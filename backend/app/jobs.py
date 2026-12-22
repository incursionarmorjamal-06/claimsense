"""Postgres-backed queue for dedicated agent-worker execution."""
from __future__ import annotations

import os
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

TERMINAL_EVENTS = frozenset({"done", "error", "approval_required"})


def execution_mode() -> str:
    mode = os.environ.get("AGENT_EXECUTION", "inline").strip().lower()
    return "queue" if mode == "queue" else "inline"


async def _connect() -> AsyncConnection:
    return await AsyncConnection.connect(os.environ["DATABASE_URL"])


async def enqueue(thread_id: str, kind: str, payload: dict[str, Any]) -> None:
    async with await _connect() as db:
        await db.execute(
            """INSERT INTO triage_jobs (thread_id, kind, payload)
               VALUES (%s, %s, %s)""",
            (thread_id, kind, Jsonb(payload)),
        )


async def has_active(thread_id: str) -> bool:
    async with await _connect() as db:
        row = await (await db.execute(
            """SELECT 1 FROM triage_jobs
               WHERE thread_id=%s AND status IN ('pending', 'leased') LIMIT 1""",
            (thread_id,),
        )).fetchone()
    return row is not None


async def request_cancel(thread_id: str) -> None:
    async with await _connect() as db:
        await db.execute(
            "UPDATE triage_starts SET cancel_requested=true WHERE thread_id=%s",
            (thread_id,),
        )


async def clear_cancel(thread_id: str) -> None:
    async with await _connect() as db:
        await db.execute(
            "UPDATE triage_starts SET cancel_requested=false WHERE thread_id=%s",
            (thread_id,),
        )


async def claim_id_for(thread_id: str) -> str | None:
    async with await _connect() as db:
        row = await (await db.execute(
            "SELECT claim_id FROM triage_starts WHERE thread_id=%s",
            (thread_id,),
        )).fetchone()
    return str(row[0]) if row is not None else None


async def claim_next(worker_id: str, lease_seconds: int = 300) -> dict[str, Any] | None:
    async with await _connect() as db:
        async with db.transaction():
            row = await (await db.execute(
                """SELECT job_id, thread_id, kind, payload
                   FROM triage_jobs
                   WHERE status = 'pending'
                      OR (status = 'leased' AND lease_until < clock_timestamp())
                   ORDER BY job_id
                   FOR UPDATE SKIP LOCKED
                   LIMIT 1""",
            )).fetchone()
            if row is None:
                return None
            job_id = row[0]
            claimed = await (await db.execute(
                """UPDATE triage_jobs
                      SET status='leased', lease_owner=%s,
                          lease_until=clock_timestamp() + (%s * interval '1 second'),
                          attempts=attempts+1, updated_at=clock_timestamp()
                    WHERE job_id=%s
                   RETURNING job_id, thread_id, kind, payload""",
                (worker_id, lease_seconds, job_id),
            )).fetchone()
    if claimed is None:
        return None
    return {"job_id": claimed[0], "thread_id": claimed[1],
            "kind": claimed[2], "payload": claimed[3]}


async def tick(job_id: int, worker_id: str, thread_id: str,
               lease_seconds: int = 300) -> str:
    """Renew the job lease and report cancellation. Returns ok/cancel/lost.

    A cancel request is consumed once so a later resume job on the same thread
    is not halted by a stale flag.
    """
    async with await _connect() as db:
        async with db.transaction():
            renewed = await (await db.execute(
                """UPDATE triage_jobs
                      SET lease_until=clock_timestamp() + (%s * interval '1 second'),
                          updated_at=clock_timestamp()
                    WHERE job_id=%s AND lease_owner=%s AND status='leased'
                   RETURNING job_id""",
                (lease_seconds, job_id, worker_id),
            )).fetchone()
            if renewed is None:
                return "lost"
            row = await (await db.execute(
                "SELECT cancel_requested FROM triage_starts WHERE thread_id=%s",
                (thread_id,),
            )).fetchone()
            if row is not None and row[0]:
                await db.execute(
                    "UPDATE triage_starts SET cancel_requested=false WHERE thread_id=%s",
                    (thread_id,),
                )
                return "cancel"
    return "ok"


async def complete(job_id: int, worker_id: str) -> None:
    async with await _connect() as db:
        await db.execute(
            """UPDATE triage_jobs
                  SET status='done', lease_owner=NULL, lease_until=NULL,
                      updated_at=clock_timestamp()
                WHERE job_id=%s AND lease_owner=%s AND status='leased'""",
            (job_id, worker_id),
        )


async def fail(job_id: int, worker_id: str, error: str) -> None:
    async with await _connect() as db:
        await db.execute(
            """UPDATE triage_jobs
                  SET status='failed', lease_owner=NULL, lease_until=NULL,
                      last_error=%s, updated_at=clock_timestamp()
                WHERE job_id=%s AND lease_owner=%s AND status='leased'""",
            (error[:500], job_id, worker_id),
        )
