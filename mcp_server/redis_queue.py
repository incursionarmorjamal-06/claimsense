"""Redis Streams transport for PostgreSQL-owned payout jobs."""

from dataclasses import dataclass
from typing import Any, cast

from redis import Redis

from backend.app.observability import payout_span


@dataclass(frozen=True)
class StreamJob:
    message_id: str
    action_id: str
    lease_epoch: int


class RedisStreamsQueue:
    def __init__(
        self,
        client: Redis,
        *,
        stream: str = "claimsense:payouts",
        group: str = "payout-workers",
        consumer: str = "payout-worker",
    ) -> None:
        self.client = client
        self.stream = stream
        self.group = group
        self.consumer = consumer

    def ensure_group(self) -> None:
        try:
            self.client.xgroup_create(self.stream, self.group, id="0-0", mkstream=True)
        except Exception as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def publish(self, action_id: str, lease_epoch: int) -> str:
        with payout_span(action_id, lease_epoch, "publish"):
            message_id = self.client.xadd(
                self.stream,
                {
                    "action_id": action_id,
                    "lease_epoch": str(lease_epoch),
                },
            )
        return cast(str, message_id)

    def read(self, count: int = 10, block_ms: int = 1000) -> list[StreamJob]:
        rows = cast(
            list[Any],
            self.client.xreadgroup(
                self.group,
                self.consumer,
                {self.stream: ">"},
                count=count,
                block=block_ms,
            ),
        )
        jobs: list[StreamJob] = []
        for _, messages in rows:
            for message_id, fields in messages:
                jobs.append(
                    StreamJob(
                        message_id=message_id,
                        action_id=fields["action_id"],
                        lease_epoch=int(fields["lease_epoch"]),
                    )
                )
        return jobs

    def reclaim(self, min_idle_ms: int = 60_000, count: int = 10) -> list[StreamJob]:
        reclaimed = cast(
            tuple[Any, list[Any], Any],
            self.client.xautoclaim(
                self.stream,
                self.group,
                self.consumer,
                min_idle_ms,
                "0-0",
                count=count,
            ),
        )
        _, messages, _ = reclaimed
        return [
            StreamJob(
                message_id=message_id,
                action_id=fields["action_id"],
                lease_epoch=int(fields["lease_epoch"]),
            )
            for message_id, fields in messages
        ]

    def acknowledge(self, job: StreamJob) -> None:
        with payout_span(job.action_id, job.lease_epoch, "ack") as trace:
            acknowledged = self.client.xack(self.stream, self.group, job.message_id)
            trace["metadata"] = {"acknowledged": acknowledged == 1}
