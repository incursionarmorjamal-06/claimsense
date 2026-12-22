import asyncio
import json
from dataclasses import replace

import httpx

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


def test_env_selected_chat_model_uses_the_structured_openai_request(monkeypatch):
    from backend.app.agent import llm

    monkeypatch.setenv("OPENAI_API_KEY", "test-provider-key")
    monkeypatch.setenv("LLM_PROVIDER", "openai-compatible")
    monkeypatch.setenv("LLM_MODEL", "custom-structured-model")
    monkeypatch.setenv("LLM_INPUT_USD_PER_1M", "1.25")
    monkeypatch.setenv("LLM_OUTPUT_USD_PER_1M", "10")
    monkeypatch.setenv("LLM_BASE_URL", "https://chat.example/v1")
    config = llm.config_from_env()
    assert config.model == "custom-structured-model"
    assert config.prices == {"custom-structured-model": (1.25, 10.0)}
    for field in ("cited_clauses", "missing_documents", "fraud_indicators"):
        assert "uniqueItems" not in llm.ASSESS_SCHEMA["schema"]["properties"][field]

    def provider(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://chat.example/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-provider-key"
        body = json.loads(request.content)
        assert body["model"] == config.model
        assert body["response_format"] == {"type": "json_schema", "json_schema": llm.ASSESS_SCHEMA}
        return httpx.Response(200, json={
            "choices": [{
                "message": {"role": "assistant", "content": json.dumps({
                    "decision": "COVERED", "primary_clause": "MOTOR-2.1",
                    "cited_clauses": ["MOTOR-2.1"], "missing_documents": [],
                    "fraud_indicators": [], "exclusion_evidence": None,
                    "rationale": "Accidental damage is covered.",
                })},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        })

    assessment, usage = asyncio.run(llm.assess(
        {"claim": {"product": "MOTOR"}},
        [{"clause_id": "MOTOR-2.1"}],
        budget=llm.AssessmentBudget(max_cost_usd=0.02),
        config=replace(config, transport=httpx.MockTransport(provider)),
    ))
    assert assessment["status"] == "ok"
    assert usage["total_tokens"] == 20
    assert usage["usage_status"] == "measured"
