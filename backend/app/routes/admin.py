"""Admin-only reviewer registry management."""
from __future__ import annotations

import os
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.auth import AuthReviewer, get_current_reviewer, hash_password

RoleName = Literal["reviewer", "leader", "dev", "admin"]
ALLOWED_ACTION_KINDS = frozenset({"record_decision"})


class UserCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer_id: str = Field(min_length=3, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    password: str = Field(min_length=8, max_length=256)
    organization: str = Field(min_length=1, max_length=128)
    role: RoleName
    enabled: bool = True
    claim_ids: list[str] = Field(default_factory=list, max_length=256)
    action_kinds: list[str] = Field(default_factory=list, max_length=16)
    payout_limit: int = Field(default=0, ge=0)

    @field_validator("reviewer_id")
    @classmethod
    def normalize_reviewer_id(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("action_kinds")
    @classmethod
    def validate_action_kinds(cls, value: list[str]) -> list[str]:
        unknown = sorted(set(value) - ALLOWED_ACTION_KINDS)
        if unknown:
            raise ValueError(f"unsupported action kinds: {', '.join(unknown)}")
        return value


class UserUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str | None = Field(default=None, min_length=8, max_length=256)
    organization: str | None = Field(default=None, min_length=1, max_length=128)
    role: RoleName | None = None
    enabled: bool | None = None
    claim_ids: list[str] | None = Field(default=None, max_length=256)
    action_kinds: list[str] | None = Field(default=None, max_length=16)
    payout_limit: int | None = Field(default=None, ge=0)

    @field_validator("action_kinds")
    @classmethod
    def validate_action_kinds(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return value
        unknown = sorted(set(value) - ALLOWED_ACTION_KINDS)
        if unknown:
            raise ValueError(f"unsupported action kinds: {', '.join(unknown)}")
        return value


class UserOut(BaseModel):
    reviewer_id: str
    organization: str
    role: str
    enabled: bool
    claim_ids: list[str]
    action_kinds: list[str]
    payout_limit: int
    updated_at: datetime


router = APIRouter(prefix="/admin", tags=["admin"])


async def _journal() -> AsyncConnection:
    return await AsyncConnection.connect(os.environ["DATABASE_URL"])


async def require_admin(request: Request) -> AuthReviewer:
    reviewer = await get_current_reviewer(request)
    if reviewer.role != "admin":
        raise HTTPException(403, "admin role required")
    return reviewer


def _user_out(row) -> UserOut:
    return UserOut(
        reviewer_id=row[0],
        organization=row[1],
        role=row[2],
        enabled=bool(row[3]),
        claim_ids=list(row[4] or []),
        action_kinds=list(row[5] or []),
        payout_limit=int(row[6]),
        updated_at=row[7],
    )


_SELECT = """SELECT reviewer_id,organization,role,enabled,claim_ids,action_kinds,payout_limit,updated_at
             FROM reviewers"""


@router.get("/users", response_model=list[UserOut])
async def list_users(request: Request):
    await require_admin(request)
    async with await _journal() as db:
        rows = await (await db.execute(f"{_SELECT} ORDER BY reviewer_id")).fetchall()
    return [_user_out(row) for row in rows]


@router.post("/users", response_model=UserOut, status_code=201)
async def create_user(body: UserCreateIn, request: Request):
    await require_admin(request)
    async with await _journal() as db:
        result = await db.execute(
            """INSERT INTO reviewers
               (reviewer_id,password_hash,organization,role,enabled,claim_ids,action_kinds,payout_limit)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (reviewer_id) DO NOTHING""",
            (
                body.reviewer_id,
                hash_password(body.password),
                body.organization,
                body.role,
                body.enabled,
                body.claim_ids,
                body.action_kinds,
                body.payout_limit,
            ),
        )
        if result.rowcount == 0:
            raise HTTPException(409, "reviewer ID is already registered")
        row = await (await db.execute(
            f"{_SELECT} WHERE reviewer_id=%s",
            (body.reviewer_id,),
        )).fetchone()
    if row is None:
        raise HTTPException(500, "created user unavailable")
    return _user_out(row)


@router.patch("/users/{reviewer_id}", response_model=UserOut)
async def update_user(reviewer_id: str, body: UserUpdateIn, request: Request):
    current = await require_admin(request)
    fields = body.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(422, "no fields to update")
    if current.reviewer_id == reviewer_id and fields.get("enabled") is False:
        raise HTTPException(409, "cannot disable your own account")

    assignments: list[str] = []
    params: list[object] = []
    if "password" in fields:
        assignments.append("password_hash=%s")
        params.append(hash_password(str(fields.pop("password"))))
    for key in ("organization", "role", "enabled", "claim_ids", "action_kinds", "payout_limit"):
        if key in fields:
            assignments.append(f"{key}=%s")
            params.append(fields[key])
    assignments.append("updated_at=now()")
    params.append(reviewer_id)

    async with await _journal() as db:
        result = await db.execute(
            f"UPDATE reviewers SET {', '.join(assignments)} WHERE reviewer_id=%s",
            tuple(params),
        )
        if result.rowcount == 0:
            raise HTTPException(404, "reviewer not found")
        row = await (await db.execute(
            f"{_SELECT} WHERE reviewer_id=%s",
            (reviewer_id,),
        )).fetchone()
    if row is None:
        raise HTTPException(500, "updated user unavailable")
    return _user_out(row)
