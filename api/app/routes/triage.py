"""HTTP routes for ClaimSense (contracts section 5.1)."""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from typing import AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from langgraph.types import Command

from api.app.agent.graph import DATA_DIR, McpClient, build_graph, get_checkpointer, new_thread_id
from api.app.contracts import ApprovalIn, ClaimDetail, ClaimSummary, TriageResult
from api.app.guards.guardrails import screen_claimant_text

router = APIRouter()

_mcp_read = McpClient()
_graph = None


async def graph():
    global _graph
    if _graph is None:
        _graph = build_graph(checkpointer=await get_checkpointer())
    return _graph


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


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
        policy = await _mcp_read.call("get_policy", {"policy_number": claim["policy_number"]})
    except Exception as e:
        raise HTTPException(404, str(e))
    g = screen_claimant_text(claim.get("claimant_statement", ""))
    return ClaimDetail(
        **{k: claim.get(k) for k in
           ("claim_id", "product", "claim_type", "claimed_amount",
            "incident_date", "reported_date", "status")},
        policy_number=claim["policy_number"], customer_id=claim["customer_id"],
        documents_received=claim.get("documents_received", []),
        claimant_statement=g.text,
        vehicle=claim.get("vehicle"), estimate=claim.get("estimate"),
        items=claim.get("items", []), trip=claim.get("trip"),
        policy=policy,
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
    if state.get("stop_reason"):
        status = "halted"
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
        missing_documents=state.get("missing_documents", []),
        fraud_indicators=state.get("fraud_list", state.get("fraud_indicators", [])),
        rationale=state.get("rationale", ""),
        status=status, stop_reason=state.get("stop_reason"),
        thread_id=thread_id, tokens=0, cost_usd=0.0,
        latency_ms=int((time.time() - started) * 1000))


def _approval_payload(state: dict, thread_id: str) -> dict:
    return {
        "thread_id": thread_id,
        "action": "record_decision" if state.get("decision") == "COVERED" else "record_decision",
        "payload": {
            "claim_id": state["claim_id"], "decision": state.get("decision"),
            "payout_amount": state.get("payout_amount", 0),
            "primary_clause": state.get("primary_clause", ""),
            "rationale": state.get("rationale", ""),
        },
    }


async def _run_graph(claim_id: str, thread_id: str, resume: dict | None = None):
    g = await graph()
    config = {"configurable": {"thread_id": thread_id}}
    started = time.time()
    initial = {"claim_id": claim_id, "thread_id": thread_id,
               "tokens": 0, "cost_usd": 0.0, "steps": 0}
    if resume is not None:
        final = await g.ainvoke(Command(resume=resume), config)
    else:
        final = await g.ainvoke(initial, config)
    return final, started


@router.post("/claims/{claim_id}/triage/run", response_model=TriageResult)
async def triage_run(claim_id: str):
    """Non-streaming run; stops at the approval gate without writing."""
    thread_id = new_thread_id()
    try:
        state, started = await _run_graph(claim_id, thread_id)
    except Exception as e:
        raise HTTPException(502, f"triage failed: {e}")
    return _result_from_state(state, thread_id, started)


@router.post("/claims/{claim_id}/triage")
async def triage_stream(claim_id: str):
    """SSE stream of the triage run until done or approval_required."""
    thread_id = new_thread_id()

    async def gen() -> AsyncIterator[str]:
        g = await graph()
        config = {"configurable": {"thread_id": thread_id}}
        started = time.time()
        initial = {"claim_id": claim_id, "thread_id": thread_id,
                   "tokens": 0, "cost_usd": 0.0, "steps": 0}
        pending_interrupt = None
        events_seen = 0
        try:
            async for chunk in g.astream(initial, config, stream_mode="updates"):
                for node, update in chunk.items():
                    if node == "__interrupt__":
                        pending_interrupt = True
                        continue
                    if node in NODE_STATUS:
                        yield _sse("status", {"node": node, "message": NODE_STATUS[node]})
                    # surface guard codes / evidence recorded in state deltas
                    upd = update if isinstance(update, dict) else {}
                    for ev in (upd.get("events", []) or [])[events_seen:]:
                        yield _sse(ev["event"], ev["data"])
                    events_seen = max(events_seen, len(upd.get("events", []) or []))
                    if node == "fraud_check" and upd.get("fraud_indicators"):
                        yield _sse("status", {"node": "fraud_check",
                                              "message": f"indicators: {upd['fraud_indicators']}"})
                    if node == "retrieve_clauses" and upd.get("retrieved"):
                        for h in upd["retrieved"][:5]:
                            yield _sse("evidence", {"clause_id": h["clause_id"],
                                                    "title": h["title"], "score": h["score"]})
                    if node == "approval_gate":
                        pending_interrupt = True
            # fetch final state for result / interrupt payload
            snap = await g.aget_state(config)
            state = snap.values if snap else {}
            result = _result_from_state(state, thread_id, started)
            yield _sse("decision", result.model_dump())
            if pending_interrupt or result.status == "awaiting_approval":
                yield _sse("approval_required", _approval_payload(state, thread_id))
            else:
                yield _sse("done", {"status": result.status, "stop_reason": result.stop_reason,
                                    "tokens": result.tokens, "cost_usd": result.cost_usd})
        except Exception as e:
            yield _sse("error", {"message": str(e), "retryable": True})

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/approvals/{thread_id}")
async def approve(thread_id: str, body: ApprovalIn):
    """Resume a paused run with the handler's decision; streams the rest."""
    g = await graph()
    config = {"configurable": {"thread_id": thread_id}}
    snap = await g.aget_state(config)
    if not snap or not snap.next:
        raise HTTPException(409, "no paused run for this thread")
    payload = {"approve": body.approve, "reviewer": body.reviewer,
               "note": body.note, "payout_override": body.payout_override}

    async def gen() -> AsyncIterator[str]:
        started = time.time()
        # events already emitted before the interrupt live in checkpointed state;
        # only stream ones appended after resume
        events_seen = len((snap.values or {}).get("events", []) or [])
        try:
            async for chunk in g.astream(Command(resume=payload), config,
                                         stream_mode="updates"):
                for node, update in chunk.items():
                    if node == "__interrupt__":
                        continue
                    if node in NODE_STATUS:
                        yield _sse("status", {"node": node, "message": NODE_STATUS[node]})
                    upd = update if isinstance(update, dict) else {}
                    evs = upd.get("events", []) or []
                    for ev in evs[events_seen:]:
                        yield _sse(ev["event"], ev["data"])
                    events_seen = max(events_seen, len(evs))
            snap2 = await g.aget_state(config)
            state = snap2.values if snap2 else {}
            result = _result_from_state(state, thread_id, started)
            yield _sse("decision", result.model_dump())
            yield _sse("done", {"status": result.status, "stop_reason": result.stop_reason,
                                "tokens": result.tokens, "cost_usd": result.cost_usd})
        except Exception as e:
            yield _sse("error", {"message": str(e), "retryable": True})

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
