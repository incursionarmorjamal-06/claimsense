from __future__ import annotations

import asyncio
from typing import Any

import pytest
from starlette.requests import Request

from backend.app import observability
from backend.app.auth import AuthReviewer
from backend.app.routes import triage


class FakeObservation:
    def __init__(self):
        self.update_args: dict[str, Any] | None = None
        self.ended = False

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
    assert "input" not in client.trace_args
    metadata = client.observation.update_args["metadata"]
    assert metadata == {
        "run_status": "completed",
        "usage_status": "measured",
        "latency_ms": 123,
        "tokens": 42,
        "cost_usd": 0.001,
    }
    assert client.observation.ended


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
