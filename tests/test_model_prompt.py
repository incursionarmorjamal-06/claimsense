import json

from api.app.agent import graph
from api.app.agent.llm import _build_messages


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
