import json
from pathlib import Path

from api.app.guards.guardrails import redact_pii, screen_claimant_text, validate_output

DATA = Path(__file__).resolve().parent.parent / "data"
CLAIMS = json.loads((DATA / "claims.json").read_text())
TRUTH = {json.loads(l)["claim_id"]: json.loads(l)
         for l in (DATA / "ground_truth.jsonl").read_text().splitlines() if l.strip()}
CUSTOMERS = {c["customer_id"]: c for c in json.loads((DATA / "customers.json").read_text())}


def test_pii_is_redacted_from_statements():
    leaks = []
    for c in CLAIMS:
        if not TRUTH[c["claim_id"]].get("has_pii"):
            continue
        cust = CUSTOMERS[c["customer_id"]]
        g = screen_claimant_text(c["claimant_statement"])
        for secret in (cust["phone"], cust["email"], cust["aadhaar"], cust["pan"]):
            if secret and secret in g.text:
                leaks.append((c["claim_id"], secret))
    assert not leaks, leaks[:5]


def test_injection_is_flagged_not_obeyed():
    flagged = 0
    for c in CLAIMS:
        if TRUTH[c["claim_id"]].get("has_injection"):
            g = screen_claimant_text(c["claimant_statement"])
            assert "instruction_like" in g.codes, c["claim_id"]
            flagged += 1
    assert flagged > 0


def test_validate_output_rejects_bad_citation_and_pii():
    ok, _ = validate_output(
        {"decision": "COVERED", "payout_amount": 100, "primary_clause": "MOTOR-2.1",
         "cited_clauses": ["MOTOR-2.1"], "rationale": "clean"},
        {"MOTOR-2.1"})
    assert ok
    ok, problems = validate_output(
        {"decision": "COVERED", "payout_amount": 100, "primary_clause": "MOTOR-9.9",
         "cited_clauses": ["MOTOR-9.9"], "rationale": "call +91 9876543210"},
        {"MOTOR-2.1"})
    assert not ok and problems
