"""Dedicated LangGraph run worker.

Claims rows from ``triage_jobs`` and executes the agent graph outside the API
process. Run events are published to ``triage_events`` by the shared execution
path, so API replicas keep serving SSE replay unchanged. Set
``AGENT_EXECUTION=queue`` on the API for this worker to receive runs; the
default ``inline`` mode keeps execution inside the API process.
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket
from pathlib import Path
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command

from backend.app import jobs
from backend.app.agent.graph import build_graph
from backend.app.persistence.checkpointer import postgres_checkpointer
from backend.app.persistence.runtime import production_mode
from backend.app.routes import triage

logger = logging.getLogger(__name__)

HEARTBEAT_PATH = Path(os.environ.get(
    "AGENT_WORKER_HEARTBEAT", "/tmp/claimsense-agent-worker-heartbeat"))
POLL_SECONDS = float(os.environ.get("AGENT_POLL_SECONDS", "0.25"))
LEASE_SECONDS = int(os.environ.get("AGENT_JOB_LEASE_SECONDS", "300"))


async def _initial_for(graph, job: dict[str, Any]):
    payload = job["payload"]
    if payload.get("resume") is not None:
        return Command(resume=payload["resume"])
    # Start and continue jobs resume from the last checkpoint when a previous
    # attempt already advanced the graph; otherwise they run fresh input.
    config = {"configurable": {"thread_id": job["thread_id"]}}
    snapshot = await graph.aget_state(config)
    if snapshot is not None and snapshot.values:
        return None
    if payload.get("input") is not None:
        return payload["input"]
    raise RuntimeError("agent job payload has no runnable input")


async def _run_job(graph, job: dict[str, Any], worker_id: str) -> str:
    thread_id = job["thread_id"]
    initial = await _initial_for(graph, job)
    claim_id = await jobs.claim_id_for(thread_id)

    async def tick() -> str:
        return await jobs.tick(
            job["job_id"], worker_id, thread_id, lease_seconds=LEASE_SECONDS)

    # A run cancelled while its job waited in the queue halts before spending
    # model calls; the same check runs between node updates inside _execute.
    if await tick() == "cancel":
        await triage._publish(
            thread_id, "done",
            triage._halted_done_payload(claim_id or "", thread_id))
        return "cancelled"
    return await triage._execute(
        graph, thread_id, initial, tick=tick, claim_id=claim_id)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    dsn = os.environ["DATABASE_URL"]
    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    if production_mode():
        checkpoint_context = postgres_checkpointer(dsn)
    else:
        checkpoint_context = AsyncPostgresSaver.from_conn_string(dsn)
    async with checkpoint_context as saver:
        if not production_mode():
            await saver.setup()
        graph = build_graph(checkpointer=saver)
        logger.info("agent worker %s ready", worker_id)
        while True:
            try:
                HEARTBEAT_PATH.touch()
            except OSError:
                pass
            try:
                job = await jobs.claim_next(worker_id, lease_seconds=LEASE_SECONDS)
            except Exception:
                logger.exception("agent job claim failed")
                await asyncio.sleep(POLL_SECONDS)
                continue
            if job is None:
                await asyncio.sleep(POLL_SECONDS)
                continue
            logger.info("claimed agent job %s (%s) for %s",
                        job["job_id"], job["kind"], job["thread_id"])
            try:
                verdict = await _run_job(graph, job, worker_id)
            except Exception as exc:
                logger.exception("agent job %s failed", job["job_id"])
                try:
                    await jobs.fail(job["job_id"], worker_id, type(exc).__name__)
                    await triage._publish(
                        job["thread_id"], "error",
                        {"thread_id": job["thread_id"], "message": "triage failed"})
                except Exception:
                    logger.exception("agent job %s failure could not be recorded",
                                     job["job_id"])
                continue
            if verdict != "lease_lost":
                await jobs.complete(job["job_id"], worker_id)
            logger.info("agent job %s finished (%s)", job["job_id"], verdict)


if __name__ == "__main__":
    asyncio.run(main())
