"""Postgres queue tests for dedicated agent-worker execution."""
import asyncio
import os
import uuid

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from backend.app import jobs
from db.migrate import migrate


@pytest.fixture
def postgres_url(monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL persistence tests")
    schema = "test_" + uuid.uuid4().hex
    identifier = sql.Identifier(schema)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
        try:
            isolated_url = make_conninfo(url, options=f"-c search_path={schema}")
            monkeypatch.setenv("DATABASE_URL", isolated_url)
            migrate()
            yield isolated_url
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(identifier))


def _start(database_url, thread_id="t-1", claim_id="C1"):
    with psycopg.connect(database_url) as conn:
        conn.execute(
            "INSERT INTO triage_starts (claim_id, request_key, thread_id) VALUES (%s,%s,%s)",
            (claim_id, f"key-{thread_id}", thread_id),
        )


def test_enqueue_claim_complete_cycle(postgres_url):
    _start(postgres_url)

    async def run():
        await jobs.enqueue("t-1", "start", {"input": {"claim_id": "C1", "thread_id": "t-1"}})
        assert await jobs.has_active("t-1")
        job = await jobs.claim_next("worker-a")
        assert job is not None and job["thread_id"] == "t-1" and job["kind"] == "start"
        assert job["payload"]["input"]["claim_id"] == "C1"
        assert await jobs.claim_next("worker-b") is None
        verdict = await jobs.tick(job["job_id"], "worker-a", "t-1")
        assert verdict == "ok"
        await jobs.complete(job["job_id"], "worker-a")
        assert not await jobs.has_active("t-1")

    asyncio.run(run())


def test_expired_lease_is_reclaimed(postgres_url):
    _start(postgres_url)

    async def run():
        await jobs.enqueue("t-1", "start", {"input": {"claim_id": "C1"}})
        first = await jobs.claim_next("worker-a", lease_seconds=3)
        assert first is not None
        with psycopg.connect(postgres_url) as conn:
            conn.execute(
                "UPDATE triage_jobs SET lease_until=clock_timestamp() - interval '1 second'"
            )
        second = await jobs.claim_next("worker-b")
        assert second is not None and second["job_id"] == first["job_id"]
        with psycopg.connect(postgres_url) as conn:
            row = conn.execute(
                "SELECT attempts, lease_owner FROM triage_jobs WHERE job_id=%s",
                (first["job_id"],),
            ).fetchone()
        assert row == (2, "worker-b")
        # The displaced worker can no longer renew or complete the job.
        assert await jobs.tick(first["job_id"], "worker-a", "t-1") == "lost"
        await jobs.complete(first["job_id"], "worker-a")
        with psycopg.connect(postgres_url) as conn:
            status = conn.execute(
                "SELECT status FROM triage_jobs WHERE job_id=%s",
                (first["job_id"],),
            ).fetchone()[0]
        assert status == "leased"

    asyncio.run(run())


def test_single_active_job_per_thread(postgres_url):
    _start(postgres_url)

    async def run():
        await jobs.enqueue("t-1", "start", {"input": {"claim_id": "C1"}})
        with pytest.raises(Exception):
            await jobs.enqueue("t-1", "resume", {"resume": {"approve": True}})
        job = await jobs.claim_next("worker-a")
        await jobs.complete(job["job_id"], "worker-a")
        await jobs.enqueue("t-1", "resume", {"resume": {"approve": True}})
        assert await jobs.has_active("t-1")

    asyncio.run(run())


def test_cancel_flag_visible_to_tick(postgres_url):
    _start(postgres_url)

    async def run():
        await jobs.enqueue("t-1", "start", {"input": {"claim_id": "C1"}})
        job = await jobs.claim_next("worker-a")
        assert await jobs.tick(job["job_id"], "worker-a", "t-1") == "ok"
        await jobs.request_cancel("t-1")
        assert await jobs.tick(job["job_id"], "worker-a", "t-1") == "cancel"

    asyncio.run(run())


def test_fail_records_error(postgres_url):
    _start(postgres_url)

    async def run():
        await jobs.enqueue("t-1", "start", {"input": {"claim_id": "C1"}})
        job = await jobs.claim_next("worker-a")
        await jobs.fail(job["job_id"], "worker-a", "RuntimeError")
        assert not await jobs.has_active("t-1")
        with psycopg.connect(postgres_url) as conn:
            row = conn.execute(
                "SELECT status, last_error FROM triage_jobs WHERE job_id=%s",
                (job["job_id"],),
            ).fetchone()
        assert row == ("failed", "RuntimeError")

    asyncio.run(run())


class _FakeGraph:
    def __init__(self, chunks=2):
        self._chunks = chunks

    async def astream(self, initial, config, stream_mode="updates"):
        for _ in range(self._chunks):
            yield {"settle": {"events": []}}

    async def aget_state(self, config):
        class Snap:
            values = {"claim_id": "C1"}
            next = ()
            config = {"configurable": {"thread_id": "t-1", "checkpoint_id": "cp-1"}}
            created_at = "2026-01-01T00:00:00+00:00"
        return Snap()


def test_execute_publishes_halted_done_on_cancel(postgres_url):
    from backend.app.routes import triage

    _start(postgres_url)

    async def run():
        await jobs.enqueue("t-1", "start", {"input": {"claim_id": "C1", "thread_id": "t-1"}})
        job = await jobs.claim_next("worker-a")

        async def tick():
            return await jobs.tick(job["job_id"], "worker-a", "t-1")

        await jobs.request_cancel("t-1")
        verdict = await triage._execute(
            _FakeGraph(), "t-1", {"claim_id": "C1", "thread_id": "t-1"},
            tick=tick, claim_id="C1")
        assert verdict == "cancelled"
        with psycopg.connect(postgres_url) as conn:
            rows = conn.execute(
                "SELECT event, payload FROM triage_events WHERE thread_id=%s ORDER BY seq",
                ("t-1",),
            ).fetchall()
        done = [row for row in rows if row[0] == "done"]
        assert done and done[-1][1]["status"] == "halted"
        assert done[-1][1]["stop_reason"] == "cancelled"
        assert done[-1][1]["claim_id"] == "C1"

    asyncio.run(run())
