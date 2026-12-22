"""Postgres-backed queue for dedicated agent-worker execution."""
from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from backend.app.observability import triage_redis_span

INSERT_JOB = """INSERT INTO triage_jobs (thread_id, kind, payload, resume_checkpoint)
                VALUES (%s, %s, %s, %s)"""

TERMINAL_EVENTS = frozenset({"done", "error", "approval_required"})


def execution_mode() -> str:
    mode = os.environ.get("AGENT_EXECUTION", "inline").strip().lower()
    return "queue" if mode == "queue" else "inline"


async def _connect() -> AsyncConnection:
    return await AsyncConnection.connect(os.environ["DATABASE_URL"])


async def enqueue(thread_id: str, kind: str, payload: dict[str, Any], *,
                  db: AsyncConnection | None = None,
                  checkpoint: str | None = None) -> None:
    if db is None:
        async with await _connect() as conn:
            await enqueue(thread_id, kind, payload, db=conn, checkpoint=checkpoint)
        return
    await db.execute(INSERT_JOB, (thread_id, kind, Jsonb(payload), checkpoint))


async def resume_exists(thread_id: str, checkpoint: str, resume: dict) -> bool:
    async with await _connect() as db:
        row = await (await db.execute(
            """SELECT 1 FROM triage_jobs WHERE thread_id=%s AND resume_checkpoint=%s
               AND (payload->'resume') - 'approval_id' = %s""",
            (thread_id, checkpoint, Jsonb(resume)),
        )).fetchone()
    return row is not None


async def dispatch_batch(publish: Callable[[int], Awaitable[None]], *,
                         retry_seconds: int) -> None:
    # Lock each candidate until its publication is recorded. A lost response
    # (or a crash before commit) can republish the same job ID.
    failure: Exception | None = None
    async with await _connect() as db:
        rows = await (await db.execute(
            """SELECT job_id, thread_id FROM triage_jobs
               WHERE (status='pending' OR
                      (status='leased' AND lease_until <= clock_timestamp()))
                 AND (published_at IS NULL OR
                      published_at <= clock_timestamp() - make_interval(secs => %s))
               ORDER BY published_at NULLS FIRST, job_id
               FOR UPDATE SKIP LOCKED LIMIT 16""",
            (retry_seconds,),
        )).fetchall()
        for job_id, thread_id in rows:
            try:
                with triage_redis_span(thread_id, "publish"):
                    await publish(job_id)
            except Exception as exc:
                failure = exc
            await db.execute(
                """UPDATE triage_jobs SET publish_attempts=publish_attempts+1,
                   published_at=CASE WHEN %s THEN clock_timestamp() ELSE published_at END
                   WHERE job_id=%s""", (failure is None, job_id),
            )
            if failure is not None:
                break
    if failure is not None:
        raise failure


async def try_lock_thread(db: AsyncConnection, job_id: int) -> str:
    row = await (await db.execute(
        """SELECT status, CASE WHEN status IN ('pending', 'leased') THEN
               pg_try_advisory_lock(hashtextextended('triage-worker:' || thread_id, 0))
               ELSE false END FROM triage_jobs WHERE job_id=%s""", (job_id,),
    )).fetchone()
    if row is None or row[0] in ('done', 'failed'):
        return "settled"
    return "locked" if row[1] else "busy"


async def reserve_assessment(thread_id: str) -> bool:
    async with await _connect() as db:
        return bool((await db.execute(
            """UPDATE triage_starts SET assessment_started=true
               WHERE thread_id=%s AND NOT assessment_started""", (thread_id,),
        )).rowcount)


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


async def claim_next(worker_id: str, lease_seconds: int = 300, *,
                     job_id: int | None = None) -> dict[str, Any] | None:
    async with await _connect() as db:
        async with db.transaction():
            # A delivery can arrive before the relay commits its publish
            # marker. Wait briefly for that row instead of losing the wakeup
            # to SKIP LOCKED, which is only needed for PostgreSQL polling.
            lock_clause = "FOR UPDATE SKIP LOCKED"
            if job_id is not None:
                await db.execute("SET LOCAL lock_timeout = '5s'")
                lock_clause = "FOR UPDATE"
            row = await (await db.execute(
                f"""SELECT job_id, thread_id, kind, payload
                   FROM triage_jobs
                   WHERE (status = 'pending'
                       OR (status = 'leased' AND lease_until <= clock_timestamp()))
                     AND (%s::bigint IS NULL OR job_id = %s)
                   ORDER BY job_id
                   {lock_clause}
                   LIMIT 1""", (job_id, job_id),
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
                   RETURNING job_id, thread_id, kind, payload, attempts, resume_checkpoint""",
                (worker_id, lease_seconds, job_id),
            )).fetchone()
    if claimed is None:
        return None
    return {"job_id": claimed[0], "thread_id": claimed[1],
            "kind": claimed[2], "payload": claimed[3],
            "attempts": claimed[4], "resume_checkpoint": claimed[5]}


async def tick(job_id: int, worker_id: str, thread_id: str,
               lease_seconds: int = 300, *, consume_cancel: bool = True) -> str:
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
                if consume_cancel:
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


async def finish(db: AsyncConnection, job_id: int, worker_id: str,
                 error: str | None = None) -> str:
    """Fence the event transaction against the job's current owner."""
    row = await (await db.execute(
        """UPDATE triage_jobs SET status=%s, last_error=%s,
                  lease_owner=NULL, lease_until=NULL, updated_at=clock_timestamp()
           WHERE job_id=%s AND lease_owner=%s AND status='leased'
           RETURNING thread_id""",
        ("failed" if error else "done", error, job_id, worker_id),
    )).fetchone()
    if row is None:
        raise RuntimeError("agent job lease lost")
    await db.execute(
        "UPDATE triage_starts SET cancel_requested=false WHERE thread_id=%s", (row[0],),
    )
    return str(row[0])


async def retry(job_id: int, worker_id: str, reason: str) -> None:
    async with await _connect() as db:
        await db.execute(
            """UPDATE triage_jobs SET last_error=%s,
                      lease_until=clock_timestamp() + interval '5 seconds'
               WHERE job_id=%s AND lease_owner=%s AND status='leased'""",
            (reason, job_id, worker_id),
        )
