"""BM25 keyword retrieval over the clause corpus.

Implements the contract signature search_clauses(query, product, k).
Pure Python, no external deps, deterministic - works offline.
"""
from __future__ import annotations

import math
import os
import re
from functools import lru_cache

from backend.app.contracts import ClauseHit
from backend.app.retrieval.clauses import Clause, load_clauses

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


class BM25Index:
    def __init__(self, clauses: list[Clause], k1: float = 1.5, b: float = 0.75):
        self.clauses = clauses
        self.k1, self.b = k1, b
        self.docs = [_tokens(f"{c.clause_id} {c.title} {c.text}") for c in clauses]
        self.doc_lens = [len(d) for d in self.docs]
        self.avgdl = sum(self.doc_lens) / max(len(self.doc_lens), 1)
        self.df: dict[str, int] = {}
        for doc in self.docs:
            for term in set(doc):
                self.df[term] = self.df.get(term, 0) + 1
        self.n = len(self.docs)
        # inverted index
        self.index: dict[str, list[tuple[int, int]]] = {}
        for i, doc in enumerate(self.docs):
            counts: dict[str, int] = {}
            for t in doc:
                counts[t] = counts.get(t, 0) + 1
            for t, tf in counts.items():
                self.index.setdefault(t, []).append((i, tf))

    def rank(self, query: str, product: str | None = None) -> list[tuple[int, float]]:
        q_terms = _tokens(query)
        scores: dict[int, float] = {}
        for term in q_terms:
            postings = self.index.get(term)
            if not postings:
                continue
            idf = math.log(1 + (self.n - self.df.get(term, 0) + 0.5) / (self.df.get(term, 0) + 0.5))
            for i, tf in postings:
                if product and self.clauses[i].product != product and self.clauses[i].product != "GENERAL":
                    continue
                dl = self.doc_lens[i]
                denom = tf + self.k1 * (1 - self.b + self.b * dl / max(self.avgdl, 1e-9))
                scores[i] = scores.get(i, 0.0) + idf * tf * (self.k1 + 1) / denom
        return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))

    def search(self, query: str, product: str | None = None, k: int = 5) -> list[ClauseHit]:
        hits = []
        for i, score in self.rank(query, product)[:k]:
            c = self.clauses[i]
            hits.append(ClauseHit(clause_id=c.clause_id, title=c.title, text=c.text, score=round(score, 4)))
        return hits


@lru_cache(maxsize=8)
def _index_for(data_dir: str) -> BM25Index:
    return BM25Index(load_clauses(data_dir))


def get_index(data_dir: str | None = None) -> BM25Index:
    return _index_for(str(data_dir or os.environ.get("DATA_DIR", "./data")))


def search_clauses_local(query: str, product: str | None = None, k: int = 5,
                         data_dir: str | None = None) -> list[ClauseHit]:
    return get_index(data_dir).search(query, product=product, k=k)
