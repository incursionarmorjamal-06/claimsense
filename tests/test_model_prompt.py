import asyncio
import json
from dataclasses import replace

import httpx
import pytest
from langfuse import Langfuse
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from backend.app import observability
from backend.app.agent import graph
from backend.app.agent.llm import _build_messages


def test_assessment_template_keeps_claimant_text_in_user_message():
    statement = "Synthetic claimant statement with {{ 7 * 7 }} as literal text."
    messages = _build_messages(
        {"claim": {"claimant_statement": statement}},
        [{"clause_id": "MOTOR-1.1"}],
        "fixture",
    )

    system, user = messages
    assert system["role"] == "system"
    assert system["content"].startswith(
        "You are the assessment step of an insurance claims triage copilot."
    )
    assert statement not in system["content"]
    assert user["role"] == "user"
    assert statement in user["content"]


def test_graph_assessment_prompt_uses_templates_and_preserves_claimant_text():
    statement = "{{ 7 * 7 }}"
    messages = graph._build_assessment_messages(
        {"claim": {"claimant_statement": statement}},
    )

    system, user = messages
    assert system["role"] == "system"
    assert system["content"].startswith(
        "You are the assessment step of an insurance claims triage copilot."
    )
    assert user["role"] == "user"
    assert user["content"] == (
        "Assess this claim. Evidence JSON:\n"
        + json.dumps({"claim": {"claimant_statement": statement}}, default=str)
    )
    assert statement in user["content"]


@pytest.mark.parametrize("capture_model_content", [False, True])
def test_env_selected_chat_model_uses_the_structured_openai_request(
    monkeypatch, capture_model_content,
):
    from backend.app.agent import llm

    monkeypatch.setenv("OPENAI_API_KEY", "test-provider-key")
    monkeypatch.setenv("LLM_PROVIDER", "openai-compatible")
    monkeypatch.setenv("LLM_MODEL", "custom-structured-model")
    monkeypatch.setenv("LLM_INPUT_USD_PER_1M", "1.25")
    monkeypatch.setenv("LLM_OUTPUT_USD_PER_1M", "10")
    monkeypatch.setenv("LLM_BASE_URL", "https://chat.example/v1")
    monkeypatch.setenv("LANGFUSE_ENABLED", "true")
    monkeypatch.delenv("LANGFUSE_CAPTURE_MODEL_CONTENT", raising=False)
    if capture_model_content:
        monkeypatch.setenv("LANGFUSE_CAPTURE_MODEL_CONTENT", "true")
    config = llm.config_from_env()
    assert config.model == "custom-structured-model"
    assert config.prices == {"custom-structured-model": (1.25, 10.0)}
    for field in ("cited_clauses", "missing_documents", "fraud_indicators"):
        assert "uniqueItems" not in llm.ASSESS_SCHEMA["schema"]["properties"][field]

    sent_messages = []
    reply = json.dumps({
        "decision": "COVERED", "primary_clause": "MOTOR-2.1",
        "cited_clauses": ["MOTOR-2.1"], "missing_documents": [],
        "fraud_indicators": [], "exclusion_evidence": None,
        "rationale": "Accidental damage is covered.",
    })

    def provider(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://chat.example/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-provider-key"
        body = json.loads(request.content)
        assert body["model"] == config.model
        assert body["response_format"] == {"type": "json_schema", "json_schema": llm.ASSESS_SCHEMA}
        sent_messages.extend(body["messages"])
        return httpx.Response(200, json={
            "choices": [{
                "message": {"role": "assistant", "content": reply},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        })

    exporter = InMemorySpanExporter()
    trace_client = Langfuse(
        public_key=f"pk-lf-model-export-test-{capture_model_content}",
        secret_key="sk-lf-model-export-test",
        base_url="http://localhost:3000", span_exporter=exporter, tracing_enabled=True,
    )
    monkeypatch.setattr(observability, "_configured_client", lambda: trace_client)
    run = observability.start_run_trace("synthetic-test-thread", mode="assessment")
    with run.activate(), observability.assessment_span(offline=False):
        assessment, usage = asyncio.run(llm.assess(
            {"claim": {"product": "MOTOR", "claimant_statement": "trace privacy canary"}},
            [{"clause_id": "MOTOR-2.1"}],
            budget=llm.AssessmentBudget(max_cost_usd=0.02),
            config=replace(config, transport=httpx.MockTransport(provider)),
        ))
        _, offline_usage = asyncio.run(llm.assess(
            {
                "claim": {"product": "MOTOR"},
                "facts": {
                    "in_policy_period": False, "missing_documents": [], "baggage_delay_hours": 0,
                },
            },
            [{"clause_id": "GEN-1.1"}], provider="offline", config=config,
        ))
        _, blocked_usage = asyncio.run(llm.assess(
            {"claim": {"product": "MOTOR"}}, [],
            budget=llm.AssessmentBudget(max_cost_usd=0),
            config=replace(config, transport=httpx.MockTransport(provider)),
        ))
    run.finish(status="completed")
    trace_client.flush()

    assert assessment["status"] == "ok"
    assert usage["total_tokens"] == 20
    assert usage["usage_status"] == "measured"
    assert offline_usage["attempts"] == blocked_usage["attempts"] == 0
    generation, assessment_span, root = exporter.get_finished_spans()
    assert generation.name == "llm.provider.complete"
    assert generation.parent == assessment_span.context
    assert assessment_span.name == "llm.assessment"
    assert assessment_span.parent == root.context
    assert generation.attributes["langfuse.observation.type"] == "generation"
    assert generation.attributes["langfuse.observation.model.name"] == config.model
    assert json.loads(generation.attributes["langfuse.observation.usage_details"]) == {
        "input": 12, "output": 8, "total": 20,
    }
    assert json.loads(generation.attributes["langfuse.observation.cost_details"]) == {
        "total": usage["cost_usd"],
    }
    traced_input = json.loads(generation.attributes["langfuse.observation.input"])
    traced_output = json.loads(generation.attributes["langfuse.observation.output"])
    private_spans = (assessment_span, root)
    if capture_model_content:
        assert traced_input == sent_messages
        assert traced_output == {"role": "assistant", "content": reply}
    else:
        assert traced_input == {"model": config.model}
        assert traced_output == {"status": "completed"}
        private_spans = (*private_spans, generation)
    assert all("trace privacy canary" not in str(span.attributes)
               and "Accidental damage is covered." not in str(span.attributes)
               for span in private_spans)
