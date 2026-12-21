"""ClaimSense FastAPI service entrypoint."""
from __future__ import annotations

import asyncio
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
from api.app.routes.triage import drain_runs, router as triage_router
from db.migrate import migrate

DATA_DIR = os.environ.get("DATA_DIR", "./data")
MCP_URL = os.environ.get("MCP_URL", "http://localhost:8001/mcp")

@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(migrate)
    async with AsyncPostgresSaver.from_conn_string(os.environ["DATABASE_URL"]) as saver:
        await saver.setup()
        app.state.graph = build_graph(checkpointer=saver)
        try:
            yield
        finally:
            await drain_runs()


app = FastAPI(title="ClaimSense API", version="0.1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"],
                   allow_methods=["*"], allow_headers=["*"])
app.include_router(triage_router)

# simple in-process metrics
_metrics = defaultdict(float)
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
    ]
    for name, value in sorted(_metrics.items()):
        safe = name.replace("-", "_")
        lines += [f"# TYPE claimsense_{safe} counter", f"claimsense_{safe} {value}"]
    return "\n".join(lines) + "\n"


@app.get("/")
async def root():
    return {"service": "claimsense-api", "docs": "/docs"}
