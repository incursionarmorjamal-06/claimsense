"""Postgres queue tests for dedicated agent-worker execution."""
import asyncio
import os
import uuid

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from backend.app import auto_triage, jobs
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


def test_auto_triage_schedules_authorized_backlog_and_new_claims_without_duplicates(
    postgres_url, monkeypatch,
):
    visible_ids = ["C0", "C1", "C2", "C3", "C4"]

    async def list_claims(self, tool):
        assert tool == "list_claims"
        return [{"claim_id": claim_id} for claim_id in visible_ids]

    monkeypatch.setattr(auto_triage.McpClient, "call", list_claims)

    async def run():
        async with await jobs._connect() as db:
            await db.execute(
                """INSERT INTO reviewers (reviewer_id,password_hash,organization,role,claim_ids)
                   VALUES ('handler','fixture','test','reviewer',ARRAY['C00','C1','C2','C3','C4','C5'])"""
            )
            await db.execute(
                """INSERT INTO claims (claim_id,claim_version,status) VALUES
                   ('C0','v1','open'), ('C00','v1','open'), ('C1','v1','open'), ('C2','v1','open'),
                   ('C3','v1','approved'), ('C4','v1','open')"""
            )
        await auto_triage.schedule()
        async with await jobs._connect() as db:
            assert await auto_triage.latest_run(db, "C1") is None

        await auto_triage.set_enabled("handler", True)
        await asyncio.gather(auto_triage.schedule(), auto_triage.schedule())
        first = await jobs.claim_next("worker-one")
        second = await jobs.claim_next("worker-two")
        assert first is not None and second is not None
        assert {first["payload"]["input"]["claim_id"], second["payload"]["input"]["claim_id"]} == {
            "C1", "C2",
        }
        assert await jobs.claim_next("worker-three") is None
        await jobs.complete(first["job_id"], "worker-one")
        await jobs.complete(second["job_id"], "worker-two")

        async with await jobs._connect() as db:
            await db.execute("INSERT INTO claims (claim_id,claim_version) VALUES ('C5','v1')")
        visible_ids.append("C5")
        await auto_triage.schedule()
        async with await jobs._connect() as db:
            scheduled = await (await db.execute(
                "SELECT claim_id FROM triage_starts WHERE automatic ORDER BY claim_id"
            )).fetchall()
            assert scheduled == [("C1",), ("C2",), ("C4",), ("C5",)]
            run = await auto_triage.latest_run(db, "C5")
            assert run is not None
            assert await auto_triage.can_start(db, run[0])

        await auto_triage.set_enabled("handler", False)
        async with await jobs._connect() as db:
            assert not await auto_triage.can_start(db, run[0])

    asyncio.run(run())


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


def test_stream_replays_job_after_checkpoint_without_repeating_approval(postgres_url, monkeypatch):
    from types import SimpleNamespace

    from fakeredis.aioredis import FakeRedis
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import interrupt
    from redis.asyncio import Redis
    from redis.exceptions import ConnectionError

    from backend.app import triage_stream, worker
    from backend.app.auth import AuthReviewer
    from backend.app.routes import triage

    namespace = f"test:triage:{uuid.uuid4().hex}"
    monkeypatch.setattr(triage_stream, "STREAM", namespace)
    monkeypatch.setenv("AGENT_EXECUTION", "queue")
    effects = []
    fingerprint = "a" * 64

    def load_claim(state):
        return {**state, "claim": {"claim_version": fingerprint}, "decision": "COVERED"}

    def approval_gate(state):
        return {**state, "approval": interrupt({"decision": state["decision"]})}

    def act(state):
        effects.append(state["approval"])
        return {**state, "act_payload": {"outcome": "recorded"}}

    builder = StateGraph(dict)
    for node in (load_claim, approval_gate, act):
        builder.add_node(node.__name__, node)
    builder.add_edge(START, "load_claim")
    builder.add_edge("load_claim", "approval_gate")
    builder.add_edge("approval_gate", "act")
    builder.add_edge("act", END)
    graph = builder.compile(checkpointer=InMemorySaver())

    async def reviewer(_request):
        return AuthReviewer(
            reviewer_id="handler", organization="Aster", role="reviewer",
            enabled=True, claim_ids=frozenset({"C1"}),
            action_kinds=frozenset({"record_decision"}), payout_limit=500000,
        )

    monkeypatch.setattr(triage, "get_current_reviewer", reviewer)

    async def unavailable(_job_id):
        raise ConnectionError("redis unavailable")

    async def exercise(redis):
        stream = triage_stream.TriageStream(redis, "test-consumer")
        await stream.ensure_group()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(graph=graph)))
        response = await triage.triage_stream("C1", request, "same-key")
        await triage.triage_stream("C1", request, "same-key")
        with pytest.raises(ConnectionError):
            await jobs.dispatch_batch(unavailable, retry_seconds=30)
        await jobs.dispatch_batch(stream.publish, retry_seconds=30)
        [(_, fields)] = await redis.xrange(namespace)
        assert set(fields) == {"job_id"}
        [start] = [entry async for entry in stream.deliver(1000)]
        assert await worker._handle(graph, "start-worker", start[1])
        await stream.acknowledge(start[0])
        frames = "".join([frame async for frame in response.body_iterator])
        assert "event: approval_required" in frames
        async with await jobs._connect() as db:
            rows = await (await db.execute(
                "SELECT thread_id, publish_attempts FROM triage_jobs"
            )).fetchall()
        [(thread_id, attempts)] = rows
        assert attempts == 2
        state = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        checkpoint = state.config["configurable"]["checkpoint_id"]
        await jobs.enqueue(thread_id, "resume", {"resume": {"approve": True}}, checkpoint=checkpoint)

        # Simulate an entry lost from Redis before delivery. Reconcile from the
        # committed intent, then deliver the replacement.
        await jobs.dispatch_batch(stream.publish, retry_seconds=30)
        [lost] = await redis.xrange(namespace)
        await redis.xdel(namespace, lost[0])
        await jobs.dispatch_batch(stream.publish, retry_seconds=0)
        [resume] = [entry async for entry in stream.deliver(1000)]

        finish = worker._finish

        async def crash_before_commit(*args, **kwargs):
            raise ConnectionError("completion transaction unavailable")

        monkeypatch.setattr(worker, "_finish", crash_before_commit)
        assert not await worker._handle(graph, "crashed-worker", resume[1])
        assert effects == [{"approve": True}]
        async with await jobs._connect() as db:
            await db.execute(
                "UPDATE triage_jobs SET lease_until=clock_timestamp() WHERE job_id=%s",
                (resume[1],),
            )
        monkeypatch.setattr(worker, "_finish", finish)
        replacement_worker = triage_stream.TriageStream(redis, "replacement")
        [pending] = [entry async for entry in replacement_worker.deliver(0)]
        assert pending == (*resume[:2], "reclaim")
        assert await worker._handle(graph, "replacement", pending[1])
        await replacement_worker.acknowledge(pending[0])
        # A second delivery after durable completion must also be acknowledged.
        await stream.publish(resume[1])
        [duplicate] = [entry async for entry in stream.deliver(1000)]
        assert await worker._handle(graph, "duplicate-worker", duplicate[1])
        await stream.acknowledge(duplicate[0])
        assert await redis.xlen(namespace) == 0
        assert effects == [{"approve": True}]
        async with await jobs._connect() as db:
            events = await (await db.execute(
                """SELECT event FROM triage_events WHERE event IN ('done', 'approval_required')
                   ORDER BY seq"""
            )).fetchall()
        assert events == [("approval_required",), ("done",)]

    async def run():
        redis_url = os.environ.get("TEST_REDIS_URL")
        client = Redis.from_url(redis_url, decode_responses=True) if redis_url else FakeRedis(
            decode_responses=True
        )
        async with client:
            try:
                await exercise(client)
            finally:
                await client.delete(namespace)

    asyncio.run(run())
