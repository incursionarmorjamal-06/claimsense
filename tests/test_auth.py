"""App-owned JWT and reviewer registry boundary tests."""
from __future__ import annotations

import asyncio

import httpx
import jwt
import pytest
from fastapi import FastAPI, HTTPException
from starlette.requests import Request

from backend.app import auth
from backend.app.auth import AuthReviewer, hash_password, make_token, verify_password
from backend.app.routes import triage


def reviewer() -> AuthReviewer:
    return AuthReviewer(
        reviewer_id="handler",
        organization="Aster",
        role="reviewer",
        enabled=True,
        claim_ids=frozenset({"CLM-1"}),
        action_kinds=frozenset({"record_decision"}),
        payout_limit=500000,
    )


def test_password_hash_round_trip_and_wrong_password():
    encoded = hash_password("correct horse battery")
    assert verify_password("correct horse battery", encoded)
    assert not verify_password("wrong password", encoded)


def test_jwt_contains_reviewer_scope_and_expires(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "x" * 48)
    monkeypatch.setenv("JWT_TTL_SECONDS", "60")
    token = make_token(reviewer())
    payload = jwt.decode(token, "x" * 48, algorithms=["HS256"])
    assert payload["sub"] == "handler"
    assert payload["org"] == "Aster"
    assert payload["claim_ids"] == ["CLM-1"]
    assert payload["action_kinds"] == ["record_decision"]
    assert payload["exp"] - payload["iat"] == 60


def test_jwt_defaults_to_five_minute_lifetime(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "x" * 48)
    monkeypatch.delenv("JWT_TTL_SECONDS", raising=False)
    token = make_token(reviewer())
    payload = jwt.decode(token, "x" * 48, algorithms=["HS256"])
    assert payload["exp"] - payload["iat"] == 300


def test_short_jwt_secret_is_rejected(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "short")
    monkeypatch.setenv("SIMULATED_AUTH_ENABLED", "false")
    with pytest.raises(HTTPException) as exc:
        make_token(reviewer())
    assert exc.value.status_code == 500


def test_simulated_auth_is_disabled_by_default(monkeypatch):
    from backend.app.auth import get_current_reviewer

    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.delenv("SIMULATED_AUTH_ENABLED", raising=False)
    request = Request({
        "type": "http",
        "headers": [(b"x-reviewer-id", b"handler")],
    })
    with pytest.raises(HTTPException) as exc:
        asyncio.run(get_current_reviewer(request))
    assert exc.value.status_code == 401


def test_empty_claim_scope_lists_nothing_and_denies_claim_and_triage_routes(monkeypatch):
    calls = []
    monkeypatch.setenv("CLAIMSENSE_PROFILE", "interactive")

    class ReadClient:
        async def call(self, tool, args=None):
            calls.append((tool, args))
            return [
                {"claim_id": "CLM-1", "product": "MOTOR", "claim_type": "collision",
                 "claimed_amount": 1000, "incident_date": "2026-01-01",
                 "reported_date": "2026-01-02", "status": "open"},
            ]

    async def current_reviewer(_request):
        return AuthReviewer(
            "handler", "Aster", "reviewer", True, frozenset(),
            frozenset({"record_decision"}), 500000,
        )

    monkeypatch.setattr(triage, "_mcp_read", ReadClient())
    monkeypatch.setattr(triage, "get_current_reviewer", current_reviewer)
    app = FastAPI()
    app.include_router(triage.router)

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            queue = await client.get("/claims")
            detail = await client.get("/claims/CLM-1")
            start = await client.post(
                "/claims/CLM-1/triage", headers={"Idempotency-Key": "scope-test"}
            )
            evaluation = await client.post("/claims/CLM-1/triage/run")
            monkeypatch.setenv("CLAIMSENSE_PROFILE", "evaluation")
            scoped_evaluation = await client.post("/claims/CLM-1/triage/run")
            return queue, detail, start, evaluation, scoped_evaluation

    queue, detail, start, evaluation, scoped_evaluation = asyncio.run(exercise())
    assert queue.status_code == 200 and queue.json() == []
    assert detail.status_code == 403
    assert start.status_code == 403
    assert evaluation.status_code == 404
    assert scoped_evaluation.status_code == 403
    assert calls == [("list_open_claims", None)]


class FakeAuthConnection:
    def __init__(self, rowcount: int = 1):
        self.rowcount = rowcount
        self.query = ""
        self.params = ()

    async def __aenter__(self):
        return self

    async def __aexit__(self, _type, _value, _traceback):
        return False

    async def execute(self, query, params=()):
        self.query = query
        self.params = params
        return self


def test_role_helpers_scope_workspaces():
    assert auth.can_access_claims("reviewer")
    assert auth.can_access_claims("admin")
    assert not auth.can_access_claims("leader")
    assert not auth.can_access_claims("dev")
    assert auth.can_view_roi("leader")
    assert auth.can_view_roi("admin")
    assert not auth.can_view_roi("reviewer")
    assert not auth.can_view_roi("dev")
    assert auth.can_debug_runs("dev")
    assert auth.can_debug_runs("admin")
    assert not auth.can_debug_runs("reviewer")
    assert not auth.can_debug_runs("leader")


def test_admin_routes_require_admin_role(monkeypatch):
    from backend.app.routes import admin, dashboards

    leader = AuthReviewer(
        "leader-1", "Aster", "leader", True, frozenset(), frozenset(), 0
    )
    admin_user = AuthReviewer(
        "admin-1", "Aster", "admin", True, frozenset(), frozenset(), 0
    )

    async def leader_current(_request):
        return leader

    monkeypatch.setattr(admin, "get_current_reviewer", leader_current)
    monkeypatch.setattr(dashboards, "get_current_reviewer", leader_current)
    with pytest.raises(HTTPException) as admin_exc:
        asyncio.run(admin.require_admin(None))
    assert admin_exc.value.status_code == 403
    assert asyncio.run(dashboards.require_roi(None)).reviewer_id == "leader-1"
    with pytest.raises(HTTPException) as debug_exc:
        asyncio.run(dashboards.require_debug(None))
    assert debug_exc.value.status_code == 403

    async def admin_current(_request):
        return admin_user

    monkeypatch.setattr(admin, "get_current_reviewer", admin_current)
    monkeypatch.setattr(dashboards, "get_current_reviewer", admin_current)
    assert asyncio.run(admin.require_admin(None)).reviewer_id == "admin-1"
    assert asyncio.run(dashboards.require_roi(None)).reviewer_id == "admin-1"
    assert asyncio.run(dashboards.require_debug(None)).reviewer_id == "admin-1"


def test_bootstrap_admin_requires_explicit_local_enablement(monkeypatch):
    monkeypatch.setenv("AUTH_BOOTSTRAP_REVIEWER_ID", "admin")
    monkeypatch.setenv("AUTH_BOOTSTRAP_ROLE", "admin")
    monkeypatch.setenv("AUTH_BOOTSTRAP_PASSWORD", "admin123")
    monkeypatch.delenv("AUTH_DEFAULT_ADMIN_ENABLED", raising=False)

    with pytest.raises(RuntimeError, match="AUTH_DEFAULT_ADMIN_ENABLED"):
        asyncio.run(auth.ensure_bootstrap_reviewer())

    monkeypatch.setenv("AUTH_DEFAULT_ADMIN_ENABLED", "true")
    connection = FakeAuthConnection()

    async def journal():
        return connection

    monkeypatch.setattr(auth, "_journal", journal)
    asyncio.run(auth.ensure_bootstrap_reviewer())

    assert connection.params[0] == "admin"
    assert verify_password("admin123", connection.params[1])
    assert connection.params[3] == "admin"
