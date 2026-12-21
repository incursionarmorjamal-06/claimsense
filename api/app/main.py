"""ClaimSense FastAPI service entrypoint."""
from __future__ import annotations

import os
import time
from collections import defaultdict

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse

from api.app.routes.triage import router as triage_router

DATA_DIR = os.environ.get("DATA_DIR", "./data")
MCP_URL = os.environ.get("MCP_URL", "http://localhost:8001/mcp")

app = FastAPI(title="ClaimSense API", version="0.1.0")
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
    ok = checks["data_dir"] and checks["mcp_reachable"]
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
