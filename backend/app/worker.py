"""Execute durable triage jobs delivered over Redis Streams."""
from __future__ import annotations

import asyncio
import logging
import os
import socket
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from redis.asyncio import Redis

from backend.app import auto_triage, jobs
from backend.app.agent.graph import build_graph
from backend.app.observability import triage_redis_span
from backend.app.persistence.checkpointer import postgres_checkpointer
from backend.app.persistence.runtime import production_mode
from backend.app.routes import triage
from backend.app.triage_stream import TriageStream

logger = logging.getLogger(__name__)

HEARTBEAT_PATH = Path(os.environ.get(
    "AGENT_WORKER_HEARTBEAT", "/tmp/claimsense-agent-worker-heartbeat"))
POLL_SECONDS = float(os.environ.get("AGENT_POLL_SECONDS", "0.25"))
LEASE_SECONDS = max(3, int(os.environ.get("AGENT_JOB_LEASE_SECONDS", "300")))
REPUBLISH_SECONDS = 30
MAX_ATTEMPTS = 3


def _heartbeat() -> None:
    try:
        HEARTBEAT_PATH.touch()
    except OSError:
        pass


async def _initial_for(graph, job: dict[str, Any]) -> tuple[dict | Command | None, bool]:
    payload = job["payload"]
    config = {"configurable": {"thread_id": job["thread_id"]}}
    snapshot = await graph.aget_state(config)
    if snapshot is None or not snapshot.values:
        if payload.get("input") is not None:
            return payload["input"], False
        raise RuntimeError("resume checkpoint unavailable")

    paused = any(task.interrupts for task in snapshot.tasks)
    resume = payload.get("resume")
    expected = job["resume_checkpoint"]
    checkpoint = snapshot.config["configurable"].get("checkpoint_id")
    if resume is not None:
        if paused and snapshot.next == ("approval_gate",) and checkpoint == expected:
            return Command(resume=resume), False
        if expected is None and paused and snapshot.next == ("approval_gate",):
            # Legacy jobs have versions but no checkpoint ID. Resolve their
            # target through the proposal journal before applying the decision.
            version = await triage._proposal_for_checkpoint(job["thread_id"], checkpoint)
            if version and version[0] == resume.get("proposal_version"):
                return Command(resume=resume), False
    return None, paused or not snapshot.next


async def _finish(job: dict, worker_id: str, events: list[tuple[str, dict]],
                  error: str | None = None) -> None:
    async with await jobs._connect() as db:
        thread_id = await jobs.finish(db, job["job_id"], worker_id, error)
        await triage._write_events(db, thread_id, events)


async def _run_job(graph, job: dict[str, Any], worker_id: str, lock) -> None:
    thread_id = job["thread_id"]
    claim_id = await jobs.claim_id_for(thread_id)

    async def tick() -> str:
        await lock.execute("SELECT 1")
        _heartbeat()
        return await jobs.tick(
            job["job_id"], worker_id, thread_id, LEASE_SECONDS, consume_cancel=False,
        )

    async def finish(events: list[tuple[str, dict]]) -> None:
        await lock.execute("SELECT 1")
        await _finish(job, worker_id, events)

    async def execute() -> None:
        initial, checkpoint_only = await _initial_for(graph, job)
        if await tick() == "cancel":
            await finish([("done", triage._halted_done_payload(claim_id or "", thread_id))])
            return
        if isinstance(initial, dict) and not await auto_triage.can_start(lock, thread_id):
            halted = triage._halted_done_payload(claim_id or "", thread_id)
            halted["stop_reason"] = "auto_triage_ineligible"
            await finish([("done", halted)])
            return
        verdict = await triage._execute(
            graph, thread_id, initial, tick=tick, claim_id=claim_id, finish=finish,
            checkpoint_only=checkpoint_only,
        )
        if verdict == "lease_lost":
            raise RuntimeError("agent job lease lost")

    async def renew() -> None:
        while True:
            await asyncio.sleep(min(10, LEASE_SECONDS / 3))
            if await tick() == "lost":
                raise RuntimeError("agent job lease lost")

    execution = asyncio.create_task(execute())
    renewal = asyncio.create_task(renew())
    try:
        done, _ = await asyncio.wait((execution, renewal), return_when=asyncio.FIRST_COMPLETED)
        if execution in done:
            await execution
        else:
            await renewal
    finally:
        for task in (execution, renewal):
            if not task.done():
                task.cancel()
        await asyncio.gather(execution, renewal, return_exceptions=True)


async def _handle(
    graph, worker_id: str, job_id: int, *, thread_id: str | None = None,
    pickup_source: Literal["read", "reclaim"] | None = None,
) -> bool:
    # Closing this separate session releases the advisory lock on any exit.
    # Autocommit keeps the session from holding an idle transaction.
    async with await jobs._connect() as lock:
        await lock.set_autocommit(True)
        pickup = (triage_redis_span(thread_id, "pickup", source=pickup_source)
                  if thread_id is not None else nullcontext())
        with pickup:
            state = await jobs.try_lock_thread(lock, job_id)
            if state != "locked":
                return state == "settled"
            job = await jobs.claim_next(worker_id, LEASE_SECONDS, job_id=job_id)
        if job is None:
            return False
        try:
            if job["attempts"] > MAX_ATTEMPTS:
                raise RuntimeError("agent job attempts exhausted")
            await _run_job(graph, job, worker_id, lock)
        except Exception as exc:
            logger.warning("agent job %s failed (%s)", job_id, type(exc).__name__)
            await lock.execute("SELECT 1")
            if job["attempts"] < MAX_ATTEMPTS:
                await jobs.retry(job_id, worker_id, type(exc).__name__)
                return False
            await _finish(
                job, worker_id,
                [("error", {"thread_id": job["thread_id"], "message": "triage failed"})],
                type(exc).__name__,
            )
        return True


async def _relay(stream: TriageStream) -> None:
    while True:
        try:
            await stream.ensure_group()
            await jobs.dispatch_batch(stream.publish, retry_seconds=REPUBLISH_SECONDS)
        except Exception as exc:
            logger.warning("triage relay unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(2)
        else:
            await asyncio.sleep(POLL_SECONDS)


async def _schedule() -> None:
    while True:
        try:
            await auto_triage.schedule()
        except Exception as exc:
            logger.warning("auto-triage scheduler unavailable (%s)", type(exc).__name__)
        await asyncio.sleep(2)


async def _consume(graph, stream: TriageStream, worker_id: str) -> None:
    while True:
        _heartbeat()
        try:
            await stream.ensure_group()
            async for message_id, job_id, source in stream.deliver(LEASE_SECONDS * 1000):
                if job_id is None:
                    await stream.acknowledge(message_id)
                    continue
                async with await jobs._connect() as db:
                    row = await (await db.execute(
                        "SELECT thread_id FROM triage_jobs WHERE job_id=%s", (job_id,),
                    )).fetchone()
                if row is None:
                    await stream.acknowledge(message_id)
                elif await _handle(graph, worker_id, job_id, thread_id=row[0], pickup_source=source):
                    with triage_redis_span(row[0], "ack", source=source):
                        await stream.acknowledge(message_id)
        except Exception as exc:
            logger.warning("triage consumer unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(2)


async def _poll_postgres(graph, worker_id: str) -> None:
    """Rollback path for draining durable intents after Redis workers stop."""
    while True:
        _heartbeat()
        try:
            # Discover a candidate without leasing it. _handle takes the thread
            # lock first and uses the same completion path as Redis delivery.
            async with await jobs._connect() as db:
                row = await (await db.execute(
                    """SELECT job_id FROM triage_jobs WHERE status='pending'
                       OR (status='leased' AND lease_until <= clock_timestamp())
                       ORDER BY job_id LIMIT 1"""
                )).fetchone()
            if row is not None and await _handle(graph, worker_id, row[0]):
                continue
        except Exception as exc:
            logger.warning("triage PostgreSQL worker unavailable (%s)", type(exc).__name__)
        await asyncio.sleep(POLL_SECONDS)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    dsn = os.environ["DATABASE_URL"]
    worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:8]}"
    if production_mode():
        checkpoint_context = postgres_checkpointer(dsn)
    else:
        checkpoint_context = AsyncPostgresSaver.from_conn_string(dsn)
    async with checkpoint_context as saver:
        if not production_mode():
            await saver.setup()
        graph = build_graph(checkpointer=saver, reserve_assessment=jobs.reserve_assessment)
        redis_url = os.environ.get("AGENT_REDIS_URL")
        if not redis_url:
            async with asyncio.TaskGroup() as group:
                group.create_task(_schedule())
                for slot in range(auto_triage.CONCURRENCY):
                    group.create_task(_poll_postgres(graph, f"{worker_id}-{slot}"))
            return
        async with Redis.from_url(redis_url, decode_responses=True,
                                  socket_connect_timeout=2, socket_timeout=3) as redis:
            async with asyncio.TaskGroup() as group:
                group.create_task(_schedule())
                group.create_task(_relay(TriageStream(redis, worker_id)))
                for slot in range(auto_triage.CONCURRENCY):
                    consumer = f"{worker_id}-{slot}"
                    group.create_task(_consume(graph, TriageStream(redis, consumer), consumer))


if __name__ == "__main__":
    asyncio.run(main())
