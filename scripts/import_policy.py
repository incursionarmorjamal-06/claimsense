#!/usr/bin/env python3
"""Import the policy wording corpus into PostgreSQL/pgvector (TDD-02, Seat B).

    python scripts/import_policy.py --data-dir data
    python scripts/import_policy.py --data-dir data --emit-manifest   # write manifest.json first
    python scripts/import_policy.py --data-dir data --manifest path/to/manifest.json

Reads ``<data-dir>/policy_wordings/*.md`` plus the import manifest mapping each
wording file to publication status, effective interval and immutable revision
(derived from source checksums — ``--emit-manifest`` writes a default all-
published manifest; edit it to model drafts, retirements or effective windows).

Applies ``backend/app/retrieval/schema.sql`` and upserts revisions and clause rows.
Unique key ``(product, revision, clause_id)`` keeps clause identity stable, so
re-importing the same corpus preserves it; a changed wording produces a new
revision and rebuilds embeddings under the recorded embedding model.

Requires ``DATABASE_URL`` (see docker-compose). Exit non-zero on manifest or
binding errors — ambiguous or absent bindings are rejected, never guessed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.app.retrieval.clauses import clause_text, iter_clause_parts
from backend.app.retrieval.embed import EMBEDDING_DIMS, configured_model, embed_batch
from backend.app.retrieval.manifest import (
    GENERAL,
    ManifestError,
    load_manifest,
    manifest_path_for,
    wording_digests,
    write_default_manifest,
)

SCHEMA_SQL = ROOT / "backend" / "app" / "retrieval" / "schema.sql"


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in vec) + "]"


def import_corpus(wordings_dir: Path, manifest_path: Path, dsn: str) -> dict:
    import psycopg

    entries = load_manifest(manifest_path, wordings_dir)  # validates bindings
    digests = wording_digests(wordings_dir)
    general_bytes = digests[GENERAL]
    gen_rev = hashlib.sha256(general_bytes).hexdigest()

    model = configured_model()
    stats = {"revisions": 0, "clauses": 0, "general_clauses": 0}
    with psycopg.connect(dsn) as conn:
        conn.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
        conn.execute("SELECT pg_advisory_xact_lock(45217002)")

        for entry in entries:
            raw = digests[entry.product]
            text = raw.decode("utf-8")
            bound_gen = None if entry.product == GENERAL else gen_rev
            checksum = hashlib.sha256(
                raw + (b"\0" + general_bytes if entry.product != GENERAL else b"")
            ).hexdigest()
            conn.execute(
                """INSERT INTO policy_revisions
                       (product, revision, general_revision, status,
                        effective_from, effective_to, source_checksum)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (product, revision) DO UPDATE SET
                       status = EXCLUDED.status,
                       effective_from = EXCLUDED.effective_from,
                       effective_to = EXCLUDED.effective_to""",
                (entry.product, entry.revision, bound_gen, entry.status,
                 entry.effective_from, entry.effective_to, checksum))
            stats["revisions"] += 1

            target_product = entry.product
            target_rev = entry.revision
            parts = list(iter_clause_parts(text))
            texts = [clause_text(title, body) for _, title, body, _ in parts]
            existing = dict(conn.execute(
                """SELECT content_hash, embedding::text FROM policy_clauses
                   WHERE product=%s AND revision=%s AND embedding_model=%s AND embedding_dims=%s""",
                (target_product, target_rev, model, EMBEDDING_DIMS),
            ).fetchall())
            hashes = [hashlib.sha256(item.encode("utf-8")).hexdigest() for item in texts]
            missing = {digest: item for digest, item in zip(hashes, texts) if digest not in existing}
            existing.update(zip(missing, map(_vector_literal, embed_batch(list(missing.values()), model))))
            for (clause_id, title, _, ordinal), ctext, digest in zip(parts, texts, hashes):
                conn.execute(
                    """INSERT INTO policy_clauses
                           (product, revision, clause_id, ordinal, title, text,
                            content_hash, embedding_model, embedding_dims, embedding)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector)
                       ON CONFLICT (product, revision, clause_id) DO UPDATE SET
                           ordinal = EXCLUDED.ordinal,
                           title = EXCLUDED.title,
                           text = EXCLUDED.text,
                           content_hash = EXCLUDED.content_hash,
                           embedding_model = EXCLUDED.embedding_model,
                           embedding_dims = EXCLUDED.embedding_dims,
                           embedding = EXCLUDED.embedding""",
                    (target_product, target_rev, clause_id, ordinal, title, ctext,
                     digest, model, EMBEDDING_DIMS, existing[digest]))
                stats["clauses"] += 1
                if entry.product == GENERAL:
                    stats["general_clauses"] += 1
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "data"))
    ap.add_argument("--manifest", default=None,
                    help="manifest JSON path (default: <wordings>/manifest.json)")
    ap.add_argument("--emit-manifest", action="store_true",
                    help="write a default all-published manifest and exit")
    ap.add_argument("--database-url", default=os.environ.get("DATABASE_URL"),
                    help="PostgreSQL DSN (default: $DATABASE_URL)")
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    wordings_dir = data_dir / "policy_wordings"
    manifest_path = manifest_path_for(wordings_dir, args.manifest)

    if args.emit_manifest:
        path = write_default_manifest(wordings_dir)
        print(json.dumps({"manifest": str(path), "entries": len(json.loads(path.read_text())["entries"])}))
        return 0
    if not args.database_url:
        print("error: DATABASE_URL is required for import", file=sys.stderr)
        return 2
    try:
        stats = import_corpus(wordings_dir, manifest_path, args.database_url)
    except ManifestError as exc:
        print(f"manifest error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"wordings": str(wordings_dir), "manifest": str(manifest_path),
                      "embedding_model": configured_model(), **stats}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
