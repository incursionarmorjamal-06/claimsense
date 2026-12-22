"""PostgreSQL LangGraph checkpointer lifecycle."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

_CHECKPOINT_SETUP_LOCK = 45217004


@asynccontextmanager
async def postgres_checkpointer(dsn: str) -> AsyncGenerator[AsyncPostgresSaver, None]:
    async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
        await saver.conn.execute("SET ROLE claimsense_api_runtime")
        await saver.conn.execute("SET search_path TO claimsense_checkpoints")
        # Serialize schema setup across API workers and keep checkpoint tables
        # owned by the runtime group so API logins can be rotated.
        await saver.conn.execute("SELECT pg_advisory_lock(%s)", (_CHECKPOINT_SETUP_LOCK,))
        try:
            await saver.setup()
        finally:
            await saver.conn.execute("SELECT pg_advisory_unlock(%s)", (_CHECKPOINT_SETUP_LOCK,))
        yield saver
