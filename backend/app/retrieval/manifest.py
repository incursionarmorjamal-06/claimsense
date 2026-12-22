"""Import manifest: binds policy wording files to publication metadata.

The manifest is supplied separately from the generated wording corpus (TDD-02).
Each entry maps one wording file to a publication status, an effective interval
and an immutable revision derived from the source checksums. Product revisions
match the ``policy_version`` digest already bound to policies at generation
time: ``sha256(product_bytes + b"\\0" + GENERAL_bytes)``. The GENERAL wording
has its own revision, ``sha256(GENERAL_bytes)``, and every product revision
records which GENERAL revision it was imported with.

Only policy wording sources belong here — never claimant data or evaluation
labels.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

GENERAL = "GENERAL"
MANIFEST_NAME = "manifest.json"
STATUSES = {"published", "unpublished"}


class ManifestError(ValueError):
    """Manifest is absent, ambiguous or inconsistent with the wording files."""


@dataclass(frozen=True)
class ManifestEntry:
    product: str
    file: str
    status: str
    effective_from: date | None
    effective_to: date | None
    revision: str

    @property
    def published(self) -> bool:
        return self.status == "published"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _normalized_bytes(path: Path) -> bytes:
    """UTF-8 bytes with universal-newline normalization (``\\r\\n`` -> ``\\n``).

    Matches the digests bound into ``policies.json`` at generation time, which
    hash the wording strings (LF) rather than platform-newline file bytes.
    """
    return path.read_text(encoding="utf-8").encode("utf-8")


def wording_digests(wordings_dir: str | Path) -> dict[str, bytes]:
    root = Path(wordings_dir)
    return {p.stem: _normalized_bytes(p) for p in sorted(root.glob("*.md"))}


def general_revision(wordings_dir: str | Path) -> str:
    return _sha256(_normalized_bytes(Path(wordings_dir, f"{GENERAL}.md")))


def product_revision(product: str, wordings_dir: str | Path) -> str:
    """Revision bound to policies: product wording + GENERAL wording digest."""
    root = Path(wordings_dir)
    return _sha256(_normalized_bytes(root / f"{product}.md")
                   + b"\0" + _normalized_bytes(root / f"{GENERAL}.md"))


def default_manifest(wordings_dir: str | Path) -> dict:
    """All wordings published with an open effective interval."""
    digests = wording_digests(wordings_dir)
    entries = []
    for product in sorted(digests):
        if product == GENERAL:
            revision = _sha256(digests[product])
        else:
            revision = _sha256(digests[product] + b"\0" + digests[GENERAL])
        entries.append({"product": product, "file": f"{product}.md",
                        "status": "published", "effective_from": None,
                        "effective_to": None, "revision": revision})
    return {"version": 1, "entries": entries}


def write_default_manifest(wordings_dir: str | Path) -> Path:
    path = Path(wordings_dir, MANIFEST_NAME)
    path.write_text(json.dumps(default_manifest(wordings_dir), indent=1) + "\n",
                    encoding="utf-8")
    return path


def _parse_date(value) -> date | None:
    if value in (None, ""):
        return None
    return date.fromisoformat(str(value))


def load_manifest(
    manifest_path: str | Path, wordings_dir: str | Path, *, allow_demo_default: bool = False,
) -> list[ManifestEntry]:
    """Load and validate the manifest against the wording files on disk.

    Rejects absent bindings (wording file without an entry), unknown files and
    revision mismatches — an ambiguous or stale binding must never import.
    """
    path = Path(manifest_path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if not allow_demo_default:
            raise ManifestError(f"manifest not found: {path}") from None
        raw = default_manifest(wordings_dir)
    entries_raw = raw.get("entries")
    if not isinstance(entries_raw, list) or not entries_raw:
        raise ManifestError("manifest has no entries")

    digests = wording_digests(wordings_dir)
    seen: set[str] = set()
    entries: list[ManifestEntry] = []
    for i, e in enumerate(entries_raw):
        product = str(e.get("product", ""))
        fname = str(e.get("file", ""))
        status = str(e.get("status", ""))
        if product in seen:
            raise ManifestError(f"duplicate manifest entry for product {product!r}")
        seen.add(product)
        if fname not in {f"{p}.md" for p in digests}:
            raise ManifestError(f"entry {i}: unknown wording file {fname!r}")
        stem = Path(fname).stem
        if stem != product:
            raise ManifestError(f"entry {i}: file {fname!r} does not match product {product!r}")
        if product not in digests:
            raise ManifestError(f"entry {i}: no wording file for product {product!r}")
        if status not in STATUSES:
            raise ManifestError(f"entry {i}: invalid status {status!r}")
        revision = str(e.get("revision", ""))
        expected = (_sha256(digests[product]) if product == GENERAL
                    else _sha256(digests[product] + b"\0" + digests[GENERAL]))
        if revision != expected:
            raise ManifestError(
                f"entry {i}: revision mismatch for {product!r} — wording changed "
                "or binding is stale; regenerate the manifest")
        entries.append(ManifestEntry(
            product=product, file=fname, status=status,
            effective_from=_parse_date(e.get("effective_from")),
            effective_to=_parse_date(e.get("effective_to")),
            revision=revision))

    missing = set(digests) - seen
    if missing:
        raise ManifestError(f"wording files without manifest entries: {sorted(missing)}")
    return entries


def manifest_path_for(wordings_dir: str | Path, override: str | Path | None = None) -> Path:
    return Path(override) if override else Path(wordings_dir, MANIFEST_NAME)
