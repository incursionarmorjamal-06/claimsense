"""TDD-02 retrieval tests: scoped pgvector/corpus retrieval contract.

Covers the acceptance cases — expired version, unpublished clause, other
product, applicable GENERAL clause, deciding clause outside the top-k hits —
plus typed failures, manifest binding validation and restart-stable citations.
PostgreSQL/pgvector coverage runs when TEST_DATABASE_URL or DATABASE_URL is set (see
TestPostgresStore); the corpus store exercises identical scope semantics
key-free.
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import date
from pathlib import Path

import pytest

from backend.app.retrieval import (
    NoApplicableClausesError,
    RetrievalScope,
    retrieve,
    scope_for_policy,
)
from backend.app.retrieval.manifest import (
    ManifestError,
    default_manifest,
    load_manifest,
    manifest_path_for,
    write_default_manifest,
)
from backend.app.retrieval.service import UnknownScopeError
from backend.app.retrieval.store import CorpusStore

GENERAL_MD = """# General Conditions

## GEN-1.1 Policy period
Cover applies only to incidents within the policy period.

## GEN-2.1 Required documents
A claim cannot be decided until every required document has been received.
"""

MOTOR_MD = """# Motor Policy

## MOTOR-2.1 Accidental damage
We pay for accidental damage to the insured vehicle.

## MOTOR-4.1 Exclusion: alcohol
We do not pay while the driver is under the influence of alcohol.
"""

HOME_MD = """# Home Policy

## HOME-2.1 Escape of water
We pay for sudden escape of water damage to contents.
"""


def _write_corpus(root: Path) -> Path:
    wd = root / "policy_wordings"
    wd.mkdir(parents=True)
    (wd / "GENERAL.md").write_text(GENERAL_MD, encoding="utf-8")
    (wd / "MOTOR.md").write_text(MOTOR_MD, encoding="utf-8")
    (wd / "HOME.md").write_text(HOME_MD, encoding="utf-8")
    return wd


def _manifest(wd: Path, **overrides) -> Path:
    """Write a manifest; ``overrides`` maps product -> dict of field changes."""
    manifest = default_manifest(wd)
    for product, changes in overrides.items():
        for e in manifest["entries"]:
            if e["product"] == product:
                e.update(changes)
    path = wd / "manifest.json"
    path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return path


@pytest.fixture()
def corpus(tmp_path):
    wd = _write_corpus(tmp_path)
    mpath = _manifest(wd)
    return wd, mpath, CorpusStore(wd, mpath)


def _scope(store, product="MOTOR", as_of=date(2026, 6, 1)):
    entry = next(e for e in store.entries if e.product == product)
    return RetrievalScope(product=product, revision=entry.revision, as_of=as_of)


def test_returns_hits_and_full_clause_map(corpus):
    wd, mpath, store = corpus
    result = retrieve(_scope(store), "accidental damage vehicle repair",
                      k=2, store=store)
    ids = [h.clause_id for h in result.ranked_hits]
    assert ids[0] == "MOTOR-2.1"
    assert len(result.ranked_hits) <= 2
    # full map: product clauses + applicable GENERAL clauses
    map_ids = {c.clause_id for c in result.applicable_clauses}
    assert {"MOTOR-2.1", "MOTOR-4.1", "GEN-1.1", "GEN-2.1"} <= map_ids
    assert not any(c.product == "HOME" for c in result.applicable_clauses)
    for c in result.applicable_clauses:
        assert c.policy_version
        assert len(c.content_hash) == 64


def test_offline_workflow_prioritizes_claim_facts_and_checks_revision(tmp_path, monkeypatch):
    from backend.app.agent import graph
    from backend.app.retrieval.embed import EMBEDDING_MODEL

    root = _write_corpus(tmp_path)
    revision = next(e["revision"] for e in default_manifest(root)["entries"]
                    if e["product"] == "MOTOR")
    monkeypatch.setattr(graph, "DATA_DIR", str(tmp_path))
    monkeypatch.setenv("EMBEDDING_MODEL", EMBEDDING_MODEL)
    query = "MOTOR collision coverage exclusion settlement "
    store = CorpusStore(root, allow_demo_default=True)
    expected = retrieve(_scope(store), query, store=store, ranking="bm25",
                        priority_ids=["GEN-2.1", "MOTOR-2.1"])
    events = []
    monkeypatch.setattr(graph, "_emit", lambda _state, event, payload: events.append((event, payload)))
    state = {
        "steps": 0,
        "claim": {"product": "MOTOR", "claim_type": "collision", "incident_date": "2026-06-01",
                  "documents_received": ["driving_licence", "registration_certificate"]},
        "policy": {"product": "MOTOR", "policy_version": revision, "inception_date": "2026-06-01",
                   "expiry_date": "2027-05-31"},
    }
    result = asyncio.run(graph.retrieve_clauses_node(state))
    assert [(p["clause_id"], p["score"]) for event, p in events if event == "evidence"] == [
        (hit.clause_id, hit.score) for hit in expected.ranked_hits
    ]
    assert result["retrieved_ids"] == {row.clause_id for row in expected.applicable_clauses}
    assert [row["clause_id"] for row in result["retrieved"][:2]] == ["GEN-2.1", "MOTOR-2.1"]
    assert not manifest_path_for(root).exists()

    stale_state = {**state, "policy": {**state["policy"], "policy_version": "stale-revision"}}
    events.clear()
    result = asyncio.run(graph.retrieve_clauses_node(stale_state))
    assert result["stop_reason"] == "policy_wording_unavailable"
    assert all(event != "evidence" for event, _ in events)


def test_priority_clauses_stay_in_scope_and_keep_search_order(corpus):
    _, _, store = corpus
    scope = _scope(store)
    query = "accidental damage alcohol"
    baseline = retrieve(scope, query, store=store, ranking="bm25")
    result = retrieve(scope, query, k=3, store=store, ranking="bm25",
                      priority_ids=["HOME-2.1", "GEN-2.1", "GEN-2.1"])

    assert [hit.clause_id for hit in result.ranked_hits] == [
        "GEN-2.1", *(hit.clause_id for hit in baseline.ranked_hits[:2])
    ]
    assert result.ranked_hits[0].score == 0.0
    assert {row.clause_id for row in result.applicable_clauses} == {
        row.clause_id for row in baseline.applicable_clauses
    }


def test_general_clause_is_citable(corpus):
    wd, mpath, store = corpus
    result = retrieve(_scope(store), "required documents missing", k=5, store=store)
    ids = {c.clause_id for c in result.applicable_clauses}
    assert "GEN-2.1" in ids


def test_expired_version_is_excluded(tmp_path):
    wd = _write_corpus(tmp_path)
    _manifest(wd, MOTOR={"effective_to": "2026-01-31"})
    store = CorpusStore(wd, manifest_path_for(wd))
    scope = _scope(store, as_of=date(2026, 6, 1))
    with pytest.raises(Exception) as exc:
        retrieve(scope, "damage", store=store)
    assert getattr(exc.value, "code", "") == "unknown_scope"


def test_unpublished_product_is_excluded(tmp_path):
    wd = _write_corpus(tmp_path)
    _manifest(wd, MOTOR={"status": "unpublished"})
    store = CorpusStore(wd, manifest_path_for(wd))
    scope = _scope(store)
    with pytest.raises(Exception) as exc:
        retrieve(scope, "damage", store=store)
    assert getattr(exc.value, "code", "") == "unknown_scope"


def test_other_product_clauses_never_leak(tmp_path):
    wd = _write_corpus(tmp_path)
    _manifest(wd, HOME={"status": "unpublished"})
    store = CorpusStore(wd, manifest_path_for(wd))
    # HOME unpublished -> its revision cannot resolve even when asked for
    home = next(e for e in store.entries if e.product == "HOME")
    with pytest.raises(Exception) as exc:
        retrieve(RetrievalScope(product="HOME", revision=home.revision,
                                as_of=date(2026, 6, 1)), "water", store=store)
    assert getattr(exc.value, "code", "") == "unknown_scope"
    # and MOTOR scope never contains HOME clauses
    result = retrieve(_scope(store), "water damage", store=store)
    assert all(c.product != "HOME" for c in result.applicable_clauses)


def test_deciding_clause_outside_top_k_still_citable(corpus):
    """A deciding clause may rank below top-k; the full map still cites it."""
    wd, mpath, store = corpus
    result = retrieve(_scope(store), "vehicle", k=1, store=store)
    top_ids = {h.clause_id for h in result.ranked_hits}
    map_ids = {c.clause_id for c in result.applicable_clauses}
    assert len(top_ids) == 1
    assert map_ids - top_ids  # deciding clause can live outside ranked hits
    assert "GEN-1.1" in map_ids


def test_unknown_product_and_revision_typed_failures(corpus):
    wd, mpath, store = corpus
    with pytest.raises(Exception) as exc:
        retrieve(RetrievalScope(product="LIFE", revision="x"), "q", store=store)
    assert getattr(exc.value, "code", "") == "unknown_scope"
    with pytest.raises(Exception) as exc:
        retrieve(RetrievalScope(product="MOTOR", revision="deadbeef"), "q", store=store)
    assert getattr(exc.value, "code", "") == "unknown_scope"


def test_scope_for_policy_keeps_period_clause_citable_for_a_late_incident(tmp_path):
    wd = _write_corpus(tmp_path)
    period = {"effective_from": "2026-01-01", "effective_to": "2026-06-30"}
    store = CorpusStore(wd, _manifest(wd, GENERAL=period, MOTOR=period))
    bound_scope = _scope(store)
    policy = {
        "product": "MOTOR",
        "policy_version": bound_scope.revision,
        "inception_date": "2026-03-01",
        "expiry_date": "2026-06-30",
    }
    incident = date(2026, 7, 1)
    with pytest.raises(UnknownScopeError):
        retrieve(RetrievalScope("MOTOR", bound_scope.revision, incident), "policy period", store=store)

    scope = scope_for_policy(policy)
    assert scope == RetrievalScope("MOTOR", bound_scope.revision, date(2026, 3, 1))
    result = retrieve(scope, "policy period", store=store)
    assert "GEN-1.1" in {clause.clause_id for clause in result.applicable_clauses}


def test_scope_for_policy_reports_missing_or_invalid_binding():
    with pytest.raises(UnknownScopeError):
        scope_for_policy({"product": "MOTOR"})
    with pytest.raises(UnknownScopeError):
        scope_for_policy({
            "product": "MOTOR", "policy_version": "rev", "inception_date": "invalid",
        })


def test_published_revision_with_no_clauses_has_distinct_error(tmp_path):
    wd = _write_corpus(tmp_path)
    (wd / "GENERAL.md").write_text("# Empty general wording", encoding="utf-8")
    (wd / "MOTOR.md").write_text("# Empty motor wording", encoding="utf-8")
    store = CorpusStore(wd, _manifest(wd))
    with pytest.raises(NoApplicableClausesError):
        retrieve(_scope(store), "damage", store=store)


def test_restart_reproduces_ids_and_hashes(tmp_path):
    """Same corpus + scope after a 'restart' (fresh store) gives same citations."""
    wd = _write_corpus(tmp_path)
    _manifest(wd)
    store = CorpusStore(wd)
    scope = _scope(store)
    first = retrieve(scope, "accidental damage", k=5, store=store)
    second = retrieve(scope, "accidental damage", k=5, store=CorpusStore(wd))
    def snap(result):
        return [
            (clause.clause_id, clause.policy_version, clause.content_hash)
            for clause in result.applicable_clauses
        ]

    assert snap(first) == snap(second)
    assert [h.clause_id for h in first.ranked_hits] == [h.clause_id for h in second.ranked_hits]


def test_manifest_rejects_stale_revision(tmp_path):
    wd = _write_corpus(tmp_path)
    mpath = _manifest(wd)
    raw = json.loads(mpath.read_text())
    raw["entries"][1]["revision"] = "0" * 64
    mpath.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ManifestError):
        load_manifest(mpath, wd)


def test_manifest_rejects_missing_binding(tmp_path):
    wd = _write_corpus(tmp_path)
    mpath = _manifest(wd)
    raw = json.loads(mpath.read_text())
    raw["entries"] = [e for e in raw["entries"] if e["product"] != "HOME"]
    mpath.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ManifestError):
        load_manifest(mpath, wd)


def test_emit_manifest_roundtrip(tmp_path):
    wd = _write_corpus(tmp_path)
    path = write_default_manifest(wd)
    entries = load_manifest(path, wd)
    assert {e.product for e in entries} == {"GENERAL", "MOTOR", "HOME"}
    assert all(e.published for e in entries)


class TestPostgresStore:
    """pgvector path. A configured database must pass, including in CI."""

    @pytest.fixture()
    def pg_store(self, tmp_path, request):
        dsn = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
        if not dsn:
            pytest.skip("TEST_DATABASE_URL or DATABASE_URL is required for pgvector integration")
        from backend.app.retrieval.store import PostgresStore
        from scripts.import_policy import import_corpus

        wd = _write_corpus(tmp_path)
        if getattr(request, "param", None) == "empty":
            (wd / "GENERAL.md").write_text("# Empty general wording", encoding="utf-8")
            (wd / "MOTOR.md").write_text("# Empty motor wording", encoding="utf-8")
        import_corpus(wd, _manifest(wd), dsn)
        return PostgresStore(dsn), wd

    @pytest.mark.parametrize("pg_store", ["empty"], indirect=True)
    def test_published_revision_with_no_clauses_has_distinct_error(self, pg_store):
        store, wd = pg_store
        revision = next(entry.revision for entry in load_manifest(manifest_path_for(wd), wd)
                        if entry.product == "MOTOR")
        with pytest.raises(NoApplicableClausesError):
            retrieve(RetrievalScope("MOTOR", revision), "damage", store=store)

    def test_scoped_retrieval_matches_corpus(self, pg_store):
        store, wd = pg_store
        manifest = json.loads((wd / "manifest.json").read_text())
        rev = next(e["revision"] for e in manifest["entries"] if e["product"] == "MOTOR")
        scope = RetrievalScope(product="MOTOR", revision=rev, as_of=date(2026, 6, 1))
        rows = store.scoped_clauses(scope)
        ids = {r.clause_id for r in rows}
        assert {"MOTOR-2.1", "MOTOR-4.1", "GEN-1.1", "GEN-2.1"} <= ids
        result = retrieve(scope, "accidental damage", k=2, store=store)
        assert result.ranked_hits[0].clause_id == "MOTOR-2.1"
        assert result.ranked_hits[0].policy_version == rev
        assert len(result.ranked_hits[0].content_hash) == 64


def test_openai_embedding_request_keeps_index_order_and_validates_dimensions(monkeypatch):
    import httpx

    from backend.app.retrieval import embed

    monkeypatch.setenv("OPENAI_API_KEY", "test-provider-key")
    monkeypatch.setenv("EMBEDDING_MODEL", "text-embedding-3-small")
    monkeypatch.setenv("EMBEDDING_BASE_URL", "https://embedding.example/v1")
    model = embed.configured_model()
    dims = embed.EMBEDDING_DIMS
    response_rows = [
        {"index": 1, "embedding": [0, 7] + [0] * (dims - 2)},
        {"index": 0, "embedding": [9] + [0] * (dims - 1)},
    ]

    def post(url, *, headers, json, timeout):
        assert url == "https://embedding.example/v1/embeddings"
        assert headers == {"Authorization": "Bearer test-provider-key"}
        assert json == {"model": model, "input": ["one clause", "another clause"],
                        "dimensions": dims, "encoding_format": "float"}
        assert timeout > 0
        return httpx.Response(200, json={"data": response_rows}, request=httpx.Request("POST", url))

    monkeypatch.setattr(embed.httpx, "post", post)
    assert [vec[:2] for vec in embed.embed_batch(["one clause", "another clause"], model)] == [
        [1, 0], [0, 1],
    ]
    response_rows[0]["embedding"] = [1, 0]
    with pytest.raises(embed.EmbeddingError, match="embedding_provider_failed"):
        embed.embed_batch(["one clause", "another clause"], model)
