import json
from pathlib import Path
from time import perf_counter

from backend.app.retrieval import retrieve, scope_for_policy, search_clauses
from backend.app.retrieval.manifest import write_default_manifest
from backend.app.retrieval.service import Ranking
from backend.app.retrieval.store import CorpusStore
from eval.harness import aggregate, score_case


def test_search_clauses_finds_cover_clause():
    hits = search_clauses("motor collision accidental damage repair estimate", product="MOTOR", k=3)
    ids = [h.clause_id for h in hits]
    assert "MOTOR-2.1" in ids


def test_scoring_self_test_is_100_percent():
    """Scoring ground truth against itself must give perfect scores."""
    import json
    data = Path(__file__).resolve().parent.parent / "data"
    cases = [
        json.loads(line)
        for line in (data / "ground_truth.jsonl").read_text().splitlines()
        if line.strip()
    ][:25]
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


def test_citation_score_uses_the_bound_general_wording_revision(tmp_path, monkeypatch):
    out, store = _frozen_corpus(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(out))
    claim = json.loads((out / "claims.json").read_text())[0]
    policies = {p["policy_number"]: p for p in json.loads((out / "policies.json").read_text())}
    scope = scope_for_policy(policies[claim["policy_number"]])
    rows = {row.clause_id: row for row in store.scoped_clauses(scope)}
    general = rows["GEN-2.1"]
    expected = {
        "claim_id": claim["claim_id"],
        "decision": "NEEDS_INFO",
        "primary_clause": general.clause_id,
        "missing_documents": [],
    }
    snapshot = {
        "clause_id": general.clause_id,
        "policy_version": general.revision,
        "content_hash": general.content_hash,
    }
    response = {
        **expected,
        "cited_clauses": [general.clause_id],
        "citation_snapshots": [snapshot],
    }

    assert score_case(expected, response)["citation_valid"]
    snapshot["policy_version"] = scope.revision
    assert not score_case(expected, response)["citation_valid"]
    snapshot["policy_version"] = general.revision
    snapshot["content_hash"] = "incorrect"
    assert not score_case(expected, response)["citation_valid"]


def test_scoped_retrieval_report(tmp_path, capsys):
    """TDD-02 acceptance metric: top-5 deciding-clause recall vs full-map
    citation validity for three rankers on the same frozen queries and scope."""
    out, store = _frozen_corpus(tmp_path)
    claims = json.loads((out / "claims.json").read_text())
    policies = {p["policy_number"]: p for p in json.loads((out / "policies.json").read_text())}
    truth = {
        json.loads(line)["claim_id"]: json.loads(line)
        for line in (out / "ground_truth.jsonl").read_text().splitlines()
        if line.strip()
    }

    modes: tuple[Ranking, ...] = ("bm25", "vector", "hybrid")
    recall = dict.fromkeys(modes, 0)
    valid = dict.fromkeys(modes, 0)
    elapsed = dict.fromkeys(modes, 0.0)
    for claim in claims:
        t = truth[claim["claim_id"]]
        deciding = t["primary_clause"]
        policy = policies[claim["policy_number"]]
        scope = scope_for_policy(policy)
        query = _query_for(claim)
        for mode in modes:
            started = perf_counter()
            result = retrieve(scope, query, k=5, store=store, ranking=mode)
            elapsed[mode] += perf_counter() - started
            valid[mode] += deciding in {c.clause_id for c in result.applicable_clauses}
            recall[mode] += deciding in {h.clause_id for h in result.ranked_hits}

    n = len(claims)
    report = {
        "cases": n,
        "top5_deciding_recall": {mode: round(recall[mode] / n, 4) for mode in modes},
        "fullmap_citation_validity": {mode: round(valid[mode] / n, 4) for mode in modes},
        "mean_retrieval_ms": {mode: round(elapsed[mode] * 1000 / n, 3) for mode in modes},
    }
    with capsys.disabled():
        print("\nretrieval report:", json.dumps(report, indent=1))
    # every deciding clause must be citable from the scoped map
    assert all(count == n for count in valid.values())
    # scoped candidate retrieval must be at least as good as the BM25 baseline
    assert recall["hybrid"] >= recall["bm25"]
