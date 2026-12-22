"""Transactional storage for triage runs and per-claim event replay."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb


class PersistenceError(RuntimeError):
    """Base exception for persistence contract violations."""


class UnknownClaim(PersistenceError):
    """A run was requested for a claim that is not in the database."""


class UnknownRun(PersistenceError):
    """An event was requested for a run that is not in the database."""


class ActiveRunConflict(PersistenceError):
    """A different active run already exists for the claim."""


class RunLeaseConflict(PersistenceError):
    """A run is currently leased by another worker."""


class StaleRunLease(PersistenceError):
    """A worker attempted to write with an expired or superseded lease."""


class IdempotencyConflict(PersistenceError):
    """An idempotency key was reused with a different claim or payload."""


@dataclass(frozen=True)
class Run:
    run_id: str
    claim_id: str
    request_id: str
    thread_id: str
    claim_version: str
    status: str
    lease_epoch: int
    lease_owner: str | None
    lease_until: datetime | None


@dataclass(frozen=True)
class Event:
    claim_id: str
    sequence: int
    run_id: str
    event_key: str
    payload: dict[str, Any]
    duplicate: bool = False


@dataclass(frozen=True)
class ClaimSnapshot:
    claim_id: str
    claim_version: str
    status: str
    watermark: int


def _run_from_row(row: tuple[Any, ...]) -> Run:
    return Run(*row)


class RunStore:
    """Transactional run, lease and per-claim event store."""

    def __init__(self, dsn: str | None = None):
        self.dsn = dsn or os.environ["DATABASE_URL"]

    def start(self, claim_id: str, request_id: str) -> Run:
        if not claim_id.strip() or not request_id.strip():
            raise ValueError("claim_id and request_id are required")

        with psycopg.connect(self.dsn) as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (request_id,),
            )
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('claim:' || %s, 0))",
                (claim_id,),
            )
            existing = conn.execute(
                """SELECT run_id, claim_id, request_id, thread_id,
                          claim_version, status, lease_epoch, lease_owner, lease_until
                   FROM triage_runs WHERE request_id = %s""",
                (request_id,),
            ).fetchone()
            if existing is not None:
                run = _run_from_row(existing)
                if run.claim_id != claim_id:
                    raise IdempotencyConflict(
                        "request_id was already used for a different claim"
                    )
                return run

            claim = conn.execute(
                "SELECT claim_version FROM claims WHERE claim_id = %s",
                (claim_id,),
            ).fetchone()
            if claim is None:
                raise UnknownClaim(claim_id)

            active = conn.execute(
                """SELECT 1 FROM triage_runs
                   WHERE claim_id = %s AND status IN ('running', 'awaiting_approval')""",
                (claim_id,),
            ).fetchone()
            if active is not None:
                raise ActiveRunConflict(f"claim {claim_id!r} already has an active run")

            run = Run(
                run_id=uuid4().hex,
                claim_id=claim_id,
                request_id=request_id,
                thread_id=uuid4().hex,
                claim_version=claim[0],
                status="running",
                lease_epoch=0,
                lease_owner=None,
                lease_until=None,
            )
            conn.execute(
                """INSERT INTO triage_runs
                       (run_id, claim_id, request_id, thread_id, claim_version,
                        status, lease_epoch)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (
                    run.run_id,
                    run.claim_id,
                    run.request_id,
                    run.thread_id,
                    run.claim_version,
                    run.status,
                    run.lease_epoch,
                ),
            )
            conn.execute(
                "INSERT INTO claim_event_counters (claim_id) VALUES (%s) "
                "ON CONFLICT (claim_id) DO NOTHING",
                (claim_id,),
            )
            return run

    def acquire(
        self,
        run_id: str,
        worker_id: str,
        *,
        lease_seconds: int = 60,
        resume_approval: bool = False,
    ) -> Run:
        if not worker_id.strip():
            raise ValueError("worker_id is required")
        if lease_seconds < 3:
            raise ValueError("lease_seconds must be at least 3")

        with psycopg.connect(self.dsn) as conn:
            current = conn.execute(
                """SELECT run_id, claim_id, request_id, thread_id, claim_version,
                          status, lease_epoch, lease_owner, lease_until,
                          lease_until > clock_timestamp()
                   FROM triage_runs WHERE run_id = %s FOR UPDATE""",
                (run_id,),
            ).fetchone()
            if current is None:
                raise UnknownRun(run_id)
            if current[5] not in {"running", "awaiting_approval"}:
                raise RunLeaseConflict(f"run {run_id!r} is terminal")
            if current[5] == "awaiting_approval" and not resume_approval:
                raise RunLeaseConflict("approval-paused runs require an approved resume")
            if current[9] is True:
                raise RunLeaseConflict(f"run {run_id!r} is leased by another worker")

            resumed_status = "running" if current[5] == "awaiting_approval" else current[5]
            row = conn.execute(
                """UPDATE triage_runs
                   SET lease_epoch = lease_epoch + 1,
                       lease_owner = %s,
                       lease_until = clock_timestamp() + (%s * interval '1 second'),
                       status = %s
                   WHERE run_id = %s
                   RETURNING run_id, claim_id, request_id, thread_id, claim_version,
                             status, lease_epoch, lease_owner, lease_until""",
                (worker_id, lease_seconds, resumed_status, run_id),
            ).fetchone()
        if row is None:
            raise RunLeaseConflict(f"run {run_id!r} changed while acquiring its lease")
        return _run_from_row(row)

    def renew(
        self,
        run_id: str,
        worker_id: str,
        lease_epoch: int,
        *,
        lease_seconds: int = 60,
    ) -> datetime:
        if lease_seconds < 3:
            raise ValueError("lease_seconds must be at least 3")
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                """UPDATE triage_runs
                   SET lease_until = clock_timestamp() + (%s * interval '1 second')
                   WHERE run_id = %s AND status = 'running'
                     AND lease_owner = %s AND lease_epoch = %s
                     AND lease_until > clock_timestamp()
                   RETURNING lease_until""",
                (lease_seconds, run_id, worker_id, lease_epoch),
            ).fetchone()
            if row is None:
                raise StaleRunLease(f"lease for run {run_id!r} is no longer current")
        return row[0]

    def set_status(
        self,
        tx: Connection,
        claim_id: str,
        run_id: str,
        status: str,
        *,
        worker_id: str,
        lease_epoch: int,
    ) -> None:
        if status not in {"running", "awaiting_approval", "halted", "rejected", "completed"}:
            raise ValueError(f"unsupported run status {status!r}")
        if tx.autocommit:
            raise ValueError("set_status requires a transaction")
        row = tx.execute(
            """UPDATE triage_runs
               SET status = %s,
                   lease_owner = CASE WHEN %s = 'running' THEN lease_owner ELSE NULL END,
                   lease_until = CASE WHEN %s = 'running' THEN lease_until ELSE NULL END
               WHERE claim_id = %s AND run_id = %s AND status = 'running'
                 AND lease_owner = %s AND lease_epoch = %s
                 AND lease_until > clock_timestamp()
               RETURNING run_id""",
            (status, status, status, claim_id, run_id, worker_id, lease_epoch),
        ).fetchone()
        if row is None:
            raise StaleRunLease(f"lease for run {run_id!r} is no longer current")

    def recoverable_runs(self) -> list[Run]:
        with psycopg.connect(self.dsn) as conn:
            rows = conn.execute(
                """SELECT run_id, claim_id, request_id, thread_id, claim_version,
                          status, lease_epoch, lease_owner, lease_until
                   FROM triage_runs
                   WHERE status = 'running'
                     AND (lease_until IS NULL OR lease_until <= clock_timestamp())
                   ORDER BY started_at"""
            ).fetchall()
        return [_run_from_row(row) for row in rows]

    def get_by_thread(
        self, claim_id: str, thread_id: str, request_id: str
    ) -> Run:
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                """SELECT run_id, claim_id, request_id, thread_id, claim_version,
                          status, lease_epoch, lease_owner, lease_until
                   FROM triage_runs
                   WHERE claim_id = %s AND thread_id = %s AND request_id = %s""",
                (claim_id, thread_id, request_id),
            ).fetchone()
        if row is None:
            raise UnknownRun(thread_id)
        return _run_from_row(row)

    def read_run_after(self, run_id: str, cursor: int) -> list[Event]:
        if cursor < 0:
            raise ValueError("cursor must be non-negative")
        with psycopg.connect(self.dsn) as conn:
            rows = conn.execute(
                """SELECT claim_id, sequence, run_id, event_key, payload
                   FROM claim_events
                   WHERE run_id = %s AND sequence > %s
                   ORDER BY sequence""",
                (run_id, cursor),
            ).fetchall()
        return [Event(*row) for row in rows]

    def outcome_for(self, claim_id: str, claim_version: str) -> tuple[str, dict[str, Any]] | None:
        with psycopg.connect(self.dsn) as conn:
            row = conn.execute(
                """SELECT action_id, payload FROM outcomes
                   WHERE claim_id = %s AND claim_version = %s""",
                (claim_id, claim_version),
            ).fetchone()
        return row

    def reconcile_outcome(
        self,
        tx: Connection,
        claim_id: str,
        run_id: str,
        *,
        worker_id: str,
        lease_epoch: int,
    ) -> Event | None:
        if tx.autocommit:
            raise ValueError("reconcile_outcome requires a transaction")
        run = tx.execute(
            """SELECT claim_version FROM triage_runs
               WHERE claim_id = %s AND run_id = %s""",
            (claim_id, run_id),
        ).fetchone()
        if run is None:
            raise UnknownRun(run_id)
        outcome = tx.execute(
            """SELECT action_id, payload FROM outcomes
               WHERE claim_id = %s AND claim_version = %s""",
            (claim_id, run[0]),
        ).fetchone()
        if outcome is None:
            return None

        action_id, payload = outcome
        event = self.append(
            tx,
            claim_id,
            run_id,
            f"reconciled-outcome:{action_id}",
            {"event": "done", "data": {"action_id": action_id, "payload": payload}},
            worker_id=worker_id,
            lease_epoch=lease_epoch,
        )
        self.set_status(
            tx,
            claim_id,
            run_id,
            "completed",
            worker_id=worker_id,
            lease_epoch=lease_epoch,
        )
        return event

    def quarantine_checkpoint(
        self,
        tx: Connection,
        claim_id: str,
        run_id: str,
        thread_id: str,
        reason: str,
        *,
        worker_id: str,
        lease_epoch: int,
    ) -> None:
        allowed_reasons = {
            "checkpoint_claim_mismatch",
            "checkpoint_thread_mismatch",
            "checkpoint_schema_mismatch",
            "checkpoint_contains_unscreened_evidence",
        }
        if reason not in allowed_reasons:
            raise ValueError(f"unsupported checkpoint quarantine reason {reason!r}")
        self.set_status(
            tx,
            claim_id,
            run_id,
            "halted",
            worker_id=worker_id,
            lease_epoch=lease_epoch,
        )
        tx.execute(
            """INSERT INTO triage_checkpoint_quarantine (run_id, thread_id, reason)
               VALUES (%s, %s, %s)
               ON CONFLICT (run_id) DO NOTHING""",
            (run_id, thread_id, reason),
        )

    def append(
        self,
        tx: Connection,
        claim_id: str,
        run_id: str,
        event_key: str,
        payload: dict[str, Any],
        *,
        worker_id: str,
        lease_epoch: int,
    ) -> Event:
        if tx.autocommit:
            raise ValueError("append requires a transaction")
        if not event_key.strip():
            raise ValueError("event_key is required")

        run = tx.execute(
            """SELECT status, lease_epoch, lease_owner,
                      lease_until > clock_timestamp()
               FROM triage_runs
               WHERE claim_id = %s AND run_id = %s FOR UPDATE""",
            (claim_id, run_id),
        ).fetchone()
        if run is None:
            raise UnknownRun(run_id)
        if (
            run[0] != "running"
            or run[1] != lease_epoch
            or run[2] != worker_id
            or run[3] is not True
        ):
            raise StaleRunLease(f"lease for run {run_id!r} is no longer current")

        existing = tx.execute(
            """SELECT sequence, payload FROM claim_events
               WHERE run_id = %s AND event_key = %s""",
            (run_id, event_key),
        ).fetchone()
        if existing is not None:
            if existing[1] != payload:
                raise IdempotencyConflict(
                    f"event_key {event_key!r} was replayed with a different payload"
                )
            return Event(claim_id, existing[0], run_id, event_key, existing[1], True)

        counter = tx.execute(
            "SELECT last_sequence FROM claim_event_counters "
            "WHERE claim_id = %s FOR UPDATE",
            (claim_id,),
        ).fetchone()
        if counter is None:
            raise PersistenceError(f"missing event counter for claim {claim_id!r}")
        sequence = counter[0] + 1
        tx.execute(
            """INSERT INTO claim_events
                   (claim_id, sequence, run_id, event_key, payload)
               VALUES (%s, %s, %s, %s, %s)""",
            (claim_id, sequence, run_id, event_key, Jsonb(payload)),
        )
        tx.execute(
            "UPDATE claim_event_counters SET last_sequence = %s WHERE claim_id = %s",
            (sequence, claim_id),
        )
        return Event(claim_id, sequence, run_id, event_key, payload)

    def read_after(self, claim_id: str, cursor: int) -> list[Event]:
        if cursor < 0:
            raise ValueError("cursor must be non-negative")
        with psycopg.connect(self.dsn) as conn:
            rows = conn.execute(
                """SELECT claim_id, sequence, run_id, event_key, payload
                   FROM claim_events
                   WHERE claim_id = %s AND sequence > %s
                   ORDER BY sequence""",
                (claim_id, cursor),
            ).fetchall()
        return [Event(*row) for row in rows]

    def snapshot(self, claim_id: str) -> ClaimSnapshot:
        with psycopg.connect(self.dsn) as conn:
            with conn.transaction():
                conn.execute(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                )
                claim = conn.execute(
                    """SELECT claim_version, status
                       FROM claims WHERE claim_id = %s""",
                    (claim_id,),
                ).fetchone()
                if claim is None:
                    raise UnknownClaim(claim_id)
                counter = conn.execute(
                    "SELECT last_sequence FROM claim_event_counters WHERE claim_id = %s",
                    (claim_id,),
                ).fetchone()
                watermark = counter[0] if counter is not None else 0
        return ClaimSnapshot(claim_id, claim[0], claim[1], watermark)
