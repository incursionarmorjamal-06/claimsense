"""Schedule versioned, authorized starts through the durable triage outbox."""
from psycopg import AsyncConnection

from backend.app import jobs
from backend.app.agent.graph import McpClient, new_thread_id

CONCURRENCY = 2

AUTHORIZED_CLAIM = """EXISTS (
    SELECT 1 FROM auto_triage_preferences p JOIN reviewers r USING (reviewer_id)
    WHERE r.enabled AND (r.role='admin' OR
        (r.role='reviewer' AND c.claim_id=ANY(r.claim_ids)))
)"""


async def lock_starts(db: AsyncConnection) -> None:
    # Serialize admission with manual starts and preference changes.
    await db.execute("SELECT pg_advisory_xact_lock(hashtext('claimsense-triage-admission'))")


async def set_enabled(reviewer_id: str, enabled: bool) -> None:
    async with await jobs._connect() as db:
        await lock_starts(db)
        if enabled:
            await db.execute(
                "INSERT INTO auto_triage_preferences VALUES (%s) ON CONFLICT DO NOTHING",
                (reviewer_id,),
            )
        else:
            await db.execute(
                "DELETE FROM auto_triage_preferences WHERE reviewer_id=%s", (reviewer_id,),
            )


async def is_enabled(reviewer_id: str) -> bool:
    async with await jobs._connect() as db:
        return await (await db.execute(
            "SELECT 1 FROM auto_triage_preferences WHERE reviewer_id=%s", (reviewer_id,),
        )).fetchone() is not None


async def latest_run(
    db: AsyncConnection, claim_id: str, *, active_only: bool = False,
) -> tuple[str, str] | None:
    return await (await db.execute(
        """SELECT s.thread_id, s.request_key
           FROM triage_starts s
           JOIN claims c ON c.claim_id=s.claim_id AND c.claim_version=s.source_version
           JOIN triage_jobs j ON j.thread_id=s.thread_id AND j.kind='start'
           WHERE s.claim_id=%s AND (NOT %s OR EXISTS (
               SELECT 1 FROM triage_jobs active WHERE active.thread_id=s.thread_id
                   AND active.status IN ('pending', 'leased')
           ))
           ORDER BY j.job_id DESC LIMIT 1""",
        (claim_id, active_only),
    )).fetchone()


async def can_start(db: AsyncConnection, thread_id: str) -> bool:
    return await (await db.execute(
        f"""SELECT 1 FROM triage_starts s LEFT JOIN claims c ON c.claim_id=s.claim_id
            WHERE s.thread_id=%s AND (NOT s.automatic OR
                (c.status='open' AND c.claim_version=s.source_version AND {AUTHORIZED_CLAIM}))""",
        (thread_id,),
    )).fetchone() is not None


async def schedule() -> None:
    async with await jobs._connect() as db:
        if await (await db.execute("SELECT 1 FROM auto_triage_preferences LIMIT 1")).fetchone() is None:
            return
    # The reviewer grant and the worker's evidence grant are independent.
    visible_claims = await McpClient().call("list_claims")
    visible_ids = [claim["claim_id"] for claim in visible_claims]
    if not visible_ids:
        return

    async with await jobs._connect() as db:
        await lock_starts(db)
        rows = await (await db.execute(
            f"""SELECT c.claim_id, c.claim_version
               FROM claims c
               WHERE c.status='open' AND c.claim_id=ANY(%s) AND {AUTHORIZED_CLAIM}
                 AND NOT EXISTS (
                     SELECT 1 FROM triage_starts s WHERE s.claim_id=c.claim_id
                         AND (s.source_version IS NULL OR (
                                  s.source_version=c.claim_version AND NOT EXISTS (
                                      SELECT 1 FROM triage_events e WHERE e.thread_id=s.thread_id
                                          AND e.event='done'
                                          AND e.payload->>'stop_reason'='auto_triage_ineligible'
                                  )
                              ) OR EXISTS (
                                  SELECT 1 FROM triage_jobs j WHERE j.thread_id=s.thread_id
                                      AND j.status IN ('pending', 'leased')
                              ))
                 )
               ORDER BY c.claim_id
               LIMIT GREATEST(0, %s - (
                   SELECT count(*) FROM triage_jobs j JOIN triage_starts s USING (thread_id)
                   WHERE s.automatic AND j.kind='start' AND j.status IN ('pending', 'leased')
               ))""",
            (visible_ids, CONCURRENCY),
        )).fetchall()
        for claim_id, version in rows:
            thread_id = new_thread_id()
            await db.execute(
                """INSERT INTO triage_starts
                   (claim_id, request_key, thread_id, source_version, automatic)
                   VALUES (%s,%s,%s,%s,true)""",
                (claim_id, f"auto-{thread_id}", thread_id, version),
            )
            await jobs.enqueue(thread_id, "start", {
                "input": {"claim_id": claim_id, "thread_id": thread_id},
            }, db=db)
