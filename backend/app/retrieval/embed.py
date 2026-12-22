"""Offline and OpenAI embeddings for the policy index."""
from __future__ import annotations

import hashlib
import math
import os
import re

import httpx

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


class EmbeddingError(RuntimeError):
    """The configured embedding backend or its index is unavailable."""


def configured_model() -> str:
    return os.environ.get("EMBEDDING_MODEL", "").strip() or EMBEDDING_MODEL


def embed_batch(texts: list[str], model: str) -> list[list[float]]:
    if model == EMBEDDING_MODEL:
        return [embed_text(item) for item in texts]
    if not texts:
        return []
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise EmbeddingError("embedding_key_missing")
    url = os.environ.get("EMBEDDING_BASE_URL") or "https://api.openai.com/v1"
    try:
        response = httpx.post(
            f"{url.rstrip('/')}/embeddings",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "input": texts, "dimensions": EMBEDDING_DIMS,
                  "encoding_format": "float"},
            timeout=10.0,
        )
        response.raise_for_status()
        rows = response.json()["data"]
        by_index = {row["index"]: row["embedding"] for row in rows}
        if len(rows) != len(texts) or set(by_index) != set(range(len(texts))):
            raise ValueError("invalid embedding indices")
        vectors = []
        for index in range(len(texts)):
            vector = by_index[index]
            if not isinstance(vector, list) or len(vector) != EMBEDDING_DIMS or not all(
                type(value) in (int, float) and math.isfinite(value) for value in vector
            ):
                raise ValueError("invalid embedding vector")
            norm = math.hypot(*vector)
            if not norm or not math.isfinite(norm):
                raise ValueError("invalid embedding norm")
            vectors.append([value / norm for value in vector])
        return vectors
    except (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError):
        raise EmbeddingError("embedding_provider_failed") from None
