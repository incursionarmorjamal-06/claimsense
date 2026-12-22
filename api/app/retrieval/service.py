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

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from api.app.contracts import ClauseHit
from api.app.retrieval.embed import EMBEDDING_DIMS, EMBEDDING_MODEL, EmbeddingError, embed_batch

if TYPE_CHECKING:
    from api.app.retrieval.store import ClauseRow, ClauseStore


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
                        title=row.title, text=row.text, score=round(score, 4))


def _to_hit(row: "ClauseRow", score: float) -> ClauseHit:
    return ClauseHit(clause_id=row.clause_id, title=row.title, text=row.text,
                     score=round(score, 4), policy_version=row.revision,
                     content_hash=row.content_hash)


def retrieve(scope: RetrievalScope, query: str, k: int = 5, *,
             store: "ClauseStore | None" = None,
             data_dir: str | Path | None = None,
             manifest_path: str | Path | None = None,
             model: str = EMBEDDING_MODEL) -> RetrievalResult:
    """Return the applicable clause map plus ranked hits for ``query``."""
    if store is None:
        from api.app.retrieval.store import default_store
        store = default_store(data_dir, manifest_path)
    rows = store.scoped_clauses(scope)
    if not rows:
        raise NoApplicableClausesError(
            f"revision {scope.product}@{scope.revision} resolved but has no clauses")

    if any(r.embedding_model != model or len(r.embedding) != EMBEDDING_DIMS for r in rows):
        raise EmbeddingError("embedding_index_model_mismatch")
    q_vec = embed_batch([query], model)[0]
    scored = sorted(
        ((_cosine(q_vec, r.embedding), r) for r in rows),
        key=lambda sr: (-sr[0], sr[1].clause_id, sr[1].product))
    applicable = [_to_record(r, s) for s, r in scored]
    ranked = [_to_hit(r, s) for s, r in scored[:k]]
    return RetrievalResult(scope=scope, applicable_clauses=applicable,
                           ranked_hits=ranked, embedding_model=model)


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
