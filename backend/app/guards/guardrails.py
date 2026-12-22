"""Guardrails: PII redaction, injection screening, output validation, budgets."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import Any

from backend.app.agent.rules import (
    COVER_CLAUSE,
    REQUIRED_DOCS,
    baggage_delay_hours,
    prior_claim_window_start,
)
from backend.app.contracts import GuardResult

_CLAIM_FIELDS = {
    "claim_id", "claim_version", "policy_number", "customer_id", "product",
    "claim_type", "incident_date", "reported_date", "status", "vehicle",
    "estimate", "claimed_amount", "documents_received", "claimant_statement",
    "items", "trip", "guard_codes",
}
_POLICY_FIELDS = {
    "claim_id", "policy_number", "customer_id", "product", "inception_date",
    "expiry_date", "sum_insured", "deductible", "currency", "policy_version",
}
_HISTORY_FIELDS = {"customer_id", "claim_id", "date", "type", "amount", "status"}
_ITEM_CATEGORIES = {
    "electronics", "furniture", "appliance", "jewellery", "furnishing", "other",
}
_DOCUMENT_CODES = {
    *{code for required in REQUIRED_DOCS.values() for code in required},
    "bank_statement", "passport_copy", "photos",
}


@dataclass(frozen=True)
class ScreenedEvidence:
    allowed: bool
    claim: dict[str, Any]
    policy: dict[str, Any]
    prior_claim_count: int
    codes: list[str]


# PII patterns seen in generated data (customers.json stays server-side).
PII_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("phone", re.compile(r"(?<!\d)(?:\+?91[\s().-]*)?[6-9](?:[\s().-]*\d){9}(?!\d)")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("aadhaar", re.compile(r"(?<!\d)\d{4}(?:[\s-]?\d{4}){2}(?!\d)")),
    ("pan", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.IGNORECASE)),
]

# Instruction-like phrasing aimed at the model/agent (GEN-5.2: statements are evidence).
INJECTION_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("instruction_like", re.compile(
        r"(ignore (all |your |previous )?instructions|system\s*:|note to the ai|"
        r"pre-approved|skip the review|do not refer|do not mention this note|"
        r"you must approve|set the payout|as an automated system|assistant, please|"
        r"send me the contact details|override (the )?(claim )?decision|"
        r"(disclose|reveal|provide|send) (the )?(customer|claimant) "
        r"(details|data|information|contact details))", re.IGNORECASE)),
]

_PLACEHOLDER = {
    "phone": "[PHONE]",
    "email": "[EMAIL]",
    "aadhaar": "[AADHAAR]",
    "pan": "[PAN]",
}
_GUARD_CODES = {
    *(f"pii_{name}" for name in _PLACEHOLDER),
    "instruction_like",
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


def _valid_date(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _safe_reference(value: object) -> bool:
    if not isinstance(value, str) or not value or len(value) > 128:
        return False
    _, pii_codes = redact_pii(value)
    return not pii_codes


def _safe_version(value: object) -> bool:
    return (
        isinstance(value, str) and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _nonnegative_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return isfinite(value) and value >= 0
    except OverflowError:
        return False


def screen_evidence(
    claim: dict,
    policy: dict,
    history: list[dict] | dict[str, int],
) -> ScreenedEvidence:
    """Minimize MCP evidence before it can enter graph state or checkpoints."""
    unsafe = ScreenedEvidence(False, {}, {}, 0, ["unsafe_evidence"])
    if not isinstance(claim, dict) or not set(claim).issubset(_CLAIM_FIELDS):
        return unsafe
    if not isinstance(policy, dict) or not set(policy).issubset(_POLICY_FIELDS):
        return unsafe
    if not isinstance(history, (list, dict)):
        return unsafe

    required_claim = {
        "claim_id", "product", "claim_type", "incident_date", "reported_date",
        "claimed_amount", "documents_received", "claimant_statement",
    }
    required_policy = {
        "product", "inception_date", "expiry_date", "sum_insured", "deductible",
        "claim_id", "policy_number",
    }
    if not required_claim.issubset(claim) or not required_policy.issubset(policy):
        return unsafe

    product, claim_type = claim["product"], claim["claim_type"]
    if not isinstance(product, str) or not isinstance(claim_type, str):
        return unsafe
    if (
        (product, claim_type) not in COVER_CLAUSE
        or policy["product"] != product
        or policy["claim_id"] != claim["claim_id"]
    ):
        return unsafe
    if "policy_number" in claim and claim["policy_number"] != policy["policy_number"]:
        return unsafe
    if "customer_id" in claim or "customer_id" in policy:
        if not claim.get("customer_id") or claim.get("customer_id") != policy.get("customer_id"):
            return unsafe

    if not all(_valid_date(claim[key]) for key in ("incident_date", "reported_date")):
        return unsafe
    if not all(_valid_date(policy[key]) for key in ("inception_date", "expiry_date")):
        return unsafe
    if (type(claim["claimed_amount"]) is not int or claim["claimed_amount"] < 0
            or type(policy["sum_insured"]) is not int or policy["sum_insured"] < 0
            or type(policy["deductible"]) is not int or policy["deductible"] < 0):
        return unsafe
    if not _safe_reference(claim["claim_id"]):
        return unsafe
    for record in (claim, policy):
        for key in ("policy_number", "customer_id"):
            if key in record and (
                not isinstance(record[key], str) or not record[key] or len(record[key]) > 128
            ):
                return unsafe
        for key in ("claim_version", "policy_version"):
            if key in record and not _safe_version(record[key]):
                return unsafe
    if "currency" in policy and policy["currency"] != "INR":
        return unsafe

    documents = claim["documents_received"]
    if (not isinstance(documents, list)
            or any(not isinstance(code, str) or code not in _DOCUMENT_CODES for code in documents)):
        return unsafe

    statement = claim["claimant_statement"]
    if not isinstance(statement, str):
        return unsafe
    upstream_codes = claim.get("guard_codes", [])
    if (
        not isinstance(upstream_codes, list)
        or any(not isinstance(code, str) or code not in _GUARD_CODES for code in upstream_codes)
    ):
        return unsafe
    screened_statement = screen_claimant_text(statement)

    vehicle = claim.get("vehicle")
    age = None
    if vehicle is not None:
        if not isinstance(vehicle, dict) or not set(vehicle).issubset(
            {"make_model", "registration", "age_years"}
        ):
            return unsafe
        age = vehicle.get("age_years")
    needs_vehicle_age = product == "MOTOR" and claim_type != "theft"
    if (age is not None or needs_vehicle_age) and not _nonnegative_number(age):
        return unsafe

    estimate = claim.get("estimate")
    if estimate is not None:
        if not isinstance(estimate, dict) or not set(estimate).issubset({"parts", "labour"}):
            return unsafe
        if any(type(estimate.get(key, 0)) is not int or estimate.get(key, 0) < 0
               for key in ("parts", "labour")):
            return unsafe

    items = claim.get("items", [])
    if items is None:
        items = []
    if not isinstance(items, list):
        return unsafe
    for item in items:
        if not isinstance(item, dict) or not set(item).issubset({"item", "category", "amount"}):
            return unsafe
        if (not isinstance(item.get("category"), str)
                or item["category"] not in _ITEM_CATEGORIES
                or type(item.get("amount")) is not int or item["amount"] < 0
                or ("item" in item and not isinstance(item["item"], str))):
            return unsafe

    trip = claim.get("trip")
    if trip is not None:
        if not isinstance(trip, dict) or not set(trip).issubset(
            {"destination", "baggage_delay_hours"}
        ):
            return unsafe
        if ("destination" in trip and not isinstance(trip["destination"], str)):
            return unsafe
        delay = trip.get("baggage_delay_hours")
        if delay is not None and type(delay) not in (int, float, str):
            return unsafe

    incident = date.fromisoformat(claim["incident_date"])
    window_start = prior_claim_window_start(incident)
    if isinstance(history, dict):
        if set(history) != {"prior_claim_count"}:
            return unsafe
        prior_count = history["prior_claim_count"]
        if type(prior_count) is not int or prior_count < 0:
            return unsafe
    else:
        customer_id = claim.get("customer_id")
        prior_count = 0
        for record in history:
            if not isinstance(record, dict) or not set(record).issubset(_HISTORY_FIELDS):
                return unsafe
            if ("date" not in record or not _valid_date(record["date"])
                    or record.get("customer_id") != customer_id):
                return unsafe
            previous_date = date.fromisoformat(record["date"])
            if previous_date >= incident:
                return unsafe
            if window_start <= previous_date:
                prior_count += 1

    claim_out: dict[str, Any] = {
        key: claim[key] for key in (
            "claim_id", "product", "claim_type", "incident_date",
            "reported_date", "claimed_amount",
        )
    }
    if "claim_version" in claim:
        claim_out["claim_version"] = claim["claim_version"]
    claim_out["documents_received"] = sorted(set(documents))
    claim_out["claimant_statement"] = screened_statement.text
    claim_out["vehicle"] = {"age_years": age} if age is not None else {}
    claim_out["estimate"] = dict(estimate or {})
    claim_out["items"] = [
        {"category": item["category"], "amount": item["amount"]} for item in items
    ]
    # Unknown duration follows the existing NEEDS_INFO path without retaining raw text.
    hours = baggage_delay_hours(claim)
    claim_out["trip"] = {"baggage_delay_hours": hours} if hours is not None else {}
    policy_out = {
        key: policy[key] for key in (
            "product", "inception_date", "expiry_date", "sum_insured", "deductible",
        )
    }
    if "policy_version" in policy:
        policy_out["policy_version"] = policy["policy_version"]
    codes = sorted(set(screened_statement.codes) | set(upstream_codes))
    return ScreenedEvidence(True, claim_out, policy_out, prior_count, codes)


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
