from api.app.agent import rules
from api.app.guards.guardrails import validate_output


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
    base = claim(claimant_statement="I was drunk")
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
        assessed_exclusion="MOTOR-4.1",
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
