"""Scoped policy retrieval service (TDD-02 contract for R1).

``retrieve(scope, query)`` resolves the claim's policy binding — product plus
the immutable wording revision — then returns every applicable citation
candidate (the complete scoped clause map) and the ranked top-k subset. Each
result carries the stable clause ID, wording revision and content hash so R1
can persist reproducible citations.

Failures are typed: ``UnknownScopeError`` when no published applicable wording
exists for the scope (unknown product, absent binding, unpublished or expired
revision), ``NoApplicableClausesError`` when the revision resolves but yields
no clauses. R1 maps these to its safe-failure path.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from backend.app.contracts import ClauseHit
from backend.app.retrieval.bm25 import BM25Index
from backend.app.retrieval.clauses import Clause
from backend.app.retrieval.embed import EMBEDDING_DIMS, EMBEDDING_MODEL, EmbeddingError, embed_batch

if TYPE_CHECKING:
    from backend.app.retrieval.store import ClauseRow, ClauseStore

Ranking = Literal["hybrid", "bm25", "vector"]
RRF_RANK_CONSTANT = 60


class RetrievalError(Exception):
    """Base class for typed retrieval failures returned to R1."""
    code = "retrieval_error"


class UnknownScopeError(RetrievalError):
    code = "unknown_scope"


class NoApplicableClausesError(RetrievalError):
    code = "no_applicable_clauses"


@dataclass(frozen=True)
class RetrievalScope:
    """What the claim's policy binds: product, wording revision, as-of date."""
    product: str
    revision: str
    as_of: date | None = None


@dataclass(frozen=True)
class ClauseRecord:
    """One applicable citation candidate (full-map entry)."""
    clause_id: str
    product: str
    policy_version: str          # wording revision the clause was imported under
    content_hash: str
    title: str
    text: str
    score: float = 0.0


@dataclass(frozen=True)
class RetrievalResult:
    scope: RetrievalScope
    applicable_clauses: list[ClauseRecord]   # complete scoped clause map
    ranked_hits: list[ClauseHit]             # top-k subset used for evidence
    embedding_model: str = field(default="")


def _cosine(query_vec: list[float], row_vec: tuple[float, ...]) -> float:
    return sum(a * b for a, b in zip(query_vec, row_vec))


def _to_record(row: "ClauseRow", score: float) -> ClauseRecord:
    return ClauseRecord(clause_id=row.clause_id, product=row.product,
                        policy_version=row.revision, content_hash=row.content_hash,
                        title=row.title, text=row.text, score=score)


def _to_hit(row: "ClauseRow", score: float) -> ClauseHit:
    return ClauseHit(clause_id=row.clause_id, title=row.title, text=row.text,
                     score=score, policy_version=row.revision,
                     content_hash=row.content_hash)


def _rank_clauses(
    rows: list[ClauseRow], query: str, model: str, ranking: Ranking,
) -> list[tuple[float, ClauseRow]]:
    # Use the same scoped rows for both rankers and a stable order for ties.
    rows = sorted(rows, key=lambda row: (row.clause_id, row.product, row.revision))
    lexical: list[tuple[int, float]] = []
    if ranking != "vector":
        index = BM25Index([Clause(row.clause_id, row.product, row.title, row.text) for row in rows])
        lexical = index.rank(query)
    if ranking == "bm25":
        scores = dict(lexical)
        order = sorted(range(len(rows)), key=lambda i: -scores.get(i, 0.0))
        return [(scores.get(i, 0.0), rows[i]) for i in order]

    if any(r.embedding_model != model or len(r.embedding) != EMBEDDING_DIMS for r in rows):
        raise EmbeddingError("embedding_index_model_mismatch")
    query_vector = embed_batch([query], model)[0]
    similarities = [_cosine(query_vector, row.embedding) for row in rows]
    vector_order = sorted(range(len(rows)), key=lambda i: -similarities[i])
    if ranking == "vector":
        return [(round(similarities[i], 4), rows[i]) for i in vector_order]

    # Reciprocal rank fusion gives each ranker equal weight without mixing score scales.
    scores = dict.fromkeys(range(len(rows)), 0.0)
    for order in ([i for i, _ in lexical], vector_order):
        for rank, i in enumerate(order, start=1):
            scores[i] += 1 / (RRF_RANK_CONSTANT + rank)
    return [(scores[i], rows[i]) for i in sorted(scores, key=lambda i: -scores[i])]


def retrieve(scope: RetrievalScope, query: str, k: int = 5, *,
             store: "ClauseStore | None" = None,
             data_dir: str | Path | None = None,
             manifest_path: str | Path | None = None,
             model: str = EMBEDDING_MODEL, ranking: Ranking = "hybrid",
             priority_ids: Sequence[str] = ()) -> RetrievalResult:
    """Return scoped clauses and top hits, placing applicable priority IDs first."""
    if store is None:
        from backend.app.retrieval.store import default_store
        store = default_store(data_dir, manifest_path)
    rows = store.scoped_clauses(scope)
    if not rows:
        raise NoApplicableClausesError(
            f"revision {scope.product}@{scope.revision} resolved but has no clauses")

    scored = _rank_clauses(rows, query, model, ranking)
    priority_order = {clause_id: i for i, clause_id in enumerate(dict.fromkeys(priority_ids))}
    if priority_order:
        scored.sort(key=lambda pair: priority_order.get(pair[1].clause_id, len(priority_order)))
    applicable = [_to_record(r, s) for s, r in scored]
    candidates: dict[str, tuple[float, ClauseRow]] = {}
    for score, row in scored:
        if ranking != "bm25" or score > 0 or row.clause_id in priority_order:
            candidates.setdefault(row.clause_id, (score, row))
    ranked = [_to_hit(row, score) for score, row in list(candidates.values())[:k]]
    return RetrievalResult(scope=scope, applicable_clauses=applicable,
                           ranked_hits=ranked, embedding_model="" if ranking == "bm25" else model)


def scope_for_policy(policy: dict) -> RetrievalScope:
    """Resolve wording at policy inception. R1 checks incident eligibility separately."""
    product = policy.get("product")
    revision = policy.get("policy_version")
    inception = policy.get("inception_date")
    if not product or not revision or not inception:
        raise UnknownScopeError("policy lacks product, policy_version or inception_date binding")
    try:
        as_of = date.fromisoformat(inception) if isinstance(inception, str) else inception
    except ValueError as exc:
        raise UnknownScopeError("policy has an invalid inception_date binding") from exc
    if not isinstance(as_of, date):
        raise UnknownScopeError("policy has an invalid inception_date binding")
    return RetrievalScope(product=product, revision=revision, as_of=as_of)
