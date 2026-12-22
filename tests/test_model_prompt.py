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
