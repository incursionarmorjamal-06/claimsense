from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from starlette.requests import Request

from backend.app import observability
from backend.app.agent import graph
from backend.app.auth import AuthReviewer
from backend.app.routes import triage


class FakeObservation:
    def __init__(self):
        self.update_args: dict[str, Any] | None = None
        self.children: list[tuple[dict[str, Any], FakeObservation]] = []
        self.ended = False

    def start_observation(self, **kwargs):
        child = FakeObservation()
        self.children.append((kwargs, child))
        return child

    def update(self, **kwargs):
        self.update_args = kwargs
        return self

    def end(self):
        self.ended = True


class FakeLangfuse:
    def __init__(self):
        self.observation = FakeObservation()
        self.trace_args = None
        self.scores = []

    def start_observation(self, **kwargs):
        self.trace_args = kwargs
        return self.observation

    def create_score(self, **kwargs):
        self.scores.append(kwargs)


def _configure(monkeypatch, *, enabled="true"):
    monkeypatch.setenv("LANGFUSE_ENABLED", enabled)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://langfuse-web:3000")
    monkeypatch.setenv("LLM_MODEL", "gpt-4o-mini")


def test_run_trace_uses_opaque_id_and_allowlisted_metadata(monkeypatch):
    _configure(monkeypatch)
    client = FakeLangfuse()
    monkeypatch.setattr(observability, "get_client", lambda: client)

    trace = observability.start_run_trace("opaque-thread-id", mode="interactive")
    trace.finish(
        status="completed",
        latency_ms=123,
        tokens=42,
        cost_usd=0.001,
        usage_status="measured",
    )

    assert client.trace_args["trace_context"]["trace_id"] == observability.trace_id_for_run(
        "opaque-thread-id"
    )
    assert client.trace_args["metadata"] == {
        "workflow": "claim_triage",
        "mode": "interactive",
        "model": "gpt-4o-mini",
    }
    assert "opaque-thread-id" not in repr(client.trace_args)
    assert client.trace_args["input"] == {"workflow": "claim_triage", "mode": "interactive"}
    metadata = client.observation.update_args["metadata"]
    assert metadata == {
        "run_status": "completed",
        "usage_status": "measured",
        "latency_ms": 123,
        "tokens": 42,
        "cost_usd": 0.001,
    }
    assert client.observation.ended


def test_triage_redis_operations_share_the_graph_trace_without_exporting_ids(monkeypatch):
    _configure(monkeypatch)
    client = FakeLangfuse()
    monkeypatch.setattr(observability, "get_client", lambda: client)
    thread_id = "private-thread-id"
    trace = observability.start_run_trace(thread_id, mode="interactive")
    trace.finish(status="completed")

    for operation in ("publish", "pickup", "ack"):
        with observability.triage_redis_span(thread_id, operation):
            pass
        assert client.trace_args["trace_context"] == {"trace_id": trace.trace_id}
        assert client.trace_args["name"] == f"triage.redis.{operation}"
        assert client.trace_args["metadata"] == {"workflow": "triage"}
        assert thread_id not in repr(client.trace_args)

    with observability.triage_redis_span(thread_id, "pickup", source="reclaim"):
        pass
    assert client.trace_args["metadata"]["delivery_source"] == "reclaim"


def test_workflow_traces_hybrid_lookup_and_approval_pause_resume(monkeypatch):
    _configure(monkeypatch)
    client = FakeLangfuse()
    monkeypatch.setattr(observability, "get_client", lambda: client)
    monkeypatch.setattr(graph, "configured_model", lambda: "synthetic-live-model")
    monkeypatch.setattr(graph, "PostgresStore", lambda: object())
    monkeypatch.setattr(graph.rules, "priority_clause_ids", lambda *args, **kwargs: [])

    async def load(state, _mcp):
        return {
            **state,
            "claim": {"product": "MOTOR", "claim_type": "QUERY-CANARY"},
            "policy": {"product": "MOTOR", "policy_version": "REVISION-CANARY",
                       "inception_date": "2026-01-01"},
            "decision": "COVERED",
            "rationale": "RATIONALE-CANARY",
        }

    async def keep_state(state):
        return state

    def retrieve(_scope, query, **kwargs):
        assert kwargs["ranking"] == "hybrid"
        assert "QUERY-CANARY" in query
        hit = SimpleNamespace(clause_id="CLAUSE-CANARY", title="TITLE-CANARY", score=0.3)
        return SimpleNamespace(applicable_clauses=[], ranked_hits=[hit])

    monkeypatch.setattr(graph, "load_claim", load)
    monkeypatch.setattr(graph, "screen_input", keep_state)
    monkeypatch.setattr(graph, "fraud_check", keep_state)
    monkeypatch.setattr(graph, "retrieve", retrieve)
    monkeypatch.setattr(graph, "assess", keep_state)
    monkeypatch.setattr(graph, "settle_node", lambda state: state)
    monkeypatch.setattr(graph, "validate_output_node", lambda state: state)

    async def run():
        workflow = graph.build_graph(checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": "THREAD-CANARY"}}
        trace = observability.start_run_trace("THREAD-CANARY", mode="interactive")
        with trace.activate():
            await workflow.ainvoke({"claim_id": "CLAIM-CANARY", "thread_id": "THREAD-CANARY"}, config)
            assert (await workflow.aget_state(config)).next == ("approval_gate",)
            result = await workflow.ainvoke(Command(resume={"approve": False}), config)
        trace.finish(status="stopped")
        return result

    assert asyncio.run(run())["stop_reason"] == "rejected_by_handler"
    children = client.observation.children
    assert [args["name"] for args, _ in children] == [
        "load_claim", "screen_input", "fraud_check", "retrieve_clauses", "assess", "settle",
        "validate_output", "approval_gate", "approval_gate", "halt",
    ]
    lookup_args, lookup = children[3]
    assert lookup_args["input"] == {"ranking": "hybrid"}
    assert lookup.update_args["output"] == {"status": "completed", "hit_count": 1}
    assert children[7][1].update_args == {"output": {"status": "awaiting_approval"}}
    assert children[8][1].update_args == {"output": {"status": "completed"}}
    assert children[9][1].update_args == {"output": {"status": "stopped"}}
    assert all(child.ended for _, child in children)
    payload = repr([(args, child.update_args) for args, child in children])
    assert "CANARY" not in payload


def test_provider_failure_is_nested_under_assessment(monkeypatch):
    _configure(monkeypatch)
    client = FakeLangfuse()
    monkeypatch.setattr(observability, "get_client", lambda: client)
    trace = observability.start_run_trace("run", mode="assessment")
    with trace.activate(), observability.assessment_span(offline=False):
        with pytest.raises(OSError), observability.model_generation("gpt-4o-mini"):
            raise OSError("PRIVATE-PROVIDER-CANARY")
    trace.finish(status="stopped")

    (assessment_args, assessment), = client.observation.children
    (generation_args, generation), = assessment.children
    assert assessment_args["name"] == "llm.assessment"
    assert generation_args["as_type"] == "generation"
    assert generation.update_args == {
        "output": {"status": "failed"}, "level": "ERROR", "status_message": "operation_failed",
    }
    assert assessment.ended and generation.ended


def test_evaluation_scores_only_export_allowlisted_boolean_values(monkeypatch):
    _configure(monkeypatch)
    client = FakeLangfuse()
    monkeypatch.setattr(observability, "get_client", lambda: client)

    observability.emit_evaluation_scores(
        "opaque-thread-id",
        {
            "decision_correct": True,
            "citation_valid": False,
            "claim_id": "CLM-123",
            "claimant_statement": "SYNTHETIC PII CANARY",
            "policy_text": "SYNTHETIC POLICY CANARY",
            "prompt": "SYNTHETIC PROMPT CANARY",
        },
    )

    assert [score["name"] for score in client.scores] == [
        "eval_citation_valid",
        "eval_decision_correct",
    ]
    assert all(
        score["trace_id"] == observability.trace_id_for_run("opaque-thread-id")
        for score in client.scores
    )
    assert all("claim_id" not in score and "comment" not in score for score in client.scores)
    exported = repr((client.trace_args, client.scores, client.observation.update_args))
    for canary in ("CLM-123", "SYNTHETIC PII CANARY", "SYNTHETIC POLICY CANARY",
                   "SYNTHETIC PROMPT CANARY"):
        assert canary not in exported


def test_disabled_and_unavailable_tracing_do_not_raise(monkeypatch):
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    monkeypatch.setattr(
        observability,
        "get_client",
        lambda: pytest.fail("disabled tracing must not initialize the client"),
    )
    observability.start_run_trace("opaque-thread-id", mode="assessment").finish(
        status="completed"
    )

    _configure(monkeypatch)

    def unavailable():
        raise OSError("private connection details")

    monkeypatch.setattr(observability, "get_client", unavailable)
    observability.start_run_trace("opaque-thread-id", mode="assessment").finish(
        status="failed"
    )


def test_assessment_continues_when_langfuse_client_is_unavailable(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setenv("CLAIMSENSE_PROFILE", "evaluation")

    def unavailable():
        raise OSError("private connection details")

    monkeypatch.setattr(observability, "get_client", unavailable)

    class FakeGraph:
        async def ainvoke(self, state):
            return {
                "claim_id": state["claim_id"],
                "decision": "NEEDS_INFO",
                "assess_only": True,
            }

    monkeypatch.setattr(triage, "build_graph", lambda **_: FakeGraph())

    async def current_reviewer(_request):
        return AuthReviewer(
            "handler", "Aster", "reviewer", True, frozenset({"synthetic-claim"}),
            frozenset({"record_decision"}), 500000,
        )

    monkeypatch.setattr(triage, "get_current_reviewer", current_reviewer)
    result = asyncio.run(triage.triage_run(
        "synthetic-claim", Request({"type": "http", "headers": []})
    ))

    assert result.status == "assessed"
