"""Evaluation harness: run the triage API over the golden set and score it.

Usage:
    CLAIMSENSE_EVAL_TOKEN=<reviewer-token> python -m eval.harness \
        --base-url http://localhost:8000 --out eval/reports/baseline.json

Scoring functions are pure and unit-tested by scoring ground truth against itself.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import time
import urllib.request
from pathlib import Path

from backend.app.observability import emit_evaluation_scores, flush_traces
from backend.app.retrieval.manifest import ManifestError
from backend.app.retrieval.service import RetrievalError, scope_for_policy
from backend.app.retrieval.store import CorpusStore

GOLDEN = Path(__file__).parent / "golden_set.jsonl"
DECISIONS = {"COVERED", "NOT_COVERED", "NEEDS_INFO", "REFER_SIU"}


def _decision_valid(decision: object) -> bool:
    return isinstance(decision, str) and decision in DECISIONS


def _string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _citation_validity(claim_id: str, got: dict) -> bool:
    cited = got.get("cited_clauses")
    primary = got.get("primary_clause")
    snapshots = got.get("citation_snapshots")
    if not _string_list(cited) or not cited or not isinstance(primary, str) or not primary:
        return False
    if primary not in cited or not isinstance(snapshots, list):
        return False

    data_dir = Path(os.environ.get("DATA_DIR", "./data"))
    claims_path = data_dir / "claims.json"
    policies_path = data_dir / "policies.json"
    if not claims_path.exists() or not policies_path.exists():
        return False
    claims = {row["claim_id"]: row for row in json.loads(claims_path.read_text())}
    policies = {row["policy_number"]: row for row in json.loads(policies_path.read_text())}
    claim = claims.get(claim_id)
    if claim is None:
        return False
    policy = policies.get(claim.get("policy_number"))
    if policy is None or policy.get("product") != claim.get("product"):
        return False

    try:
        scope = scope_for_policy(policy)
        store = CorpusStore(data_dir / "policy_wordings", allow_demo_default=True)
        clauses = {clause.clause_id: clause for clause in store.scoped_clauses(scope)}
    except (ManifestError, RetrievalError, OSError):
        return False
    snapshot_by_id = {
        row.get("clause_id"): row
        for row in snapshots
        if isinstance(row, dict) and isinstance(row.get("clause_id"), str)
    }
    for clause_id in cited:
        clause = clauses.get(clause_id)
        snapshot = snapshot_by_id.get(clause_id)
        if clause is None or snapshot is None:
            return False
        if snapshot.get("policy_version") != clause.revision:
            return False
        if snapshot.get("content_hash") != clause.content_hash:
            return False
    return True


def score_case(expected: dict, got: dict) -> dict:
    """Per-case metrics vs brief 9.1."""
    expected_indicators = set(expected.get("fraud_indicators") or [])
    got_indicators = got.get("fraud_indicators", [])
    missing_documents = got.get("missing_documents", [])
    decision = got.get("decision")
    payout = got.get("payout_amount")
    response_valid = (
        _decision_valid(decision)
        and got.get("status") != "halted"
        and got.get("claim_id", expected["claim_id"]) == expected["claim_id"]
        and _string_list(got_indicators)
        and _string_list(missing_documents)
    )
    res = {
        "claim_id": expected["claim_id"],
        "tag": expected.get("tag", ""),
        "decision_correct": response_valid and decision == expected["decision"],
        "response_valid": response_valid,
        "decision_expected": expected["decision"],
        "decision_got": decision if response_valid else None,
        "payout_correct": None,
        "payout_exact": None,
        "primary_clause_correct": (
            response_valid and expected["primary_clause"] == got.get("primary_clause")
        ),
        "citation_valid": response_valid and _citation_validity(expected["claim_id"], got),
        "missing_docs_match": None,
        "fraud_indicators_expected": sorted(expected_indicators),
        "fraud_indicators_got": sorted(set(got_indicators)) if response_valid else [],
        "status": got.get("status"),
        "usage_status": got.get("usage_status", "unknown"),
        "tokens": got.get("tokens"),
        "cost_usd": got.get("cost_usd"),
    }
    if expected["decision"] == "COVERED":
        valid_payout = response_valid and decision == "COVERED" and type(payout) is int
        res["payout_exact"] = valid_payout and payout == expected["payout_amount"]
        res["payout_correct"] = valid_payout and abs(
            payout - expected["payout_amount"]) <= 1
    if expected["decision"] == "NEEDS_INFO":
        res["missing_docs_match"] = (
            response_valid
            and "missing_documents" in got
            and sorted(missing_documents) == sorted(expected.get("missing_documents") or [])
        )
    return res


def _assessment_error(got: object, claim_id: str) -> str | None:
    if isinstance(got, dict) and got.get("status") == "halted":
        return "halted"
    if not (
        isinstance(got, dict)
        and got.get("status") == "assessed"
        and got.get("claim_id") == claim_id
        and _decision_valid(got.get("decision"))
        and type(got.get("payout_amount")) is int
        and isinstance(got.get("primary_clause"), str)
        and _string_list(got.get("cited_clauses"))
        and isinstance(got.get("citation_snapshots"), list)
        and _string_list(got.get("missing_documents"))
        and _string_list(got.get("fraud_indicators"))
    ):
        return "invalid_response"
    return None


def aggregate(results: list[dict]) -> dict:
    def rate(key):
        vals = [r[key] for r in results if r.get(key) is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    referral_tp = sum(
        r["decision_expected"] == r["decision_got"] == "REFER_SIU" for r in results
    )
    referral_fp = sum(
        r["decision_expected"] != "REFER_SIU" and r["decision_got"] == "REFER_SIU"
        for r in results
    )
    referral_fn = sum(
        r["decision_expected"] == "REFER_SIU" and r["decision_got"] != "REFER_SIU"
        for r in results
    )
    indicator_tp = sum(
        len(set(r["fraud_indicators_expected"]) & set(r["fraud_indicators_got"]))
        for r in results
    )
    expected_indicator_count = sum(len(r["fraud_indicators_expected"]) for r in results)
    predicted_indicator_count = sum(len(r["fraud_indicators_got"]) for r in results)
    single_indicator_cases = [
        r for r in results
        if r["decision_expected"] != "REFER_SIU" and len(r["fraud_indicators_expected"]) == 1
    ]
    single_indicator_false_referrals = sum(
        r["decision_got"] == "REFER_SIU" for r in single_indicator_cases
    )
    return {
        "n": len(results),
        "failed_cases": sum(not r["response_valid"] for r in results),
        "decision_accuracy": rate("decision_correct"),
        "payout_accuracy": rate("payout_correct"),
        "payout_exact_accuracy": rate("payout_exact"),
        "primary_clause_accuracy": rate("primary_clause_correct"),
        "citation_validity": rate("citation_valid"),
        "missing_docs_match": rate("missing_docs_match"),
        "fraud_recall": _ratio(referral_tp, referral_tp + referral_fn),
        "fraud_precision": _ratio(referral_tp, referral_tp + referral_fp),
        "fraud_true_positives": referral_tp,
        "fraud_false_positives": referral_fp,
        "fraud_false_negatives": referral_fn,
        "fraud_indicator_recall": _ratio(indicator_tp, expected_indicator_count),
        "fraud_indicator_precision": _ratio(indicator_tp, predicted_indicator_count),
        "single_indicator_false_referrals": single_indicator_false_referrals,
        "single_indicator_false_referral_rate": _ratio(
            single_indicator_false_referrals, len(single_indicator_cases)
        ),
        "per_case": results,
    }


def run(base_url: str, golden: Path = GOLDEN, timeout: int = 120) -> dict:
    cases = [json.loads(line) for line in golden.read_text().splitlines() if line.strip()]
    reviewer_token = os.environ.get("CLAIMSENSE_EVAL_TOKEN")
    headers = {"Authorization": f"Bearer {reviewer_token}"} if reviewer_token else {}
    results, lat = [], []
    for c in cases:
        req = urllib.request.Request(
            f"{base_url}/claims/{c['claim_id']}/triage/run", headers=headers, method="POST")
        t0 = time.monotonic()
        got: object = {}
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                got = json.loads(resp.read())
        except TimeoutError:
            failure = "timeout"
        except (OSError, http.client.HTTPException):
            failure = "request_failed"
        except ValueError:
            failure = "invalid_json"
        else:
            failure = _assessment_error(got, c["claim_id"])
        lat.append((time.monotonic() - t0) * 1000)
        scored = score_case(c, got if failure is None else {})
        if failure:
            scored["failure_reason"] = failure
            if failure == "halted":
                scored["status"] = "halted"
        results.append(scored)
        run_id = got.get("thread_id") if isinstance(got, dict) and failure is None else None
        if isinstance(run_id, str):
            emit_evaluation_scores(run_id, scored)
    lat.sort()
    out = aggregate(results)
    out["latency_ms"] = {"p50": lat[len(lat)//2] if lat else 0,
                         "p95": lat[int(len(lat)*0.95)] if lat else 0}
    flush_traces()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("API_URL", "http://localhost:8000"))
    ap.add_argument("--golden", default=str(GOLDEN))
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    report = run(a.base_url, Path(a.golden))
    text = json.dumps(report, indent=1)
    print(text)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text)


if __name__ == "__main__":
    main()
