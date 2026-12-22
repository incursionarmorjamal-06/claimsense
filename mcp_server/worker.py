"""Run one outbox pass using the dispatcher's MCP credential."""

import asyncio
import logging
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from redis import Redis
from redis.exceptions import RedisError

from backend.app.observability import payout_span
from backend.app.persistence.runtime import production_mode, verify_runtime_dsn
from mcp_server.dispatch import Dispatcher, LeasedPayout
from mcp_server.outbox import PostgresOutbox
from mcp_server.redis_queue import RedisStreamsQueue, StreamJob
from mcp_server.simulator import PayoutSimulator

logger = logging.getLogger(__name__)
COMMITTED_STATES = {"PENDING", "FAILED", "SUCCEEDED"}


def _delivery_result(result: Any, action_id: str) -> str | None:
    if getattr(result, "is_error", False):
        return None
    data = getattr(result, "structured_content", None)
    if data is None:
        data = getattr(result, "data", None)
    if data is not None and hasattr(data, "model_dump"):
        data = data.model_dump()
    if not isinstance(data, Mapping) or data.get("action_id") != action_id:
        return None
    state = data.get("delivery_state")
    state = getattr(state, "value", state)
    return state if isinstance(state, str) and state in COMMITTED_STATES else None


def _job_resolved(outbox: PostgresOutbox, job: StreamJob) -> bool:
    current = outbox.delivery_status(job.action_id)
    if current is None:
        return True
    current_epoch, current_state = current
    return current_epoch > job.lease_epoch or (
        current_epoch == job.lease_epoch and current_state in COMMITTED_STATES
    )


async def _dispatch_stream_job(
    client: Client,
    outbox: PostgresOutbox,
    queue: RedisStreamsQueue,
    job: StreamJob,
    *,
    source: Literal["read", "reclaim"] = "read",
) -> None:
    with payout_span(job.action_id, job.lease_epoch, "pickup", source=source) as trace:
        try:
            if _job_resolved(outbox, job):
                queue.acknowledge(job)
                trace["metadata"] = {"result": "already_resolved"}
                return
            result = await client.call_tool(
                "issue_payout",
                {"action_id": job.action_id, "lease_epoch": job.lease_epoch},
            )
            state = _delivery_result(result, job.action_id)
            if state is None:
                trace["metadata"] = {"result": "invalid_tool_result"}
                logger.warning(
                    "Payout result was missing or invalid; leaving stream entry pending "
                    "(action_id=%s, lease_epoch=%s)",
                    job.action_id, job.lease_epoch,
                )
                return
            if _job_resolved(outbox, job):
                queue.acknowledge(job)
                trace["metadata"] = {"result": state}
            else:
                trace["metadata"] = {"result": "pending_verification"}
                logger.warning(
                    "Payout result is not committed in PostgreSQL; leaving stream entry pending "
                    "(action_id=%s, lease_epoch=%s, result_state=%s)",
                    job.action_id, job.lease_epoch, state,
                )
        except Exception as exc:
            trace.update(level="ERROR", status_message="dispatch_error")
            logger.warning(
                "Payout dispatch remains recoverable "
                "(action_id=%s, lease_epoch=%s, error_type=%s)",
                job.action_id, job.lease_epoch, type(exc).__name__,
            )
            try:
                if _job_resolved(outbox, job):
                    queue.acknowledge(job)
            except Exception as status_error:
                logger.warning(
                    "Could not verify payout state for acknowledgment "
                    "(action_id=%s, lease_epoch=%s, error_type=%s)",
                    job.action_id, job.lease_epoch, type(status_error).__name__,
                )


async def _dispatch_claimed(
    client: Client, outbox: PostgresOutbox, payout: LeasedPayout,
) -> None:
    job = StreamJob("direct", payout.action_id, payout.lease_epoch)
    try:
        with payout_span(payout.action_id, payout.lease_epoch, "direct") as trace:
            result = await client.call_tool(
                "issue_payout",
                {"action_id": payout.action_id, "lease_epoch": payout.lease_epoch},
            )
            state = _delivery_result(result, payout.action_id)
            trace["metadata"] = {"result": state or "invalid"}
        if state is None:
            logger.warning(
                "Direct payout result was missing or invalid "
                "(action_id=%s, lease_epoch=%s)",
                payout.action_id, payout.lease_epoch,
            )
            return
        if not _job_resolved(outbox, job):
            logger.warning(
                "Direct payout result is not committed in PostgreSQL "
                "(action_id=%s, lease_epoch=%s, result_state=%s)",
                payout.action_id, payout.lease_epoch, state,
            )
    except Exception as exc:
        logger.warning(
            "Direct payout remains recoverable "
            "(action_id=%s, lease_epoch=%s, error_type=%s)",
            payout.action_id, payout.lease_epoch, type(exc).__name__,
        )


async def _publish_or_dispatch(
    client: Client,
    outbox: PostgresOutbox,
    queue: RedisStreamsQueue,
    payout: LeasedPayout,
) -> bool:
    try:
        queue.publish(payout.action_id, payout.lease_epoch)
        return True
    except RedisError as exc:
        logger.warning(
            "Redis publish failed; dispatching the same lease directly "
            "(action_id=%s, lease_epoch=%s, error_type=%s)",
            payout.action_id, payout.lease_epoch, type(exc).__name__,
        )
        await _dispatch_claimed(client, outbox, payout)
        return False


async def main() -> None:
    token = os.environ["MCP_PAYOUT_TOKEN"]
    if not token or any(char.isspace() for char in token):
        raise ValueError("MCP_PAYOUT_TOKEN must be configured")
    dsn = os.environ["DATABASE_URL"]
    if production_mode():
        verify_runtime_dsn(dsn, "claimsense_decision_runtime")
    outbox = PostgresOutbox(dsn)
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
            except RedisError as exc:
                logger.warning("Redis queue unavailable during startup: %s", type(exc).__name__)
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
                except RedisError as exc:
                    logger.warning("Redis queue unavailable; using PostgreSQL fallback: %s",
                                   type(exc).__name__)
                    queue = None

            if queue is not None:
                try:
                    due_payout = outbox.claim_due()
                    if due_payout is not None:
                        if not await _publish_or_dispatch(
                            client, outbox, queue, due_payout
                        ):
                            queue = None
                            await asyncio.sleep(1)
                            continue
                    reclaimed, received = queue.reclaim(), queue.read()
                    for job in reclaimed:
                        await _dispatch_stream_job(client, outbox, queue, job, source="reclaim")
                    for job in received:
                        await _dispatch_stream_job(client, outbox, queue, job)
                    continue
                except RedisError as exc:
                    logger.warning("Redis operation failed; using PostgreSQL fallback: %s",
                                   type(exc).__name__)
                    queue = None

            # Redis outage fallback: PostgreSQL leases and direct MCP delivery
            # remain authoritative and do not require the stream.
            due_payout = outbox.claim_due()
            if due_payout is not None:
                await _dispatch_claimed(client, outbox, due_payout)
            await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(main())
