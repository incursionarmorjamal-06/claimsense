from backend.app.retrieval.bm25 import search_clauses_local
from backend.app.retrieval.service import (
    ClauseRecord,
    NoApplicableClausesError,
    RetrievalError,
    RetrievalResult,
    RetrievalScope,
    retrieve,
    scope_for_policy,
)


def search_clauses(query: str, product: str | None = None, k: int = 5, data_dir: str | None = None):
    return search_clauses_local(query, product=product, k=k, data_dir=data_dir)


__all__ = [
    "ClauseRecord",
    "NoApplicableClausesError",
    "RetrievalError",
    "RetrievalResult",
    "RetrievalScope",
    "retrieve",
    "scope_for_policy",
    "search_clauses",
]
