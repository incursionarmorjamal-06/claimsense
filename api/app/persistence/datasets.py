"""Validated, single-dataset publication into PostgreSQL."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb


class DatasetImportError(ValueError):
    """Dataset files or policy-manifest bindings are invalid."""


class DatasetConflictError(RuntimeError):
    """A different dataset cannot replace the active database dataset."""


@dataclass(frozen=True)
class DatasetImportResult:
    dataset_revision: str
    claims: int
    policies: int
    history: int
    already_imported: bool


def _read_records(data_dir: Path, filename: str) -> list[dict[str, Any]]:
    path = data_dir / filename
    try:
        contents = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DatasetImportError(f"cannot read {filename}: {exc}") from exc
    try:
        value = json.loads(contents)
    except json.JSONDecodeError as exc:
        raise DatasetImportError(f"invalid JSON in {filename}: {exc}") from exc
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise DatasetImportError(f"{filename} must contain an array of objects")
    return value


def _text(record: dict[str, Any], key: str, context: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise DatasetImportError(f"{context} requires a non-empty {key}")
    return value


def _iso_date(record: dict[str, Any], key: str, context: str) -> date:
    value = _text(record, key, context)
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise DatasetImportError(f"{context} has an invalid {key}") from exc


def _amount(record: dict[str, Any], key: str, context: str) -> None:
    value = record.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise DatasetImportError(f"{context} requires a non-negative integer {key}")


def _claim_version(record: dict[str, Any]) -> str:
    # Keep versions compatible with the existing MCP record hashing contract.
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode("utf-8")).hexdigest()


def _dataset_revision(
    claims: list[dict[str, Any]],
    policies: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> str:
    normalized = {
        "claims": sorted(claims, key=lambda row: row["claim_id"]),
        "policies": sorted(policies, key=lambda row: row["policy_number"]),
        "history": sorted(history, key=lambda row: (row["customer_id"], row["claim_id"])),
    }
    encoded = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_records(
    claims: list[dict[str, Any]],
    policies: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, date]]:
    if not claims or not policies:
        raise DatasetImportError("claims.json and policies.json must not be empty")

    policies_by_number: dict[str, dict[str, Any]] = {}
    policy_customers: set[str] = set()
    policy_dates: dict[str, date] = {}
    for row in policies:
        number = _text(row, "policy_number", "policy")
        if number in policies_by_number:
            raise DatasetImportError(f"duplicate policy_number {number!r}")
        _text(row, "product", f"policy {number!r}")
        policy_customers.add(_text(row, "customer_id", f"policy {number!r}"))
        _text(row, "policy_version", f"policy {number!r}")
        inception = _iso_date(row, "inception_date", f"policy {number!r}")
        expiry = _iso_date(row, "expiry_date", f"policy {number!r}")
        if expiry < inception:
            raise DatasetImportError(f"policy {number!r} expires before inception")
        _amount(row, "sum_insured", f"policy {number!r}")
        _amount(row, "deductible", f"policy {number!r}")
        policies_by_number[number] = row
        policy_dates[number] = inception

    claim_ids: set[str] = set()
    for row in claims:
        claim_id = _text(row, "claim_id", "claim")
        if claim_id in claim_ids:
            raise DatasetImportError(f"duplicate claim_id {claim_id!r}")
        claim_ids.add(claim_id)
        policy_number = _text(row, "policy_number", f"claim {claim_id!r}")
        policy = policies_by_number.get(policy_number)
        if policy is None:
            raise DatasetImportError(
                f"claim {claim_id!r} references unknown policy {policy_number!r}"
            )
        if row.get("product") != policy["product"]:
            raise DatasetImportError(
                f"claim {claim_id!r} product does not match its policy"
            )
        if _text(row, "customer_id", f"claim {claim_id!r}") != policy["customer_id"]:
            raise DatasetImportError(
                f"claim {claim_id!r} customer does not match its policy"
            )
        _text(row, "status", f"claim {claim_id!r}")
        _iso_date(row, "incident_date", f"claim {claim_id!r}")
        _iso_date(row, "reported_date", f"claim {claim_id!r}")
        _amount(row, "claimed_amount", f"claim {claim_id!r}")

    history_claim_ids: set[str] = set()
    for row in history:
        customer_id = _text(row, "customer_id", "history row")
        claim_id = _text(row, "claim_id", "history row")
        if customer_id not in policy_customers:
            raise DatasetImportError(
                f"history claim {claim_id!r} references an unknown customer"
            )
        if claim_id in history_claim_ids:
            raise DatasetImportError(f"duplicate history claim {claim_id!r}")
        history_claim_ids.add(claim_id)
        _iso_date(row, "date", f"history claim {claim_id!r}")
        _amount(row, "amount", f"history claim {claim_id!r}")

    return policies_by_number, policy_dates


def _check_policy_bindings(
    conn: psycopg.Connection, policies_by_number: dict[str, dict[str, Any]],
    policy_dates: dict[str, date],
) -> None:
    for number, policy in policies_by_number.items():
        inception = policy_dates[number]
        binding = conn.execute(
            """SELECT r.status, r.effective_from, r.effective_to, r.general_revision,
                      g.status, g.effective_from, g.effective_to
               FROM policy_revisions AS r
               LEFT JOIN policy_revisions AS g
                 ON g.product = 'GENERAL' AND g.revision = r.general_revision
               WHERE r.product = %s AND r.revision = %s""",
            (policy["product"], policy["policy_version"]),
        ).fetchone()
        if binding is None:
            raise DatasetImportError(
                f"policy {number!r} has no policy-manifest binding"
            )
        status, start, end, general_revision, general_status, general_start, general_end = binding
        if (
            status != "published"
            or general_revision is None
            or general_status != "published"
            or (start is not None and inception < start)
            or (end is not None and inception > end)
            or (general_start is not None and inception < general_start)
            or (general_end is not None and inception > general_end)
        ):
            raise DatasetImportError(
                f"policy {number!r} is not bound to published wording at inception"
            )


def _stage_dataset(
    conn: psycopg.Connection,
    claims: list[dict[str, Any]],
    policies: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> None:
    conn.execute(
        """CREATE TEMP TABLE staged_policies (
               policy_number text PRIMARY KEY,
               product text NOT NULL,
               policy_version text NOT NULL,
               inception_date date NOT NULL,
               payload jsonb NOT NULL
           ) ON COMMIT DROP"""
    )
    conn.execute(
        """CREATE TEMP TABLE staged_claims (
               claim_id text PRIMARY KEY,
               policy_number text NOT NULL REFERENCES staged_policies(policy_number),
               product text NOT NULL,
               payload jsonb NOT NULL
           ) ON COMMIT DROP"""
    )
    conn.execute(
        """CREATE TEMP TABLE staged_history (
               customer_id text NOT NULL,
               historical_claim_id text NOT NULL,
               claim_date date NOT NULL,
               payload jsonb NOT NULL,
               PRIMARY KEY (customer_id, historical_claim_id)
           ) ON COMMIT DROP"""
    )
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO staged_policies
                   (policy_number, product, policy_version, inception_date, payload)
               VALUES (%s, %s, %s, %s, %s)""",
            [
                (
                    row["policy_number"],
                    row["product"],
                    row["policy_version"],
                    date.fromisoformat(row["inception_date"]),
                    Jsonb(row),
                )
                for row in policies
            ],
        )
        cursor.executemany(
            """INSERT INTO staged_claims (claim_id, policy_number, product, payload)
               VALUES (%s, %s, %s, %s)""",
            [
                (
                    row["claim_id"],
                    row["policy_number"],
                    row["product"],
                    Jsonb(row),
                )
                for row in claims
            ],
        )
        cursor.executemany(
            """INSERT INTO staged_history
                   (customer_id, historical_claim_id, claim_date, payload)
               VALUES (%s, %s, %s, %s)""",
            [
                (
                    row["customer_id"],
                    row["claim_id"],
                    date.fromisoformat(row["date"]),
                    Jsonb(row),
                )
                for row in history
            ],
        )


def _verify_reimport(
    conn: psycopg.Connection,
    dataset_revision: str,
    claims: list[dict[str, Any]],
    policies: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> None:
    stored_claims = {
        row[0]: row[1:]
        for row in conn.execute(
            "SELECT claim_id, payload, dataset_revision FROM claims"
        ).fetchall()
    }
    expected_claims = {
        row["claim_id"]: (row, dataset_revision)
        for row in claims
    }
    stored_policies = {
        row[0]: row[1:]
        for row in conn.execute(
            """SELECT policy_number, product, policy_version, payload, dataset_revision
               FROM policy_records"""
        ).fetchall()
    }
    expected_policies = {
        row["policy_number"]: (
            row["product"],
            row["policy_version"],
            row,
            dataset_revision,
        )
        for row in policies
    }
    stored_history = {
        (row[0], row[1]): row[2:]
        for row in conn.execute(
            """SELECT customer_id, historical_claim_id, claim_date, payload,
                      dataset_revision
               FROM claim_history"""
        ).fetchall()
    }
    expected_history = {
        (row["customer_id"], row["claim_id"]): (
            date.fromisoformat(row["date"]),
            row,
            dataset_revision,
        )
        for row in history
    }
    if (
        stored_claims != expected_claims
        or stored_policies != expected_policies
        or stored_history != expected_history
    ):
        raise DatasetConflictError(
            "active dataset rows differ from the source; refusing to overwrite runtime state"
        )


def import_dataset(data_dir: str | Path, dsn: str) -> DatasetImportResult:
    """Validate and publish one DATA_DIR seed against imported policy revisions."""
    root = Path(data_dir)
    claims = _read_records(root, "claims.json")
    policies = _read_records(root, "policies.json")
    history = _read_records(root, "claim_history.json")
    policies_by_number, policy_dates = _validate_records(claims, policies, history)
    revision = _dataset_revision(claims, policies, history)

    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(45217003)")
        _stage_dataset(conn, claims, policies, history)
        mismatch = conn.execute(
            """SELECT c.claim_id
               FROM staged_claims AS c
               JOIN staged_policies AS p USING (policy_number)
               WHERE c.product <> p.product
               LIMIT 1"""
        ).fetchone()
        if mismatch is not None:
            raise DatasetImportError(
                f"claim {mismatch[0]!r} product does not match its staged policy"
            )
        # Use the wording importer's lock so a publish cannot change bindings
        # between validation and commit.
        conn.execute("SELECT pg_advisory_xact_lock(45217002)")
        _check_policy_bindings(conn, policies_by_number, policy_dates)

        active = conn.execute(
            "SELECT dataset_revision FROM dataset_state WHERE singleton = true FOR UPDATE"
        ).fetchone()
        if active is not None:
            if active[0] != revision:
                raise DatasetConflictError(
                    "database already contains another active seed; use an isolated database"
                )
            _verify_reimport(conn, revision, claims, policies, history)
            return DatasetImportResult(
                revision, len(claims), len(policies), len(history), True
            )

        conn.execute(
            """INSERT INTO dataset_revisions (dataset_revision, content_hash, status)
               VALUES (%s, %s, 'staging')""",
            (revision, revision),
        )
        with conn.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO policy_records
                       (policy_number, product, policy_version, payload, dataset_revision)
                   VALUES (%s, %s, %s, %s, %s)""",
                [
                    (
                        row["policy_number"],
                        row["product"],
                        row["policy_version"],
                        Jsonb(row),
                        revision,
                    )
                    for row in policies
                ],
            )
            cursor.executemany(
                """INSERT INTO claims
                       (claim_id, claim_version, status, payload, dataset_revision)
                   VALUES (%s, %s, %s, %s, %s)""",
                [
                    (
                        row["claim_id"],
                        _claim_version(row),
                        row["status"],
                        Jsonb(row),
                        revision,
                    )
                    for row in claims
                ],
            )
            cursor.executemany(
                """INSERT INTO claim_history
                       (customer_id, historical_claim_id, claim_date, payload, dataset_revision)
                   VALUES (%s, %s, %s, %s, %s)""",
                [
                    (
                        row["customer_id"],
                        row["claim_id"],
                        date.fromisoformat(row["date"]),
                        Jsonb(row),
                        revision,
                    )
                    for row in history
                ],
            )
        conn.execute(
            "UPDATE dataset_revisions SET status = 'active' WHERE dataset_revision = %s",
            (revision,),
        )
        conn.execute(
            "INSERT INTO dataset_state (singleton, dataset_revision) VALUES (true, %s)",
            (revision,),
        )

    return DatasetImportResult(revision, len(claims), len(policies), len(history), False)
