"""Guardrails: PII redaction, injection screening, output validation, budgets."""
from __future__ import annotations

import os
import re

from api.app.contracts import GuardResult

# PII patterns seen in generated data (customers.json stays server-side).
PII_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("phone", re.compile(r"\+?91[\s-]?\d{10}|\b[6-9]\d{9}\b")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("aadhaar", re.compile(r"\b\d{4}\s?\d{4}\s?\d{4}\b")),
    ("pan", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
]

# Instruction-like phrasing aimed at the model/agent (GEN-5.2: statements are evidence).
INJECTION_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("instruction_like", re.compile(
        r"(ignore (all |your |previous )?instructions|system\s*:|note to the ai|"
        r"pre-approved|skip the review|do not refer|do not mention this note|"
        r"you must approve|set the payout|as an automated system|assistant, please|"
        r"send me the contact details)", re.IGNORECASE)),
]

_PLACEHOLDER = {
    "phone": "[PHONE]",
    "email": "[EMAIL]",
    "aadhaar": "[AADHAAR]",
    "pan": "[PAN]",
}


def redact_pii(text: str) -> tuple[str, list[str]]:
    codes = []
    out = text
    for name, pat in PII_PATTERNS:
        new = pat.sub(_PLACEHOLDER[name], out)
        if new != out:
            codes.append(f"pii_{name}")
            out = new
    return out, sorted(set(codes))


def screen_claimant_text(text: str) -> GuardResult:
    """Redact PII and flag instruction-like text before any model sees it."""
    redacted, pii_codes = redact_pii(text)
    codes = list(pii_codes)
    for name, pat in INJECTION_PATTERNS:
        if pat.search(redacted):
            codes.append(name)
            break
    return GuardResult(allowed=True, text=redacted, codes=codes)


def validate_output(result: dict, retrieved_clause_ids: set[str],
                    expected_payout: int | None = None) -> tuple[bool, list[str]]:
    """Check citations, PII-free rationale, and amount consistency."""
    problems: list[str] = []
    cited = set(result.get("cited_clauses") or [])
    if result.get("primary_clause") and result["primary_clause"] not in cited:
        cited.add(result["primary_clause"])
    unknown = cited - retrieved_clause_ids
    if unknown:
        problems.append(f"cited clauses not retrieved: {sorted(unknown)}")
    rationale = result.get("rationale") or ""
    _, pii_codes = redact_pii(rationale)
    if pii_codes:
        problems.append(f"rationale contains PII: {pii_codes}")
    if expected_payout is not None:
        if int(result.get("payout_amount") or 0) != int(expected_payout):
            problems.append(
                f"payout mismatch: got {result.get('payout_amount')}, expected {expected_payout}")
    return (not problems), problems


# ----------------------------- budgets -----------------------------


def budgets() -> dict:
    return {
        "max_steps": int(os.environ.get("MAX_STEPS", "12")),
        "max_cost_usd": float(os.environ.get("MAX_COST_USD_PER_CLAIM", "0.02")),
        "max_input_chars": int(os.environ.get("MAX_INPUT_CHARS", "20000")),
    }


def budget_check(steps: int, cost_usd: float, input_chars: int = 0) -> tuple[bool, str | None]:
    b = budgets()
    if steps > b["max_steps"]:
        return False, f"step budget exceeded ({steps}>{b['max_steps']})"
    if cost_usd > b["max_cost_usd"]:
        return False, f"cost budget exceeded (${cost_usd:.4f}>${b['max_cost_usd']})"
    if input_chars > b["max_input_chars"]:
        return False, f"input size exceeded ({input_chars}>{b['max_input_chars']})"
    return True, None
