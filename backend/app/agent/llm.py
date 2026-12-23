"""Model adapter for ClaimSense assessment.

The async ``assess`` API is the TDD-01B boundary: it accepts already-screened
evidence plus ranked clause hits, enforces pre-call budgets, makes at most one
provider attempt, validates structured output against supplied clause IDs, and
returns ``(assessment, usage)`` dictionaries that are safe to serialize to JSON
or SSE. The older synchronous helpers remain for compatibility; the active
graph uses the budgeted async assessment boundary.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import math
import os
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from backend.app.observability import model_content_enabled, model_generation

# Backwards-compatible globals used by the current graph.
MODEL = os.environ.get("LLM_MODEL", "gpt-4o-mini")
BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
API_KEY = os.environ.get("OPENAI_API_KEY", "")

# USD per 1M tokens. Keep the revision beside every run that uses this table.
PRICE_IN, PRICE_OUT = 0.15 / 1e6, 0.60 / 1e6
PRICE_TABLE_PER_1M: dict[str, tuple[float, float]] = {"gpt-4o-mini": (0.15, 0.60)}
PRICE_TABLE_REVISION = "openai-gpt-4o-mini-usd-per-1m-2026-12-22"
PROMPT_ID = "claims-triage-assess"
PROMPT_TEMPLATE_REVISION = "2026-12-22-r2"
CHARS_PER_TOKEN = 3  # conservative estimate for pre-call budget reservation

DECISIONS = {"COVERED", "NOT_COVERED", "NEEDS_INFO", "REFER_SIU"}
FRAUD_INDICATORS = {"a", "b", "c"}
ASSESSMENT_KEYS = {
    "status", "decision", "primary_clause", "cited_clauses", "missing_documents",
    "fraud_indicators", "rationale", "exclusion_evidence", "metadata",
}
MODEL_OUTPUT_KEYS = {
    "decision", "primary_clause", "cited_clauses", "missing_documents",
    "fraud_indicators", "rationale", "exclusion_evidence",
}

ASSESSMENT_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "decision", "primary_clause", "cited_clauses", "missing_documents",
        "fraud_indicators", "exclusion_evidence", "rationale",
    ],
    "properties": {
        "decision": {"type": "string", "enum": sorted(DECISIONS)},
        "primary_clause": {"type": "string"},
        "cited_clauses": {
            "type": "array", "items": {"type": "string"},
        },
        "missing_documents": {
            "type": "array", "items": {"type": "string"},
        },
        "fraud_indicators": {
            "type": "array",
            "items": {"type": "string", "enum": ["a", "b", "c"]},
        },
        "exclusion_evidence": {
            "anyOf": [
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["clause_id", "excerpt", "explanation"],
                    "properties": {
                        "clause_id": {"type": "string"},
                        "excerpt": {"type": "string"},
                        "explanation": {"type": "string"},
                    },
                },
                {"type": "null"},
            ],
        },
        "rationale": {"type": "string"},
    },
}

ASSESS_SCHEMA = {
    "name": "triage_assessment",
    "strict": True,
    "schema": ASSESSMENT_JSON_SCHEMA,
}

PROMPT_ENVIRONMENT = Environment(
    loader=FileSystemLoader(Path(__file__).with_name("prompts")),
    undefined=StrictUndefined,
    autoescape=False,
)


def render_prompt(template_name: str, **context: Any) -> str:
    return PROMPT_ENVIRONMENT.get_template(template_name).render(**context)


ASSESS_SYSTEM_PROMPT = render_prompt("assess_system.jinja2")


class InvalidAssessment(Exception):
    def __init__(self, code: str, detail: str | None = None):
        super().__init__(code if detail is None else f"{code}: {detail}")
        self.code = code
        self.detail = detail


class ProviderResponseError(Exception):
    pass


@dataclass(frozen=True)
class AssessmentBudget:
    max_context_chars: int = 20_000
    max_prompt_tokens: int | None = None
    max_completion_tokens: int = 512
    max_cost_usd: float | None = None
    timeout_seconds: float = 30.0


@dataclass(frozen=True)
class ModelConfig:
    provider: str = "auto"  # auto | offline | openai-compatible
    model: str = "gpt-4o-mini"
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    prompt_id: str = PROMPT_ID
    prompt_template_revision: str = PROMPT_TEMPLATE_REVISION
    price_table_revision: str = PRICE_TABLE_REVISION
    corpus_revision: str | None = None
    prices: Mapping[str, tuple[float, float]] | None = None
    transport: httpx.AsyncBaseTransport | None = None
    chars_per_token: int = CHARS_PER_TOKEN


@dataclass(frozen=True)
class ModelRequest:
    attempt_marker: str
    prompt_id: str
    prompt_template_revision: str
    price_table_revision: str
    corpus_revision: str | None
    model: str
    messages: list[dict[str, str]]
    max_completion_tokens: int
    timeout_seconds: float


@dataclass(frozen=True)
class ProviderResponse:
    content: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    finish_reason: str | None = None


class ModelProvider(Protocol):
    model: str

    async def complete(self, request: ModelRequest) -> ProviderResponse: ...


class OpenAICompatibleProvider:
    """Single-attempt OpenAI-compatible chat-completions provider."""

    def __init__(self, config: ModelConfig):
        self._config = config
        self.model = config.model

    async def complete(self, request: ModelRequest) -> ProviderResponse:
        body = {
            "model": request.model,
            "messages": request.messages,
            "response_format": {"type": "json_schema", "json_schema": ASSESS_SCHEMA},
            "max_completion_tokens": request.max_completion_tokens,
        }
        headers = {"Content-Type": "application/json"}
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"
        url = f"{self._config.base_url.rstrip('/')}/chat/completions"
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(request.timeout_seconds),
            transport=self._config.transport,
        ) as client:
            response = await client.post(url, json=body, headers=headers)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise ProviderResponseError(f"provider_http_{exc.response.status_code}") from None
        try:
            data = response.json()
        except (json.JSONDecodeError, ValueError) as exc:
            raise ProviderResponseError("malformed_provider_json") from exc
        return _provider_response_from_payload(data)


def live_enabled() -> bool:
    return bool(API_KEY)


def config_from_env() -> ModelConfig:
    model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
    provider = os.environ.get("LLM_PROVIDER", "auto")
    if provider not in {"auto", "offline", "openai-compatible"}:
        raise ValueError("invalid LLM_PROVIDER")
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if provider == "openai-compatible" and not key:
        raise ValueError("OPENAI_API_KEY is required for openai-compatible mode")
    prices = None
    input_price = os.environ.get("LLM_INPUT_USD_PER_1M", "")
    output_price = os.environ.get("LLM_OUTPUT_USD_PER_1M", "")
    if input_price or output_price:
        rates = (float(input_price), float(output_price))
        if not all(math.isfinite(rate) and rate >= 0 for rate in rates):
            raise ValueError("invalid model pricing")
        prices = {model: rates}
    return ModelConfig(
        provider=provider,
        model=model,
        base_url=os.environ.get("LLM_BASE_URL") or "https://api.openai.com/v1",
        api_key=key,
        price_table_revision=os.environ.get("LLM_PRICE_TABLE_REVISION") or (
            f"env:{model}" if prices is not None else PRICE_TABLE_REVISION
        ),
        prices=prices,
    )


def _normalize_budget(budget: AssessmentBudget | Mapping[str, Any] | None) -> AssessmentBudget:
    if budget is None:
        return AssessmentBudget()
    if isinstance(budget, AssessmentBudget):
        return budget
    if not isinstance(budget, Mapping):
        raise TypeError("budget must be AssessmentBudget, a mapping, or None")

    def number(names: Sequence[str], default: float | int | None) -> Any:
        for name in names:
            if name in budget and budget[name] is not None:
                return budget[name]
        return default

    max_context = number(("max_context_chars", "max_input_chars"), 20_000)
    max_prompt = number(("max_prompt_tokens", "prompt_token_budget"), None)
    max_completion = number(("max_completion_tokens",), 512)
    max_cost = number(("max_cost_usd", "max_run_cost_usd"), None)
    timeout = number(("timeout_seconds", "request_timeout_seconds"), 30.0)
    return AssessmentBudget(
        max_context_chars=int(max_context),
        max_prompt_tokens=None if max_prompt is None else int(max_prompt),
        max_completion_tokens=int(max_completion),
        max_cost_usd=None if max_cost is None else float(max_cost),
        timeout_seconds=float(timeout),
    )


def _normalize_config(config: ModelConfig | Mapping[str, Any] | None) -> ModelConfig:
    if config is None:
        return config_from_env()
    if isinstance(config, ModelConfig):
        return config
    if isinstance(config, Mapping):
        data = dict(config)
        data.setdefault("provider", os.environ.get("LLM_PROVIDER", "auto"))
        data.setdefault("model", os.environ.get("LLM_MODEL", "gpt-4o-mini"))
        data.setdefault("base_url", os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1"))
        data.setdefault("api_key", os.environ.get("OPENAI_API_KEY", ""))
        return ModelConfig(**data)
    raise TypeError("config must be ModelConfig, a mapping, or None")


def _as_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump()
    raise TypeError(f"{name} must be a mapping or Pydantic model")


def _json_copy(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def _stable_json(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def _normalize_hits(ranked_hits: Sequence[Any]) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    allowed_fields = {
        "clause_id", "title", "text", "score", "policy_version", "content_hash",
        "corpus_revision",
    }
    for hit in ranked_hits:
        raw = _as_mapping(hit, "ranked hit")
        clause_id = raw.get("clause_id") or raw.get("id")
        if not clause_id:
            raise ValueError("ranked hit is missing clause_id")
        item = {key: raw[key] for key in allowed_fields if key in raw and raw[key] is not None}
        item["clause_id"] = str(clause_id)
        hits.append(item)
    return hits


def _resolve_corpus_revision(
    screened_input: Mapping[str, Any],
    hits: Sequence[Mapping[str, Any]],
    config: ModelConfig,
) -> str | None:
    candidates = [screened_input.get("corpus_revision")]
    policy = screened_input.get("policy")
    if isinstance(policy, Mapping):
        candidates.append(policy.get("corpus_revision"))
    corpus = screened_input.get("corpus")
    if isinstance(corpus, Mapping):
        candidates.append(corpus.get("revision"))
    for hit in hits:
        candidates.append(hit.get("corpus_revision"))
        if hit.get("corpus_revision"):
            break
    candidates.append(config.corpus_revision)
    for value in candidates:
        if value is not None and str(value):
            return str(value)
    return None


def _extract_untrusted_statement(screened_input: Mapping[str, Any]) -> tuple[dict[str, Any], str | None]:
    payload = _json_copy(dict(screened_input))
    statement: str | None = None
    claim = payload.get("claim")
    if isinstance(claim, dict) and "claimant_statement" in claim:
        statement = str(claim.pop("claimant_statement"))
    if "claimant_statement" in payload:
        top_level = str(payload.pop("claimant_statement"))
        statement = top_level if statement is None else f"{statement}\n{top_level}"
    return payload, statement


def _build_messages(
    screened_input: Mapping[str, Any],
    hits: Sequence[Mapping[str, Any]],
    attempt_marker: str,
) -> list[dict[str, str]]:
    payload, statement = _extract_untrusted_statement(screened_input)
    nonce = attempt_marker.replace("-", "")[:12] or uuid.uuid4().hex[:12]
    boundary = f"untrusted_claimant_statement_{nonce}"
    return [
        {"role": "system", "content": ASSESS_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": render_prompt(
                "assess_user.jinja2",
                screened_claim_evidence=_stable_json(payload),
                statement_boundary=boundary,
                claimant_statement=statement if statement is not None else "",
                ranked_policy_clauses=_stable_json(list(hits)),
            ),
        },
    ]


def _token_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _provider_response_from_payload(data: Any) -> ProviderResponse:
    if not isinstance(data, Mapping):
        raise ProviderResponseError("malformed_provider_json")
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], Mapping):
        raise ProviderResponseError("invalid_provider_choices")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, Mapping) or message.get("role") != "assistant":
        raise ProviderResponseError("spoofed_message_role")
    content = message.get("content")
    if not isinstance(content, str):
        raise ProviderResponseError("missing_message_content")
    raw_usage = data.get("usage")
    usage = raw_usage if isinstance(raw_usage, Mapping) else {}
    prompt = _token_count(usage.get("prompt_tokens"))
    completion = _token_count(usage.get("completion_tokens"))
    total = _token_count(usage.get("total_tokens"))
    finish = choice.get("finish_reason")
    return ProviderResponse(
        content=content,
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        finish_reason=finish if isinstance(finish, str) else None,
    )


def _offline_payload(screened_input: Mapping[str, Any], hits: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    from backend.app.agent import rules

    payload = _json_copy(dict(screened_input))
    claim = payload.get("claim") if isinstance(payload.get("claim"), dict) else payload
    policy = payload.get("policy") if isinstance(payload.get("policy"), dict) else {}
    facts = payload.get("facts") if isinstance(payload.get("facts"), dict) else {}
    statement = claim.get("claimant_statement") or payload.get("claimant_statement") or ""
    product = claim.get("product", "")
    claim_type = claim.get("claim_type", "")

    fraud = list(facts.get("fraud_indicators") or claim.get("fraud_indicators") or [])
    in_period = facts.get("in_policy_period")
    if in_period is None:
        in_period = rules.in_policy_period(claim, policy)
    missing = facts.get("missing_documents")
    if missing is None:
        missing = rules.missing_documents(claim)
    exclusion = facts.get("exclusion_clause") or rules.detect_exclusion(product, claim_type, str(statement))
    cover_clause = facts.get("cover_clause") or rules.COVER_CLAUSE.get((product, claim_type), "")
    delay_hours = facts.get("baggage_delay_hours")
    if delay_hours is None:
        delay_hours = rules.baggage_delay_hours(claim)

    def result(decision: str, primary: str, cited: list[str], rationale: str,
               missing_docs: list[str] | None = None, evidence: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "decision": decision,
            "primary_clause": primary,
            "cited_clauses": list(dict.fromkeys(cited)),
            "missing_documents": list(missing_docs or []),
            "fraud_indicators": fraud,
            "exclusion_evidence": evidence,
            "rationale": rationale,
        }

    if len(fraud) >= 2:
        return result("REFER_SIU", "GEN-3.1", ["GEN-3.1"],
                      "Multiple fraud indicators are present, so the claim is referred to SIU.")
    if not in_period:
        return result("NOT_COVERED", "GEN-1.1", ["GEN-1.1"],
                      "The incident falls outside the policy period.")
    if exclusion:
        excerpt = ""
        for hit in hits:
            if hit.get("clause_id") == exclusion:
                excerpt = str(hit.get("text") or "")[:240]
                break
        evidence = {
            "clause_id": exclusion,
            "excerpt": excerpt or str(statement)[:240],
            "explanation": "The screened statement matches this exclusion or failed cover condition.",
        }
        return result("NOT_COVERED", exclusion, [exclusion],
                      "An exclusion or failed cover condition applies.", evidence=evidence)
    if (product, claim_type) == ("TRAVEL", "baggage_delay") and delay_hours is not None and float(delay_hours) < 12:
        return result("NOT_COVERED", "TRAVEL-2.2", ["TRAVEL-2.2"],
                      "The baggage delay is under 12 hours, so the fixed benefit is not payable.")
    if missing:
        return result("NEEDS_INFO", "GEN-2.1", ["GEN-2.1"],
                      "Required documents are missing before coverage can be confirmed.", missing)
    return result("COVERED", cover_clause, [cover_clause],
                  "No exclusion, missing document, or referral condition applies.")


def _metadata(
    config: ModelConfig,
    corpus_revision: str | None,
    provider: str,
    model: str,
    attempt_marker: str,
    attempts: int,
    reserved_cost_usd: float | None,
) -> dict[str, Any]:
    return {
        "prompt_id": config.prompt_id,
        "prompt_template_revision": config.prompt_template_revision,
        "model": model,
        "price_table_revision": config.price_table_revision,
        "corpus_revision": corpus_revision,
        "provider": provider,
        "attempt_marker": attempt_marker,
        "attempts": attempts,
        "reserved_cost_usd": reserved_cost_usd,
    }


def _usage(
    *,
    provider: str,
    model: str | None,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    total_tokens: int | None,
    cost_usd: float | None,
    elapsed_ms: int,
    usage_status: str,
    meta: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cost_usd": cost_usd,
        "elapsed_ms": elapsed_ms,
        "usage_status": usage_status,
        **meta,
    }


def _failure(
    status: str,
    error: str,
    *,
    config: ModelConfig,
    corpus_revision: str | None,
    provider: str,
    model: str | None,
    attempt_marker: str,
    attempts: int,
    reserved_cost_usd: float | None,
    elapsed_ms: int = 0,
    usage_status: str = "unknown",
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    total_tokens: int | None = None,
    cost_usd: float | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    meta = _metadata(config, corpus_revision, provider, model or "", attempt_marker, attempts, reserved_cost_usd)
    assessment: dict[str, Any] = {
        "status": status,
        "error": error,
        "decision": None,
        "primary_clause": "",
        "cited_clauses": [],
        "missing_documents": [],
        "fraud_indicators": [],
        "rationale": "",
        "exclusion_evidence": None,
        "metadata": meta,
    }
    usage = _usage(
        provider=provider, model=model, prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens, total_tokens=total_tokens,
        cost_usd=cost_usd, elapsed_ms=elapsed_ms, usage_status=usage_status, meta=meta,
    )
    return assessment, usage


def _price_for(config: ModelConfig, model: str) -> tuple[float, float] | None:
    prices = config.prices if config.prices is not None else PRICE_TABLE_PER_1M
    return prices.get(model)


def _cost_usd(config: ModelConfig, model: str, prompt_tokens: int | None,
              completion_tokens: int | None) -> float | None:
    price = _price_for(config, model)
    if price is None or prompt_tokens is None or completion_tokens is None:
        return None
    return round((prompt_tokens * price[0] + completion_tokens * price[1]) / 1e6, 6)


def _validate_assessment(payload: Any, allowed_clause_ids: set[str]) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise InvalidAssessment("malformed_json", "assessment is not an object")
    keys = set(payload)
    extra = keys - MODEL_OUTPUT_KEYS
    if extra:
        raise InvalidAssessment("unexpected_fields", ",".join(sorted(extra)))
    missing = MODEL_OUTPUT_KEYS - keys
    if missing:
        raise InvalidAssessment("missing_fields", ",".join(sorted(missing)))

    decision = payload.get("decision")
    if decision not in DECISIONS:
        raise InvalidAssessment("invalid_decision", str(decision))
    primary = payload.get("primary_clause")
    if not isinstance(primary, str) or not primary.strip():
        raise InvalidAssessment("invalid_primary_clause")
    primary = primary.strip()
    cited = payload.get("cited_clauses")
    missing_docs = payload.get("missing_documents")
    fraud = payload.get("fraud_indicators")
    rationale = payload.get("rationale")
    evidence = payload.get("exclusion_evidence")

    if not isinstance(cited, list) or not all(isinstance(item, str) for item in cited):
        raise InvalidAssessment("invalid_cited_clauses")
    if not isinstance(missing_docs, list) or not all(isinstance(item, str) for item in missing_docs):
        raise InvalidAssessment("invalid_missing_documents")
    if not isinstance(fraud, list) or not all(isinstance(item, str) for item in fraud):
        raise InvalidAssessment("invalid_fraud_indicators")
    if len(set(cited)) != len(cited) or len(set(missing_docs)) != len(missing_docs) or len(set(fraud)) != len(fraud):
        raise InvalidAssessment("duplicate_array_items")
    if not set(fraud) <= FRAUD_INDICATORS:
        raise InvalidAssessment("invalid_fraud_indicator")
    if not isinstance(rationale, str) or not rationale.strip() or len(rationale) > 1000:
        raise InvalidAssessment("invalid_rationale")

    supplied = {primary, *cited}
    if evidence is not None:
        if not isinstance(evidence, Mapping):
            raise InvalidAssessment("invalid_exclusion_evidence")
        evidence_keys = set(evidence)
        if not evidence_keys <= {"clause_id", "excerpt", "explanation"}:
            raise InvalidAssessment("invalid_exclusion_evidence", "unexpected fields")
        if not {"clause_id", "excerpt", "explanation"} <= evidence_keys:
            raise InvalidAssessment("invalid_exclusion_evidence", "missing fields")
        if not all(isinstance(evidence.get(key), str) for key in ("clause_id", "excerpt", "explanation")):
            raise InvalidAssessment("invalid_exclusion_evidence", "fields must be strings")
        if evidence.get("clause_id"):
            supplied.add(evidence["clause_id"].strip())
    disallowed = supplied - allowed_clause_ids
    if disallowed:
        raise InvalidAssessment("citation_not_allowed", ",".join(sorted(disallowed)))

    normalized_evidence = None
    if evidence is not None and any(str(evidence.get(key) or "").strip() for key in evidence):
        normalized_evidence = {
            "clause_id": str(evidence.get("clause_id") or "").strip(),
            "excerpt": str(evidence.get("excerpt") or ""),
            "explanation": str(evidence.get("explanation") or ""),
        }
        if normalized_evidence["clause_id"] and normalized_evidence["clause_id"] not in allowed_clause_ids:
            raise InvalidAssessment("citation_not_allowed", normalized_evidence["clause_id"])

    return {
        "decision": decision,
        "primary_clause": primary,
        "cited_clauses": list(dict.fromkeys([primary, *cited])),
        "missing_documents": missing_docs,
        "fraud_indicators": fraud,
        "rationale": rationale.strip(),
        "exclusion_evidence": normalized_evidence,
    }


def _estimate_tokens(text: str, chars_per_token: int) -> int:
    return max(1, math.ceil(len(text) / max(1, chars_per_token)))


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def assess(
    screened_input: Mapping[str, Any],
    ranked_hits: Sequence[Any],
    budget: AssessmentBudget | Mapping[str, Any] | None = None,
    *,
    provider: ModelProvider | str | None = None,
    config: ModelConfig | Mapping[str, Any] | None = None,
    attempt_marker: str | None = None,
    before_send: Callable[[ModelRequest], Awaitable[None] | None] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Assess screened evidence with at most one bounded provider attempt.

    Returns ``(assessment, usage)``. ``assessment["status"]`` is ``"ok"`` for a
    validated candidate or a terminal failure code. R1 still owns reconciliation,
    settlement and approval; this adapter never performs writes.
    """
    started = time.monotonic()
    cfg = _normalize_config(config)
    b = _normalize_budget(budget)
    screened = _as_mapping(screened_input, "screened_input")
    hits = _normalize_hits(ranked_hits)
    allowed_ids = {hit["clause_id"] for hit in hits}
    corpus_revision = _resolve_corpus_revision(screened, hits, cfg)
    marker = attempt_marker or uuid.uuid4().hex
    model = cfg.model

    provider_name = "offline"
    provider_obj: ModelProvider | None = None
    if isinstance(provider, str):
        provider_name = provider
        if provider_name != "offline":
            if cfg.provider == "offline" or not cfg.api_key:
                provider_name = "offline"
            else:
                provider_obj = OpenAICompatibleProvider(cfg)
    elif provider is not None:
        provider_obj = provider
        provider_name = getattr(provider, "name", "custom") or "custom"
        model = getattr(provider, "model", cfg.model) or cfg.model
    elif cfg.provider != "offline" and cfg.api_key:
        provider_obj = OpenAICompatibleProvider(cfg)
        provider_name = "openai-compatible"

    if provider_name == "offline":
        offline_started = time.monotonic()
        evidence_size = len(_stable_json({"input": screened, "hits": hits}))
        if evidence_size > b.max_context_chars:
            return _failure(
                "budget_exceeded", "context_budget_exceeded", config=cfg,
                corpus_revision=corpus_revision, provider="offline", model="offline-rules",
                attempt_marker=marker, attempts=0, reserved_cost_usd=0.0,
                elapsed_ms=int((time.monotonic() - offline_started) * 1000), usage_status="offline",
                prompt_tokens=0, completion_tokens=0, total_tokens=0, cost_usd=0.0,
            )
        try:
            payload = _offline_payload(screened, hits)
            validated = _validate_assessment(payload, allowed_ids)
        except InvalidAssessment as exc:
            elapsed = int((time.monotonic() - offline_started) * 1000)
            return _failure(
                "invalid_output", exc.code, config=cfg, corpus_revision=corpus_revision,
                provider="offline", model="offline-rules", attempt_marker=marker,
                attempts=0, reserved_cost_usd=0.0, elapsed_ms=elapsed,
                usage_status="offline", prompt_tokens=0, completion_tokens=0,
                total_tokens=0, cost_usd=0.0,
            )
        elapsed = int((time.monotonic() - offline_started) * 1000)
        meta = _metadata(cfg, corpus_revision, "offline", "offline-rules", marker, 0, 0.0)
        assessment = {"status": "ok", **validated, "metadata": meta}
        usage = _usage(
            provider="offline", model="offline-rules", prompt_tokens=0,
            completion_tokens=0, total_tokens=0, cost_usd=0.0, elapsed_ms=elapsed,
            usage_status="offline", meta=meta,
        )
        return assessment, usage

    messages = _build_messages(screened, hits, marker)
    prompt_chars = sum(len(message["content"]) for message in messages)
    estimated_prompt_tokens = _estimate_tokens("".join(message["content"] for message in messages), cfg.chars_per_token)
    elapsed = int((time.monotonic() - started) * 1000)

    def budget_failure(error: str) -> tuple[dict[str, Any], dict[str, Any]]:
        return _failure(
            "budget_exceeded", error, config=cfg, corpus_revision=corpus_revision,
            provider=provider_name, model=model, attempt_marker=marker, attempts=0,
            reserved_cost_usd=None, elapsed_ms=elapsed, usage_status="unknown",
        )

    if prompt_chars > b.max_context_chars:
        return budget_failure("context_budget_exceeded")
    if b.max_prompt_tokens is not None and estimated_prompt_tokens > b.max_prompt_tokens:
        return budget_failure("prompt_token_budget_exceeded")
    if b.max_completion_tokens <= 0:
        return budget_failure("completion_token_budget_exceeded")

    price = _price_for(cfg, model)
    reserved_cost: float | None = None
    if price is not None:
        reserved_cost = round(
            (estimated_prompt_tokens * price[0] + b.max_completion_tokens * price[1]) / 1e6, 6)
    if b.max_cost_usd is not None:
        if reserved_cost is None:
            return budget_failure("price_unknown")
        if reserved_cost > b.max_cost_usd:
            return budget_failure("cost_budget_exceeded")

    request = ModelRequest(
        attempt_marker=marker,
        prompt_id=cfg.prompt_id,
        prompt_template_revision=cfg.prompt_template_revision,
        price_table_revision=cfg.price_table_revision,
        corpus_revision=corpus_revision,
        model=model,
        messages=messages,
        max_completion_tokens=b.max_completion_tokens,
        timeout_seconds=b.timeout_seconds,
    )

    if before_send is not None:
        try:
            await _maybe_await(before_send(request))
        except asyncio.CancelledError:
            raise
        except Exception:
            return _failure(
                "provider_error", "attempt_marker_not_persisted", config=cfg,
                corpus_revision=corpus_revision, provider=provider_name, model=model,
                attempt_marker=marker, attempts=0, reserved_cost_usd=reserved_cost,
                elapsed_ms=int((time.monotonic() - started) * 1000), usage_status="unknown",
            )

    call_started = time.monotonic()
    capture_model_content = model_content_enabled()
    try:
        assert provider_obj is not None
        with model_generation(
            model, messages=request.messages if capture_model_content else None,
        ) as generation:
            response = await asyncio.wait_for(
                provider_obj.complete(request), timeout=b.timeout_seconds,
            )
            prompt_tokens = response.prompt_tokens
            completion_tokens = response.completion_tokens
            total_tokens = response.total_tokens
            if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
                total_tokens = prompt_tokens + completion_tokens
            cost = _cost_usd(cfg, model, prompt_tokens, completion_tokens)
            usage_details = {
                key: value for key, value in (
                    ("input", prompt_tokens), ("output", completion_tokens), ("total", total_tokens),
                )
                if type(value) is int and value >= 0
            }
            if usage_details:
                generation["usage_details"] = usage_details
            if cost is not None and math.isfinite(cost) and cost >= 0:
                generation["cost_details"] = {"total": cost}
            generation["output"] = (
                {"role": "assistant", "content": response.content}
                if capture_model_content else {"status": "completed"}
            )
    except asyncio.CancelledError:
        raise
    except (asyncio.TimeoutError, httpx.TimeoutException):
        elapsed = int((time.monotonic() - call_started) * 1000)
        return _failure(
            "provider_error", "timeout", config=cfg, corpus_revision=corpus_revision,
            provider=provider_name, model=model, attempt_marker=marker, attempts=1,
            reserved_cost_usd=reserved_cost, elapsed_ms=elapsed, usage_status="unknown",
        )
    except ProviderResponseError as exc:
        elapsed = int((time.monotonic() - call_started) * 1000)
        return _failure(
            "provider_error", str(exc) or "provider_error", config=cfg,
            corpus_revision=corpus_revision, provider=provider_name, model=model,
            attempt_marker=marker, attempts=1, reserved_cost_usd=reserved_cost,
            elapsed_ms=elapsed, usage_status="unknown",
        )
    except httpx.HTTPError:
        elapsed = int((time.monotonic() - call_started) * 1000)
        return _failure(
            "provider_error", "provider_unavailable", config=cfg,
            corpus_revision=corpus_revision, provider=provider_name, model=model,
            attempt_marker=marker, attempts=1, reserved_cost_usd=reserved_cost,
            elapsed_ms=elapsed, usage_status="unknown",
        )

    elapsed = int((time.monotonic() - call_started) * 1000)
    measured = prompt_tokens is not None and completion_tokens is not None
    usage_status = "measured" if measured else "unknown"
    meta = _metadata(cfg, corpus_revision, provider_name, model, marker, 1, reserved_cost)

    try:
        payload = json.loads(response.content)
        validated = _validate_assessment(payload, allowed_ids)
    except (json.JSONDecodeError, ValueError):
        return _failure(
            "invalid_output", "malformed_json", config=cfg, corpus_revision=corpus_revision,
            provider=provider_name, model=model, attempt_marker=marker, attempts=1,
            reserved_cost_usd=reserved_cost, elapsed_ms=elapsed, usage_status=usage_status,
            prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
            total_tokens=total_tokens, cost_usd=cost,
        )
    except InvalidAssessment as exc:
        return _failure(
            "invalid_output", exc.code, config=cfg, corpus_revision=corpus_revision,
            provider=provider_name, model=model, attempt_marker=marker, attempts=1,
            reserved_cost_usd=reserved_cost, elapsed_ms=elapsed, usage_status=usage_status,
            prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
            total_tokens=total_tokens, cost_usd=cost,
        )

    assessment = {"status": "ok", **validated, "metadata": meta}
    usage = _usage(
        provider=provider_name, model=model, prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens, total_tokens=total_tokens, cost_usd=cost,
        elapsed_ms=elapsed, usage_status=usage_status, meta=meta,
    )
    return assessment, usage


# ----------------------------- legacy graph helpers -----------------------------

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
    req = __import__("urllib.request", fromlist=["request"]).Request(
        f"{BASE_URL.rstrip('/')}/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {API_KEY}"}, method="POST")
    with __import__("urllib.request", fromlist=["request"]).urlopen(req, timeout=60) as resp:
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
                "fraud_indicators": fraud, "exclusion_evidence": None,
                "rationale": "Multiple fraud indicators present; referred to SIU."}
    if not facts.get("in_policy_period", ev.get("in_policy_period", True)):
        return {"decision": "NOT_COVERED", "primary_clause": "GEN-1.1",
                "cited_clauses": ["GEN-1.1"], "missing_documents": [],
                "fraud_indicators": fraud, "exclusion_evidence": None,
                "rationale": "Incident outside the policy period."}
    excl = facts.get("exclusion_clause") or ev.get("exclusion_clause")
    if excl:
        return {"decision": "NOT_COVERED", "primary_clause": excl,
                "cited_clauses": [excl], "missing_documents": [],
                "fraud_indicators": fraud,
                "exclusion_evidence": {"clause_id": excl, "excerpt": "", "explanation": ""},
                "rationale": "Statement indicates an exclusion applies."}
    claim = ev.get("claim") or {}
    if ((claim.get("product"), claim.get("claim_type")) == ("TRAVEL", "baggage_delay")
            and (ev.get("facts") or {}).get("baggage_delay_hours") is not None
            and ev["facts"]["baggage_delay_hours"] < 12):
        return {"decision": "NOT_COVERED", "primary_clause": "TRAVEL-2.2",
                "cited_clauses": ["TRAVEL-2.2"], "missing_documents": [],
                "fraud_indicators": fraud, "exclusion_evidence": None,
                "rationale": "Baggage delay under 12 hours; fixed benefit not payable."}
    missing = facts.get("missing_documents") or ev.get("missing_documents") or []
    if missing:
        return {"decision": "NEEDS_INFO", "primary_clause": "GEN-2.1",
                "cited_clauses": ["GEN-2.1"], "missing_documents": missing,
                "fraud_indicators": fraud, "exclusion_evidence": None,
                "rationale": "Required documents are missing."}
    return {"decision": "COVERED",
            "primary_clause": facts.get("cover_clause") or ev.get("cover_clause", ""),
            "cited_clauses": [facts.get("cover_clause") or ev.get("cover_clause", "")],
            "missing_documents": [], "fraud_indicators": fraud,
            "exclusion_evidence": None,
            "rationale": "No exclusion or missing document; claim is covered."}
