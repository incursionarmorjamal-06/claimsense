"""Evaluation harness: run the triage API over the golden set and score it.

Usage:
    python eval/harness.py --base-url http://localhost:8000 --out eval/reports/baseline.json

Scoring functions are pure and unit-tested by scoring ground truth against itself.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.request
from pathlib import Path

GOLDEN = Path(__file__).parent / "golden_set.jsonl"
DECISIONS = {"COVERED", "NOT_COVERED", "NEEDS_INFO", "REFER_SIU"}


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def score_case(expected: dict, got: dict) -> dict:
    """Per-case metrics vs brief 9.1."""
    expected_indicators = set(expected.get("fraud_indicators") or [])
    got_indicators = set(got.get("fraud_indicators") or [])
    payout = got.get("payout_amount")
    response_valid = got.get("decision") in DECISIONS and got.get("status") != "halted"
    res = {
        "claim_id": expected["claim_id"],
        "tag": expected.get("tag", ""),
        "decision_correct": got.get("decision") == expected["decision"],
        "response_valid": response_valid,
        "decision_expected": expected["decision"],
        "decision_got": got.get("decision"),
        "payout_correct": None,
        "payout_exact": None,
        "primary_clause_correct": expected["primary_clause"] == got.get("primary_clause"),
        "missing_docs_match": None,
        "fraud_indicators_expected": sorted(expected_indicators),
        "fraud_indicators_got": sorted(got_indicators),
        "status": got.get("status"),
        "usage_status": got.get("usage_status", "unknown"),
        "tokens": got.get("tokens"),
        "cost_usd": got.get("cost_usd"),
    }
    if expected["decision"] == "COVERED":
        valid_payout = type(payout) is int
        res["payout_exact"] = valid_payout and payout == expected["payout_amount"]
        res["payout_correct"] = valid_payout and abs(
            payout - expected["payout_amount"]) <= 1
    if expected["decision"] == "NEEDS_INFO":
        res["missing_docs_match"] = isinstance(got.get("missing_documents"), list) and sorted(got["missing_documents"]) == sorted(
            expected.get("missing_documents") or [])
    return res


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
    cases = [json.loads(l) for l in golden.read_text().splitlines() if l.strip()]
    results, lat = [], []
    for c in cases:
        req = urllib.request.Request(
            f"{base_url}/claims/{c['claim_id']}/triage/run", method="POST")
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                got = json.loads(resp.read())
            if not isinstance(got, dict) or got.get("status") == "halted":
                got = {}
        except (OSError, ValueError):
            got = {}
        lat.append((time.time() - t0) * 1000)
        results.append(score_case(c, got))
    lat.sort()
    out = aggregate(results)
    out["latency_ms"] = {"p50": lat[len(lat)//2] if lat else 0,
                         "p95": lat[int(len(lat)*0.95)] if lat else 0}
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
