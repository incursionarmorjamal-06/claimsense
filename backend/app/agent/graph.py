"""ClaimSense triage agent: LangGraph state machine (brief Figure 2).

Node responsibilities follow the brief: deterministic code where the rules are
deterministic (fraud_check, settle, validate_output, budget/guard checks); one
structured-output LLM call in assess for judgement (exclusions in free text,
citations, rationale). The LLM sees only retrieved clauses and the redacted
statement. Works offline via a deterministic fallback assess.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.types import PaginatedRequestParams, Tool

from backend.app.agent import llm, rules
from backend.app.guards.guardrails import budget_check, budgets, screen_evidence, validate_output
from backend.app.observability import RetrievalMode, assessment_span, retrieval_span, triage_stage
from backend.app.retrieval import search_clauses
from backend.app.retrieval.clauses import load_clauses
from backend.app.retrieval.embed import EMBEDDING_MODEL, EmbeddingError, configured_model
from backend.app.retrieval.service import (
    RetrievalError,
    UnknownScopeError,
    retrieve,
    scope_for_policy,
)
from backend.app.retrieval.store import CorpusStore, PostgresStore

DATA_DIR = os.environ.get("DATA_DIR", "./data")


# ----------------------------- MCP client -----------------------------

class McpClient:
    """Thin async client over the claims-mcp streamable-http endpoint."""

    def __init__(self, url: str | None = None, token: str | None = None):
        self.url = url or os.environ.get("MCP_URL", "http://localhost:8001/mcp")
        self.token = token or os.environ.get("MCP_READ_TOKEN", "dev-read-token")

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[ClientSession]:
        headers = {"Authorization": f"Bearer {self.token}"}
        async with streamablehttp_client(self.url, headers=headers) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                yield session

    async def list_tools(self) -> list[Tool]:
        async with self._session() as session:
            page = await session.list_tools()
            tools = list(page.tools)
            while page.nextCursor is not None:
                page = await session.list_tools(params=PaginatedRequestParams(cursor=page.nextCursor))
                tools.extend(page.tools)
            return tools

    async def call(self, tool: str, args: dict | None = None) -> Any:
        async with self._session() as session:
            res = await session.call_tool(tool, args or {})
            if res.isError:
                raise RuntimeError(f"mcp tool {tool} failed: {res.content}")
            if res.structuredContent is not None:
                sc = res.structuredContent
                if isinstance(sc, dict) and set(sc) == {"result"}:
                    return sc["result"]
                return sc
            for block in res.content:
                text = getattr(block, "text", "")
                try:
                    return json.loads(text)
                except Exception:
                    return text
            return None


# ----------------------------- state -----------------------------

class AgentState(TypedDict, total=False):
    thread_id: str
    claim_id: str
    claim: dict
    policy: dict
    history: list
    prior_claim_count: int
    guard_codes: list
    redacted_statement: str
    statement_chars: int
    fraud_indicators: list
    retrieved: list
    retrieved_ids: set
    llm_output: dict
    tokens: int | None
    cost_usd: float | None
    usage_status: str
    assess_only: bool
    decision: str
    primary_clause: str
    cited_clauses: list
    missing_documents: list
    fraud_list: list
    payout_amount: int
    breakdown: str
    rationale: str
    problems: list
    approval: dict
    act_payload: dict
    action_id: str
    delivery_state: str
    steps: int
    stop_reason: str | None
    events: list


def _emit(state: AgentState, event: str, data: dict) -> None:
    state.setdefault("events", []).append({"event": event, "data": data})


# ----------------------------- nodes -----------------------------

async def load_claim(state: AgentState, mcp: McpClient) -> AgentState:
    state["history"] = []
    state["steps"] = state.get("steps", 0) + 1
    _emit(state, "status", {"node": "load_claim", "message": "loading claim"})
    scope = {"claim_id": state["claim_id"]}
    claim = await mcp.call("get_claim", scope)
    policy = await mcp.call("get_policy", scope)
    history = await mcp.call("get_claim_history", scope)
    screened = screen_evidence(claim, policy, history)
    if not screened.allowed:
        state["stop_reason"] = screened.codes[0]
        state["guard_codes"] = screened.codes
        return state

    ok, why = budget_check(state["steps"], state.get("cost_usd") or 0.0, len(json.dumps(claim)))
    if not ok:
        state["stop_reason"] = why
        return state
    state["claim"] = screened.claim
    state["policy"] = screened.policy
    state["prior_claim_count"] = screened.prior_claim_count
    state["guard_codes"] = screened.codes
    return state


async def screen_input(state: AgentState) -> AgentState:
    state["steps"] = state.get("steps", 0) + 1
    _emit(state, "status", {"node": "screen_input", "message": "screening claimant statement"})
    statement = state["claim"]["claimant_statement"]
    state["redacted_statement"] = statement
    state["statement_chars"] = len(statement)
    for code in state.get("guard_codes", []):
        _emit(state, "guard", {"code": code, "detail": "claimant statement screening"})
    return state


async def fraud_check(state: AgentState) -> AgentState:
    state["steps"] = state.get("steps", 0) + 1
    _emit(state, "status", {"node": "fraud_check", "message": "checking fraud indicators"})
    inds = rules.fraud_indicators(
        state["claim"], state["policy"], state.get("history", []), scoped_history=True,
        prior_claim_count=state.get("prior_claim_count"),
    )
    state["fraud_indicators"] = inds
    state["fraud_list"] = inds
    if len(inds) >= 2:
        state["decision"] = "REFER_SIU"
        state["primary_clause"] = "GEN-3.1"
        state["cited_clauses"] = ["GEN-3.1"]
        state["missing_documents"] = []
        state["rationale"] = (
            "Two or more fraud indicators were found "
            f"({', '.join(inds)}), so the claim is referred to the "
            "Special Investigations Unit."
        )
    return state


async def retrieve_clauses_node(state: AgentState) -> AgentState:
    state["steps"] = state.get("steps", 0) + 1
    _emit(state, "status", {"node": "retrieve_clauses", "message": "retrieving policy clauses"})
    model = configured_model()
    offline = model == EMBEDDING_MODEL
    legacy = offline and state["policy"].get("policy_version") is None
    ranking: RetrievalMode = "legacy_bm25" if legacy else "bm25" if offline else "hybrid"
    with retrieval_span(ranking=ranking) as trace:
        return await _retrieve_clauses(state, model, legacy=legacy, trace=trace)


async def _retrieve_clauses(
    state: AgentState, model: str, *, legacy: bool, trace: dict[str, Any],
) -> AgentState:
    claim = state["claim"]
    offline = model == EMBEDDING_MODEL
    query = f"{claim['product']} {claim['claim_type']} coverage exclusion settlement"
    if offline:
        query += f" {state.get('redacted_statement', '')[:600]}"
    if not legacy:
        try:
            scope = scope_for_policy(state["policy"])
            if scope.product != claim["product"]:
                raise UnknownScopeError("claim and policy products differ")
            store = (await asyncio.to_thread(CorpusStore, Path(DATA_DIR) / "policy_wordings",
                                             allow_demo_default=True)
                     if offline else PostgresStore())
            priority_ids = rules.priority_clause_ids(
                claim, state["policy"], fraud_indicator_count=len(state.get("fraud_indicators", [])),
            )
            result = await asyncio.to_thread(
                retrieve, scope, query, store=store, model=model,
                ranking="bm25" if offline else "hybrid", priority_ids=priority_ids,
            )
        except (EmbeddingError, RetrievalError, KeyError, ValueError, OSError):
            state["stop_reason"] = ("policy_wording_unavailable" if offline
                                    else "embedding_retrieval_unavailable")
            trace["output"] = {"status": "failed"}
            trace.update(level="ERROR", status_message="retrieval_failed")
            return state
        state["retrieved"] = [dict(clause_id=row.clause_id, title=row.title, text=row.text,
                                  score=row.score, policy_version=row.policy_version,
                                  content_hash=row.content_hash) for row in result.applicable_clauses]
        state["retrieved_ids"] = {row.clause_id for row in result.applicable_clauses}
        for hit in result.ranked_hits:
            _emit(state, "evidence", {"clause_id": hit.clause_id, "title": hit.title, "score": hit.score})
        trace["output"] = {"status": "completed", "hit_count": len(result.ranked_hits)}
        return state
    # Older offline records can lack a wording revision to scope the search.
    hits = search_clauses(query, product=claim["product"], k=8, data_dir=DATA_DIR)
    # Always keep the full product + GENERAL clause set retrievable: answers may
    # legitimately cite any of them (GEN-2.2 order, exclusions, settlement).
    wanted = {h.clause_id: h for h in hits}
    for c in load_clauses(DATA_DIR):
        if c.product in (claim["product"], "GENERAL"):
            wanted.setdefault(c.clause_id, _clause_hit(c))
    ordered = sorted(wanted.values(), key=lambda h: -h.score)
    state["retrieved"] = [
        h.model_copy(update={"policy_version": state["policy"].get("policy_version"),
                             "content_hash": hashlib.sha256(h.text.encode()).hexdigest()}).model_dump()
        for h in ordered
    ]
    state["retrieved_ids"] = set(wanted)
    for h in hits[:5]:
        _emit(state, "evidence", {"clause_id": h.clause_id, "title": h.title, "score": h.score})
    trace["output"] = {"status": "completed", "hit_count": len(hits)}
    return state


def _clause_hit(c) -> "object":
    from backend.app.contracts import ClauseHit
    return ClauseHit(clause_id=c.clause_id, title=c.title, text=c.text, score=0.0)


SYSTEM_PROMPT = llm.render_prompt("graph_assess_system.jinja2")


def _assess_evidence(state: AgentState) -> dict:
    claim = dict(state["claim"])
    claim["claimant_statement"] = state.get("redacted_statement", "")
    return {
        "claim": claim,
        "policy": {k: state["policy"].get(k) for k in
                   ("product", "inception_date", "expiry_date", "sum_insured", "deductible")},
        "facts": {
            "in_policy_period": rules.in_policy_period(state["claim"], state["policy"]),
            "missing_documents": rules.missing_documents(state["claim"]),
            "fraud_indicators": state.get("fraud_indicators", []),
            "baggage_delay_hours": rules.baggage_delay_hours(state["claim"]),
            # offline fallback hint only; ignored by the live model path
            "exclusion_clause": rules.detect_exclusion(
                state["claim"]["product"], state["claim"]["claim_type"],
                state.get("redacted_statement", "")),
            "cover_clause": rules.COVER_CLAUSE.get(
                (state["claim"]["product"], state["claim"]["claim_type"]), ""),
        },
        "clauses": state.get("retrieved", []),
    }


def _build_assessment_messages(evidence: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": llm.render_prompt(
                "graph_assess_user.jinja2",
                evidence_json=json.dumps(evidence, default=str),
            ),
        },
    ]


async def assess(state: AgentState, *,
                 reserve_assessment: Callable[[str], Awaitable[bool]] | None = None) -> AgentState:
    """One structured-output LLM call (offline: deterministic fallback)."""
    state["steps"] = state.get("steps", 0) + 1
    _emit(state, "status", {"node": "assess", "message": "assessing coverage"})
    evidence = _assess_evidence(state)
    bypass_model = ("instruction_like" in state.get("guard_codes", [])
                    or len(state.get("fraud_indicators", [])) >= 2
                    or not evidence["facts"]["in_policy_period"])
    budget = budgets()
    try:
        model_config = llm.config_from_env()
    except ValueError:
        state["stop_reason"] = "invalid_model_configuration"
        return state
    offline_assessment = bypass_model or (
        model_config.provider == "offline" or not model_config.api_key
    )
    assessment_input = evidence
    if not offline_assessment:
        if reserve_assessment is not None and not await reserve_assessment(state["thread_id"]):
            state["stop_reason"] = "assessment_budget_unavailable"
            _emit(state, "guard", {"code": state["stop_reason"]})
            return state
        live_facts = {key: value for key, value in evidence["facts"].items()
                      if key not in {"exclusion_clause", "cover_clause"}}
        assessment_input = {**evidence, "facts": live_facts}
    with assessment_span(offline=offline_assessment) as trace:
        out, usage = await llm.assess(
            assessment_input,
            state.get("retrieved", []),
            budget=llm.AssessmentBudget(
                max_context_chars=budget["max_input_chars"],
                max_cost_usd=budget["max_cost_usd"],
            ),
            config=model_config,
            provider="offline" if bypass_model else None,
            attempt_marker=state.get("thread_id"),
        )
        status = out.get("status")
        usage_status = usage.get("usage_status")
        summary = {
            "provider_attempted": bool(usage.get("attempts")),
            "usage_status": usage_status if usage_status in ("offline", "measured") else "unknown",
            "assessment_status": status if status in (
                "ok", "budget_exceeded", "invalid_output", "provider_error",
            ) else "unknown",
        }
        trace.update(output=summary, metadata=summary)
        if status in ("invalid_output", "provider_error"):
            trace.update(level="ERROR", status_message="assessment_failed")
    state["tokens"] = usage.get("total_tokens")
    state["cost_usd"] = usage.get("cost_usd")
    state["usage_status"] = usage.get("usage_status", "unknown")
    if out.get("status") != "ok":
        state["stop_reason"] = out.get("error") or out.get("status") or "assessment_failed"
        _emit(state, "guard", {"code": state["stop_reason"]})
        return state

    # Deterministic reconciliation: pure facts impose GEN-2.2 first-match
    # precedence even if a model or provider fallback returns a different outcome.
    ruled = rules.evaluate_claim(
        state["claim"],
        state["policy"],
        state.get("history"),
        assessed_denial=(
            out.get("primary_clause")
            if out.get("decision") == "NOT_COVERED" else None
        ),
        scoped_history=True,
        prior_claim_count=state.get("prior_claim_count"),
    )
    decision = ruled["decision"]
    primary = ruled["primary_clause"]
    cited = [primary] if primary else []
    missing = ruled["missing_documents"]
    if decision == "REFER_SIU":
        fraud = ruled["fraud_indicators"]
        rationale = ("Two or more fraud indicators were found "
                     f"({', '.join(fraud)}), so the claim is referred to the "
                     "Special Investigations Unit.")
    elif decision == "NOT_COVERED" and primary == "GEN-1.1":
        rationale = "The incident occurred outside the policy period."
    elif decision == "NOT_COVERED" and primary == "TRAVEL-2.2":
        rationale = "The baggage delay was under 12 hours, so the fixed benefit is not payable."
    elif decision == "NOT_COVERED":
        rationale = out.get("rationale") or "The evidence indicates that the policy does not cover this claim."
    elif decision == "NEEDS_INFO":
        rationale = ("Confirm the baggage delay duration to determine eligibility."
                     if primary == "TRAVEL-2.2" else "Required documents are missing.")
    elif out.get("decision") == decision and out.get("primary_clause") == primary:
        rationale = out.get("rationale", "")
    else:
        rationale = "No higher-precedence rule applies; the claim is covered."

    cited = list(dict.fromkeys([primary, *filter(None, cited)]))
    state["decision"] = decision
    state["primary_clause"] = primary
    state["cited_clauses"] = cited
    state["missing_documents"] = missing
    state["rationale"] = rationale
    return state


def settle_node(state: AgentState) -> AgentState:
    """Deterministic settlement calculator for COVERED claims (brief 2.4)."""
    state["steps"] = state.get("steps", 0) + 1
    _emit(state, "status", {"node": "settle", "message": "calculating payout"})
    if state.get("decision") != "COVERED":
        state["payout_amount"] = 0
        return state
    payout, supporting, breakdown = rules.settle(state["claim"], state["policy"])
    state["payout_amount"] = payout
    state["breakdown"] = breakdown
    state["cited_clauses"] = list(dict.fromkeys(
        (state.get("cited_clauses") or []) + supporting))
    return state


def validate_output_node(state: AgentState) -> AgentState:
    state["steps"] = state.get("steps", 0) + 1
    _emit(state, "status", {"node": "validate_output", "message": "validating output"})
    expected = state.get("payout_amount") if state.get("decision") == "COVERED" else 0
    ok, problems = validate_output({
        "decision": state.get("decision"),
        "payout_amount": state.get("payout_amount", 0),
        "primary_clause": state.get("primary_clause", ""),
        "cited_clauses": state.get("cited_clauses", []),
        "rationale": state.get("rationale", ""),
    }, state.get("retrieved_ids", set()), expected_payout=expected)
    state["problems"] = problems
    if problems:
        _emit(state, "guard", {"code": "validation_failed"})
    if not ok:
        state["stop_reason"] = "validation_failed"
        state["rationale"] = ""
        state["primary_clause"] = ""
        state["cited_clauses"] = []
    return state


def _route_after_validate(state: AgentState) -> str:
    if state.get("stop_reason"):
        return "halt"
    if state.get("assess_only") or state.get("decision") in ("REFER_SIU", "NEEDS_INFO"):
        return END
    return "approval_gate"


def _route_after_assess(state: AgentState) -> str:
    return "halt" if state.get("stop_reason") else "settle"


def approval_gate(state: AgentState) -> AgentState:
    """Pause for human approval (GEN-4.1). interrupt() resumes with handler payload."""
    action = {
        "claim_id": state["claim_id"],
        "decision": state["decision"],
        "payout_amount": state.get("payout_amount", 0),
        "primary_clause": state.get("primary_clause", ""),
        "rationale": state.get("rationale", ""),
        "breakdown": state.get("breakdown", ""),
    }
    _emit(state, "approval_required", {"thread_id": state["thread_id"],
                                       "action": "record_decision", "payload": action})
    decision = interrupt({"action": "approve_decision", "payload": action})
    state["approval"] = decision or {"approve": False, "reviewer": "unknown",
                                     "note": "no response"}
    return state


def _route_after_gate(state: AgentState) -> str:
    approval = state.get("approval", {})
    if approval.get("payout_override") is not None:
        return "edit"
    return "act" if approval.get("approve") else "halt"


def edit(state: AgentState) -> AgentState:
    state["payout_amount"] = state["approval"]["payout_override"]
    state["approval"] = {}
    return state


async def act(state: AgentState, mcp_decide: McpClient) -> AgentState:
    approval = state["approval"]
    approval_id = approval.get("approval_id")
    if not isinstance(approval_id, str) or not approval_id:
        raise RuntimeError("durable approval required")
    receipt = await mcp_decide.call("record_decision", {
        "claim_id": state["claim_id"], "approval_id": approval_id,
    })
    if not isinstance(receipt, dict) or not isinstance(receipt.get("outcome_id"), str):
        raise RuntimeError("invalid outcome receipt")
    action_ids = receipt.get("action_ids")
    if not isinstance(action_ids, list) or any(not isinstance(item, str) for item in action_ids):
        raise RuntimeError("invalid payout receipt")
    if len(action_ids) != int(state["payout_amount"] > 0):
        raise RuntimeError("unexpected payout receipt")
    if action_ids:
        state["action_id"] = action_ids[0]
        state["delivery_state"] = "PENDING"
    state["act_payload"] = {"outcome": "recorded", "payout_amount": state["payout_amount"]}
    return state


async def halt(state: AgentState) -> AgentState:
    if not state.get("stop_reason"):
        if state.get("approval", {}).get("approve") is False:
            state["stop_reason"] = "rejected_by_handler"
        else:
            state["stop_reason"] = "halted"
    _emit(state, "status", {"node": "halt", "message": f"halted: {state['stop_reason']}"})
    return state


# ----------------------------- graph -----------------------------

def _traced_node(name: str, node: Callable[..., Any]) -> Callable[..., Any]:
    def record_status(trace: dict[str, Any], result: AgentState) -> AgentState:
        trace["output"] = {"status": "stopped" if result.get("stop_reason") else "completed"}
        return result

    if inspect.iscoroutinefunction(node):
        async def run_async(state: AgentState) -> AgentState:
            with triage_stage(name) as trace:
                return record_status(trace, await node(state))

        return run_async

    def run_sync(state: AgentState) -> AgentState:
        with triage_stage(name) as trace:
            return record_status(trace, node(state))

    return run_sync


def build_graph(checkpointer=None, *, read_only=False, reserve_assessment=None):
    mcp_read = McpClient(token=os.environ.get("MCP_READ_TOKEN", "dev-read-token"))
    mcp_decide = None if read_only else McpClient(token=os.environ.get("MCP_DECIDE_TOKEN", "dev-decide-token"))

    async def _load(s):
        return await load_claim({**s, "assess_only": read_only}, mcp_read)

    async def _act(s):
        assert mcp_decide is not None
        return await act(s, mcp_decide)

    g = StateGraph(AgentState)
    g.add_node("load_claim", _traced_node("load_claim", _load))
    g.add_node("screen_input", _traced_node("screen_input", screen_input))
    g.add_node("fraud_check", _traced_node("fraud_check", fraud_check))
    g.add_node("retrieve_clauses", retrieve_clauses_node)
    assess_node = (partial(assess, reserve_assessment=reserve_assessment)
                   if reserve_assessment is not None else assess)
    g.add_node("assess", _traced_node("assess", assess_node))
    g.add_node("settle", _traced_node("settle", settle_node))
    g.add_node("validate_output", _traced_node("validate_output", validate_output_node))
    g.add_node("approval_gate", _traced_node("approval_gate", approval_gate))
    g.add_node("act", _traced_node("act", _act))
    g.add_node("edit", _traced_node("edit", edit))
    g.add_node("halt", _traced_node("halt", halt))

    g.add_edge(START, "load_claim")
    g.add_conditional_edges("load_claim", lambda s: "halt" if s.get("stop_reason") else "screen_input",
                            {"halt": "halt", "screen_input": "screen_input"})
    g.add_edge("screen_input", "fraud_check")
    g.add_edge("fraud_check", "retrieve_clauses")
    g.add_conditional_edges("retrieve_clauses", lambda s: "halt" if s.get("stop_reason") else "assess",
                            {"halt": "halt", "assess": "assess"})
    g.add_conditional_edges("assess", _route_after_assess,
                            {"halt": "halt", "settle": "settle"})
    g.add_edge("settle", "validate_output")
    g.add_conditional_edges("validate_output", _route_after_validate,
                            {END: END, "approval_gate": "approval_gate", "halt": "halt"})
    g.add_conditional_edges("approval_gate", _route_after_gate,
                            {"act": "act", "halt": "halt", "edit": "edit"})
    g.add_edge("edit", "approval_gate")
    g.add_edge("act", END)
    g.add_edge("halt", END)
    return g.compile(checkpointer=checkpointer)


def new_thread_id() -> str:
    return uuid.uuid4().hex[:16]
