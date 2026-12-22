"""ClaimSense FastAPI service entrypoint."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import defaultdict
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, Error

from api.app.agent.graph import build_graph
from api.app.auth import ensure_bootstrap_reviewer
from api.app.auth import router as auth_router
from api.app.observability import flush_traces, instrumentation_error_count, is_enabled
from api.app.routes.triage import drain_runs
from api.app.routes.triage import router as triage_router
from db.migrate import migrate

logger = logging.getLogger(__name__)
DATA_DIR = os.environ.get("DATA_DIR", "./data")
MCP_URL = os.environ.get("MCP_URL", "http://localhost:8001/mcp")

@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(migrate)
    async with AsyncPostgresSaver.from_conn_string(os.environ["DATABASE_URL"]) as saver:
        await saver.setup()
        await ensure_bootstrap_reviewer()
        app.state.graph = build_graph(checkpointer=saver)
        try:
            yield
        finally:
            await drain_runs()
            try:
                await asyncio.wait_for(asyncio.to_thread(flush_traces), timeout=5)
            except TimeoutError:
                logger.warning("Timed out while flushing Langfuse observations at shutdown")


app = FastAPI(title="ClaimSense API", version="0.1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"],
                   allow_methods=["*"], allow_headers=["*"])
app.include_router(triage_router)
app.include_router(auth_router)

# simple in-process metrics
_metrics: defaultdict[str, float] = defaultdict(float)
_started = time.time()


def incr(name: str, amount: float = 1.0) -> None:
    _metrics[name] += amount


@app.get("/health")
async def health():
    checks = {"data_dir": os.path.isdir(DATA_DIR), "mcp_url": MCP_URL}
    checks["llm_key"] = bool(os.environ.get("OPENAI_API_KEY"))
    # cheap MCP reachability via TCP
    import socket
    from urllib.parse import urlparse
    try:
        u = urlparse(MCP_URL)
        with socket.create_connection((u.hostname, u.port or 80), timeout=1):
            checks["mcp_reachable"] = True
    except Exception:
        checks["mcp_reachable"] = False
    try:
        async with await AsyncConnection.connect(os.environ["DATABASE_URL"], connect_timeout=2):
            checks["postgres_reachable"] = True
    except Error:
        checks["postgres_reachable"] = False
    ok = checks["data_dir"] and checks["mcp_reachable"] and checks["postgres_reachable"]
    return {"status": "ok" if ok else "degraded", "checks": checks,
            "llm_mode": "live" if checks["llm_key"] else "offline"}


@app.get("/metrics", response_class=PlainTextResponse)
async def metrics():
    lines = [
        "# HELP claimsense_uptime_seconds Service uptime",
        "# TYPE claimsense_uptime_seconds gauge",
        f"claimsense_uptime_seconds {time.time() - _started:.0f}",
        "# HELP claimsense_langfuse_enabled Whether privacy-minimized Langfuse tracing is enabled",
        "# TYPE claimsense_langfuse_enabled gauge",
        f"claimsense_langfuse_enabled {int(is_enabled())}",
        "# HELP claimsense_langfuse_instrumentation_errors_total Langfuse instrumentation/configuration errors",
        "# TYPE claimsense_langfuse_instrumentation_errors_total counter",
        f"claimsense_langfuse_instrumentation_errors_total {instrumentation_error_count()}",
    ]
    for name, value in sorted(_metrics.items()):
        safe = name.replace("-", "_")
        lines += [f"# TYPE claimsense_{safe} counter", f"claimsense_{safe} {value}"]
    return "\n".join(lines) + "\n"


@app.get("/")
async def root():
    return {"service": "claimsense-api", "docs": "/docs"}
