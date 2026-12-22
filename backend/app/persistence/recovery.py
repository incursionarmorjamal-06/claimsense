"""Restart reconciliation for durable triage runs."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, Protocol
from uuid import uuid4

import psycopg

from backend.app.agent.graph import AgentState
from backend.app.guards.guardrails import screen_claimant_text
from backend.app.persistence.runs import (
    Event,
    Run,
    RunLeaseConflict,
    RunStore,
    StaleRunLease,
)

RecoveryAction = Literal[
    "start", "resume", "awaiting_approval", "completed", "halted", "rejected", "quarantined"
]


class CheckpointTask(Protocol):
    interrupts: Sequence[Any]


class CheckpointSnapshot(Protocol):
    values: dict[str, Any]
    next: tuple[str, ...]
    tasks: Sequence[CheckpointTask]


class RecoverableGraph(Protocol):
    async def aget_state(
        self, config: dict[str, dict[str, str]]
    ) -> CheckpointSnapshot | None: ...


@dataclass(frozen=True)
class RecoveryResult:
    run: Run
    worker_id: str
    action: RecoveryAction
    snapshot: CheckpointSnapshot | None = None
    event: Event | None = None


def _checkpoint_issue(run: Run, snapshot: CheckpointSnapshot) -> str | None:
    values = snapshot.values
    if not isinstance(values, dict):
        return "checkpoint_schema_mismatch"
    if not values:
        return None if not snapshot.next else "checkpoint_schema_mismatch"
    if values.get("claim_id") != run.claim_id:
        return "checkpoint_claim_mismatch"
    if values.get("thread_id") != run.thread_id:
        return "checkpoint_thread_mismatch"
    if set(values) - AgentState.__annotations__.keys():
        return "checkpoint_schema_mismatch"

    claim = values.get("claim")
    policy = values.get("policy")
    if claim is not None:
        if not isinstance(claim, dict) or claim.get("claim_version") != run.claim_version:
            return "checkpoint_schema_mismatch"
        if "customer_id" in claim or "policy_number" in claim:
            return "checkpoint_contains_unscreened_evidence"
        if "claimant_statement" in claim:
            statement = claim["claimant_statement"]
            if (
                not isinstance(statement, str)
                or screen_claimant_text(statement).text != statement
            ):
                return "checkpoint_contains_unscreened_evidence"
    if policy is not None:
        if not isinstance(policy, dict):
            return "checkpoint_schema_mismatch"
        if "customer_id" in policy or "policy_number" in policy:
            return "checkpoint_contains_unscreened_evidence"
    history = values.get("history")
    if history is not None and (
        not isinstance(history, list)
        or any(not isinstance(item, dict) or set(item) != {"date"} for item in history)
    ):
        return "checkpoint_contains_unscreened_evidence"
    return None


def _reconcile_outcome(store: RunStore, run: Run, worker_id: str) -> Event | None:
    with psycopg.connect(store.dsn) as conn:
        with conn.transaction():
            return store.reconcile_outcome(
                conn,
                run.claim_id,
                run.run_id,
                worker_id=worker_id,
                lease_epoch=run.lease_epoch,
            )


def _quarantine(
    store: RunStore, run: Run, worker_id: str, reason: str
) -> None:
    with psycopg.connect(store.dsn) as conn:
        with conn.transaction():
            store.quarantine_checkpoint(
                conn,
                run.claim_id,
                run.run_id,
                run.thread_id,
                reason,
                worker_id=worker_id,
                lease_epoch=run.lease_epoch,
            )


def _set_run_status(store: RunStore, run: Run, worker_id: str, status: str) -> None:
    with psycopg.connect(store.dsn) as conn:
        with conn.transaction():
            store.set_status(
                conn,
                run.claim_id,
                run.run_id,
                status,
                worker_id=worker_id,
                lease_epoch=run.lease_epoch,
            )


async def _recover_run(
    store: RunStore,
    graph: RecoverableGraph,
    run: Run,
    worker_id: str,
    lease_seconds: int,
) -> RecoveryResult:
    event = await asyncio.to_thread(_reconcile_outcome, store, run, worker_id)
    if event is not None:
        finished = replace(run, status="completed", lease_owner=None, lease_until=None)
        return RecoveryResult(finished, worker_id, "completed", event=event)

    config = {"configurable": {"thread_id": run.thread_id}}
    snapshot = await graph.aget_state(config)
    if snapshot is not None:
        issue = _checkpoint_issue(run, snapshot)
        if issue is not None:
            await asyncio.to_thread(_quarantine, store, run, worker_id, issue)
            halted = replace(run, status="halted", lease_owner=None, lease_until=None)
            return RecoveryResult(halted, worker_id, "quarantined")

    if snapshot and snapshot.next and any(task.interrupts for task in snapshot.tasks):
        await asyncio.to_thread(_set_run_status, store, run, worker_id, "awaiting_approval")
        paused = replace(
            run, status="awaiting_approval", lease_owner=None, lease_until=None
        )
        return RecoveryResult(paused, worker_id, "awaiting_approval", snapshot)

    if snapshot is None or not snapshot.values or snapshot.next:
        lease_until = await asyncio.to_thread(
            store.renew, run.run_id, worker_id, run.lease_epoch, lease_seconds=lease_seconds
        )
        action: Literal["start", "resume"] = (
            "resume" if snapshot and snapshot.values else "start"
        )
        return RecoveryResult(
            replace(run, lease_until=lease_until), worker_id, action, snapshot
        )

    status: Literal["completed", "halted", "rejected"] = "completed"
    stop_reason = snapshot.values.get("stop_reason")
    if stop_reason:
        status = "rejected" if stop_reason == "rejected_by_handler" else "halted"
    await asyncio.to_thread(_set_run_status, store, run, worker_id, status)
    finished = replace(run, status=status, lease_owner=None, lease_until=None)
    return RecoveryResult(finished, worker_id, status, snapshot)


async def recover_expired_runs(
    store: RunStore,
    graph: RecoverableGraph,
    *,
    lease_seconds: int = 60,
) -> list[RecoveryResult]:
    """Reconcile expired runs before inspecting their LangGraph checkpoints."""
    candidates = await asyncio.to_thread(store.recoverable_runs)
    results: list[RecoveryResult] = []
    for candidate in candidates:
        worker_id = uuid4().hex
        try:
            run = await asyncio.to_thread(
                store.acquire,
                candidate.run_id,
                worker_id,
                lease_seconds=lease_seconds,
            )
            result = await _recover_run(store, graph, run, worker_id, lease_seconds)
        except (RunLeaseConflict, StaleRunLease):
            continue
        results.append(result)
    return results
