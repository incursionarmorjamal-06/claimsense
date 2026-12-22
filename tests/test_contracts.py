import pytest
from pydantic import ValidationError

from backend.app.contracts import ApprovalIn, TriageResult


def test_approval_contract_requires_positive_integer_versions():
    approval = ApprovalIn(
        reviewer_id="reviewer-1",
        choice="approve",
        expected_claim_version=7,
        expected_proposal_version=2,
    )

    assert approval.expected_claim_version == 7
    assert approval.expected_proposal_version == 2

    with pytest.raises(ValidationError):
        ApprovalIn(
            reviewer_id="reviewer-1",
            choice="approve",
            expected_claim_version="7",
            expected_proposal_version=2,
        )
    with pytest.raises(ValidationError):
        ApprovalIn(
            reviewer_id="reviewer-1",
            choice="approve",
            expected_claim_version=7,
            expected_proposal_version=0,
        )


def test_approval_contract_rejects_legacy_and_extra_fields():
    with pytest.raises(ValidationError):
        ApprovalIn(
            reviewer_id="reviewer-1",
            choice="approve",
            expected_claim_version=7,
            expected_proposal_version=2,
            approve=True,
        )


def test_triage_result_versions_are_positive_integers():
    result = {
        "claim_id": "C1",
        "claim_version": "7",
        "proposal_version": 2,
        "decision": "COVERED",
        "payout_amount": 100,
        "primary_clause": "MOTOR-1.1",
        "cited_clauses": ["MOTOR-1.1"],
        "rationale": "Covered.",
        "status": "awaiting_approval",
        "thread_id": "t1",
        "tokens": 0,
        "cost_usd": 0,
        "latency_ms": 1,
    }

    with pytest.raises(ValidationError):
        TriageResult.model_validate(result)
