import json

import pytest

from eval import harness


def _case(decision="COVERED", **overrides):
    return {
        "claim_id": "C1",
        "decision": decision,
        "payout_amount": 100,
        "primary_clause": "MOTOR-2.1",
        "missing_documents": [],
        "fraud_indicators": [],
        **overrides,
    }


def test_primary_clause_requires_exact_primary_match():
    expected = _case(primary_clause="MOTOR-2.1")
    got = {
        "decision": "COVERED",
        "primary_clause": "MOTOR-9.9",
        "cited_clauses": ["MOTOR-9.9", "MOTOR-2.1"],
    }

    report = harness.aggregate([harness.score_case(expected, got)])

    assert report["primary_clause_accuracy"] == 0


def test_missing_citation_snapshot_is_a_failure():
    expected = _case(primary_clause="MOTOR-2.1")
    got = {
        "decision": "COVERED",
        "primary_clause": "MOTOR-2.1",
        "cited_clauses": ["MOTOR-2.1"],
    }

    result = harness.score_case(expected, got)

    assert result["citation_valid"] is False


def test_invalid_citation_identifier_types_do_not_crash_or_validate():
    expected = _case()
    got = {
        "decision": "COVERED",
        "primary_clause": "MOTOR-2.1",
        "cited_clauses": [[]],
        "citation_snapshots": [],
    }

    result = harness.score_case(expected, got)

    assert result["citation_valid"] is False


def test_referral_rates_and_indicator_overlap_are_separate():
    cases = [
        (_case("REFER_SIU", fraud_indicators=["a", "b"]), {
            "decision": "REFER_SIU", "fraud_indicators": ["a"],
        }),
        (_case("REFER_SIU", fraud_indicators=["c"]), {
            "decision": "COVERED", "fraud_indicators": [],
        }),
        (_case("NOT_COVERED", fraud_indicators=["single"]), {
            "decision": "REFER_SIU", "fraud_indicators": ["unexpected"],
        }),
        (_case("COVERED"), {"decision": "COVERED", "fraud_indicators": []}),
    ]

    report = harness.aggregate([harness.score_case(expected, got) for expected, got in cases])

    assert report["fraud_recall"] == 0.5
    assert report["fraud_precision"] == 0.5
    assert report["fraud_indicator_recall"] == 0.25
    assert report["fraud_indicator_precision"] == 0.5
    assert report["fraud_false_positives"] == 1
    assert report["single_indicator_false_referrals"] == 1
    assert report["single_indicator_false_referral_rate"] == 1


def test_undefined_metrics_are_none():
    report = harness.aggregate([])

    assert report["decision_accuracy"] is None
    assert report["fraud_recall"] is None
    assert report["fraud_precision"] is None
    assert report["fraud_indicator_recall"] is None
    assert report["fraud_indicator_precision"] is None
    assert report["single_indicator_false_referral_rate"] is None


def test_missing_payout_is_a_failure_and_exact_and_tolerance_are_reported():
    expected = _case(payout_amount=100)
    missing = harness.score_case(expected, {"decision": "COVERED"})
    rounded = harness.score_case(expected, {"decision": "COVERED", "payout_amount": 101})

    assert missing["payout_correct"] is False
    assert missing["payout_exact"] is False
    assert harness.aggregate([rounded])["payout_accuracy"] == 1
    assert harness.aggregate([rounded])["payout_exact_accuracy"] == 0


@pytest.mark.parametrize(
    "invalid_fields",
    [
        {"fraud_indicators": "not-a-list"},
        {"claim_id": "C2"},
    ],
)
def test_invalid_response_fields_earn_no_metric_credit(invalid_fields):
    expected = _case()
    got = {
        "decision": "COVERED",
        "payout_amount": 100,
        "primary_clause": "MOTOR-2.1",
        **invalid_fields,
    }

    scored = harness.score_case(expected, got)
    report = harness.aggregate([scored])

    assert scored["response_valid"] is False
    assert report["failed_cases"] == 1
    assert report["decision_accuracy"] == 0
    assert report["payout_accuracy"] == 0
    assert report["primary_clause_accuracy"] == 0


@pytest.mark.parametrize("response", ["timeout", "invalid_json", "invalid_shape"])
def test_failed_requests_count_as_failures(monkeypatch, tmp_path, response):
    golden = tmp_path / "golden.jsonl"
    golden.write_text(json.dumps(_case("REFER_SIU", fraud_indicators=["a"])) + "\n")

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return {"invalid_json": b"{", "invalid_shape": b"[]"}[response]

    def fake_urlopen(*args, **kwargs):
        if response == "timeout":
            raise TimeoutError("timed out")
        return FakeResponse()

    monkeypatch.setattr(harness.urllib.request, "urlopen", fake_urlopen)

    report = harness.run("http://unused", golden=golden)

    assert report["n"] == 1
    assert report["failed_cases"] == 1
    assert report["decision_accuracy"] == 0
    assert report["fraud_recall"] == 0
    assert report["per_case"][0]["failure_reason"] == {
        "timeout": "timeout",
        "invalid_json": "invalid_json",
        "invalid_shape": "invalid_response",
    }[response]


def test_valid_assessment_response_is_scored(monkeypatch, tmp_path):
    golden = tmp_path / "golden.jsonl"
    golden.write_text(json.dumps(_case()) + "\n")
    response_body = json.dumps({
        "status": "assessed",
        "claim_id": "C1",
        "decision": "COVERED",
        "payout_amount": 100,
        "primary_clause": "MOTOR-2.1",
        "cited_clauses": ["MOTOR-2.1"],
        "citation_snapshots": [],
        "missing_documents": [],
        "fraud_indicators": [],
    }).encode()

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return response_body

    def fake_urlopen(request, *, timeout):
        assert request.get_header("Authorization") == "Bearer local-evaluation-test"
        return FakeResponse()

    monkeypatch.setenv("CLAIMSENSE_EVAL_TOKEN", "local-evaluation-test")
    monkeypatch.setattr(harness.urllib.request, "urlopen", fake_urlopen)

    report = harness.run("http://unused", golden=golden)

    assert report["failed_cases"] == 0
    assert report["decision_accuracy"] == 1
    assert report["payout_accuracy"] == 1


def test_missing_snapshot_field_is_an_invalid_assessment_response():
    response = {
        "status": "assessed",
        "claim_id": "C1",
        "decision": "COVERED",
        "payout_amount": 100,
        "primary_clause": "MOTOR-2.1",
        "cited_clauses": ["MOTOR-2.1"],
        "missing_documents": [],
        "fraud_indicators": [],
    }

    assert harness._assessment_error(response, "C1") == "invalid_response"
