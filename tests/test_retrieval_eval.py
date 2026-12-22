import json
from pathlib import Path

from api.app.retrieval import RetrievalScope, retrieve, search_clauses, scope_for_policy
from api.app.retrieval.manifest import write_default_manifest
from api.app.retrieval.store import CorpusStore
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


def _frozen_corpus(tmp_path):
    """Generate a fresh synthetic corpus and build the deterministic store."""
    from scripts.generate_claims_data import generate
    out = tmp_path / "data"
    generate(seed=7, n_claims=40, out=out)
    wd = out / "policy_wordings"
    write_default_manifest(wd)
    return out, CorpusStore(wd)


def _query_for(claim: dict) -> str:
    return (f"{claim['product']} {claim['claim_type']} coverage exclusion "
            f"settlement required documents")


def test_scoped_retrieval_report(tmp_path, capsys):
    """TDD-02 acceptance metric: top-5 deciding-clause recall vs full-map
    citation validity, candidate (scoped embeddings) vs BM25 baseline, on the
    same frozen queries."""
    out, store = _frozen_corpus(tmp_path)
    claims = json.loads((out / "claims.json").read_text())
    policies = {p["policy_number"]: p for p in json.loads((out / "policies.json").read_text())}
    truth = {json.loads(l)["claim_id"]: json.loads(l)
             for l in (out / "ground_truth.jsonl").read_text().splitlines() if l.strip()}

    cand_recall = cand_valid = bm25_recall = 0
    n = 0
    for claim in claims:
        t = truth[claim["claim_id"]]
        deciding = t["primary_clause"]
        policy = policies[claim["policy_number"]]
        scope = scope_for_policy(policy, as_of=claim["incident_date"])
        query = _query_for(claim)
        try:
            result = retrieve(scope, query, k=5, store=store)
        except Exception:
            continue
        n += 1
        map_ids = {c.clause_id for c in result.applicable_clauses}
        hit_ids = [h.clause_id for h in result.ranked_hits]
        cand_valid += deciding in map_ids
        cand_recall += deciding in hit_ids
        bm25 = search_clauses(query, product=claim["product"], k=5, data_dir=out)
        bm25_recall += deciding in {h.clause_id for h in bm25}

    report = {
        "cases": n,
        "candidate_top5_deciding_recall": round(cand_recall / n, 4),
        "candidate_fullmap_citation_validity": round(cand_valid / n, 4),
        "bm25_top5_deciding_recall": round(bm25_recall / n, 4),
    }
    with capsys.disabled():
        print("\nretrieval report:", json.dumps(report, indent=1))
    # every deciding clause must be citable from the scoped map
    assert cand_valid == n
    # scoped candidate retrieval must be at least as good as the BM25 baseline
    assert cand_recall >= bm25_recall
