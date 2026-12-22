"""Privacy-minimized Langfuse tracing and evaluation scores."""
from __future__ import annotations

import hashlib
import logging
import math
import os
import re
from collections.abc import Mapping
from typing import Any, Literal, Protocol, cast

from langfuse import get_client

logger = logging.getLogger(__name__)


class Observation(Protocol):
    def update(
        self,
        *,
        output: Any | None = None,
        metadata: Any | None = None,
        level: Literal["DEFAULT", "ERROR"] | None = None,
        status_message: str | None = None,
    ) -> object: ...

    def end(self) -> None: ...


class TraceClient(Protocol):
    def start_observation(
        self,
        *,
        trace_context: dict[str, str],
        name: str,
        as_type: Literal["span"],
        metadata: dict[str, str],
    ) -> Observation: ...

    def create_score(
        self,
        *,
        name: str,
        value: float,
        trace_id: str,
        data_type: Literal["BOOLEAN"],
    ) -> None: ...

    def flush(self) -> None: ...


class RunTrace:
    def __init__(self, observation: Observation | None, trace_id: str | None):
        self._observation = observation
        self.trace_id = trace_id
        self._ended = False

    def finish(
        self,
        *,
        status: Literal["completed", "stopped", "failed"],
        latency_ms: int | None = None,
        tokens: int | None = None,
        cost_usd: float | None = None,
        usage_status: Literal["offline", "measured", "unknown"] = "unknown",
    ) -> None:
        if self._observation is None or self._ended:
            return

        metadata: dict[str, str | int | float] = {
            "run_status": status,
            "usage_status": usage_status,
        }
        if type(latency_ms) is int and latency_ms >= 0:
            metadata["latency_ms"] = latency_ms
        if type(tokens) is int and tokens >= 0:
            metadata["tokens"] = tokens
        if isinstance(cost_usd, (int, float)) and math.isfinite(cost_usd) and cost_usd >= 0:
            metadata["cost_usd"] = round(float(cost_usd), 8)

        try:
            self._observation.update(
                output={"status": status},
                metadata=metadata,
                level="ERROR" if status == "failed" else "DEFAULT",
                status_message="triage_failed" if status == "failed" else None,
            )
        except Exception as exc:
            _report_export_error("finish trace", exc)
        finally:
            try:
                self._observation.end()
            except Exception as exc:
                _report_export_error("end trace", exc)
            self._ended = True


_instrumentation_errors = 0
_configuration_error_reported = False


def _report_export_error(operation: str, exc: Exception) -> None:
    global _instrumentation_errors
    _instrumentation_errors += 1
    logger.warning("Langfuse %s failed (%s)", operation, type(exc).__name__)


def is_enabled() -> bool:
    return os.environ.get("LANGFUSE_ENABLED", "false").strip().lower() == "true"


def _configured_client() -> TraceClient | None:
    global _configuration_error_reported, _instrumentation_errors
    if not is_enabled():
        return None

    missing = [
        key for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")
        if not os.environ.get(key)
    ]
    if missing:
        if not _configuration_error_reported:
            logger.error("Langfuse enabled without required configuration: %s", ", ".join(missing))
            _configuration_error_reported = True
            _instrumentation_errors += 1
        return None

    try:
        return cast(TraceClient, get_client())
    except Exception as exc:
        _report_export_error("client initialization", exc)
        return None


def trace_id_for_run(run_id: str) -> str:
    """Derive a stable opaque Langfuse ID without exporting the application run ID."""
    return hashlib.sha256(f"claimsense-triage:{run_id}".encode()).hexdigest()[:32]


def start_run_trace(run_id: str, *, mode: Literal["interactive", "assessment"]) -> RunTrace:
    client = _configured_client()
    if client is None:
        return RunTrace(None, None)

    trace_id = trace_id_for_run(run_id)
    model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
    if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", model):
        model = "configured"
    try:
        observation = client.start_observation(
            name="claimsense-triage",
            as_type="span",
            trace_context={"trace_id": trace_id},
            metadata={
                "workflow": "claim_triage",
                "mode": mode,
                "model": model,
            },
        )
    except Exception as exc:
        _report_export_error("start trace", exc)
        return RunTrace(None, None)
    return RunTrace(observation, trace_id)


def emit_evaluation_scores(run_id: str, scores: Mapping[str, object]) -> None:
    client = _configured_client()
    if client is None:
        return

    trace_id = trace_id_for_run(run_id)
    allowed_scores = {
        "decision_correct",
        "response_valid",
        "primary_clause_correct",
        "citation_valid",
        "payout_correct",
        "missing_docs_match",
    }
    try:
        for name in sorted(allowed_scores):
            value = scores.get(name)
            if type(value) is bool:
                client.create_score(
                    name=f"eval_{name}",
                    value=float(value),
                    trace_id=trace_id,
                    data_type="BOOLEAN",
                )
    except Exception as exc:
        _report_export_error("evaluation score export", exc)


def flush_traces() -> None:
    client = _configured_client()
    if client is None:
        return
    try:
        client.flush()
    except Exception as exc:
        _report_export_error("flush", exc)


def instrumentation_error_count() -> int:
    return _instrumentation_errors
