"""Run one outbox pass using the dispatcher's MCP credential."""

import asyncio
import os
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from redis import Redis
from redis.exceptions import RedisError

from mcp_server.dispatch import Dispatcher
from mcp_server.outbox import PostgresOutbox
from mcp_server.redis_queue import RedisStreamsQueue
from mcp_server.simulator import PayoutSimulator


async def main() -> None:
    token = os.environ["MCP_PAYOUT_TOKEN"]
    if not token or any(char.isspace() for char in token):
        raise ValueError("MCP_PAYOUT_TOKEN must be configured")
    outbox = PostgresOutbox(os.environ["DATABASE_URL"])
    simulator = PayoutSimulator(Path(os.environ["MCP_PAYOUT_SIMULATOR_DB"]), outbox.active_payout)
    dispatcher = Dispatcher(outbox, simulator)
    for payout in outbox.unknown_payouts():
        dispatcher.reconcile(payout)

    transport = StreamableHttpTransport(os.environ["MCP_URL"], auth=token)
    async with Client(transport) as client:
        redis_url = os.environ.get("REDIS_URL")
        queue = None
        if redis_url:
            redis = Redis.from_url(redis_url, decode_responses=True)
            queue = RedisStreamsQueue(
                redis,
                stream=os.environ.get("REDIS_PAYOUT_STREAM", "claimsense:payouts"),
                group=os.environ.get("REDIS_PAYOUT_GROUP", "payout-workers"),
                consumer=os.environ.get(
                    "REDIS_PAYOUT_CONSUMER",
                    f"payout-worker-{os.getpid()}",
                ),
            )
            try:
                queue.ensure_group()
            except RedisError:
                queue = None

        while True:
            for payout in outbox.unknown_payouts():
                dispatcher.reconcile(payout)

            if queue is None and redis_url:
                try:
                    redis = Redis.from_url(redis_url, decode_responses=True)
                    queue = RedisStreamsQueue(
                        redis,
                        stream=os.environ.get("REDIS_PAYOUT_STREAM", "claimsense:payouts"),
                        group=os.environ.get("REDIS_PAYOUT_GROUP", "payout-workers"),
                        consumer=os.environ.get(
                            "REDIS_PAYOUT_CONSUMER",
                            f"payout-worker-{os.getpid()}",
                        ),
                    )
                    queue.ensure_group()
                except RedisError:
                    queue = None

            if queue is not None:
                try:
                    due_payout = outbox.claim_due()
                    if due_payout is not None:
                        queue.publish(
                            due_payout.action_id,
                            due_payout.lease_epoch,
                            due_payout.attempt_count,
                        )
                    for job in queue.reclaim() + queue.read():
                        try:
                            await client.call_tool(
                                "issue_payout",
                                {
                                    "action_id": job.action_id,
                                    "lease_epoch": job.lease_epoch,
                                },
                            )
                            queue.acknowledge(job)
                        except Exception:
                            # The stream delivery remains pending for
                            # lease-fenced reclamation; PostgreSQL owns retry state.
                            continue
                    continue
                except RedisError:
                    queue = None

            # Redis outage fallback: PostgreSQL leases and direct MCP delivery
            # remain authoritative and do not require the stream.
            due_payout = outbox.claim_due()
            if due_payout is not None:
                try:
                    await client.call_tool(
                        "issue_payout",
                        {"action_id": due_payout.action_id, "lease_epoch": due_payout.lease_epoch},
                    )
                except Exception:
                    # Keep the dispatcher alive; claim_due will return this
                    # lease again after its PostgreSQL retry interval.
                    pass
            await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(main())
