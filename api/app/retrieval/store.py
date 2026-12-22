"""Clause stores for scoped policy retrieval (TDD-02).

Two implementations share one scope contract:

- ``CorpusStore`` — in-memory, built from the wording files plus the import
  manifest. Key-free and deterministic; used for plumbing tests, offline
  development and as the lexical/BM25 comparison corpus.
- ``PostgresStore`` — PostgreSQL + pgvector, the system of record. Schema in
  ``schema.sql`` (migration owned by R3); ``scripts/import_policy.py`` applies
  it and loads the corpus idempotently.

Scope resolution is identical in both: a scope names a product and the
immutable wording revision bound to the claim's policy. Only revisions that are
published and inside their effective interval at ``scope.as_of`` resolve;
GENERAL clauses ride along under the GENERAL revision recorded on the product
revision row, so a wording change re-binds every product consistently.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Protocol

from api.app.retrieval.clauses import clause_text, iter_clause_parts
from api.app.retrieval.embed import embed_text
from api.app.retrieval.manifest import (
    GENERAL,
    load_manifest,
    manifest_path_for,
    wording_digests,
)
from api.app.retrieval.service import RetrievalScope, UnknownScopeError


@dataclass(frozen=True)
class ClauseRow:
    clause_id: str
    product: str
    revision: str
    ordinal: int
    title: str
    text: str
    content_hash: str
    embedding: tuple[float, ...]


@dataclass(frozen=True)
class RevisionRow:
    product: str
    revision: str
    general_revision: str | None
    status: str
    effective_from: date | None
    effective_to: date | None
    source_checksum: str


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _in_effective_window(row: RevisionRow, as_of: date | None) -> bool:
    if as_of is None:
        return True
    if row.effective_from is not None and as_of < row.effective_from:
        return False
    if row.effective_to is not None and as_of > row.effective_to:
        return False
    return True


def _resolve(rows_by_key: dict[tuple[str, str], RevisionRow],
             clauses: dict[tuple[str, str], list[ClauseRow]],
             scope: RetrievalScope) -> tuple[RevisionRow, str] | None:
    """Return (product revision row, bound GENERAL revision) or None."""
    rev = rows_by_key.get((scope.product, scope.revision))
    if rev is None or rev.status != "published" or not _in_effective_window(rev, scope.as_of):
        return None
    return rev, rev.general_revision or ""


def _scoped_from_maps(rows_by_key, clauses, scope) -> list[ClauseRow]:
    resolved = _resolve(rows_by_key, clauses, scope)
    if resolved is None:
        return []
    rev, gen_rev = resolved
    out = list(clauses.get((scope.product, scope.revision), ()))
    if gen_rev:
        gen = rows_by_key.get((GENERAL, gen_rev))
        if gen is not None and gen.status == "published" \
                and _in_effective_window(gen, scope.as_of):
            out.extend(clauses.get((GENERAL, gen_rev), ()))
    return sorted(out, key=lambda r: (r.clause_id, r.product))


class ClauseStore(Protocol):
    def scoped_clauses(self, scope: RetrievalScope) -> list[ClauseRow]:
        """All applicable clause rows for the scope, or raise UnknownScopeError."""
        ...


class CorpusStore:
    """In-memory store over wording files + manifest. Deterministic, offline."""

    def __init__(self, wordings_dir: str | Path, manifest_path: str | Path | None = None):
        self.wordings_dir = Path(wordings_dir)
        self.entries = load_manifest(manifest_path_for(self.wordings_dir, manifest_path),
                                     self.wordings_dir)
        self.rows_by_key: dict[tuple[str, str], RevisionRow] = {}
        self.clauses: dict[tuple[str, str], list[ClauseRow]] = {}
        digests = wording_digests(self.wordings_dir)
        general_bytes = digests.get(GENERAL, b"")
        gen_rev = hashlib.sha256(general_bytes).hexdigest() if general_bytes else ""
        for entry in self.entries:
            raw = digests[entry.product]
            checksum = hashlib.sha256(
                raw + (b"\0" + general_bytes if entry.product != GENERAL else b"")
            ).hexdigest()
            bound_gen = None if entry.product == GENERAL else gen_rev
            self.rows_by_key[(entry.product, entry.revision)] = RevisionRow(
                product=entry.product, revision=entry.revision,
                general_revision=bound_gen, status=entry.status,
                effective_from=entry.effective_from, effective_to=entry.effective_to,
                source_checksum=checksum)
            rows = []
            for clause_id, title, body, ordinal in iter_clause_parts(raw.decode("utf-8").replace("\r\n", "\n")):
                text = clause_text(title, body)
                rows.append(ClauseRow(
                    clause_id=clause_id, product=entry.product, revision=entry.revision,
                    ordinal=ordinal, title=title, text=text,
                    content_hash=_content_hash(text),
                    embedding=tuple(embed_text(text))))
            self.clauses[(entry.product, entry.revision)] = rows

    def scoped_clauses(self, scope: RetrievalScope) -> list[ClauseRow]:
        if scope.product not in {e.product for e in self.entries}:
            raise UnknownScopeError(f"unknown product scope: {scope.product!r}")
        rows = _scoped_from_maps(self.rows_by_key, self.clauses, scope)
        if not rows:
            raise UnknownScopeError(
                f"no published applicable wording for {scope.product}@{scope.revision}")
        return rows


class PostgresStore:
    """PostgreSQL + pgvector store. Requires the schema in ``schema.sql``."""

    def __init__(self, dsn: str | None = None):
        self.dsn = dsn or os.environ["DATABASE_URL"]

    def _connect(self):
        import psycopg
        return psycopg.connect(self.dsn)

    def scoped_clauses(self, scope: RetrievalScope) -> list[ClauseRow]:
        as_of = scope.as_of.isoformat() if scope.as_of else None
        with self._connect() as conn:
            rev = conn.execute(
                """SELECT general_revision FROM policy_revisions
                   WHERE product = %s AND revision = %s AND status = 'published'
                     AND (%s::date IS NULL OR effective_from IS NULL OR effective_from <= %s::date)
                     AND (%s::date IS NULL OR effective_to IS NULL OR effective_to >= %s::date)""",
                (scope.product, scope.revision, as_of, as_of, as_of, as_of)).fetchone()
            if rev is None:
                raise UnknownScopeError(
                    f"no published applicable wording for {scope.product}@{scope.revision}")
            gen_rev = rev[0]
            sql = """SELECT clause_id, product, revision, ordinal, title, text,
                            content_hash, embedding::text
                     FROM policy_clauses
                     WHERE (product = %s AND revision = %s)"""
            params: list = [scope.product, scope.revision]
            if gen_rev:
                ok = conn.execute(
                    """SELECT 1 FROM policy_revisions
                       WHERE product = %s AND revision = %s AND status = 'published'
                         AND (%s::date IS NULL OR effective_from IS NULL OR effective_from <= %s::date)
                         AND (%s::date IS NULL OR effective_to IS NULL OR effective_to >= %s::date)""",
                    (GENERAL, gen_rev, as_of, as_of, as_of, as_of)).fetchone()
                if ok:
                    sql += " OR (product = %s AND revision = %s)"
                    params += [GENERAL, gen_rev]
            sql += " ORDER BY clause_id, product"
            cur = conn.execute(sql, params)
            rows = [ClauseRow(
                clause_id=r[0], product=r[1], revision=r[2], ordinal=r[3],
                title=r[4], text=r[5], content_hash=r[6],
                embedding=_parse_vector(r[7])) for r in cur.fetchall()]
        if not rows:
            raise UnknownScopeError(
                f"no applicable clauses for {scope.product}@{scope.revision}")
        return rows


def _parse_vector(raw: str) -> tuple[float, ...]:
    return tuple(float(x) for x in raw.strip("[]").split(","))


def default_store(data_dir: str | Path | None = None,
                  manifest_path: str | Path | None = None) -> ClauseStore:
    """Postgres when DATABASE_URL is set, otherwise the deterministic corpus."""
    if os.environ.get("DATABASE_URL"):
        return PostgresStore()
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    return CorpusStore(root / "policy_wordings", manifest_path)
