from api.app.retrieval import search_clauses
from eval.harness import aggregate, score_case


def test_search_clauses_finds_cover_clause():
    hits = search_clauses("motor collision accidental damage repair estimate", product="MOTOR", k=3)
    ids = [h.clause_id for h in hits]
    assert "MOTOR-2.1" in ids


def test_scoring_self_test_is_100_percent():
    """Scoring ground truth against itself must give perfect scores."""
    import json
    from pathlib import Path
    data = Path(__file__).resolve().parent.parent / "data"
    cases = [json.loads(l) for l in (data / "ground_truth.jsonl").read_text().splitlines()
             if l.strip()][:25]
    results = [score_case(c, {
        "decision": c["decision"], "payout_amount": c["payout_amount"],
        "primary_clause": c["primary_clause"],
        "cited_clauses": [c["primary_clause"]] + c.get("supporting_clauses", []),
        "missing_documents": c["missing_documents"],
        "fraud_indicators": c["fraud_indicators"], "status": "recorded"})
        for c in cases]
    agg = aggregate(results)
    assert agg["decision_accuracy"] == 1.0
    assert agg["payout_accuracy"] in (1.0, None)
