"""Role-scoped operational dashboards and read-only diagnostics."""
from __future__ import annotations

import asyncio
import os
from datetime import date, datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from psycopg import AsyncConnection
from pydantic import BaseModel

from backend.app import jobs
from backend.app.auth import AuthReviewer, can_debug_runs, can_view_roi, get_current_reviewer
from backend.app.routes.triage import _mcp_read, run_active

router = APIRouter(tags=["dashboards"])

_MAX_DIAGNOSTIC_EVENTS = 20
_MCP_LIST_TOOLS = frozenset({"list_claims", "list_open_claims"})
_MCP_CLAIM_TOOLS = frozenset({"get_claim", "get_policy", "get_claim_history"})
_PRE_ASSESSMENT_STOP_REASONS = {
    "assessment_budget_unavailable",
    "attempt_marker_not_persisted",
    "completion_token_budget_exceeded",
    "context_budget_exceeded",
    "cost_budget_exceeded",
    "embedding_retrieval_unavailable",
    "invalid_model_configuration",
    "policy_wording_unavailable",
    "price_unknown",
    "prompt_token_budget_exceeded",
}


async def _journal() -> AsyncConnection:
    return await AsyncConnection.connect(os.environ["DATABASE_URL"])


async def require_roi(request: Request) -> AuthReviewer:
    reviewer = await get_current_reviewer(request)
    if not can_view_roi(reviewer.role):
        raise HTTPException(403, "leader or admin role required")
    return reviewer


async def require_debug(request: Request) -> AuthReviewer:
    reviewer = await get_current_reviewer(request)
    if not can_debug_runs(reviewer.role):
        raise HTTPException(403, "dev or admin role required")
    return reviewer


@router.get("/dev/mcp/tools")
async def mcp_tools(request: Request):
    await require_debug(request)
    try:
        async with asyncio.timeout(10):
            tools = await _mcp_read.list_tools()
    except Exception:
        raise HTTPException(502, "MCP tool catalog unavailable") from None
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.inputSchema,
            "output_schema": tool.outputSchema,
            "runnable": tool.name in _MCP_LIST_TOOLS or tool.name in _MCP_CLAIM_TOOLS,
        }
        for tool in tools
    ]


class McpToolCall(BaseModel):
    arguments: dict[str, Any]


@router.post("/dev/mcp/tools/{tool_name}/run")
async def run_mcp_tool(tool_name: str, call: McpToolCall, request: Request):
    reviewer = await require_debug(request)
    if tool_name in _MCP_CLAIM_TOOLS:
        claim_id = call.arguments.get("claim_id")
        if set(call.arguments) != {"claim_id"} or not isinstance(claim_id, str) or not claim_id.strip():
            raise HTTPException(422, "Enter a claim_id string.")
        if claim_id not in reviewer.claim_ids:
            raise HTTPException(403, "Claim access required.")
    elif tool_name in _MCP_LIST_TOOLS:
        if call.arguments:
            raise HTTPException(422, "This tool takes no arguments.")
    else:
        raise HTTPException(403, "This tool requires the approval or delivery workflow.")

    try:
        async with asyncio.timeout(10):
            result = await _mcp_read.call(tool_name, call.arguments)
    except TimeoutError:
        raise HTTPException(504, "The MCP tool timed out.") from None
    except Exception:
        raise HTTPException(502, "The MCP tool could not complete the call.") from None

    if tool_name in _MCP_LIST_TOOLS and reviewer.role != "admin":
        result = [row for row in result if row.get("claim_id") in reviewer.claim_ids]
    return {"result": result}


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


async def _queue_metrics() -> dict[str, Any]:
    try:
        rows = await _mcp_read.call("list_open_claims")
    except Exception:
        raise HTTPException(502, "claims queue unavailable") from None
    by_status: dict[str, int] = {}
    claimed_total = 0
    oldest_days: int | None = None
    today = date.today()
    for row in rows:
        status = str(row.get("status") or "unknown")
        by_status[status] = by_status.get(status, 0) + 1
        claimed_total += int(row.get("claimed_amount") or 0)
        incident = row.get("incident_date")
        if isinstance(incident, str):
            try:
                age = (today - date.fromisoformat(incident)).days
                oldest_days = age if oldest_days is None else max(oldest_days, age)
            except ValueError:
                pass
    return {
        "total_open": len(rows),
        "claimed_amount_total": claimed_total,
        "by_status": by_status,
        "oldest_open_days": oldest_days,
    }


async def _outcome_metrics(db: AsyncConnection) -> dict[str, Any]:
    rows = await (await db.execute("SELECT payload, recorded_at FROM outcomes")).fetchall()
    by_decision: dict[str, int] = {}
    payout_total = 0
    last_recorded_at = None
    for payload, recorded_at in rows:
        payload = payload or {}
        decision = str(payload.get("decision") or "unknown")
        by_decision[decision] = by_decision.get(decision, 0) + 1
        payout_total += int(payload.get("payout_amount") or 0)
        if last_recorded_at is None or recorded_at > last_recorded_at:
            last_recorded_at = recorded_at
    return {
        "total": len(rows),
        "by_decision": by_decision,
        "payout_amount_total": payout_total,
        "last_recorded_at": last_recorded_at,
    }


async def _approval_metrics(db: AsyncConnection) -> dict[str, int]:
    rows = await (await db.execute("SELECT status, COUNT(*) FROM approvals GROUP BY status")).fetchall()
    return {str(status): int(count) for status, count in rows}


async def _payout_metrics(db: AsyncConnection) -> dict[str, dict[str, Any]]:
    rows = await (await db.execute(
        """SELECT delivery_state, COUNT(*), COALESCE(SUM(amount),0), COALESCE(AVG(attempt_count),0)
           FROM payout_outbox GROUP BY delivery_state"""
    )).fetchall()
    return {
        str(state): {
            "count": int(count),
            "amount_total": int(amount),
            "avg_attempts": round(float(avg_attempts or 0), 2),
        }
        for state, count, amount, avg_attempts in rows
    }


async def _cost_metrics(db: AsyncConnection) -> dict[str, Any]:
    rows = await (await db.execute(
        "SELECT payload FROM triage_events WHERE event='decision'"
    )).fetchall()
    assessed = len(rows)
    total_tokens = 0
    total_cost = 0.0
    runs_with_cost = 0
    total_latency = 0
    measured_latency = 0
    unknown_usage = 0
    for (payload,) in rows:
        payload = payload or {}
        tokens = payload.get("tokens")
        if isinstance(tokens, int):
            total_tokens += tokens
        cost = payload.get("cost_usd")
        if isinstance(cost, (int, float)):
            total_cost += float(cost)
            runs_with_cost += 1
        elif (
            payload.get("status") == "halted"
            and payload.get("stop_reason") in _PRE_ASSESSMENT_STOP_REASONS
        ):
            # These runs stopped before sending an assessment request, so their assessment cost is zero.
            runs_with_cost += 1
        elif payload.get("usage_status") == "unknown":
            unknown_usage += 1
        latency = payload.get("latency_ms")
        if isinstance(latency, int):
            total_latency += latency
            measured_latency += 1
    return {
        "assessed_runs": assessed,
        "runs_with_cost": runs_with_cost,
        "total_tokens": total_tokens,
        "total_cost_usd": round(total_cost, 6),
        "avg_cost_usd": round(total_cost / runs_with_cost, 6) if runs_with_cost else None,
        "avg_latency_ms": round(total_latency / measured_latency) if measured_latency else None,
        "unknown_usage_runs": unknown_usage,
    }


@router.get("/leader/roi")
async def roi_dashboard(request: Request):
    await require_roi(request)
    async with await _journal() as db:
        outcomes = await _outcome_metrics(db)
        approvals = await _approval_metrics(db)
        payouts = await _payout_metrics(db)
        cost = await _cost_metrics(db)
    return _jsonable({
        "generated_at": datetime.now(timezone.utc),
        "queue": await _queue_metrics(),
        "outcomes": outcomes,
        "approvals": approvals,
        "payouts": payouts,
        "cost": cost,
    })


async def _latest_event(db: AsyncConnection, thread_id: str):
    return await (await db.execute(
        """SELECT seq,event,payload FROM triage_events
           WHERE thread_id=%s ORDER BY seq DESC LIMIT 1""",
        (thread_id,),
    )).fetchone()


async def _event_count(db: AsyncConnection, thread_id: str) -> int:
    row = await (await db.execute(
        "SELECT COUNT(*) FROM triage_events WHERE thread_id=%s",
        (thread_id,),
    )).fetchone()
    return int(row[0]) if row else 0


async def _run_diagnostics(db: AsyncConnection, claim_id: str, thread_id: str) -> dict[str, Any]:
    proposals = await (await db.execute(
        """SELECT proposal_version, checkpoint_id, claim_version, source_fingerprint, created_at
           FROM triage_api_proposals WHERE thread_id=%s ORDER BY proposal_version""",
        (thread_id,),
    )).fetchall()
    approvals = await (await db.execute(
        """SELECT a.approval_id, a.status, a.reviewer_id, a.expires_at, a.created_at, a.consumed_at
           FROM approvals a JOIN claim_proposals p
             ON p.proposal_id=a.proposal_id AND p.claim_id=a.claim_id
           WHERE p.run_id=%s ORDER BY a.created_at""",
        (thread_id,),
    )).fetchall()
    outcomes = await (await db.execute(
        "SELECT action_id, claim_version, payload, recorded_at FROM outcomes WHERE claim_id=%s",
        (claim_id,),
    )).fetchall()
    payouts = await (await db.execute(
        """SELECT p.action_id, p.amount, p.delivery_state, p.attempt_count,
                  p.next_attempt_at, p.receipt
           FROM payout_outbox p JOIN outcomes o USING (action_id)
           WHERE o.claim_id=%s ORDER BY p.action_id""",
        (claim_id,),
    )).fetchall()
    latest = await _latest_event(db, thread_id)
    tail = await (await db.execute(
        """SELECT seq,event,payload FROM triage_events
           WHERE thread_id=%s ORDER BY seq DESC LIMIT %s""",
        (thread_id, _MAX_DIAGNOSTIC_EVENTS),
    )).fetchall()
    return {
        "claim_id": claim_id,
        "thread_id": thread_id,
        "active": await run_active(thread_id),
        "event_count": await _event_count(db, thread_id),
        "latest_event": None if latest is None else {
            "seq": latest[0], "event": latest[1], "payload": latest[2],
        },
        "events_tail": [
            {"seq": seq, "event": event, "payload": payload}
            for seq, event, payload in reversed(tail)
        ],
        "proposals": [
            {
                "proposal_version": row[0], "checkpoint_id": row[1],
                "claim_version": row[2], "source_fingerprint": row[3],
                "created_at": row[4],
            }
            for row in proposals
        ],
        "approvals": [
            {
                "approval_id": row[0], "status": row[1], "reviewer_id": row[2],
                "expires_at": row[3], "created_at": row[4], "consumed_at": row[5],
            }
            for row in approvals
        ],
        "outcomes": [
            {"action_id": row[0], "claim_version": row[1], "payload": row[2], "recorded_at": row[3]}
            for row in outcomes
        ],
        "payouts": [
            {
                "action_id": row[0], "amount": row[1], "delivery_state": row[2],
                "attempt_count": row[3], "next_attempt_at": row[4], "receipt": row[5],
            }
            for row in payouts
        ],
    }


@router.get("/dev/diagnostics/claims/{claim_id}")
async def claim_diagnostics(claim_id: str, request: Request):
    await require_debug(request)
    async with await _journal() as db:
        claim = await (await db.execute(
            "SELECT claim_id, claim_version, status FROM claims WHERE claim_id=%s",
            (claim_id,),
        )).fetchone()
        starts = await (await db.execute(
            "SELECT thread_id, request_key FROM triage_starts WHERE claim_id=%s ORDER BY thread_id",
            (claim_id,),
        )).fetchall()
        runs = [
            await _run_diagnostics(db, claim_id, thread_id)
            for thread_id, _request_key in starts
        ]
    return _jsonable({
        "claim": None if claim is None else {
            "claim_id": claim[0], "claim_version": claim[1], "status": claim[2],
        },
        "runs": runs,
        "generated_at": datetime.now(timezone.utc),
    })


@router.get("/dev/diagnostics/runs/{thread_id}")
async def run_diagnostics(thread_id: str, request: Request):
    await require_debug(request)
    async with await _journal() as db:
        start = await (await db.execute(
            "SELECT claim_id FROM triage_starts WHERE thread_id=%s",
            (thread_id,),
        )).fetchone()
        if start is None:
            raise HTTPException(404, "unknown run")
        diagnostics = await _run_diagnostics(db, start[0], thread_id)
    return _jsonable({**diagnostics, "generated_at": datetime.now(timezone.utc)})


@router.get("/dev/diagnostics/stuck")
async def stuck_diagnostics(request: Request):
    await require_debug(request)
    async with await _journal() as db:
        rows = await (await db.execute(
            """SELECT s.claim_id, s.thread_id, e.seq, e.event, e.payload
               FROM triage_starts s
               JOIN LATERAL (
                   SELECT seq,event,payload FROM triage_events e
                   WHERE e.thread_id=s.thread_id ORDER BY seq DESC LIMIT 1
               ) e ON true
               ORDER BY s.claim_id, s.thread_id"""
        )).fetchall()
        payouts = await (await db.execute(
            """SELECT p.action_id, o.claim_id, p.delivery_state, p.attempt_count,
                      p.next_attempt_at, p.receipt
               FROM payout_outbox p JOIN outcomes o USING (action_id)
               WHERE p.delivery_state IN ('FAILED','UNKNOWN')
                  OR (p.delivery_state IN ('PENDING','IN_FLIGHT')
                      AND p.next_attempt_at < clock_timestamp())
               ORDER BY o.claim_id, p.action_id"""
        )).fetchall()
    runs = []
    for claim_id, thread_id, seq, event, payload in rows:
        active = await run_active(thread_id)
        reasons = []
        if event not in jobs.TERMINAL_EVENTS:
            reasons.append("no_terminal_event")
        if active:
            reasons.append("active")
        if reasons:
            runs.append({
                "claim_id": claim_id,
                "thread_id": thread_id,
                "last_seq": seq,
                "last_event": event,
                "last_payload": payload,
                "active": active,
                "reasons": reasons,
            })
    return _jsonable({
        "runs": runs,
        "payouts": [
            {
                "action_id": row[0], "claim_id": row[1], "delivery_state": row[2],
                "attempt_count": row[3], "next_attempt_at": row[4], "receipt": row[5],
            }
            for row in payouts
        ],
        "generated_at": datetime.now(timezone.utc),
    })
