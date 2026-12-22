import asyncio

import pytest

from backend.app.agent import graph, rules
from backend.app.guards.guardrails import validate_output


def policy(**updates):
    base = {
        "inception_date": "2026-01-01",
        "expiry_date": "2026-12-31",
        "sum_insured": 100000,
        "deductible": 2500,
    }
    base.update(updates)
    return base


def claim(**updates):
    base = {
        "customer_id": "C1",
        "product": "MOTOR",
        "claim_type": "collision",
        "incident_date": "2026-06-01",
        "reported_date": "2026-06-02",
        "documents_received": ["repair_estimate", "driving_licence", "registration_certificate"],
        "vehicle": {"age_years": 0.5},
        "estimate": {"parts": 10000, "labour": 3000},
    }
    base.update(updates)
    return base


def test_first_match_precedence_fraud_period_exclusion_missing():
    fraud_policy = policy()
    history = [
        {"date": "2025-09-01"},
        {"date": "2025-10-01"},
        {"date": "2025-11-01"},
    ]
    fraud_claim = claim(
        incident_date="2026-01-10",
        reported_date="2026-04-15",
        documents_received=[],
    )
    result = rules.evaluate_claim(
        fraud_claim, fraud_policy, history, "I was drunk", scoped_history=True)
    assert result["decision"] == "REFER_SIU"
    assert result["primary_clause"] == "GEN-3.1"

    period = rules.evaluate_claim(
        claim(incident_date="2025-12-31"),
        fraud_policy,
        [],
        "",
        scoped_history=True,
    )
    assert (period["decision"], period["primary_clause"]) == ("NOT_COVERED", "GEN-1.1")

    excluded = rules.evaluate_claim(
        claim(documents_received=[]),
        fraud_policy,
        [],
        assessed_denial="MOTOR-4.1",
        scoped_history=True,
    )
    assert (excluded["decision"], excluded["primary_clause"]) == ("NOT_COVERED", "MOTOR-4.1")

    missing = rules.evaluate_claim(
        claim(documents_received=[]),
        fraud_policy,
        [],
        "",
        scoped_history=True,
    )
    assert (missing["decision"], missing["primary_clause"]) == ("NEEDS_INFO", "GEN-2.1")


def test_single_fraud_indicator_does_not_refer():
    result = rules.evaluate_claim(
        claim(),
        policy(inception_date="2026-05-20"),
        [],
        "",
        scoped_history=True,
    )
    assert result["decision"] == "COVERED"
    assert result["fraud_indicators"] == ["a"]


def test_claim_facts_prioritize_each_applicable_clause():
    out_of_period = claim(incident_date="2025-12-31", documents_received=[])
    assert rules.priority_clause_ids(out_of_period, policy(), fraud_indicator_count=2) == [
        "GEN-3.1", "GEN-1.1", "GEN-2.1", "MOTOR-2.1",
    ]
    assert rules.priority_clause_ids(claim(), policy(), fraud_indicator_count=1) == ["MOTOR-2.1"]


def test_motor_depreciation_thresholds_and_caps():
    assert rules.depreciation_rate(0.999) == 0.0
    assert rules.depreciation_rate(1.0) == 0.15
    assert rules.depreciation_rate(2.999) == 0.15
    assert rules.depreciation_rate(3.0) == 0.30
    assert rules.depreciation_rate(4.999) == 0.30
    assert rules.depreciation_rate(5.0) == 0.50

    payout, _, _ = rules.settle(
        claim(vehicle={"age_years": 5.0},
              estimate={"parts": 200000, "labour": 150000}),
        policy(sum_insured=100000, deductible=2500),
    )
    assert payout == 97500


def test_nearest_rupee_and_no_negative_settlement():
    assert rules.nearest_rupee(1.49) == 1
    assert rules.nearest_rupee(1.5) == 2
    assert rules.nearest_rupee(-1.5) == -2

    payout, _, _ = rules.settle(
        claim(),
        policy(sum_insured=1000, deductible=2500),
    )
    assert payout == 0


def test_baggage_12_hour_condition_and_terminal_output_guard():
    base = claim(product="TRAVEL", claim_type="baggage_delay",
                 trip={"baggage_delay_hours": 11.99},
                 documents_received=["airline_pir"])
    result = rules.evaluate_claim(base, policy(), [], "", scoped_history=True)
    assert (result["decision"], result["primary_clause"]) == ("NOT_COVERED", "TRAVEL-2.2")

    base["trip"]["baggage_delay_hours"] = 12
    result = rules.evaluate_claim(base, policy(), [], "", scoped_history=True)
    assert result["decision"] == "COVERED"

    ok, problems = validate_output(
        {"decision": "COVERED", "payout_amount": 1,
         "primary_clause": "UNKNOWN", "cited_clauses": ["UNKNOWN"],
         "rationale": "ok"},
        {"MOTOR-2.1"},
        expected_payout=0,
    )
    assert not ok
    assert problems


def test_motor_settlement_rounds_exact_half_rupee():
    payout, _, breakdown = rules.settle(
        claim(vehicle={"age_years": 3}, estimate={"parts": 45, "labour": 3000}),
        policy(),
    )
    assert payout == 532
    assert "depreciation 30% (13.50)" in breakdown
    assert "rounded settlement 532" in breakdown


def run_graph(monkeypatch, input_claim, clause_ids, *, expect_stop=False):
    async def read(self, tool, args):
        if tool == "get_claim":
            return {
                "claim_id": args["claim_id"], "claimed_amount": 13000,
                "claimant_statement": "",
                **{key: value for key, value in input_claim.items()
                   if key not in {"customer_id", "policy_number"}},
            }
        if tool == "get_policy":
            return {
                **policy(policy_number="P1", product=input_claim["product"]),
                "claim_id": args["claim_id"],
            }
        assert tool == "get_claim_history"
        return []

    async def retrieve(state):
        state["retrieved_ids"] = set(clause_ids)
        state["retrieved"] = [{"clause_id": clause_id} for clause_id in clause_ids]
        return state

    monkeypatch.setattr(graph.McpClient, "call", read)
    monkeypatch.setattr(graph, "retrieve_clauses_node", retrieve)
    workflow = graph.build_graph(read_only=True)
    result = asyncio.run(workflow.ainvoke({"claim_id": "C1"}))
    if not expect_stop:
        assert not result.get("stop_reason")
    assert not result.get("problems")
    return result


def test_provider_outage_fails_closed_without_offline_fallback(monkeypatch):
    captured = []

    async def unavailable(screened_input, ranked_hits, budget, **kwargs):
        captured.append((screened_input, ranked_hits, budget, kwargs))
        return (
            {"status": "provider_error", "error": "timeout"},
            {"total_tokens": None, "cost_usd": None, "usage_status": "unknown"},
        )

    monkeypatch.setattr(graph.llm, "assess", unavailable)
    result = run_graph(
        monkeypatch, claim(claimant_statement="I was drunk while driving."),
        ["MOTOR-4.1"], expect_stop=True,
    )
    assert result["stop_reason"] == "timeout"
    assert "decision" not in result
    assert (result["usage_status"], result["tokens"], result["cost_usd"]) == (
        "unknown", None, None
    )
    assert len(captured) == 1
    assert captured[0][2].max_cost_usd == 0.02
    assert captured[0][3]["attempt_marker"] is None
    assert any(event["data"].get("code") == "timeout" for event in result["events"])


def test_model_cost_reservation_blocks_provider_call_before_send(monkeypatch):
    calls = []

    async def complete(self, request):
        calls.append(request)
        raise AssertionError("budget-exceeded assessment must not call the provider")

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("LLM_PROVIDER", "openai-compatible")
    monkeypatch.setenv("MAX_COST_USD_PER_CLAIM", "0")
    monkeypatch.setattr(graph.llm.OpenAICompatibleProvider, "complete", complete)

    result = run_graph(monkeypatch, claim(), ["MOTOR-2.1"], expect_stop=True)

    assert result["stop_reason"] == "cost_budget_exceeded"
    assert result["usage_status"] == "unknown"
    assert result["tokens"] is None
    assert result["cost_usd"] is None
    assert not calls


def test_assessor_denial_for_failed_cover_condition_is_preserved(monkeypatch):
    rationale = "The burglary did not involve forcible entry."

    async def assess(screened_input, ranked_hits, budget, **kwargs):
        return {
            "status": "ok",
            "decision": "NOT_COVERED",
            "primary_clause": "HOME-2.3",
            "cited_clauses": ["HOME-2.3"],
            "missing_documents": [],
            "fraud_indicators": [],
            "rationale": rationale,
            "exclusion_evidence": None,
        }, {"total_tokens": 0, "cost_usd": 0.0, "usage_status": "offline"}

    monkeypatch.setattr(graph.llm, "API_KEY", "test")
    monkeypatch.setattr(graph.llm, "assess", assess)
    result = run_graph(
        monkeypatch,
        claim(product="HOME", claim_type="burglary", documents_received=["fir"],
              claimant_statement="The front door was unlocked. There was no forcible entry."),
        ["HOME-2.3"],
    )
    assert (result["decision"], result["primary_clause"], result["payout_amount"]) == (
        "NOT_COVERED", "HOME-2.3", 0
    )
    assert result["rationale"] == rationale


@pytest.mark.parametrize(
    ("trip", "decision", "payout"),
    [
        ({}, "NEEDS_INFO", 0),
        ({"baggage_delay_hours": "unknown"}, "NEEDS_INFO", 0),
        ({"baggage_delay_hours": float("nan")}, "NEEDS_INFO", 0),
        ({"baggage_delay_hours": 11.99}, "NOT_COVERED", 0),
        ({"baggage_delay_hours": 12}, "COVERED", 5000),
    ],
)
def test_baggage_delay_requires_confirmed_duration(monkeypatch, trip, decision, payout):
    monkeypatch.setattr(graph.llm, "API_KEY", "")
    result = run_graph(
        monkeypatch,
        claim(product="TRAVEL", claim_type="baggage_delay", trip=trip,
              documents_received=["airline_pir"]),
        ["TRAVEL-2.2"],
    )
    assert (result["decision"], result["primary_clause"], result["payout_amount"]) == (
        decision, "TRAVEL-2.2", payout
    )
    assert result["missing_documents"] == []
    if decision == "NEEDS_INFO":
        assert "duration" in result["rationale"]
