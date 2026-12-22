"""ClaimSense FastAPI service entrypoint."""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
from collections import defaultdict
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, Error

from backend.app.agent.graph import build_graph
from backend.app.agent.llm import config_from_env
from backend.app.auth import ensure_bootstrap_reviewer, ensure_simulated_reviewers
from backend.app.auth import router as auth_router
from backend.app.observability import flush_traces, instrumentation_error_count, is_enabled
from backend.app.persistence.checkpointer import postgres_checkpointer
from backend.app.persistence.runtime import production_mode, verify_runtime_dsn
from backend.app.retrieval.embed import EMBEDDING_MODEL, configured_model
from backend.app.routes.admin import router as admin_router
from backend.app.routes.dashboards import router as dashboards_router
from backend.app.routes.intake import router as intake_router
from backend.app.routes.triage import assessment_router, drain_runs, evaluation_profile
from backend.app.routes.triage import router as triage_router
from db.migrate import migrate, verify_applied

logger = logging.getLogger(__name__)
DATA_DIR = os.environ.get("DATA_DIR", "./data")
MCP_URL = os.environ.get("MCP_URL", "http://localhost:8001/mcp")


def _validate_production_api(dsn: str) -> None:
    if os.environ.get("SIMULATED_AUTH_ENABLED", "").strip().lower() == "true":
        raise RuntimeError("Production requires authenticated reviewers")
    if os.environ.get("CLAIMSENSE_PROFILE", "interactive") != "interactive":
        raise RuntimeError("Production requires the interactive API profile")
    if os.environ.get("AUTH_BOOTSTRAP_PASSWORD") or os.environ.get("MIGRATION_DATABASE_URL"):
        raise RuntimeError("Provision reviewers and run migrations outside the production API")
    if len(os.environ.get("JWT_SECRET", "").encode()) < 32:
        raise RuntimeError("Production JWT_SECRET must contain at least 32 bytes")
    config = config_from_env()
    if config.provider == "offline" or not config.api_key:
        raise RuntimeError("Production assessment requires a configured live model")
    if urlsplit(config.base_url).scheme != "https":
        raise RuntimeError("Production assessment requires an HTTPS provider endpoint")
    embedding_url = os.environ.get("EMBEDDING_BASE_URL") or "https://api.openai.com/v1"
    if configured_model() != EMBEDDING_MODEL and urlsplit(embedding_url).scheme != "https":
        raise RuntimeError("Production embeddings require an HTTPS provider endpoint")
    if not os.environ.get("MCP_READ_TOKEN") or not os.environ.get("MCP_DECIDE_TOKEN"):
        raise RuntimeError("Production requires scoped MCP credentials")
    if os.environ["MCP_READ_TOKEN"] == os.environ["MCP_DECIDE_TOKEN"]:
        raise RuntimeError("Production MCP credentials must be distinct")
    verify_runtime_dsn(dsn, "claimsense_api_runtime")
    verify_applied(dsn)


@asynccontextmanager
async def lifespan(app: FastAPI):
    dsn = os.environ["DATABASE_URL"]
    production = production_mode()
    evaluation = evaluation_profile()
    if production:
        await asyncio.to_thread(_validate_production_api, dsn)
    async with AsyncExitStack() as resources:
        if not evaluation:
            if production:
                saver = await resources.enter_async_context(postgres_checkpointer(dsn))
            else:
                await asyncio.to_thread(migrate)
                saver = await resources.enter_async_context(AsyncPostgresSaver.from_conn_string(dsn))
                await saver.setup()
                await ensure_bootstrap_reviewer()
                await ensure_simulated_reviewers()
            app.state.graph = build_graph(checkpointer=saver)
        try:
            yield
        finally:
            if not evaluation:
                await drain_runs()
            try:
                await asyncio.wait_for(asyncio.to_thread(flush_traces), timeout=5)
            except TimeoutError:
                logger.warning("Timed out while flushing Langfuse observations at shutdown")


app = FastAPI(title="ClaimSense API", version="0.1.0", lifespan=lifespan)
origins = [origin.strip() for origin in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",") if origin.strip()]
if "*" in origins:
    raise RuntimeError("CORS_ALLOWED_ORIGINS requires explicit origins")
if origins:
    app.add_middleware(
        CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"], allow_headers=["*"],
    )
app.include_router(auth_router)
if evaluation_profile():
    app.include_router(assessment_router)
else:
    app.include_router(triage_router)
    app.include_router(admin_router)
    app.include_router(dashboards_router)
    app.include_router(intake_router)

_metrics: defaultdict[str, float] = defaultdict(float)
_started = time.time()


def incr(name: str, amount: float = 1.0) -> None:
    _metrics[name] += amount


def _mcp_reachable() -> bool:
    try:
        url = urlsplit(MCP_URL)
        port = url.port or (443 if url.scheme == "https" else 80)
        with socket.create_connection((url.hostname or "", port), timeout=1):
            return True
    except (ValueError, OSError):
        return False


@app.get("/health")
async def health():
    checks = {
        "data_dir": os.path.isdir(DATA_DIR),
        "mcp_reachable": await asyncio.to_thread(_mcp_reachable),
    }
    try:
        async with await AsyncConnection.connect(os.environ["DATABASE_URL"], connect_timeout=2):
            checks["postgres_reachable"] = True
    except Error:
        checks["postgres_reachable"] = False
    ok = all(checks.values())
    live = bool(os.environ.get("OPENAI_API_KEY")) and os.environ.get("LLM_PROVIDER") != "offline"
    return JSONResponse(
        {"status": "ok" if ok else "degraded", "checks": checks, "llm_mode": "live" if live else "offline"},
        status_code=200 if ok else 503,
    )


@app.get("/metrics")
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
    return PlainTextResponse("\n".join(lines) + "\n")


@app.get("/")
async def root():
    return {"service": "claimsense-backend", "docs": "/docs"}
