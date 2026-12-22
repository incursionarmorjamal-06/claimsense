"""Claim intake endpoint for the standalone mobile app.

Creates a new open claim bound to an existing policy record, appends it to the
shared evidence dataset and registers it in Postgres so triage foreign keys
resolve. Intended for the local demo; any authenticated reviewer may file.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from backend.app.auth import get_current_reviewer
from backend.app.routes.triage import _journal, _require_claim_access

router = APIRouter(prefix="/intake", tags=["intake"])

CLAIM_PREFIX = "CLM-MOB-"
_write_lock = asyncio.Lock()


class EstimateIn(BaseModel):
    parts: int = Field(ge=0)
    labour: int = Field(ge=0)


class ItemIn(BaseModel):
    item: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=100)
    amount: int = Field(ge=0)


class IntakeClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product: Literal["MOTOR", "HOME", "TRAVEL"]
    claim_type: str = Field(min_length=1, max_length=100)
    incident_date: date
    reported_date: date
    claimed_amount: int = Field(gt=0)
    claimant_statement: str = Field(min_length=1, max_length=20000)
    documents_received: list[str] = []
    estimate: EstimateIn | None = None
    vehicle_age_years: float | None = None
    trip_destination: str | None = None
    baggage_delay_hours: int | None = None
    items: list[ItemIn] | None = None


def _data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", "data"))


def _read_json(name: str) -> list[dict]:
    try:
        return json.loads((_data_dir() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "evidence dataset unavailable") from exc


def _pick_policy(product: str) -> dict:
    policies = [row for row in _read_json("policies.json") if row.get("product") == product]
    if not policies:
        raise HTTPException(503, f"no policy records for product {product}")
    policies.sort(key=lambda row: row["policy_number"])
    return policies[0]


def _next_claim_id(existing: list[dict]) -> str:
    highest = 0
    for row in existing:
        claim_id = row.get("claim_id", "")
        if claim_id.startswith(CLAIM_PREFIX) and claim_id[len(CLAIM_PREFIX):].isdigit():
            highest = max(highest, int(claim_id[len(CLAIM_PREFIX):]))
    return f"{CLAIM_PREFIX}{highest + 1:04d}"


def _append_claim(record: dict) -> None:
    """Append the claim to the shared claims.json evidence file atomically."""
    path = _data_dir() / "claims.json"
    rows = _read_json("claims.json")
    rows.append(record)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".claims-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, ensure_ascii=False)
        os.chmod(tmp, 0o444)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise HTTPException(503, "evidence dataset is not writable") from exc


async def _active_dataset_revision() -> str | None:
    async with await _journal() as db:
        row = await (await db.execute(
            "SELECT dataset_revision FROM dataset_state WHERE singleton = true"
        )).fetchone()
    return row[0] if row else None


def _claim_version(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode("utf-8")).hexdigest()


@router.post("/claims", status_code=201)
async def create_claim(body: IntakeClaimIn, request: Request):
    await get_current_reviewer(request)
    policy = _pick_policy(body.product)

    record: dict = {
        "claim_id": "",
        "policy_number": policy["policy_number"],
        "customer_id": policy["customer_id"],
        "product": body.product,
        "claim_type": body.claim_type,
        "incident_date": body.incident_date.isoformat(),
        "reported_date": body.reported_date.isoformat(),
        "status": "open",
        "claimed_amount": body.claimed_amount,
        "documents_received": body.documents_received,
        "claimant_statement": body.claimant_statement,
    }
    if body.estimate is not None:
        record["estimate"] = {"parts": body.estimate.parts, "labour": body.estimate.labour}
    if body.vehicle_age_years is not None:
        record["vehicle"] = {"age_years": body.vehicle_age_years}
    if body.trip_destination is not None or body.baggage_delay_hours is not None:
        record["trip"] = {
            key: value for key, value in {
                "destination": body.trip_destination,
                "baggage_delay_hours": body.baggage_delay_hours,
            }.items() if value is not None
        }
    if body.items:
        record["items"] = [item.model_dump() for item in body.items]

    async with _write_lock:
        record["claim_id"] = _next_claim_id(_read_json("claims.json"))
        _append_claim(record)
        revision = await _active_dataset_revision()
        try:
            async with await _journal() as db:
                await db.execute(
                    """INSERT INTO claims (claim_id, claim_version, status, payload, dataset_revision)
                       VALUES (%s, %s, 'open', %s, %s)""",
                    (record["claim_id"], _claim_version(record), Jsonb(record), revision),
                )
        except Exception:
            rows = [row for row in _read_json("claims.json") if row.get("claim_id") != record["claim_id"]]
            path = _data_dir() / "claims.json"
            fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".claims-", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(rows, handle, ensure_ascii=False)
            os.chmod(tmp, 0o444)
            os.replace(tmp, path)
            raise HTTPException(503, "claim registration failed") from None

    return {
        "claim_id": record["claim_id"],
        "policy_number": record["policy_number"],
        "customer_id": record["customer_id"],
        "product": record["product"],
        "status": "open",
    }


@router.get("/claims/{claim_id}/status")
async def claim_status(claim_id: str, request: Request):
    """Latest recorded outcome and payout delivery state for a claim."""
    reviewer = await get_current_reviewer(request)
    _require_claim_access(reviewer, claim_id)
    async with await _journal() as db:
        outcome = await (await db.execute(
            "SELECT payload, recorded_at FROM outcomes WHERE claim_id=%s ORDER BY recorded_at DESC LIMIT 1",
            (claim_id,),
        )).fetchone()
        payouts = await (await db.execute(
            """SELECT p.action_id, p.amount, p.delivery_state, p.receipt
               FROM payout_outbox p JOIN outcomes o USING (action_id)
               WHERE o.claim_id=%s ORDER BY p.action_id""",
            (claim_id,),
        )).fetchall()
    return {
        "claim_id": claim_id,
        "outcome": None if outcome is None else {
            "decision": outcome[0].get("decision"),
            "payout_amount": outcome[0].get("payout_amount"),
            "primary_clause": outcome[0].get("primary_clause"),
            "rationale": outcome[0].get("rationale"),
            "recorded_at": outcome[1].isoformat() if outcome[1] else None,
        },
        "payouts": [
            {"action_id": row[0], "amount": row[1], "delivery_state": row[2], "receipt": row[3]}
            for row in payouts
        ],
    }
