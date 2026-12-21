"""Clause corpus: split policy wordings into clauses and index them."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

CLAUSE_RE = re.compile(r"^##\s+([A-Z]+-\d+\.\d+)\s+(.+)$", re.MULTILINE)


@dataclass(frozen=True)
class Clause:
    clause_id: str
    product: str
    title: str
    text: str


def load_clauses(data_dir: str | Path | None = None) -> list[Clause]:
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data")) / "policy_wordings"
    clauses: list[Clause] = []
    for path in sorted(root.glob("*.md")):
        product = path.stem
        text = path.read_text(encoding="utf-8")
        matches = list(CLAUSE_RE.finditer(text))
        for i, m in enumerate(matches):
            start = m.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            body = text[start:end].strip()
            clauses.append(Clause(
                clause_id=m.group(1),
                product=product,
                title=m.group(2).strip(),
                text=f"{m.group(2).strip()}: {body}" if body else m.group(2).strip(),
            ))
    return clauses
