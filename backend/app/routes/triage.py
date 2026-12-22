"""HTTP routes for ClaimSense (contracts section 5.1)."""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from typing import AsyncIterator

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from langgraph.types import Command
from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from backend.app import auto_triage, jobs
from backend.app.agent.graph import McpClient, build_graph, new_thread_id
from backend.app.approval.postgres import stage_approval
from backend.app.approval.service import ReviewError
from backend.app.auth import AuthReviewer, can_access_claims, get_current_reviewer
from backend.app.contracts import (
    ApprovalIn,
    AutoTriageIn,
    ClaimDetail,
    ClaimRun,
    ClaimSummary,
    TriageResult,
    TriageStatus,
)
from backend.app.guards.guardrails import screen_claimant_text
from backend.app.observability import RunStatus, start_run_trace

router = APIRouter()
assessment_router = APIRouter()


def evaluation_profile() -> bool:
    return os.environ.get("CLAIMSENSE_PROFILE", "interactive").lower() == "evaluation"

_mcp_read = McpClient()
_running: dict[str, asyncio.Task] = {}
_reviewing: set[str] = set()


def run_is_active(thread_id: str) -> bool:
    task = _running.get(thread_id)
    return task is not None and not task.done()


async def run_active(thread_id: str) -> bool:
    if jobs.execution_mode() == "queue":
        return await jobs.has_active(thread_id)
    return run_is_active(thread_id)


def _halted_done_payload(claim_id: str, thread_id: str) -> dict:
    return {
        "claim_id": claim_id,
        "run_id": thread_id,
        "thread_id": thread_id,
        "decision": "NEEDS_INFO",
        "payout_amount": 0,
        "primary_clause": "",
        "cited_clauses": [],
        "missing_documents": [],
        "fraud_indicators": [],
        "rationale": "",
        "status": "halted",
        "stop_reason": "cancelled",
        "tokens": None,
        "cost_usd": None,
        "usage_status": "unknown",
        "latency_ms": 0,
    }


async def drain_runs() -> None:
    await asyncio.gather(*tuple(_running.values()), return_exceptions=True)


def _sse(event: str, data: dict, cursor: str) -> str:
    return f"id: {cursor}\nevent: {event}\ndata: {json.dumps(data)}\n\n"


def _require_claim_access(reviewer: AuthReviewer, claim_id: str) -> None:
    if reviewer.role == "admin":
        return
    if not can_access_claims(reviewer.role) or claim_id not in reviewer.claim_ids:
        raise HTTPException(403, "claim not authorized")


# ----------------------------- queue & detail -----------------------------

async def _display_claim_statuses(statuses: dict[str, str]) -> dict[str, str]:
    claim_ids = [claim_id for claim_id, status in statuses.items() if status in ("open", "approved")]
    if not claim_ids:
        return statuses
    async with await _journal() as db:
        assessments = await (await db.execute(
            """SELECT DISTINCT ON (s.claim_id) s.claim_id,
                     CASE WHEN e.payload->>'status' = 'awaiting_approval' AND EXISTS (
                         SELECT 1 FROM triage_events terminal
                         WHERE terminal.thread_id = e.thread_id AND terminal.seq > e.seq
                           AND (terminal.event = 'error' OR
                                (terminal.event = 'done' AND terminal.payload->>'status' = 'halted'))
                     ) THEN NULL ELSE e.payload->>'status' END
               FROM triage_starts s
               JOIN triage_events e ON e.thread_id = s.thread_id
               JOIN api_claim_versions v ON v.claim_id = s.claim_id
               WHERE s.claim_id = ANY(%s)
                 AND e.event IN ('decision', 'done')
                 AND e.payload->'claim_version' = to_jsonb(v.version)
               ORDER BY s.claim_id, e.seq DESC""",
            (claim_ids,),
        )).fetchall()
        outcomes = await (await db.execute(
            """SELECT DISTINCT ON (o.claim_id) o.claim_id, o.payload->>'decision', p.delivery_state
               FROM outcomes o
               JOIN claims c ON c.claim_id = o.claim_id AND c.claim_version = o.claim_version
               LEFT JOIN payout_outbox p ON p.action_id = o.action_id
               WHERE o.claim_id = ANY(%s)
               ORDER BY o.claim_id, o.recorded_at DESC""",
            (claim_ids,),
        )).fetchall()
    assessment_badges = {
        "awaiting_approval": "approval_required",
        "info_requested": "needs_info",
        "referred": "siu_required",
        "rejected": "rejected",
    }
    payout_badges = {
        "PENDING": "payout_pending",
        "IN_FLIGHT": "payout_in_progress",
        "SUCCEEDED": "payout_sent",
        "UNKNOWN": "payout_unconfirmed",
        "FAILED": "payout_failed",
    }
    display = dict(statuses)
    for claim_id, status in assessments:
        if statuses[claim_id] == "open" and status in assessment_badges:
            display[claim_id] = assessment_badges[status]
    for claim_id, decision, delivery_state in outcomes:
        display[claim_id] = ("not_covered" if decision == "NOT_COVERED"
                             else payout_badges.get(delivery_state, "approved"))
    return display


@router.get("/claims", response_model=list[ClaimSummary])
async def list_claims(request: Request):
    reviewer = await get_current_reviewer(request)
    if not can_access_claims(reviewer.role):
        return []
    rows = await _mcp_read.call("list_claims")
    if reviewer.role != "admin":
        rows = [row for row in rows if row.get("claim_id") in reviewer.claim_ids]
    statuses = await _display_claim_statuses({r["claim_id"]: r["status"] for r in rows})
    return [ClaimSummary(
        **{k: r.get(k) for k in ("claim_id", "product", "claim_type", "claimed_amount",
                                "incident_date", "reported_date")},
        status=statuses[r["claim_id"]],
    ) for r in rows]


@router.get("/auto-triage")
async def get_auto_triage(request: Request):
    reviewer = await get_current_reviewer(request)
    if not can_access_claims(reviewer.role):
        raise HTTPException(403, "claims access required")
    available = jobs.execution_mode() == "queue"
    return {"enabled": available and await auto_triage.is_enabled(reviewer.reviewer_id),
            "available": available}


@router.post("/auto-triage")
async def update_auto_triage(request: Request, body: AutoTriageIn):
    reviewer = await get_current_reviewer(request)
    if not can_access_claims(reviewer.role):
        raise HTTPException(403, "claims access required")
    if jobs.execution_mode() != "queue":
        raise HTTPException(409, "auto-triage requires the agent worker")
    await auto_triage.set_enabled(reviewer.reviewer_id, body.enabled)
    return {"enabled": body.enabled, "available": True}


@router.get("/claims/{claim_id}", response_model=ClaimDetail)
async def get_claim(claim_id: str, request: Request):
    reviewer = await get_current_reviewer(request)
    _require_claim_access(reviewer, claim_id)
    try:
        claim = await _mcp_read.call("get_claim", {"claim_id": claim_id})
        policy = await _mcp_read.call("get_policy", {"claim_id": claim_id})
    except Exception:
        raise HTTPException(404, "claim unavailable")
    g = screen_claimant_text(claim.get("claimant_statement", ""))
    claim_version = await _claim_contract_version(claim_id, _source_fingerprint(claim))
    statuses = await _display_claim_statuses({claim_id: claim["status"]})
    latest_run = None
    if jobs.execution_mode() == "queue":
        async with await _journal() as db:
            run = await auto_triage.latest_run(db, claim_id)
        if run:
            latest_run = ClaimRun(thread_id=run[0], request_key=run[1])
    return ClaimDetail(
        latest_run=latest_run,
        **{k: claim.get(k) for k in
           ("claim_id", "product", "claim_type", "claimed_amount",
            "incident_date", "reported_date")},
        status=statuses[claim_id],
        claim_version=claim_version,
        policy_number=policy["policy_number"],
        documents_received=claim.get("documents_received", []),
        claimant_statement=g.text,
        vehicle={k: v for k, v in (claim.get("vehicle") or {}).items() if k == "age_years"},
        estimate=claim.get("estimate"),
        items=[{k: v for k, v in item.items() if k in {"category", "amount"}}
               for item in claim.get("items") or []],
        trip={k: v for k, v in (claim.get("trip") or {}).items() if k == "baggage_delay_hours"},
        policy={k: v for k, v in policy.items()
                if k not in {"claim_id", "customer_id", "policy_number"}},
    )


# ----------------------------- triage -----------------------------

NODE_STATUS = {
    "load_claim": "loading claim", "screen_input": "screening claimant statement",
    "fraud_check": "fraud check", "retrieve_clauses": "retrieving clauses",
    "assess": "assessing coverage", "settle": "calculating payout",
    "validate_output": "validating output", "approval_gate": "waiting for approval",
    "act": "writing outcome", "halt": "halted",
}


def _result_from_state(
    state: dict,
    thread_id: str,
    started: float,
    *,
    claim_version: int | None = None,
    proposal_version: int | None = None,
) -> TriageResult:
    status_map: dict[str, TriageStatus] = {
        "COVERED": "awaiting_approval", "NOT_COVERED": "awaiting_approval",
        "NEEDS_INFO": "info_requested", "REFER_SIU": "referred",
    }
    outcome = (state.get("act_payload") or {}).get("outcome")
    status: TriageStatus
    if state.get("stop_reason") == "rejected_by_handler":
        status = "rejected"
    elif state.get("stop_reason"):
        status = "halted"
    elif state.get("assess_only"):
        status = "assessed"
    elif outcome == "recorded":
        status = "recorded"
    elif outcome == "info_requested":
        status = "info_requested"
    elif outcome == "referred":
        status = "referred"
    elif state.get("approval", {}).get("approve") is False and "approval" in state:
        status = "rejected"
    else:
        status = status_map.get(state.get("decision", ""), "awaiting_approval")
    return TriageResult(
        claim_id=state["claim_id"], run_id=thread_id,
        claim_version=claim_version,
        proposal_version=proposal_version,
        action_id=state.get("action_id"),
        delivery_state=state.get("delivery_state"),
        decision=state.get("decision", "NEEDS_INFO"),
        payout_amount=int(state.get("payout_amount", 0) or 0),
        primary_clause=state.get("primary_clause", ""),
        cited_clauses=state.get("cited_clauses", []),
        citation_snapshots=state.get("retrieved", []),
        missing_documents=state.get("missing_documents", []),
        fraud_indicators=state.get("fraud_list", state.get("fraud_indicators", [])),
        rationale=state.get("rationale", ""),
        status=status, stop_reason=state.get("stop_reason"),
        thread_id=thread_id, tokens=state.get("tokens"), cost_usd=state.get("cost_usd"),
        usage_status=state.get("usage_status", "unknown"),
        latency_ms=int((time.time() - started) * 1000))


def _approval_payload(
    state: dict, thread_id: str, claim_version: int, proposal_version: int
) -> dict:
    return {
        "thread_id": thread_id,
        "action": "record_decision",
        "proposal_version": proposal_version,
        "claim_version": claim_version,
        "payload": {
            "claim_id": state["claim_id"], "decision": state.get("decision"),
            "payout_amount": state.get("payout_amount", 0),
            "primary_clause": state.get("primary_clause", ""),
            "rationale": state.get("rationale", ""),
        },
    }


async def _journal() -> AsyncConnection:
    return await AsyncConnection.connect(os.environ["DATABASE_URL"])


def _source_fingerprint(claim: dict) -> str:
    fingerprint = claim.get("claim_version")
    if not isinstance(fingerprint, str) or not fingerprint:
        raise HTTPException(502, "claim version unavailable")
    return fingerprint


async def _claim_contract_version(claim_id: str, fingerprint: str) -> int:
    async with await _journal() as db:
        row = await (await db.execute(
            """INSERT INTO api_claim_versions (claim_id, source_fingerprint, version)
               VALUES (%s, %s, 1)
               ON CONFLICT (claim_id) DO UPDATE SET
                   version = CASE
                       WHEN api_claim_versions.source_fingerprint = EXCLUDED.source_fingerprint
                       THEN api_claim_versions.version
                       ELSE api_claim_versions.version + 1
                   END,
                   source_fingerprint = EXCLUDED.source_fingerprint,
                   updated_at = now()
               RETURNING version""",
            (claim_id, fingerprint),
        )).fetchone()
    if row is None:
        raise HTTPException(500, "claim version unavailable")
    return int(row[0])


async def _proposal_contract_version(
    claim_id: str,
    thread_id: str,
    checkpoint_id: str,
    claim_version: int,
    fingerprint: str,
) -> int:
    async with await _journal() as db:
        await db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"proposal:{claim_id}",),
        )
        row = await (await db.execute(
            """INSERT INTO triage_api_proposals
                   (claim_id, thread_id, checkpoint_id, claim_version, source_fingerprint)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (thread_id, checkpoint_id) DO NOTHING
               RETURNING proposal_version, claim_id, claim_version, source_fingerprint""",
            (claim_id, thread_id, checkpoint_id, claim_version, fingerprint),
        )).fetchone()
        if row is None:
            row = await (await db.execute(
                """SELECT proposal_version, claim_id, claim_version, source_fingerprint
                   FROM triage_api_proposals
                   WHERE thread_id=%s AND checkpoint_id=%s""",
                (thread_id, checkpoint_id),
            )).fetchone()
    if row is None or row[1:] != (claim_id, claim_version, fingerprint):
        raise HTTPException(409, "proposal version conflict")
    return int(row[0])


async def _proposal_for_checkpoint(thread_id: str, checkpoint_id: str) -> tuple[int, int, str] | None:
    async with await _journal() as db:
        row = await (await db.execute(
            """SELECT proposal_version, claim_version, source_fingerprint
               FROM triage_api_proposals
               WHERE thread_id=%s AND checkpoint_id=%s""",
            (thread_id, checkpoint_id),
        )).fetchone()
    if row is None:
        return None
    return int(row[0]), int(row[1]), str(row[2])


async def _latest_proposal_version(claim_id: str) -> int | None:
    async with await _journal() as db:
        row = await (await db.execute(
            """SELECT proposal_version FROM triage_api_proposals
               WHERE claim_id=%s ORDER BY proposal_version DESC LIMIT 1""",
            (claim_id,),
        )).fetchone()
    return int(row[0]) if row is not None else None


async def _latest_thread_proposal_version(thread_id: str) -> int | None:
    async with await _journal() as db:
        row = await (await db.execute(
            """SELECT proposal_version FROM triage_api_proposals
               WHERE thread_id=%s ORDER BY proposal_version DESC LIMIT 1""",
            (thread_id,),
        )).fetchone()
    return int(row[0]) if row is not None else None


async def _write_events(db: AsyncConnection, thread_id: str, events: list[tuple[str, dict]]) -> None:
    # Serialize sequence allocation for this run through commit.
    await db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                     (f"triage-events:{thread_id}",))
    for event, payload in events:
        await db.execute("INSERT INTO triage_events (thread_id,event,payload) VALUES (%s,%s,%s)",
                         (thread_id, event, Jsonb(payload)))


async def _publish(thread_id: str, event: str, payload: dict) -> None:
    async with await _journal() as db:
        await _write_events(db, thread_id, [(event, payload)])


async def _execute(g, thread_id: str, initial: dict | Command | None, *,
                   tick=None, claim_id: str | None = None, finish=None,
                   checkpoint_only: bool = False) -> str:
    async def conclude(events: list[tuple[str, dict]]) -> None:
        if finish is not None:
            await finish(events)
        else:
            async with await _journal() as db:
                await _write_events(db, thread_id, events)

    config = {"configurable": {"thread_id": thread_id}}
    started = time.time()
    trace = start_run_trace(thread_id, mode="interactive")
    try:
        seen = 0
        if isinstance(initial, dict):
            await _publish(thread_id, "status", {"thread_id": thread_id, "run_id": thread_id,
                                                 "node": "start", "message": "starting"})
        else:
            snapshot = await g.aget_state(config)
            seen = len(snapshot.values.get("events", []))
        cancelled = False
        if not checkpoint_only:
            options = {"durability": "sync"} if finish is not None else {}
            with trace.activate():
                async for chunk in g.astream(initial, config, stream_mode="updates", **options):
                    for node, update in chunk.items():
                        if node not in NODE_STATUS:
                            continue
                        await _publish(thread_id, "status", {"thread_id": thread_id, "node": node,
                                                       "message": NODE_STATUS[node]})
                        events = (update or {}).get("events", [])
                        for entry in events[seen:]:
                            if entry["event"] in {"evidence", "guard"}:
                                await _publish(thread_id, entry["event"], entry["data"])
                        seen = max(seen, len(events))
                    if tick is not None:
                        verdict = await tick()
                        if verdict == "cancel":
                            cancelled = True
                            break
                        if verdict == "lost":
                            trace.finish(status="stopped")
                            return "lease_lost"
        if cancelled:
            await conclude([("done", _halted_done_payload(claim_id or "", thread_id))])
            trace.finish(status="stopped")
            return "cancelled"
        snap = await g.aget_state(config)
        claim = snap.values.get("claim")
        claim_version = (
            await _claim_contract_version(snap.values["claim_id"], _source_fingerprint(claim))
            if isinstance(claim, dict) else None
        )
        proposal_version = None
        checkpoint_id = snap.config["configurable"].get("checkpoint_id")
        if snap.next == ("approval_gate",) and claim_version is not None and isinstance(checkpoint_id, str):
            proposal_version = await _proposal_contract_version(
                snap.values["claim_id"], thread_id, checkpoint_id, claim_version,
                _source_fingerprint(claim),
            )
        elif not snap.next:
            proposal_version = await _latest_thread_proposal_version(thread_id)
        result = _result_from_state(
            snap.values, thread_id, started,
            claim_version=claim_version, proposal_version=proposal_version,
        )
        final_events = [("decision", result.model_dump())]
        if result.status == "awaiting_approval" and snap.next:
            if claim_version is None or proposal_version is None:
                raise RuntimeError("approval version mapping unavailable")
            final_events.append((
                "approval_required",
                _approval_payload(snap.values, thread_id, claim_version, proposal_version),
            ))
        else:
            final_events.append(("done", result.model_dump()))
        await conclude(final_events)
        trace_status: RunStatus = "completed"
        if result.status == "halted":
            trace_status = "stopped"
        elif result.status == "awaiting_approval" and snap.next:
            trace_status = "awaiting_approval"
        trace.finish(
            status=trace_status,
            latency_ms=result.latency_ms,
            tokens=result.tokens,
            cost_usd=result.cost_usd,
            usage_status=result.usage_status,
        )
        return "completed"
    except Exception:
        trace.finish(status="failed")
        if finish is not None:
            raise
        await _publish(thread_id, "error", {"thread_id": thread_id, "message": "triage failed"})
        return "failed"
    except asyncio.CancelledError:
        trace.finish(status="stopped")
        if finish is not None:
            raise
        await _publish(thread_id, "error", {"thread_id": thread_id, "message": "triage cancelled"})
        return "cancelled"


async def _launch(g, thread_id: str, initial: dict | Command | None) -> None:
    if jobs.execution_mode() == "queue":
        await _enqueue(thread_id, initial)
        return
    task = asyncio.create_task(_execute(g, thread_id, initial))
    _running[thread_id] = task
    task.add_done_callback(lambda _: _running.pop(thread_id, None))


async def _enqueue(thread_id: str, initial: dict | Command | None) -> None:
    try:
        if isinstance(initial, Command):
            kind, payload = "resume", {"resume": initial.resume, "input": None}
        elif initial is None:
            kind, payload = "resume", {"resume": None, "input": None}
        else:
            kind, payload = "start", {"resume": None, "input": initial}
        await jobs.enqueue(thread_id, kind, payload)
    except Exception:
        await _publish(thread_id, "error",
                       {"thread_id": thread_id, "message": "triage failed"})


def _stream(thread_id: str, cursor: int = 0, snapshot: dict | None = None) -> StreamingResponse:
    async def gen() -> AsyncIterator[str]:
        nonlocal cursor
        if snapshot is not None:
            yield _sse("snapshot", snapshot, f"{thread_id}.{cursor}")
        while True:
            async with await _journal() as db:
                rows = await (await db.execute(
                    "SELECT seq,event,payload FROM triage_events WHERE thread_id=%s AND seq>%s ORDER BY seq",
                    (thread_id, cursor))).fetchall()
            terminal = False
            for cursor, event, payload in rows:
                yield _sse(event, payload, f"{thread_id}.{cursor}")
                if event in jobs.TERMINAL_EVENTS:
                    terminal = True
            if terminal:
                return
            if not await run_active(thread_id):
                async with await _journal() as db:
                    latest_row = await (await db.execute(
                        "SELECT MAX(seq) FROM triage_events WHERE thread_id=%s",
                        (thread_id,),
                    )).fetchone()
                if latest_row is None:
                    return
                latest = latest_row[0]
                if latest is None or latest <= cursor:
                    return
            await asyncio.sleep(0.1)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@assessment_router.post("/claims/{claim_id}/triage/run", response_model=TriageResult)
async def triage_run(claim_id: str, request: Request):
    if not evaluation_profile():
        raise HTTPException(404, "assessment endpoint unavailable")
    reviewer = await get_current_reviewer(request)
    _require_claim_access(reviewer, claim_id)
    thread_id = new_thread_id()
    started = time.time()
    trace = start_run_trace(thread_id, mode="assessment")
    try:
        with trace.activate():
            state = await build_graph(read_only=True).ainvoke({
                "claim_id": claim_id, "thread_id": thread_id,
            })
        claim = state.get("claim")
        claim_version = (
            await _claim_contract_version(claim_id, _source_fingerprint(claim))
            if isinstance(claim, dict) else None
        )
        result = _result_from_state(state, thread_id, started, claim_version=claim_version)
    except Exception:
        trace.finish(status="failed")
        raise HTTPException(502, "assessment failed") from None
    except asyncio.CancelledError:
        trace.finish(status="stopped")
        raise
    trace.finish(
        status="stopped" if result.status == "halted" else "completed",
        latency_ms=result.latency_ms,
        tokens=result.tokens,
        cost_usd=result.cost_usd,
        usage_status=result.usage_status,
    )
    return result


@router.post("/claims/{claim_id}/triage")
async def triage_stream(claim_id: str, request: Request, idempotency_key: str = Header(min_length=1, max_length=128)):
    reviewer = await get_current_reviewer(request)
    _require_claim_access(reviewer, claim_id)
    queued = jobs.execution_mode() == "queue"
    async with await _journal() as db:
        if queued:
            await auto_triage.lock_starts(db)
            existing = await (await db.execute(
                "SELECT 1 FROM triage_starts WHERE claim_id=%s AND request_key=%s",
                (claim_id, idempotency_key),
            )).fetchone()
            if not existing and await auto_triage.latest_run(db, claim_id, active_only=True):
                raise HTTPException(409, "triage already in progress")
        thread_id = new_thread_id()
        created = (await db.execute(
            """INSERT INTO triage_starts (claim_id, request_key, thread_id, source_version)
               VALUES (%s,%s,%s,(SELECT claim_version FROM claims WHERE claim_id=%s))
               ON CONFLICT (claim_id, request_key) DO NOTHING""",
            (claim_id, idempotency_key, thread_id, claim_id),
        )).rowcount
        if not created:
            existing = await (await db.execute(
                "SELECT thread_id FROM triage_starts WHERE claim_id=%s AND request_key=%s",
                (claim_id, idempotency_key),
            )).fetchone()
            if existing is None:
                raise HTTPException(500, "idempotency record unavailable")
            thread_id = existing[0]
        if created and queued:
            await jobs.enqueue(thread_id, "start", {
                "input": {"claim_id": claim_id, "thread_id": thread_id},
            }, db=db)
    if created and not queued:
        await _launch(request.app.state.graph, thread_id, {"claim_id": claim_id, "thread_id": thread_id})
    return _stream(thread_id)


@router.get("/claims/{claim_id}/payouts/{action_id}")
async def payout_status(claim_id: str, action_id: str, request: Request):
    reviewer = await get_current_reviewer(request)
    _require_claim_access(reviewer, claim_id)
    async with await _journal() as db:
        row = await (await db.execute(
            """SELECT p.delivery_state, p.receipt FROM payout_outbox p
               JOIN outcomes o USING (action_id) WHERE o.claim_id=%s AND p.action_id=%s""",
            (claim_id, action_id),
        )).fetchone()
    if row is None:
        raise HTTPException(404, "payout unavailable")
    return {"action_id": action_id, "delivery_state": row[0], "receipt": row[1]}


@router.get("/claims/{claim_id}/events")
@router.get("/claims/{claim_id}/events/{thread_id}")
async def replay(claim_id: str, thread_id: str | None = None,
                 last_event_id: str = Header(default=""),
                 idempotency_key: str | None = Header(default=None, min_length=1, max_length=128),
                 *, request: Request):
    reviewer = await get_current_reviewer(request)
    _require_claim_access(reviewer, claim_id)
    if not thread_id:
        raise HTTPException(422, "thread_id is required")
    snapshot = None
    async with await _journal() as db:
        if idempotency_key:
            start = await (await db.execute(
                "SELECT 1 FROM triage_starts WHERE claim_id=%s AND thread_id=%s AND request_key=%s",
                (claim_id, thread_id, idempotency_key))).fetchone()
        else:
            start = await (await db.execute(
                "SELECT 1 FROM triage_starts WHERE claim_id=%s AND thread_id=%s",
                (claim_id, thread_id))).fetchone()
        if not start:
            raise HTTPException(404, "unknown run")
        owner, _, seq = last_event_id.partition(".")
        cursor = None
        if owner == thread_id and seq.isascii() and seq.isdecimal() and len(seq) <= 19:
            value = int(seq)
            if 0 < value <= 2**63 - 1:
                cursor = value
        if cursor is not None and not await (await db.execute(
                "SELECT 1 FROM triage_events WHERE seq=%s AND thread_id=%s", (cursor, thread_id))).fetchone():
            cursor = None
        if cursor is None:
            await db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 0))",
                             (f"triage-events:{thread_id}",))
            rows = await (await db.execute(
                "SELECT seq,event,payload FROM triage_events WHERE thread_id=%s ORDER BY seq",
                (thread_id,))).fetchall()
            watermark = rows[-1][0] if rows else 0
            snapshot = {
                "thread_id": thread_id,
                "watermark": watermark,
                "events": [{"seq": seq, "event": event, "data": payload}
                           for seq, event, payload in rows],
            }
            cursor = watermark
    return _stream(thread_id, cursor, snapshot)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, request: Request,
                     idempotency_key: str = Header(min_length=1, max_length=128)):
    reviewer = await get_current_reviewer(request)
    async with await _journal() as db:
        row = await (await db.execute(
            "SELECT claim_id FROM triage_starts WHERE thread_id=%s",
            (run_id,),
        )).fetchone()
    if row is None:
        raise HTTPException(404, "unknown run")
    claim_id = row[0]
    _require_claim_access(reviewer, claim_id)
    if run_id in _reviewing:
        raise HTTPException(409, "review already processing")
    task = _running.pop(run_id, None)
    if task is not None and not task.done():
        task.cancel()
    if jobs.execution_mode() == "queue":
        await jobs.request_cancel(run_id)
        if await jobs.has_active(run_id):
            return {"status": "cancelled", "run_id": run_id}
        async with await _journal() as db:
            finished = await (await db.execute(
                """SELECT 1 FROM triage_events
                   WHERE thread_id=%s AND event IN ('done','error') LIMIT 1""",
                (run_id,),
            )).fetchone()
        if finished is not None:
            await jobs.clear_cancel(run_id)
            return {"status": "cancelled", "run_id": run_id}
        await jobs.clear_cancel(run_id)
    await _publish(run_id, "done", _halted_done_payload(claim_id, run_id))
    return {"status": "cancelled", "run_id": run_id}


@router.post("/approvals/{thread_id}")
async def approve(thread_id: str, body: ApprovalIn, request: Request,
                  idempotency_key: str = Header(min_length=1, max_length=128),
                  reviewer_id: str | None = Header(default=None, alias="X-Reviewer-ID")):
    reviewer = await get_current_reviewer(request)
    if reviewer.reviewer_id != body.reviewer_id or (
        reviewer_id is not None and reviewer_id != reviewer.reviewer_id
    ):
        raise HTTPException(403, "reviewer identity mismatch")
    if "record_decision" not in reviewer.action_kinds:
        raise HTTPException(403, "action not authorized")
    async with await _journal() as db:
        start = await (await db.execute(
            "SELECT claim_id FROM triage_starts WHERE thread_id=%s AND request_key=%s",
            (thread_id, idempotency_key),
        )).fetchone()
        if not start:
            raise HTTPException(404, "unknown run")
    _require_claim_access(reviewer, start[0])
    g = request.app.state.graph
    config = {"configurable": {"thread_id": thread_id}}
    snap = await g.aget_state(config)
    if thread_id in _reviewing:
        raise HTTPException(409, "review already processing")
    if snap and snap.next in ((), ("act",)):
        recorded = snap.values.get("approval") or {}
        if (
            body.choice == "approve" and recorded.get("approval_id")
            and recorded.get("reviewer") == reviewer.reviewer_id
            and recorded.get("note", "") == body.note
            and body.payout_override is None
            and recorded.get("claim_version") == body.expected_claim_version
            and recorded.get("proposal_version") == body.expected_proposal_version
        ):
            if snap.next == ("act",) and not await run_active(thread_id):
                await _launch(g, thread_id, None)
            return _stream(thread_id)
    queued = jobs.execution_mode() == "queue"
    if (not snap or snap.next != ("approval_gate",)
            or not any(task.interrupts for task in snap.tasks)):
        raise HTTPException(409, "review the current proposal")
    checkpoint_id = snap.config["configurable"].get("checkpoint_id")
    if not isinstance(checkpoint_id, str):
        raise HTTPException(409, "review the current proposal")
    created_at = datetime.fromisoformat(snap.created_at)
    expiry_seconds = int(os.environ.get("REVIEW_EXPIRY_SECONDS", "1800"))
    if (datetime.now(timezone.utc) - created_at).total_seconds() >= expiry_seconds:
        raise HTTPException(409, "proposal expired")
    checkpoint_claim = snap.values.get("claim")
    if not isinstance(checkpoint_claim, dict):
        raise HTTPException(409, "claim version mismatch")
    checkpoint_fingerprint = _source_fingerprint(checkpoint_claim)
    try:
        current_claim = await _mcp_read.call("get_claim", {"claim_id": start[0]})
    except Exception:
        raise HTTPException(502, "claim version unavailable") from None
    current_fingerprint = _source_fingerprint(current_claim)
    if checkpoint_fingerprint != current_fingerprint:
        raise HTTPException(409, "claim version mismatch")
    current_claim_version = await _claim_contract_version(start[0], current_fingerprint)
    if body.expected_claim_version != current_claim_version:
        raise HTTPException(409, "claim version mismatch")
    proposal = await _proposal_for_checkpoint(thread_id, checkpoint_id)
    if proposal is None or proposal[1:] != (body.expected_claim_version, current_fingerprint):
        raise HTTPException(409, "review the current proposal")
    proposal_version, _, _ = proposal
    if (
        body.expected_proposal_version != proposal_version
        or await _latest_proposal_version(start[0]) != proposal_version
    ):
        raise HTTPException(409, "review the current proposal")
    effective_payout = (
        body.payout_override
        if body.choice == "edit" and body.payout_override is not None
        else snap.values["payout_amount"]
    )
    if (
        body.choice != "reject"
        and snap.values["decision"] == "COVERED"
        and effective_payout > reviewer.payout_limit
    ):
        raise HTTPException(422, "payout exceeds reviewer limit")
    if body.choice == "edit":
        if (
            body.payout_override is None
            or not body.note.strip()
            or snap.values["decision"] != "COVERED"
            or body.payout_override > snap.values["payout_amount"]
            or body.payout_override > reviewer.payout_limit
        ):
            raise HTTPException(422, "invalid payout edit")
    elif body.payout_override is not None:
        raise HTTPException(422, "payout override requires edit choice")
    async with await _journal() as db:
        cursor_row = await (await db.execute(
            "SELECT COALESCE(MAX(seq),0) FROM triage_events WHERE thread_id=%s",
            (thread_id,),
        )).fetchone()
    if cursor_row is None:
        raise HTTPException(500, "event cursor unavailable")
    cursor = cursor_row[0]
    resume: dict[str, object] = {
        "approve": body.choice != "reject",
        "reviewer": body.reviewer_id,
        "note": body.note,
        "payout_override": body.payout_override if body.choice == "edit" else None,
        "claim_version": current_claim_version,
        "proposal_version": proposal_version,
    }
    if queued and await jobs.resume_exists(thread_id, checkpoint_id, resume):
        return _stream(thread_id, cursor)
    if await run_active(thread_id) or thread_id in _reviewing:
        raise HTTPException(409, "review already processing")

    def enqueue_approval(db, approval_id: str) -> None:
        db.execute(jobs.INSERT_JOB, (
            thread_id, "resume", Jsonb({"resume": {**resume, "approval_id": approval_id}}),
            checkpoint_id,
        ))

    if body.choice == "approve":
        screened_note = screen_claimant_text(body.note)
        if not screened_note.allowed or screened_note.codes:
            raise HTTPException(422, "unsafe approval note")
        result = _result_from_state(
            snap.values, thread_id, created_at.timestamp(),
            claim_version=current_claim_version, proposal_version=proposal_version,
        )
        _reviewing.add(thread_id)
        try:
            resume["approval_id"] = await asyncio.to_thread(
                stage_approval, os.environ["DATABASE_URL"], result, checkpoint_id,
                current_fingerprint, reviewer.reviewer_id, reviewer.organization,
                int(os.environ.get("APPROVAL_TTL_SECONDS", "300")),
                **({"enqueue": enqueue_approval} if queued else {}),
            )
        except (ReviewError, UniqueViolation):
            raise HTTPException(409, "review the current proposal") from None
        finally:
            _reviewing.discard(thread_id)
    elif queued:
        try:
            await jobs.enqueue(thread_id, "resume", {"resume": resume}, checkpoint=checkpoint_id)
        except UniqueViolation:
            raise HTTPException(409, "review already processing") from None
    if not queued:
        await _launch(request.app.state.graph, thread_id, Command(resume=resume))
    return _stream(thread_id, cursor)


router.include_router(assessment_router)
