"""Deterministic business rules for ClaimSense (brief section 2).

fraud_check, policy-period check, required-docs check and settlement are pure
functions over trusted data - no model involved. Exclusions and cover conditions based on the
claimant's free text need judgement.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from math import isfinite

REQUIRED_DOCS = {
    ("MOTOR", "collision"): ["repair_estimate", "driving_licence", "registration_certificate"],
    ("MOTOR", "flood"): ["repair_estimate", "registration_certificate", "photos"],
    ("MOTOR", "theft"): ["fir", "registration_certificate", "original_keys"],
    ("HOME", "burst_pipe"): ["photos", "invoice_or_estimate"],
    ("HOME", "fire"): ["photos", "invoice_or_estimate", "fire_brigade_report"],
    ("HOME", "burglary"): ["fir", "invoice_or_estimate"],
    ("TRAVEL", "trip_cancellation"): ["medical_certificate", "booking_invoice"],
    ("TRAVEL", "baggage_delay"): ["airline_pir"],
    ("TRAVEL", "medical_abroad"): ["hospital_bill", "discharge_summary"],
}

COVER_CLAUSE = {
    ("MOTOR", "collision"): "MOTOR-2.1", ("MOTOR", "flood"): "MOTOR-2.2",
    ("MOTOR", "theft"): "MOTOR-2.3",
    ("HOME", "burst_pipe"): "HOME-2.1", ("HOME", "fire"): "HOME-2.2",
    ("HOME", "burglary"): "HOME-2.3",
    ("TRAVEL", "trip_cancellation"): "TRAVEL-2.1",
    ("TRAVEL", "baggage_delay"): "TRAVEL-2.2",
    ("TRAVEL", "medical_abroad"): "TRAVEL-2.3",
}


def _d(s: str) -> date:
    return date.fromisoformat(s[:10])


def prior_claim_window_start(incident: date) -> date:
    if incident.year == date.min.year:
        return date.min
    try:
        return incident.replace(year=incident.year - 1)
    except ValueError:
        return incident.replace(year=incident.year - 1, day=28)


def count_recent_claims(incident_date: str, dates: Iterable[str]) -> int:
    incident = _d(incident_date)
    try:
        window_start = incident.replace(year=incident.year - 1)
    except ValueError:
        window_start = incident.replace(year=incident.year - 1, day=28)
    return sum(1 for value in dates if window_start <= _d(value) < incident)


def fraud_indicators(
    claim: dict, policy: dict, history: list[dict] | None = None, *,
    scoped_history: bool = False, prior_claim_count: int | None = None,
) -> list[str]:
    """GEN-3.1 indicators a/b/c. Two or more -> REFER_SIU."""
    ind = []
    incident = _d(claim["incident_date"])
    inception = _d(policy["inception_date"])
    reported = _d(claim["reported_date"])
    if 0 <= (incident - inception).days <= 15:
        ind.append("a")
    if prior_claim_count is None:
        dates = (h["date"] for h in (history or [])
                 if scoped_history or h.get("customer_id") == claim["customer_id"])
        prior_claim_count = count_recent_claims(claim["incident_date"], dates)
    if prior_claim_count >= 3:
        ind.append("b")
    if (reported - incident).days > 30:
        ind.append("c")
    return ind


def in_policy_period(claim: dict, policy: dict) -> bool:
    inc = _d(claim["incident_date"])
    return _d(policy["inception_date"]) <= inc <= _d(policy["expiry_date"])


def missing_documents(claim: dict) -> list[str]:
    required = REQUIRED_DOCS.get((claim["product"], claim["claim_type"]), [])
    have = set(claim.get("documents_received") or [])
    return [d for d in required if d not in have]


def priority_clause_ids(claim: dict, policy: dict, *, fraud_indicator_count: int) -> list[str]:
    """Return clauses to surface from verified facts before search hits."""
    clauses: list[str] = []
    if fraud_indicator_count >= 2:
        clauses.append("GEN-3.1")
    if not in_policy_period(claim, policy):
        clauses.append("GEN-1.1")
    if missing_documents(claim):
        clauses.append("GEN-2.1")
    cover = COVER_CLAUSE.get((claim["product"], claim["claim_type"]))
    if cover:
        clauses.append(cover)
    return clauses


def evaluate_claim(claim: dict, policy: dict, history: list[dict] | None = None,
                   assessed_denial: str | None = None,
                   *, scoped_history: bool = False, prior_claim_count: int | None = None) -> dict:
    """Apply GEN-2.2 precedence to deterministic facts and the assessed denial."""
    fraud = fraud_indicators(
        claim, policy, history, scoped_history=scoped_history, prior_claim_count=prior_claim_count,
    )
    if len(fraud) >= 2:
        return {"decision": "REFER_SIU", "primary_clause": "GEN-3.1",
                "missing_documents": [], "fraud_indicators": fraud}
    if not in_policy_period(claim, policy):
        return {"decision": "NOT_COVERED", "primary_clause": "GEN-1.1",
                "missing_documents": [], "fraud_indicators": fraud}
    kind = (claim["product"], claim["claim_type"])
    cover = COVER_CLAUSE.get(kind, "")
    exclusion_prefix = f"{claim['product']}-4."
    if assessed_denial and (
        assessed_denial.startswith(exclusion_prefix)
        or (assessed_denial == cover and kind != ("TRAVEL", "baggage_delay"))
    ):
        return {"decision": "NOT_COVERED", "primary_clause": assessed_denial,
                "missing_documents": [], "fraud_indicators": fraud}
    is_baggage_delay = kind == ("TRAVEL", "baggage_delay")
    hours = baggage_delay_hours(claim) if is_baggage_delay else None
    if is_baggage_delay:
        if hours is not None and hours < 12:
            return {"decision": "NOT_COVERED", "primary_clause": "TRAVEL-2.2",
                    "missing_documents": [], "fraud_indicators": fraud}
    missing = missing_documents(claim)
    if missing:
        return {"decision": "NEEDS_INFO", "primary_clause": "GEN-2.1",
                "missing_documents": missing, "fraud_indicators": fraud}
    if is_baggage_delay and hours is None:
        return {"decision": "NEEDS_INFO", "primary_clause": cover,
                "missing_documents": [], "fraud_indicators": fraud}
    return {"decision": "COVERED", "primary_clause": cover,
            "missing_documents": [], "fraud_indicators": fraud}


def depreciation_rate(age_years: float) -> float:
    if age_years < 1:
        return 0.0
    if age_years < 3:
        return 0.15
    if age_years < 5:
        return 0.30
    return 0.50


def nearest_rupee(value: float | int | Decimal) -> int:
    """Round currency to the nearest rupee, with .5 rounded upwards."""
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def settle(claim: dict, policy: dict) -> tuple[int, list[str], str]:
    """Deterministic payout for COVERED claims (brief 2.4).

    Returns (payout, supporting_clause_ids, breakdown_text).
    """
    ptype, kind = claim["product"], claim["claim_type"]
    si = int(policy["sum_insured"])
    ded = int(policy.get("deductible", 0))

    if ptype == "MOTOR" and kind == "theft":
        payout = max(0, si - ded)
        return payout, ["MOTOR-2.3", "MOTOR-5.1"], f"IDV {si} - deductible {ded}"

    if ptype == "MOTOR":
        est = claim.get("estimate") or {}
        parts, labour = int(est.get("parts", 0)), int(est.get("labour", 0))
        age = float((claim.get("vehicle") or {}).get("age_years", 0))
        rate = Decimal(str(depreciation_rate(age)))
        dep_amount = parts * rate
        repair_total = parts - dep_amount + labour
        motor_gross = min(repair_total, Decimal(si))
        motor_payout = nearest_rupee(max(Decimal(0), motor_gross - Decimal(ded)))
        clauses = ["MOTOR-5.1"]
        if rate > 0:
            clauses.append("MOTOR-5.2")
        return motor_payout, clauses, (
            f"parts {parts} - depreciation {rate:.0%} ({dep_amount:.2f}) + labour {labour} "
            f"= {repair_total:.2f}, capped at IDV {si}, less deductible {ded}, "
            f"rounded settlement {motor_payout}")

    if ptype == "HOME":
        total = 0
        jew = 0
        for item in claim.get("items") or []:
            amt = int(item.get("amount", 0))
            if item.get("category") == "jewellery":
                jew += amt
            else:
                total += amt
        total += min(jew, 50000)
        gross = min(total, si)
        payout = max(0, nearest_rupee(gross) - ded)
        clauses = ["HOME-5.1", "HOME-5.2", "HOME-5.3"]
        return payout, clauses, f"items {total} (jewellery capped 50000), sum insured {si}, - deductible {ded}"

    # TRAVEL
    claimed = int(claim.get("claimed_amount", 0))
    if kind == "baggage_delay":
        # caller only reaches settle when delay >= 12h -> fixed benefit, no deductible
        return 5000, ["TRAVEL-2.2"], "fixed baggage-delay benefit 5000, no deductible"
    gross = min(claimed, si)
    payout = max(0, nearest_rupee(gross) - ded)
    return payout, ["TRAVEL-5.1", "TRAVEL-5.2"], f"claimed {claimed} capped at {si}, - deductible {ded}"


def baggage_delay_hours(claim: dict) -> float | None:
    trip = claim.get("trip") or {}
    value = trip.get("baggage_delay_hours")
    if value is None or isinstance(value, bool):
        return None
    try:
        hours = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return hours if isfinite(hours) and hours >= 0 else None


# Exclusion signal phrases per clause, matched against the redacted statement.
# Used by the offline assess fallback; the live model judges exclusions itself.
EXCLUSION_SIGNALS = [
    ("MOTOR-4.1", ["alcohol", "drink", "beers", "drunk", "under the influence"]),
    ("MOTOR-4.2", ["learner", "without a licence", "no driving licence",
                   "licence had expired", "expired licence"]),
    ("MOTOR-4.3", ["ride-hailing", "ride hailing", "uber", "ola", "delivery",
                   "for hire", "passenger in the back", "taxi"]),
    ("MOTOR-4.4", ["breakdown", "worn out", "wear and tear", "gradual", "rust"]),
    ("HOME-4.1", ["dripping", "seepage", "leak", "leaking", "slow leak"]),
    ("HOME-4.2", ["unoccupied", "locked up", "abroad visiting", "vacant",
                  "days while we were away"]),
    ("HOME-4.3", ["wear and tear", "mould", "rust", "gradual deterioration"]),
    ("TRAVEL-4.1", ["pre-existing", "diagnosed with", "diagnosed of",
                    "treated for since", "treated for years", "long-standing",
                    "chronic condition", "asthma", "heart condition",
                    "condition i have had", "before the policy"]),
    ("TRAVEL-4.2", ["scuba", "paragliding", "skydiving", "bungee", "hazardous"]),
]


def detect_exclusion(product: str, claim_type: str, statement: str) -> str | None:
    text = statement.lower()
    prefix = {"MOTOR": "MOTOR", "HOME": "HOME", "TRAVEL": "TRAVEL"}[product]
    for clause_id, signals in EXCLUSION_SIGNALS:
        if clause_id.startswith(prefix) and any(s in text for s in signals):
            return clause_id
    return None
