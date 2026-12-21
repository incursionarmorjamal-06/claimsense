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


def score_case(expected: dict, got: dict) -> dict:
    """Per-case metrics vs brief 9.1."""
    res = {
        "claim_id": expected["claim_id"],
        "tag": expected.get("tag", ""),
        "decision_correct": got.get("decision") == expected["decision"],
        "decision_expected": expected["decision"],
        "decision_got": got.get("decision"),
        "payout_correct": None,
        "primary_clause_correct": expected["primary_clause"] == got.get("primary_clause"),
        "missing_docs_match": None,
        "fraud_recall": None,
        "fraud_precision": None,
        "status": got.get("status"),
        "usage_status": got.get("usage_status", "unknown"),
        "tokens": got.get("tokens"),
        "cost_usd": got.get("cost_usd"),
    }
    if expected["decision"] == "COVERED":
        res["payout_correct"] = isinstance(got.get("payout_amount"), int) and abs(
            got["payout_amount"] - expected["payout_amount"]) <= 1
    if expected["decision"] == "NEEDS_INFO":
        res["missing_docs_match"] = isinstance(got.get("missing_documents"), list) and sorted(got["missing_documents"]) == sorted(
            expected.get("missing_documents") or [])
    if expected["decision"] == "REFER_SIU":
        exp, got_inds = set(expected.get("fraud_indicators") or []), set(
            got.get("fraud_indicators") or [])
        res["fraud_recall"] = len(exp & got_inds) / len(exp) if exp else None
    if expected["decision"] != "REFER_SIU" and len(expected.get("fraud_indicators") or []) == 1:
        # distractor: must not be referred
        res["fraud_precision"] = got.get("decision") != "REFER_SIU"
    return res


def aggregate(results: list[dict]) -> dict:
    def rate(key):
        vals = [r[key] for r in results if r.get(key) is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    expected_referrals = sum(r["decision_expected"] == "REFER_SIU" for r in results)
    predicted_referrals = sum(r["decision_got"] == "REFER_SIU" for r in results)
    true_referrals = sum(r["decision_expected"] == r["decision_got"] == "REFER_SIU" for r in results)
    n = len(results)
    return {
        "n": n,
        "decision_accuracy": rate("decision_correct"),
        "payout_accuracy": rate("payout_correct"),
        "primary_clause_accuracy": rate("primary_clause_correct"),
        "missing_docs_match": rate("missing_docs_match"),
        "fraud_recall": round(true_referrals / expected_referrals, 4) if expected_referrals else None,
        "fraud_precision": round(true_referrals / predicted_referrals, 4) if predicted_referrals else None,
        "fraud_indicator_recall": rate("fraud_recall"),
        "fraud_precision_distractor": rate("fraud_precision"),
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
