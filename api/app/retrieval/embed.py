"""Deterministic, key-free text embeddings for policy clause retrieval.

Feature hashing (the "hashing trick") over word tokens into a fixed-dimension
vector, L2-normalized so cosine similarity reduces to a dot product. No provider
calls, no API keys, fully reproducible across processes and restarts — the
key-free test strategy agreed for plumbing tests. A provider embedder can be
swapped in later behind the same ``embed_text`` signature; the stored
``embedding_model``/``embedding_dims`` columns keep provenance per row.
"""
from __future__ import annotations

import hashlib
import math
import re

EMBEDDING_MODEL = "hash-embedding-v1"
EMBEDDING_DIMS = 256

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def embed_text(text: str, dims: int = EMBEDDING_DIMS) -> list[float]:
    """Return an L2-normalized ``dims``-vector for ``text``."""
    vec = [0.0] * dims
    for token in _tokens(text):
        digest = hashlib.md5(token.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "little") % dims
        sign = 1.0 if digest[4] & 1 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        return vec
    return [v / norm for v in vec]
