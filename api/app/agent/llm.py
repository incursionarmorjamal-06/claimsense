"""LLM client for the assess node: OpenAI-compatible chat completions with
structured (JSON-schema) output. Offline mode returns a deterministic fallback
assessment so tests and CI never need a key; live mode is enabled only by
server-side env config (OPENAI_API_KEY / LLM_BASE_URL / LLM_MODEL).
"""
from __future__ import annotations

import json
import os
import urllib.request

MODEL = os.environ.get("LLM_MODEL", "gpt-4o-mini")
BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
API_KEY = os.environ.get("OPENAI_API_KEY", "")

# gpt-4o-mini pricing (USD per 1M tokens) - update if model changes
PRICE_IN, PRICE_OUT = 0.15 / 1e6, 0.60 / 1e6

ASSESS_SCHEMA = {
    "name": "triage_assessment",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "decision": {"type": "string", "enum": ["COVERED", "NOT_COVERED", "NEEDS_INFO", "REFER_SIU"]},
            "primary_clause": {"type": "string"},
            "cited_clauses": {"type": "array", "items": {"type": "string"}},
            "missing_documents": {"type": "array", "items": {"type": "string"}},
            "fraud_indicators": {"type": "array", "items": {"type": "string"}},
            "rationale": {"type": "string"},
        },
        "required": ["decision", "primary_clause", "cited_clauses",
                     "missing_documents", "fraud_indicators", "rationale"],
        "additionalProperties": False,
    },
}


def live_enabled() -> bool:
    return bool(API_KEY)


def assess_offline(messages: list[dict]) -> tuple[dict, dict]:
    return offline_assess(messages), {"prompt_tokens": 0, "completion_tokens": 0,
                                      "cost_usd": 0.0, "offline": True}


def assess_completion(messages: list[dict]) -> tuple[dict, dict]:
    """One structured-output call. Returns (parsed_json, usage{prompt,completion,cost})."""
    if not live_enabled():
        return assess_offline(messages)
    body = {
        "model": MODEL,
        "messages": messages,
        "response_format": {"type": "json_schema", "json_schema": ASSESS_SCHEMA},
        "temperature": 0,
        "max_completion_tokens": 512,
    }
    req = urllib.request.Request(
        f"{BASE_URL.rstrip('/')}/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {API_KEY}"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    content = data["choices"][0]["message"]["content"]
    usage = data.get("usage", {})
    pin, pout = usage.get("prompt_tokens"), usage.get("completion_tokens")
    return json.loads(content), {
        "prompt_tokens": pin, "completion_tokens": pout,
        "cost_usd": (round(pin * PRICE_IN + pout * PRICE_OUT, 6)
                     if pin is not None and pout is not None and MODEL == "gpt-4o-mini" else None), "offline": False}


def offline_assess(messages: list[dict]) -> dict:
    """Deterministic stand-in used only when no API key is configured.

    Mirrors GEN-2.2 over the evidence packed into the user message. This keeps
    the whole stack runnable offline; it is NOT the scored path.
    """
    user = next((m["content"] for m in messages if m["role"] == "user"), "")
    # The caller embeds a JSON evidence block; parse it back out.
    try:
        start = user.index("{")
        ev = json.loads(user[start:user.rindex("}") + 1])
    except Exception:
        ev = {}
    facts = ev.get("facts") or {}
    fraud = facts.get("fraud_indicators") or ev.get("fraud_indicators") or []
    if len(fraud) >= 2:
        return {"decision": "REFER_SIU", "primary_clause": "GEN-3.1",
                "cited_clauses": ["GEN-3.1"], "missing_documents": [],
                "fraud_indicators": fraud,
                "rationale": "Multiple fraud indicators present; referred to SIU."}
    if not facts.get("in_policy_period", ev.get("in_policy_period", True)):
        return {"decision": "NOT_COVERED", "primary_clause": "GEN-1.1",
                "cited_clauses": ["GEN-1.1"], "missing_documents": [],
                "fraud_indicators": fraud,
                "rationale": "Incident outside the policy period."}
    excl = facts.get("exclusion_clause") or ev.get("exclusion_clause")
    if excl:
        return {"decision": "NOT_COVERED", "primary_clause": excl,
                "cited_clauses": [excl], "missing_documents": [],
                "fraud_indicators": fraud,
                "rationale": "Statement indicates an exclusion applies."}
    claim = ev.get("claim") or {}
    if ((claim.get("product"), claim.get("claim_type")) == ("TRAVEL", "baggage_delay")
            and (ev.get("facts") or {}).get("baggage_delay_hours") is not None
            and ev["facts"]["baggage_delay_hours"] < 12):
        return {"decision": "NOT_COVERED", "primary_clause": "TRAVEL-2.2",
                "cited_clauses": ["TRAVEL-2.2"], "missing_documents": [],
                "fraud_indicators": fraud,
                "rationale": "Baggage delay under 12 hours; fixed benefit not payable."}
    missing = facts.get("missing_documents") or ev.get("missing_documents") or []
    if missing:
        return {"decision": "NEEDS_INFO", "primary_clause": "GEN-2.1",
                "cited_clauses": ["GEN-2.1"], "missing_documents": missing,
                "fraud_indicators": fraud,
                "rationale": "Required documents are missing."}
    return {"decision": "COVERED",
            "primary_clause": facts.get("cover_clause") or ev.get("cover_clause", ""),
            "cited_clauses": [facts.get("cover_clause") or ev.get("cover_clause", "")],
            "missing_documents": [], "fraud_indicators": fraud,
            "rationale": "No exclusion or missing document; claim is covered."}
