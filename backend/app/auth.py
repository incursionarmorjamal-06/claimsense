"""Password and JWT authentication with a database-backed reviewer registry."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass

import jwt
from fastapi import APIRouter, HTTPException, Request
from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, Field, field_validator


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer_id: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=8, max_length=256)

    @field_validator("reviewer_id")
    @classmethod
    def normalize_reviewer_id(cls, value: str) -> str:
        return value.strip().lower()


class LoginOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    reviewer_id: str
    organization: str
    role: str


@dataclass(frozen=True)
class AuthReviewer:
    reviewer_id: str
    organization: str
    role: str
    enabled: bool
    claim_ids: frozenset[str]
    action_kinds: frozenset[str]
    payout_limit: int


APP_ROLES = frozenset({"reviewer", "leader", "dev", "admin"})
ADMIN_ROLE = "admin"


def can_manage_users(role: str) -> bool:
    return role == ADMIN_ROLE


def can_access_claims(role: str) -> bool:
    return role in {"reviewer", ADMIN_ROLE}


def can_view_roi(role: str) -> bool:
    return role in {"leader", ADMIN_ROLE}


def can_debug_runs(role: str) -> bool:
    return role in {"dev", ADMIN_ROLE}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return "pbkdf2_sha256$200000$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, rounds_text, salt_text, digest_text = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        rounds = int(rounds_text)
        salt = base64.b64decode(salt_text, validate=True)
        expected = base64.b64decode(digest_text, validate=True)
    except (ValueError, binascii.Error):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
    return hmac.compare_digest(actual, expected)


def jwt_secret() -> str:
    secret = os.environ.get("JWT_SECRET", "")
    if not secret:
        if os.environ.get("SIMULATED_AUTH_ENABLED", "false").lower() == "true":
            return ""
        raise HTTPException(500, "JWT_SECRET is not configured")
    if len(secret) < 32:
        raise HTTPException(500, "JWT_SECRET must contain at least 32 characters")
    return secret


def make_token(reviewer: AuthReviewer) -> str:
    secret = jwt_secret()
    if not secret:
        raise HTTPException(503, "production authentication is not configured")
    now = int(time.time())
    ttl = int(os.environ.get("JWT_TTL_SECONDS", "300"))
    return jwt.encode({
        "sub": reviewer.reviewer_id,
        "org": reviewer.organization,
        "role": reviewer.role,
        "claim_ids": sorted(reviewer.claim_ids),
        "action_kinds": sorted(reviewer.action_kinds),
        "payout_limit": reviewer.payout_limit,
        "iat": now,
        "exp": now + ttl,
    }, secret, algorithm="HS256")


async def _journal() -> AsyncConnection:
    return await AsyncConnection.connect(os.environ["DATABASE_URL"])


async def ensure_bootstrap_reviewer() -> None:
    reviewer_id = os.environ.get("AUTH_BOOTSTRAP_REVIEWER_ID", "").strip().lower()
    password = os.environ.get("AUTH_BOOTSTRAP_PASSWORD", "")
    if not reviewer_id or not password:
        return
    if len(password) < 8:
        raise RuntimeError("AUTH_BOOTSTRAP_PASSWORD must contain at least 8 characters")
    role = os.environ.get("AUTH_BOOTSTRAP_ROLE", "reviewer").strip().lower()
    if role not in APP_ROLES:
        raise RuntimeError("AUTH_BOOTSTRAP_ROLE must be reviewer, leader, dev, or admin")
    if role == ADMIN_ROLE and os.environ.get("AUTH_DEFAULT_ADMIN_ENABLED", "false").lower() != "true":
        raise RuntimeError("AUTH_DEFAULT_ADMIN_ENABLED must be true to provision a bootstrap admin")
    organization = os.environ.get("AUTH_BOOTSTRAP_ORGANIZATION", "Aster")
    claim_ids = [value.strip() for value in os.environ.get("AUTH_BOOTSTRAP_CLAIM_IDS", "").split(",") if value.strip()]
    async with await _journal() as db:
        await db.execute(
            """INSERT INTO reviewers
               (reviewer_id,password_hash,organization,role,enabled,claim_ids,action_kinds,payout_limit)
               VALUES (%s,%s,%s,%s,true,%s,
                       ARRAY['record_decision']::text[],%s)
               ON CONFLICT (reviewer_id) DO UPDATE SET
                   password_hash=EXCLUDED.password_hash,
                   organization=EXCLUDED.organization,
                   role=EXCLUDED.role,
                   claim_ids=EXCLUDED.claim_ids,
                   action_kinds=EXCLUDED.action_kinds,
                   payout_limit=EXCLUDED.payout_limit,
                   updated_at=now()""",
            (reviewer_id, hash_password(password), organization, role, claim_ids,
             int(os.environ.get("AUTH_BOOTSTRAP_PAYOUT_LIMIT", "500000"))),
        )


async def ensure_simulated_reviewers() -> None:
    """Provision simulated-auth reviewers so approval commits resolve them."""
    if os.environ.get("SIMULATED_AUTH_ENABLED", "false").lower() != "true":
        return
    reviewer_ids = [
        value.strip().lower()
        for value in os.environ.get("SIMULATED_REVIEWER_IDS", "").split(",")
        if value.strip()
    ]
    if not reviewer_ids:
        return
    role = os.environ.get("SIMULATED_REVIEWER_ROLE", "reviewer").strip().lower()
    if role not in APP_ROLES:
        role = "reviewer"
    organization = os.environ.get("AUTH_BOOTSTRAP_ORGANIZATION", "Aster")
    claim_ids = [
        value.strip()
        for value in os.environ.get("SIMULATED_CLAIM_IDS", "").split(",")
        if value.strip()
    ]
    placeholder = hash_password(secrets.token_urlsafe(24))
    async with await _journal() as db:
        for reviewer_id in reviewer_ids:
            await db.execute(
                """INSERT INTO reviewers
                   (reviewer_id,password_hash,organization,role,enabled,claim_ids,action_kinds,payout_limit)
                   VALUES (%s,%s,%s,%s,true,%s,
                           ARRAY['record_decision']::text[],%s)
                   ON CONFLICT (reviewer_id) DO UPDATE SET
                       organization=EXCLUDED.organization,
                       role=EXCLUDED.role,
                       claim_ids=EXCLUDED.claim_ids,
                       action_kinds=EXCLUDED.action_kinds,
                       payout_limit=EXCLUDED.payout_limit,
                       updated_at=now()""",
                (reviewer_id, placeholder, organization, role, claim_ids,
                 int(os.environ.get("SIMULATED_PAYOUT_LIMIT", "500000"))),
            )


async def get_reviewer(reviewer_id: str) -> AuthReviewer | None:
    async with await _journal() as db:
        row = await (await db.execute(
            """SELECT reviewer_id,organization,role,enabled,claim_ids,action_kinds,payout_limit
               FROM reviewers WHERE reviewer_id=%s""",
            (reviewer_id,),
        )).fetchone()
    if row is None:
        return None
    return AuthReviewer(
        reviewer_id=row[0],
        organization=row[1],
        role=row[2],
        enabled=bool(row[3]),
        claim_ids=frozenset(row[4] or []),
        action_kinds=frozenset(row[5] or []),
        payout_limit=int(row[6]),
    )


async def get_current_reviewer(request: Request) -> AuthReviewer:
    authorization = request.headers.get("Authorization", "")
    if authorization.startswith("Bearer "):
        secret = jwt_secret()
        if not secret:
            raise HTTPException(503, "production authentication is not configured")
        token = authorization.removeprefix("Bearer ").strip()
        try:
            payload = jwt.decode(token, secret, algorithms=["HS256"])
        except jwt.PyJWTError:
            raise HTTPException(401, "invalid or expired access token")
        reviewer_id = payload.get("sub")
        if not isinstance(reviewer_id, str):
            raise HTTPException(401, "invalid access token")
        reviewer = await get_reviewer(reviewer_id)
        if reviewer is None or not reviewer.enabled:
            raise HTTPException(403, "reviewer is disabled or unknown")
        return reviewer

    if os.environ.get("SIMULATED_AUTH_ENABLED", "false").lower() != "true":
        raise HTTPException(401, "authentication required")
    reviewer_id = request.headers.get("X-Reviewer-ID")
    if not reviewer_id:
        raise HTTPException(403, "reviewer identity required")
    configured = {
        value.strip() for value in os.environ.get("SIMULATED_REVIEWER_IDS", "handler").split(",")
        if value.strip()
    }
    if reviewer_id not in configured:
        raise HTTPException(403, "unknown reviewer")
    claim_ids = frozenset(
        value.strip()
        for value in os.environ.get("SIMULATED_CLAIM_IDS", "").split(",")
        if value.strip()
    )
    role = os.environ.get("SIMULATED_REVIEWER_ROLE", "reviewer").strip().lower()
    if role not in APP_ROLES:
        role = "reviewer"
    return AuthReviewer(reviewer_id, "Aster", role, True,
                        claim_ids,
                        frozenset({"record_decision"}),
                        int(os.environ.get("SIMULATED_PAYOUT_LIMIT", "500000")))


router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=LoginOut)
async def login(body: LoginIn) -> LoginOut:
    if not jwt_secret():
        raise HTTPException(503, "production authentication is not configured")
    reviewer = await get_reviewer(body.reviewer_id)
    if reviewer is None or not reviewer.enabled:
        raise HTTPException(401, "invalid credentials")
    async with await _journal() as db:
        row = await (await db.execute(
            "SELECT password_hash FROM reviewers WHERE reviewer_id=%s",
            (body.reviewer_id,),
        )).fetchone()
    if row is None or not verify_password(body.password, row[0]):
        raise HTTPException(401, "invalid credentials")
    return LoginOut(
        access_token=make_token(reviewer),
        reviewer_id=reviewer.reviewer_id,
        organization=reviewer.organization,
        role=reviewer.role,
    )
