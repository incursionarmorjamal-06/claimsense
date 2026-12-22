"""PostgreSQL LangGraph checkpointer lifecycle."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection

_CHECKPOINT_SETUP_LOCK = 45217004


@asynccontextmanager
async def postgres_checkpointer(dsn: str) -> AsyncGenerator[AsyncPostgresSaver, None]:
    async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
        if not isinstance(saver.conn, AsyncConnection):
            raise TypeError("checkpointer requires a single PostgreSQL connection")
        conn = saver.conn
        await conn.execute("SET ROLE claimsense_api_runtime")
        await conn.execute("SET search_path TO claimsense_checkpoints")
        # Serialize schema setup across API workers and keep checkpoint tables
        # owned by the runtime group so API logins can be rotated.
        await conn.execute("SELECT pg_advisory_lock(%s)", (_CHECKPOINT_SETUP_LOCK,))
        try:
            await saver.setup()
        finally:
            await conn.execute("SELECT pg_advisory_unlock(%s)", (_CHECKPOINT_SETUP_LOCK,))
        yield saver
