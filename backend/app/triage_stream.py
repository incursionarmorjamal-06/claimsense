"""Redis delivery for PostgreSQL-owned triage jobs."""
from collections.abc import AsyncIterator
from typing import Literal

from redis.asyncio import Redis
from redis.exceptions import ResponseError

STREAM = "claimsense:triage"
GROUP = "triage-workers"


class TriageStream:
    def __init__(self, redis: Redis, consumer: str):
        self.redis = redis
        self.consumer = consumer
        self.reclaim_cursor = "0-0"

    async def ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(STREAM, GROUP, id="0-0", mkstream=True)
        except ResponseError as exc:
            if not str(exc).startswith("BUSYGROUP"):
                raise

    async def publish(self, job_id: int) -> None:
        await self.redis.xadd(STREAM, {"job_id": str(job_id)})

    async def deliver(
        self, idle_ms: int,
    ) -> AsyncIterator[tuple[str, int | None, Literal["read", "reclaim"]]]:
        cursor, pending, _ = await self.redis.xautoclaim(
            STREAM, GROUP, self.consumer, idle_ms, self.reclaim_cursor, count=1,
        )
        self.reclaim_cursor = cursor
        source: Literal["read", "reclaim"] = "reclaim"
        if not pending:
            source = "read"
            streams = await self.redis.xreadgroup(
                GROUP, self.consumer, {STREAM: ">"}, count=1, block=1000,
            )
            pending = [entry for _, entries in streams for entry in entries]
        for message_id, fields in pending:
            job_id = fields.get("job_id", "")
            valid = (set(fields) == {"job_id"} and job_id.isascii() and
                     job_id.isdecimal() and len(job_id) <= 19 and 0 < int(job_id) < 2**63)
            yield message_id, int(job_id) if valid else None, source

    async def acknowledge(self, message_id: str) -> None:
        # This stream has one consumer group. Delete only after acknowledgment,
        # in the same Redis transaction, so a crash cannot leave settled entries.
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.execute_command("XACK", STREAM, GROUP, message_id)
            pipe.execute_command("XDEL", STREAM, message_id)
            await pipe.execute()
