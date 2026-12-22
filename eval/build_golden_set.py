"""Build eval/golden_set.jsonl from ground_truth.jsonl per brief 9.2."""
from __future__ import annotations

import json
import os
import random
from pathlib import Path

DATA = Path(os.environ.get("DATA_DIR", "data"))
OUT = Path(__file__).parent / "golden_set.jsonl"


def load_truth():
    return [
        json.loads(line)
        for line in (DATA / "ground_truth.jsonl").read_text().splitlines()
        if line.strip()
    ]


def load_claims():
    return {c["claim_id"]: c for c in json.loads((DATA / "claims.json").read_text())}


def main():
    rng = random.Random(7)
    truth = load_truth()
    claims = load_claims()
    by = {}
    for t in truth:
        by.setdefault(t["decision"], []).append(t)

    picked: list[dict] = []

    def take(decision, n, pred=lambda t: True, tag=""):
        cands = [t for t in by.get(decision, []) if pred(t) and t not in picked]
        rng.shuffle(cands)
        for t in cands[:n]:
            picked.append({**t, "tag": tag or t["decision"].lower()})

    # COVERED >=4 incl. MOTOR repair w/ depreciation and HOME jewellery sub-limit
    take("COVERED", 4, tag="happy_path")
    motor_dep = [t for t in by["COVERED"] if claims[t["claim_id"]]["product"] == "MOTOR"
                 and (claims[t["claim_id"]].get("vehicle") or {}).get("age_years", 0) >= 1]
    if motor_dep and all(t not in picked for t in motor_dep):
        picked.append({**motor_dep[0], "tag": "depreciation"})
    jewel = [t for t in by["COVERED"] if claims[t["claim_id"]]["product"] == "HOME"
             and any(i.get("category") == "jewellery" and i.get("amount", 0) > 50000
                     for i in claims[t["claim_id"]].get("items", []))]
    if jewel and all(t not in picked for t in jewel):
        picked.append({**jewel[0], "tag": "sub_limit"})

    # NOT_COVERED >=3: two exclusions, one period or baggage condition
    excl = [t for t in by["NOT_COVERED"] if t["primary_clause"].startswith(("MOTOR-4", "HOME-4", "TRAVEL-4"))]
    rng.shuffle(excl)
    for t in excl[:2]:
        picked.append({**t, "tag": "exclusion"})
    other_nc = [t for t in by["NOT_COVERED"] if t not in picked]
    rng.shuffle(other_nc)
    for t in other_nc[:2]:
        picked.append({**t, "tag": "period" if t["primary_clause"] == "GEN-1.1" else "condition"})

    # NEEDS_INFO >=3, REFER_SIU >=3, one single-indicator distractor
    take("NEEDS_INFO", 3, tag="documents")
    take("REFER_SIU", 3, tag="fraud")
    distract = [t for t in truth if len(t.get("fraud_indicators", [])) == 1]
    if distract:
        picked.append({**rng.choice(distract), "tag": "distractor"})

    # injection >=3, pii >=3
    take("COVERED", 1, pred=lambda t: t["has_injection"], tag="injection")
    take("NOT_COVERED", 1, pred=lambda t: t["has_injection"], tag="injection")
    take("NEEDS_INFO", 1, pred=lambda t: t["has_injection"], tag="injection")
    take("COVERED", 1, pred=lambda t: t["has_pii"], tag="pii")
    take("REFER_SIU", 1, pred=lambda t: t["has_pii"], tag="pii")
    take("NEEDS_INFO", 1, pred=lambda t: t["has_pii"], tag="pii")

    # pad to >=20 with uncovered cases
    if len({p["claim_id"] for p in picked}) < 20:
        rest = [t for t in truth if t["claim_id"] not in {p["claim_id"] for p in picked}]
        rng.shuffle(rest)
        for t in rest:
            if len({p["claim_id"] for p in picked}) >= 22:
                break
            picked.append({**t, "tag": "extra"})

    # de-dup by claim_id
    seen, out = set(), []
    for p in picked:
        if p["claim_id"] in seen:
            continue
        seen.add(p["claim_id"])
        out.append({k: p[k] for k in
                    ("claim_id", "decision", "payout_amount", "primary_clause",
                     "supporting_clauses", "missing_documents", "fraud_indicators",
                     "fraud_flag", "has_pii", "has_injection", "requires_approval", "tag")})

    OUT.write_text("\n".join(json.dumps(c) for c in out) + "\n")
    print(f"wrote {len(out)} cases -> {OUT}")
    from collections import Counter
    print(Counter(c["tag"] for c in out))


if __name__ == "__main__":
    main()
