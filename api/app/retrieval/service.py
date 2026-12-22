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

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from api.app.contracts import ClauseHit
from api.app.retrieval.embed import embed_text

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
             manifest_path: str | Path | None = None) -> RetrievalResult:
    """Return the applicable clause map plus ranked hits for ``query``."""
    if store is None:
        from api.app.retrieval.store import default_store
        store = default_store(data_dir, manifest_path)
    rows = store.scoped_clauses(scope)
    if not rows:
        raise NoApplicableClausesError(
            f"revision {scope.product}@{scope.revision} resolved but has no clauses")

    q_vec = embed_text(query)
    scored = sorted(
        ((_cosine(q_vec, r.embedding), r) for r in rows),
        key=lambda sr: (-sr[0], sr[1].clause_id, sr[1].product))
    applicable = [_to_record(r, s) for s, r in scored]
    ranked = [_to_hit(r, s) for s, r in scored[:k]]
    return RetrievalResult(scope=scope, applicable_clauses=applicable,
                           ranked_hits=ranked)


def scope_for_policy(policy: dict, as_of: date | str | None = None) -> RetrievalScope:
    """Build a RetrievalScope from a policy row (product + bound revision)."""
    revision = policy.get("policy_version")
    if not policy.get("product") or not revision:
        raise UnknownScopeError("policy lacks product or policy_version binding")
    if isinstance(as_of, str):
        as_of = date.fromisoformat(as_of)
    return RetrievalScope(product=policy["product"], revision=revision, as_of=as_of)
