"""HTTP routes for ClaimSense (contracts section 5.1)."""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from typing import AsyncIterator

from fastapi import APIRouter, Header, HTTPException, Request
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from fastapi.responses import StreamingResponse
from langgraph.types import Command

from api.app.agent.graph import McpClient, build_graph, new_thread_id
from api.app.contracts import ApprovalIn, ClaimDetail, ClaimSummary, TriageResult
from api.app.guards.guardrails import screen_claimant_text

router = APIRouter()

_mcp_read = McpClient()
_running: dict[str, asyncio.Task] = {}


async def drain_runs() -> None:
    await asyncio.gather(*tuple(_running.values()), return_exceptions=True)


def _sse(event: str, data: dict, cursor: str) -> str:
    return f"id: {cursor}\nevent: {event}\ndata: {json.dumps(data)}\n\n"


# ----------------------------- queue & detail -----------------------------

@router.get("/claims", response_model=list[ClaimSummary])
async def list_claims():
    rows = await _mcp_read.call("list_open_claims")
    return [ClaimSummary(**{k: r.get(k) for k in
            ("claim_id", "product", "claim_type", "claimed_amount",
             "incident_date", "reported_date", "status")}) for r in rows]


@router.get("/claims/{claim_id}", response_model=ClaimDetail)
async def get_claim(claim_id: str):
    try:
        claim = await _mcp_read.call("get_claim", {"claim_id": claim_id})
        policy = await _mcp_read.call("get_policy", {"claim_id": claim_id})
    except Exception:
        raise HTTPException(404, "claim unavailable")
    g = screen_claimant_text(claim.get("claimant_statement", ""))
    return ClaimDetail(
        **{k: claim.get(k) for k in
           ("claim_id", "product", "claim_type", "claimed_amount",
            "incident_date", "reported_date", "status")},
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


def _result_from_state(state: dict, thread_id: str, started: float) -> TriageResult:
    status_map = {
        "COVERED": "awaiting_approval", "NOT_COVERED": "awaiting_approval",
        "NEEDS_INFO": "info_requested", "REFER_SIU": "referred",
    }
    outcome = (state.get("act_payload") or {}).get("outcome")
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
        claim_id=state["claim_id"], decision=state.get("decision", "NEEDS_INFO"),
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


def _approval_payload(state: dict, thread_id: str, version: str) -> dict:
    return {
        "thread_id": thread_id,
        "action": "record_decision",
        "proposal_version": version,
        "claim_version": state["claim"].get("claim_version"),
        "payload": {
            "claim_id": state["claim_id"], "decision": state.get("decision"),
            "payout_amount": state.get("payout_amount", 0),
            "primary_clause": state.get("primary_clause", ""),
            "rationale": state.get("rationale", ""),
        },
    }


async def _journal() -> AsyncConnection:
    return await AsyncConnection.connect(os.environ["DATABASE_URL"])


def _configured_reviewers() -> set[str]:
    return {reviewer.strip() for reviewer in os.environ.get(
        "SIMULATED_REVIEWER_IDS", "handler").split(",") if reviewer.strip()}


async def _publish(thread_id: str, event: str, payload: dict) -> None:
    async with await _journal() as db:
        # Serialize sequence allocation for this run through commit.
        await db.execute("SELECT thread_id FROM triage_starts WHERE thread_id=%s FOR UPDATE",
                         (thread_id,))
        await db.execute("INSERT INTO triage_events (thread_id,event,payload) VALUES (%s,%s,%s)",
                         (thread_id, event, Jsonb(payload)))


async def _execute(g, thread_id: str, initial: dict | Command) -> None:
    config = {"configurable": {"thread_id": thread_id}}
    started = time.time()
    try:
        seen = 0
        if not isinstance(initial, Command):
            await _publish(thread_id, "status", {"thread_id": thread_id, "node": "start", "message": "starting"})
        if isinstance(initial, Command):
            snapshot = await g.aget_state(config)
            seen = len(snapshot.values.get("events", []))
        async for chunk in g.astream(initial, config, stream_mode="updates"):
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
        snap = await g.aget_state(config)
        result = _result_from_state(snap.values, thread_id, started)
        await _publish(thread_id, "decision", result.model_dump())
        if result.status == "awaiting_approval" and snap.next:
            version = snap.config["configurable"]["checkpoint_id"]
            await _publish(thread_id, "approval_required", _approval_payload(snap.values, thread_id, version))
        else:
            await _publish(thread_id, "done", result.model_dump())
    except Exception:
        await _publish(thread_id, "error", {"thread_id": thread_id, "message": "triage failed"})


def _launch(g, thread_id: str, initial: dict | Command) -> None:
    task = asyncio.create_task(_execute(g, thread_id, initial))
    _running[thread_id] = task
    task.add_done_callback(lambda _: _running.pop(thread_id, None))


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
            for cursor, event, payload in rows:
                yield _sse(event, payload, f"{thread_id}.{cursor}")
            if thread_id not in _running:
                async with await _journal() as db:
                    latest = (await (await db.execute("SELECT MAX(seq) FROM triage_events WHERE thread_id=%s",
                                        (thread_id,))).fetchone())[0]
                if latest is None or latest <= cursor:
                    return
            await asyncio.sleep(0.1)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/claims/{claim_id}/triage/run", response_model=TriageResult)
async def triage_run(claim_id: str):
    thread_id = new_thread_id()
    started = time.time()
    try:
        state = await build_graph(read_only=True).ainvoke({"claim_id": claim_id, "thread_id": thread_id})
    except Exception:
        raise HTTPException(502, "assessment failed") from None
    return _result_from_state(state, thread_id, started)


@router.post("/claims/{claim_id}/triage")
async def triage_stream(claim_id: str, request: Request, idempotency_key: str = Header(min_length=1, max_length=128)):
    async with await _journal() as db:
        thread_id = new_thread_id()
        created = (await db.execute("INSERT INTO triage_starts VALUES (%s,%s,%s) ON CONFLICT (claim_id, request_key) DO NOTHING",
                                    (claim_id, idempotency_key, thread_id))).rowcount
        if not created:
            thread_id = (await (await db.execute("SELECT thread_id FROM triage_starts WHERE claim_id=%s AND request_key=%s",
                                   (claim_id, idempotency_key))).fetchone())[0]
    if created:
        _launch(request.app.state.graph, thread_id, {"claim_id": claim_id, "thread_id": thread_id})
    return _stream(thread_id)


@router.get("/claims/{claim_id}/events")
@router.get("/claims/{claim_id}/events/{thread_id}")
async def replay(claim_id: str, thread_id: str | None = None,
                 last_event_id: str = Header(default=""),
                 idempotency_key: str | None = Header(default=None, min_length=1, max_length=128),
                 reviewer_id: str | None = Header(default=None, alias="X-Reviewer-ID")):
    if reviewer_id not in _configured_reviewers():
        raise HTTPException(403, "unknown reviewer")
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
            await db.execute("SELECT thread_id FROM triage_starts WHERE claim_id=%s AND thread_id=%s FOR SHARE",
                             (claim_id, thread_id))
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


@router.post("/approvals/{thread_id}")
async def approve(thread_id: str, body: ApprovalIn, request: Request,
                  idempotency_key: str = Header(min_length=1, max_length=128),
                  reviewer_id: str | None = Header(default=None, alias="X-Reviewer-ID")):
    if reviewer_id is None:
        raise HTTPException(403, "reviewer identity required")
    if reviewer_id != body.reviewer:
        raise HTTPException(403, "reviewer identity mismatch")
    if reviewer_id not in _configured_reviewers():
        raise HTTPException(403, "unknown reviewer")
    async with await _journal() as db:
        if not await (await db.execute("SELECT 1 FROM triage_starts WHERE thread_id=%s AND request_key=%s",
                          (thread_id, idempotency_key))).fetchone():
            raise HTTPException(404, "unknown run")
    g = request.app.state.graph
    config = {"configurable": {"thread_id": thread_id}}
    snap = await g.aget_state(config)
    if (thread_id in _running or not snap or snap.next != ("approval_gate",)
            or snap.config["configurable"]["checkpoint_id"] != body.proposal_version
            or not any(task.interrupts for task in snap.tasks)):
        raise HTTPException(409, "review the current proposal")
    created_at = datetime.fromisoformat(snap.created_at)
    expiry_seconds = int(os.environ.get("REVIEW_EXPIRY_SECONDS", "1800"))
    if (datetime.now(timezone.utc) - created_at).total_seconds() >= expiry_seconds:
        raise HTTPException(409, "proposal expired")
    if snap.values["claim"].get("claim_version") != body.claim_version:
        raise HTTPException(409, "claim version mismatch")
    if body.payout_override is not None:
        if (not body.approve or not body.note.strip() or snap.values["decision"] != "COVERED"
                or body.payout_override > snap.values["payout_amount"]):
            raise HTTPException(422, "invalid payout edit")
    async with await _journal() as db:
        cursor = (await (await db.execute("SELECT COALESCE(MAX(seq),0) FROM triage_events WHERE thread_id=%s",
                            (thread_id,))).fetchone())[0]
    if thread_id in _running:
        raise HTTPException(409, "review already processing")
    _launch(request.app.state.graph, thread_id, Command(resume=body.model_dump(exclude={"note", "proposal_version", "claim_version"})))
    return _stream(thread_id, cursor)
