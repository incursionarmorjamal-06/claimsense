from fakeredis import FakeRedis

from mcp_server.redis_queue import RedisStreamsQueue, StreamJob


def test_publish_read_acknowledge_and_duplicate_safe_stream():
    redis = FakeRedis(decode_responses=True)
    queue = RedisStreamsQueue(redis, stream="test:payouts", group="test-workers", consumer="w1")
    queue.ensure_group()

    message_id = queue.publish("action-1", 3, 1)
    [job] = queue.read(block_ms=1)

    assert message_id
    assert job == StreamJob(job.message_id, "action-1", 3)
    assert not queue.read(block_ms=1)
    queue.acknowledge(job)
    assert redis.xpending("test:payouts", "test-workers")["pending"] == 0


def test_reclaim_moves_stale_pending_delivery_to_active_consumer():
    redis = FakeRedis(decode_responses=True)
    queue = RedisStreamsQueue(redis, stream="test:payouts", group="test-workers", consumer="w1")
    queue.ensure_group()
    queue.publish("action-2", 1, 1)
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
