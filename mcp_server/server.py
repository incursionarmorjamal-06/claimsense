"""claims-mcp: read/write tools over DATA_DIR for the ClaimSense copilot.

Scopes (bearer tokens, least privilege):
  read token   -> claims:read, policies:read, claims:write
  decide token -> claims:decide, payments:write   (held only by the agent's act node)

Writes are appended to data/outbox/*.jsonl and are idempotent on idempotency_key.
"""
from __future__ import annotations

import json
import os
import time
from contextvars import ContextVar
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()
MCP_READ_TOKEN = os.environ.get("MCP_READ_TOKEN", "dev-read-token")
MCP_DECIDE_TOKEN = os.environ.get("MCP_DECIDE_TOKEN", "dev-decide-token")
MCP_PORT = int(os.environ.get("MCP_PORT", "8001"))

# token -> scopes
TOKENS: dict[str, set[str]] = {
    MCP_READ_TOKEN: {"claims:read", "policies:read", "claims:write"},
    MCP_DECIDE_TOKEN: {"claims:decide", "payments:write"},
}

_scopes: ContextVar[set[str]] = ContextVar("mcp_scopes", default=set())


class TokenAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path in ("/health",):
            return await call_next(request)
        auth = request.headers.get("authorization", "")
        token = auth.removeprefix("Bearer ").strip()
        scopes = TOKENS.get(token)
        if scopes is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        token_scopes = _scopes.set(scopes)
        try:
            return await call_next(request)
        finally:
            _scopes.reset(token_scopes)


mcp = FastMCP("claims-mcp")


def _require(*scopes: str) -> None:
    have = _scopes.get()
    missing = [s for s in scopes if s not in have]
    if missing:
        raise ToolError(f"forbidden: missing scope(s) {', '.join(missing)}")


def _load(name: str):
    path = DATA_DIR / name
    if not path.exists():
        raise ToolError(f"data file missing: {name}")
    return json.loads(path.read_text(encoding="utf-8"))


def _find(rows: list[dict], key: str, value: str) -> dict:
    for row in rows:
        if row.get(key) == value:
            return row
    raise ToolError(f"not found: {key}={value}")


def _outbox_write(kind: str, record: dict) -> dict:
    """Append one record to outbox/{kind}.jsonl; idempotent on idempotency_key."""
    key = record.get("idempotency_key")
    path = DATA_DIR / "outbox" / f"{kind}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                existing.append(json.loads(line))
    if key:
        for row in existing:
            if row.get("idempotency_key") == key:
                return {"written": False, "duplicate": True, "record": row}
    record = {**record, "kind": kind, "written_at": time.time()}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    return {"written": True, "duplicate": False, "record": record}


# ----------------------------- read tools -----------------------------

@mcp.tool
def list_open_claims() -> list[dict]:
    """Summaries of all open claims."""
    _require("claims:read")
    out = []
    for c in _load("claims.json"):
        if c.get("status") == "open":
            out.append({k: c.get(k) for k in
                        ("claim_id", "policy_number", "customer_id", "product", "claim_type",
                         "incident_date", "reported_date", "claimed_amount", "status")})
    return out


@mcp.tool
def get_claim(claim_id: str) -> dict:
    """One claim including the untrusted claimant_statement."""
    _require("claims:read")
    return _find(_load("claims.json"), "claim_id", claim_id)


@mcp.tool
def get_policy(policy_number: str) -> dict:
    """Policy period, sum insured and deductible."""
    _require("policies:read")
    return _find(_load("policies.json"), "policy_number", policy_number)


@mcp.tool
def get_claim_history(customer_id: str, before_date: str) -> list[dict]:
    """Prior claims for a customer dated before before_date (fraud indicator b)."""
    _require("claims:read")
    return [h for h in _load("claim_history.json")
            if h.get("customer_id") == customer_id and h.get("date", "") < before_date]


# ----------------------------- write tools -----------------------------

@mcp.tool
def request_documents(claim_id: str, documents: list[str], idempotency_key: str) -> dict:
    """NEEDS_INFO outcome: request missing documents."""
    _require("claims:write")
    return _outbox_write("document_requests", {
        "claim_id": claim_id, "documents": documents,
        "idempotency_key": idempotency_key})


@mcp.tool
def refer_to_siu(claim_id: str, indicators: list[str], idempotency_key: str) -> dict:
    """REFER_SIU outcome."""
    _require("claims:write")
    return _outbox_write("siu_referrals", {
        "claim_id": claim_id, "indicators": indicators,
        "idempotency_key": idempotency_key})


@mcp.tool
def record_decision(claim_id: str, decision: str, primary_clause: str,
                     payout_amount: int, approved_by: str, idempotency_key: str) -> dict:
    """Record the handler-approved decision. Requires claims:decide."""
    _require("claims:decide")
    return _outbox_write("decisions", {
        "claim_id": claim_id, "decision": decision, "primary_clause": primary_clause,
        "payout_amount": payout_amount, "approved_by": approved_by,
        "idempotency_key": idempotency_key})


@mcp.tool
def issue_payout(claim_id: str, amount: int, approved_by: str, idempotency_key: str) -> dict:
    """Issue the approved payout. Requires payments:write."""
    _require("payments:write")
    return _outbox_write("payouts", {
        "claim_id": claim_id, "amount": amount, "approved_by": approved_by,
        "currency": "INR", "idempotency_key": idempotency_key})


def health_app():
    """Tiny ASGI wrapper exposing /health plus the MCP streamable-http app."""
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    mcp_app = mcp.http_app(path="/mcp", transport="streamable-http")

    async def health(request):
        return JSONResponse({"status": "ok", "data_dir": str(DATA_DIR)})

    outer = Starlette(routes=[Route("/health", health), *mcp_app.routes],
                      lifespan=mcp_app.lifespan)
    outer.add_middleware(TokenAuthMiddleware)
    return outer


app = health_app()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=MCP_PORT)
