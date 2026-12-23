"""Privacy-minimized Langfuse tracing and evaluation scores."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Literal, Protocol, cast

from langfuse import get_client

_graph_interrupt: type[Exception]
try:
    from langgraph.errors import GraphInterrupt
    _graph_interrupt = GraphInterrupt
except ImportError:  # the MCP image does not install langgraph; interrupts cannot occur there
    class _UnavailableGraphInterrupt(Exception):
        pass

    _graph_interrupt = _UnavailableGraphInterrupt

logger = logging.getLogger(__name__)

RunStatus = Literal["completed", "awaiting_approval", "stopped", "failed"]
RetrievalMode = Literal["hybrid", "bm25", "legacy_bm25"]


class Observation(Protocol):
    def start_observation(
        self,
        *,
        name: str,
        as_type: Literal["span", "generation"],
        metadata: dict[str, str],
        model: str | None = None,
        input: dict[str, str] | list[dict[str, str]] | None = None,
    ) -> Observation: ...

    def update(
        self,
        *,
        output: Any | None = None,
        metadata: Any | None = None,
        level: Literal["DEFAULT", "ERROR"] | None = None,
        status_message: str | None = None,
        usage_details: dict[str, int] | None = None,
        cost_details: dict[str, float] | None = None,
    ) -> object: ...

    def end(self) -> None: ...


class TraceClient(Protocol):
    def start_observation(
        self,
        *,
        trace_context: dict[str, str],
        name: str,
        as_type: Literal["span", "generation"],
        metadata: dict[str, str],
        model: str | None = None,
        input: dict[str, str] | None = None,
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

    @contextmanager
    def activate(self) -> Iterator[None]:
        token = _run_observation.set(self._observation)
        try:
            yield
        finally:
            _run_observation.reset(token)

    def finish(
        self,
        *,
        status: RunStatus,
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
                output={"status": status, "usage_status": usage_status},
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
_run_observation: ContextVar[Observation | None] = ContextVar("run_observation", default=None)


def _model_label(model: str) -> str:
    return model if re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", model) else "configured"


@contextmanager
def _observation(
    *,
    name: str,
    metadata: dict[str, str],
    model: str | None = None,
    trace_id: str | None = None,
    input: dict[str, str] | list[dict[str, str]] | None = None,
) -> Iterator[dict[str, Any]]:
    observation: Observation | None = None
    try:
        if trace_id is not None:
            if (client := _configured_client()) is not None:
                observation = client.start_observation(
                    name=name, as_type="span", trace_context={"trace_id": trace_id},
                    metadata=metadata,
                )
        elif (parent := _run_observation.get()) is not None:
            if model is None:
                observation = parent.start_observation(
                    name=name, as_type="span", metadata=metadata, input=input,
                )
            else:
                observation = parent.start_observation(
                    name=name, as_type="generation", metadata=metadata, model=_model_label(model),
                    input=input,
                )
    except Exception as exc:
        _report_export_error("start observation", exc)
    updates: dict[str, Any] = {}
    token = _run_observation.set(observation) if observation is not None else None
    try:
        yield updates
    except _graph_interrupt:
        updates["output"] = {"status": "awaiting_approval"}
        raise
    except asyncio.CancelledError:
        updates["output"] = {"status": "stopped"}
        raise
    except BaseException:
        updates.update(output={"status": "failed"}, level="ERROR", status_message="operation_failed")
        raise
    finally:
        if token is not None:
            _run_observation.reset(token)
        if observation is not None:
            try:
                if updates:
                    observation.update(**updates)
            except Exception as exc:
                _report_export_error("update observation", exc)
            finally:
                try:
                    observation.end()
                except Exception as exc:
                    _report_export_error("end observation", exc)


def triage_stage(name: str):
    return _observation(name=name, metadata={}, input={"stage": name})


def retrieval_span(*, ranking: RetrievalMode):
    return _observation(name="retrieve_clauses", metadata={}, input={"ranking": ranking})


def assessment_span(*, offline: bool):
    return _observation(
        name="llm.assessment", metadata={}, input={"mode": "offline" if offline else "live"},
    )


def model_generation(model: str, *, messages: list[dict[str, str]] | None = None):
    return _observation(
        name="llm.provider.complete", model=model,
        metadata={"provider_attempted": "true"},
        input=messages if messages is not None else {"model": _model_label(model)},
    )


def triage_redis_span(
    thread_id: str,
    operation: Literal["publish", "pickup", "ack"],
    *,
    source: Literal["read", "reclaim"] | None = None,
):
    metadata = {"workflow": "triage"}
    if source is not None:
        metadata["delivery_source"] = source
    return _observation(
        trace_id=trace_id_for_run(thread_id), name=f"triage.redis.{operation}", metadata=metadata,
    )


def payout_span(
    action_id: str,
    lease_epoch: int,
    operation: Literal["publish", "pickup", "ack", "direct"],
    *,
    source: Literal["read", "reclaim"] | None = None,
):
    trace_id = hashlib.sha256(
        f"claimsense-payout:{action_id}:{lease_epoch}".encode()
    ).hexdigest()[:32]
    metadata = {"workflow": "payout_dispatch"}
    if source is not None:
        metadata["delivery_source"] = source
    name = "payout.direct" if operation == "direct" else f"payout.redis.{operation}"
    return _observation(trace_id=trace_id, name=name, metadata=metadata)


def _report_export_error(operation: str, exc: Exception) -> None:
    global _instrumentation_errors
    _instrumentation_errors += 1
    logger.warning("Langfuse %s failed (%s)", operation, type(exc).__name__)


def is_enabled() -> bool:
    return os.environ.get("LANGFUSE_ENABLED", "false").strip().lower() == "true"


def model_content_enabled() -> bool:
    return (
        is_enabled()
        and os.environ.get("LANGFUSE_CAPTURE_MODEL_CONTENT", "false").strip().lower() == "true"
    )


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
    model = _model_label(os.environ.get("LLM_MODEL", "gpt-4o-mini"))
    try:
        observation = client.start_observation(
            name="claimsense-triage",
            as_type="span",
            trace_context={"trace_id": trace_id},
            input={"workflow": "claim_triage", "mode": mode},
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
