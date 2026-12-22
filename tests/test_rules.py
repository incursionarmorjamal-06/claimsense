import json
from pathlib import Path

from backend.app.agent import rules

DATA = Path(__file__).resolve().parent.parent / "data"
CLAIMS = {c["claim_id"]: c for c in json.loads((DATA / "claims.json").read_text())}
POLICIES = {p["policy_number"]: p for p in json.loads((DATA / "policies.json").read_text())}
TRUTH = {
    json.loads(line)["claim_id"]: json.loads(line)
    for line in (DATA / "ground_truth.jsonl").read_text().splitlines()
    if line.strip()
}
HISTORY = json.loads((DATA / "claim_history.json").read_text())


def setup_module():
    pass


def test_fraud_indicators_match_ground_truth():
    """Deterministic fraud check must reproduce GEN-3.1 indicators."""
    bad = []
    for cid, t in TRUTH.items():
        c, p = CLAIMS[cid], POLICIES[CLAIMS[cid]["policy_number"]]
        hist = [h for h in HISTORY if h["customer_id"] == c["customer_id"]
                and h["date"] < c["incident_date"]]
        got = sorted(rules.fraud_indicators(c, p, hist))
        exp = sorted(t.get("fraud_indicators") or [])
        if got != exp:
            bad.append((cid, got, exp))
    assert not bad, bad[:5]


def test_settle_matches_ground_truth_for_covered():
    bad = []
    for cid, t in TRUTH.items():
        if t["decision"] != "COVERED":
            continue
        c, p = CLAIMS[cid], POLICIES[CLAIMS[cid]["policy_number"]]
        payout, clauses, _ = rules.settle(c, p)
        if abs(payout - t["payout_amount"]) > 1:
            bad.append((cid, payout, t["payout_amount"]))
    assert not bad, bad[:5]


def test_missing_documents_match_ground_truth():
    bad = []
    for cid, t in TRUTH.items():
        if t["decision"] != "NEEDS_INFO":
            continue
        got = sorted(rules.missing_documents(CLAIMS[cid]))
        if got != sorted(t["missing_documents"]):
            bad.append((cid, got, t["missing_documents"]))
    assert not bad, bad[:5]
