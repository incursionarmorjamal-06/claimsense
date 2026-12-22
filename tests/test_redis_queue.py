import asyncio
from types import SimpleNamespace

from fakeredis import FakeRedis
from redis.exceptions import ConnectionError

from backend.app import observability
from mcp_server.dispatch import DeliveryState
from mcp_server.redis_queue import RedisStreamsQueue, StreamJob
from mcp_server.server import PayoutDelivery
from mcp_server.worker import (
    _delivery_result,
    _dispatch_stream_job,
    _job_resolved,
    _publish_or_dispatch,
)


class StatusOutbox:
    def __init__(self, epoch=1, state="IN_FLIGHT"):
        self.current = (epoch, state)

    def delivery_status(self, action_id):
        assert action_id == "action-1"
        return self.current


class FakeClient:
    def __init__(self, result=None, error=None, after_call=None):
        self.result = result
        self.error = error
        self.after_call = after_call
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.after_call is not None:
            self.after_call()
        if self.error is not None:
            raise self.error
        return self.result


class FakeQueue:
    def __init__(self):
        self.acknowledged = []

    def acknowledge(self, job):
        self.acknowledged.append(job)


def test_publish_read_acknowledge_and_duplicate_safe_stream(monkeypatch):
    started = []
    finished = {}

    class TraceClient:
        def start_observation(self, **kwargs):
            started.append(kwargs)
            return SimpleNamespace(
                update=lambda **fields: finished.update({kwargs["name"]: fields}),
                end=lambda: None,
            )

    monkeypatch.setattr(observability, "_configured_client", TraceClient)
    redis = FakeRedis(decode_responses=True)
    queue = RedisStreamsQueue(redis, stream="test:payouts", group="test-workers", consumer="w1")
    queue.ensure_group()

    message_id = queue.publish("action-1", 3)
    [job] = queue.read(block_ms=1)

    assert message_id
    assert job == StreamJob(job.message_id, "action-1", 3)
    assert not queue.read(block_ms=1)
    asyncio.run(_dispatch_stream_job(FakeClient(), StatusOutbox(3, "SUCCEEDED"), queue, job))
    assert redis.xpending("test:payouts", "test-workers")["pending"] == 0
    [(_, entries)] = redis.xrange("test:payouts")
    assert entries == {"action_id": "action-1", "lease_epoch": "3"}
    assert [span["name"] for span in started] == [
        "payout.redis.publish", "payout.redis.pickup", "payout.redis.ack",
    ]
    assert len({span["trace_context"]["trace_id"] for span in started}) == 1
    assert started[1]["metadata"]["delivery_source"] == "read"
    assert finished["payout.redis.ack"]["metadata"] == {"acknowledged": True}
    assert "action-1" not in repr((started, finished))


def test_reclaim_moves_stale_pending_delivery_to_active_consumer():
    redis = FakeRedis(decode_responses=True)
    queue = RedisStreamsQueue(redis, stream="test:payouts", group="test-workers", consumer="w1")
    queue.ensure_group()
    queue.publish("action-2", 1)
    [pending] = queue.read(block_ms=1)

    reclaiming = RedisStreamsQueue(
        redis,
        stream="test:payouts",
        group="test-workers",
        consumer="w2",
    )
    [reclaimed] = reclaiming.reclaim(min_idle_ms=0)

    assert reclaimed.action_id == "action-2"
    assert reclaimed.lease_epoch == pending.lease_epoch


def test_worker_inspects_structured_delivery_and_postgres_before_ack():
    outbox = StatusOutbox()
    queue = FakeQueue()
    job = StreamJob("1-0", "action-1", 1)
    result = SimpleNamespace(
        is_error=False,
        data=PayoutDelivery(
            action_id="action-1",
            delivery_state=DeliveryState.SUCCEEDED,
        ),
        structured_content=None,
    )
    client = FakeClient(result, after_call=lambda: setattr(
        outbox, "current", (1, "SUCCEEDED")
    ))

    asyncio.run(_dispatch_stream_job(client, outbox, queue, job))

    assert _delivery_result(result, "action-1") == "SUCCEEDED"
    assert queue.acknowledged == [job]
    assert client.calls == [
        ("issue_payout", {"action_id": "action-1", "lease_epoch": 1}),
    ]


def test_worker_leaves_current_unresolved_and_tool_errors_pending():
    outbox = StatusOutbox()
    queue = FakeQueue()
    job = StreamJob("1-0", "action-1", 1)
    client = FakeClient(error=RuntimeError("MCP unavailable"))

    asyncio.run(_dispatch_stream_job(client, outbox, queue, job))

    assert queue.acknowledged == []
    assert outbox.current == (1, "IN_FLIGHT")


def test_worker_acks_after_ambiguous_error_only_when_postgres_confirms_commit():
    outbox = StatusOutbox()
    queue = FakeQueue()
    job = StreamJob("1-0", "action-1", 1)

    def commit_then_lose_response():
        outbox.current = (1, "SUCCEEDED")

    client = FakeClient(
        error=RuntimeError("response lost"),
        after_call=commit_then_lose_response,
    )

    asyncio.run(_dispatch_stream_job(client, outbox, queue, job))

    assert queue.acknowledged == [job]


def test_worker_acks_stale_epoch_only_after_postgres_confirms_supersession():
    outbox = StatusOutbox(epoch=2, state="IN_FLIGHT")
    queue = FakeQueue()
    job = StreamJob("1-0", "action-1", 1)
    client = FakeClient(error=RuntimeError("stale lease"))

    assert _job_resolved(outbox, job)
    asyncio.run(_dispatch_stream_job(client, outbox, queue, job))

    assert queue.acknowledged == [job]
    assert client.calls == []


def test_worker_acks_duplicate_after_postgres_confirms_same_epoch_commit():
    outbox = StatusOutbox(epoch=1, state="SUCCEEDED")
    queue = FakeQueue()
    job = StreamJob("1-0", "action-1", 1)
    client = FakeClient()

    asyncio.run(_dispatch_stream_job(client, outbox, queue, job))

    assert queue.acknowledged == [job]
    assert client.calls == []


def test_delivery_result_uses_wire_payload_before_fastmcp_converted_object():
    result = SimpleNamespace(
        is_error=False,
        data=object(),
        structured_content={"action_id": "action-1", "delivery_state": "SUCCEEDED"},
    )
    assert _delivery_result(result, "action-1") == "SUCCEEDED"
    assert _delivery_result(result, "wrong-action") is None


def test_worker_does_not_ack_mcp_success_until_postgres_commits():
    outbox = StatusOutbox()
    queue = FakeQueue()
    job = StreamJob("1-0", "action-1", 1)
    result = SimpleNamespace(
        is_error=False,
        data={"action_id": "action-1", "delivery_state": "SUCCEEDED"},
        structured_content=None,
    )
    client = FakeClient(result)

    asyncio.run(_dispatch_stream_job(client, outbox, queue, job))

    assert queue.acknowledged == []


def test_redis_publish_failure_dispatches_the_same_postgres_lease():
    outbox = StatusOutbox()
    queue = FakeQueue()

    def fail_publish(action_id, lease_epoch):
        assert (action_id, lease_epoch) == ("action-1", 1)
        raise ConnectionError("Redis unavailable")

    queue.publish = fail_publish

    def commit():
        outbox.current = (1, "SUCCEEDED")

    client = FakeClient(
        result=SimpleNamespace(
            is_error=False,
            data={"action_id": "action-1", "delivery_state": "SUCCEEDED"},
            structured_content=None,
        ),
        after_call=commit,
    )
    payout = SimpleNamespace(action_id="action-1", lease_epoch=1)

    published = asyncio.run(_publish_or_dispatch(client, outbox, queue, payout))

    assert not published
    assert client.calls == [
        ("issue_payout", {"action_id": "action-1", "lease_epoch": 1}),
    ]
    assert outbox.current == (1, "SUCCEEDED")
