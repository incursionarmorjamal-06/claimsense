import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from starlette.requests import Request

from backend.app.auth import AuthReviewer
from backend.app.routes import triage


def _authorized_request(monkeypatch, claim_ids=frozenset({"claim-1"})):
    async def current_reviewer(_request):
        return AuthReviewer(
            reviewer_id="handler", organization="Aster", role="reviewer",
            enabled=True, claim_ids=claim_ids,
            action_kinds=frozenset({"record_decision"}), payout_limit=500000,
        )

    monkeypatch.setattr(triage, "get_current_reviewer", current_reviewer)
    return Request({"type": "http", "headers": []})


class FakeResult:
    def __init__(self, rows=()):
        self.rows = list(rows)

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return self.rows


class FakeJournal:
    def __init__(self, events):
        self.events = list(events)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, query, params=()):
        if "pg_advisory_xact_lock_shared" in query:
            assert params == ("triage-events:thread-1",)
            return FakeResult()
        if "FROM triage_starts" in query:
            if "SELECT claim_id" in query:
                return FakeResult([("claim-1",)] if params == ("thread-1", "key-1") else [])
            if "claim_id=%s" in query:
                if len(params) == 3:
                    claim_id, thread_id, request_key = params
                    authorized = (claim_id, thread_id, request_key) == ("claim-1", "thread-1", "key-1")
                else:
                    claim_id, thread_id = params
                    authorized = (claim_id, thread_id) == ("claim-1", "thread-1")
            else:
                thread_id, request_key = params
                authorized = (thread_id, request_key) == ("thread-1", "key-1")
            if authorized:
                return FakeResult([(1,)])
            return FakeResult()

        if "SELECT 1 FROM triage_events" in query:
            seq, thread_id = params
            return FakeResult([(1,)] if thread_id == "thread-1" and any(
                row[0] == seq for row in self.events) else [])

        if "SELECT seq,event,payload FROM triage_events" in query:
            thread_id = params[0]
            if thread_id != "thread-1":
                return FakeResult()
            if "seq>%s" in query:
                cursor = params[1]
                rows = [row for row in self.events if row[0] > cursor]
            else:
                rows = self.events
            return FakeResult(sorted(rows, key=lambda row: row[0]))

        if "MAX(seq)" in query:
            return FakeResult([(max((row[0] for row in self.events), default=None),)])

        raise AssertionError(f"Unexpected journal query: {query}")


def _frames(text):
    return [frame for frame in text.split("\n\n") if frame]


def _event(frame):
    lines = frame.splitlines()
    return lines[1].removeprefix("event: "), json.loads(lines[2].removeprefix("data: "))


def test_missing_cursor_returns_consistent_snapshot(monkeypatch):
    journal = FakeJournal([
        (1, "status", {"node": "start"}),
        (2, "evidence", {"count": 2}),
        (3, "decision", {"status": "awaiting_approval"}),
    ])

    async def open_journal():
        return journal

    monkeypatch.setattr(triage, "_journal", open_journal)

    async def exercise():
        response = await triage.replay("claim-1", "thread-1", "", "key-1",
                                       request=_authorized_request(monkeypatch))
        body = "".join([chunk async for chunk in response.body_iterator])
        return _frames(body)

    frames = asyncio.run(exercise())
    assert _event(frames[0]) == ("snapshot", {
        "thread_id": "thread-1",
        "watermark": 3,
        "events": [
            {"seq": 1, "event": "status", "data": {"node": "start"}},
            {"seq": 2, "event": "evidence", "data": {"count": 2}},
            {"seq": 3, "event": "decision", "data": {"status": "awaiting_approval"}},
        ],
    })
    assert frames[0].startswith("id: thread-1.3\n")
    assert len(frames) == 1


@pytest.mark.parametrize("cursor", [
    "other-thread.2", "thread-1.2", "thread-1.invalid", "thread-1.9223372036854775808",
])
def test_foreign_or_expired_cursor_falls_back_to_snapshot(monkeypatch, cursor):
    journal = FakeJournal([
        (5, "status", {"node": "start"}),
        (6, "done", {"status": "assessed"}),
    ])

    async def open_journal():
        return journal

    monkeypatch.setattr(triage, "_journal", open_journal)

    async def exercise():
        response = await triage.replay("claim-1", "thread-1", cursor, "key-1",
                                       request=_authorized_request(monkeypatch))
        return "".join([chunk async for chunk in response.body_iterator])

    frames = _frames(asyncio.run(exercise()))
    assert _event(frames[0])[0] == "snapshot"
    assert _event(frames[0])[1]["watermark"] == 6
    assert len(frames) == 1


def test_valid_cursor_replays_only_subsequent_frames(monkeypatch):
    journal = FakeJournal([
        (1, "status", {"node": "start"}),
        (2, "evidence", {"count": 2}),
        (3, "done", {"status": "assessed"}),
    ])

    async def open_journal():
        return journal

    monkeypatch.setattr(triage, "_journal", open_journal)

    async def exercise():
        response = await triage.replay("claim-1", "thread-1", "thread-1.2", "key-1",
                                       request=_authorized_request(monkeypatch))
        return "".join([chunk async for chunk in response.body_iterator])

    frames = _frames(asyncio.run(exercise()))
    assert len(frames) == 1
    assert frames[0].startswith("id: thread-1.3\n")
    assert _event(frames[0]) == ("done", {"status": "assessed"})


def test_last_event_id_header_reconnects_over_http(monkeypatch):
    journal = FakeJournal([
        (1, "status", {"node": "start"}),
        (10**18, "evidence", {"count": 2}),
        (10**18 + 1, "done", {"status": "assessed"}),
    ])
    app = FastAPI()
    app.include_router(triage.router)

    async def open_journal():
        return journal

    monkeypatch.setattr(triage, "_journal", open_journal)
    monkeypatch.setenv("SIMULATED_CLAIM_IDS", "claim-1")
    monkeypatch.setenv("SIMULATED_AUTH_ENABLED", "true")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.get(
                "/claims/claim-1/events/thread-1",
                headers={"Idempotency-Key": "key-1", "Last-Event-ID": f"thread-1.{10**18}",
                         "X-Reviewer-ID": "handler"},
            )

    response = asyncio.run(exercise())
    assert response.status_code == 200
    frames = _frames(response.text)
    assert len(frames) == 1
    assert frames[0].startswith(f"id: thread-1.{10**18 + 1}\n")
    assert _event(frames[0]) == ("done", {"status": "assessed"})


def test_query_route_authorizes_replay_without_command_key(monkeypatch):
    journal = FakeJournal([(1, "done", {"status": "assessed"})])
    monkeypatch.setenv("SIMULATED_REVIEWER_IDS", "handler")

    async def open_journal():
        return journal

    monkeypatch.setattr(triage, "_journal", open_journal)
    monkeypatch.setenv("SIMULATED_CLAIM_IDS", "claim-1")
    monkeypatch.setenv("SIMULATED_AUTH_ENABLED", "true")
    app = FastAPI()
    app.include_router(triage.router)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            denied = await client.get(
                "/claims/claim-1/events", params={"thread_id": "thread-1"},
                headers={"X-Reviewer-ID": "other"},
            )
            accepted = await client.get(
                "/claims/claim-1/events", params={"thread_id": "thread-1"},
                headers={"X-Reviewer-ID": "handler"},
            )
            return denied, accepted

    denied, accepted = asyncio.run(exercise())
    assert denied.status_code == 403
    assert accepted.status_code == 200
    frames = _frames(accepted.text)
    assert _event(frames[0]) == ("snapshot", {
        "thread_id": "thread-1",
        "watermark": 1,
        "events": [{"seq": 1, "event": "done", "data": {"status": "assessed"}}],
    })


def test_append_after_snapshot_is_delivered_above_watermark(monkeypatch):
    journal = FakeJournal([
        (1, "status", {"node": "start"}),
        (2, "done", {"status": "assessed"}),
    ])

    async def open_journal():
        return journal

    monkeypatch.setattr(triage, "_journal", open_journal)

    async def exercise():
        response = await triage.replay("claim-1", "thread-1", "", "key-1",
                                       request=_authorized_request(monkeypatch))
        journal.events.append((3, "done", {"status": "recorded"}))
        return "".join([chunk async for chunk in response.body_iterator])

    frames = _frames(asyncio.run(exercise()))
    assert _event(frames[0])[1]["watermark"] == 2
    assert frames[1].startswith("id: thread-1.3\n")
    assert _event(frames[1]) == ("done", {"status": "recorded"})


def test_approval_binds_reviewer_header_and_streams_result(monkeypatch):
    journal = FakeJournal([(1, "approval_required", {"proposal_version": 2})])
    snapshot = SimpleNamespace(
        next=("approval_gate",),
        config={"configurable": {"checkpoint_id": "proposal-1"}},
        tasks=[SimpleNamespace(interrupts=[{}])],
        created_at=datetime.now(timezone.utc).isoformat(),
        values={
            "claim_id": "claim-1",
            "claim": {"claim_version": "a" * 64},
            "decision": "COVERED",
            "payout_amount": 1000,
        },
    )

    class FakeGraph:
        async def aget_state(self, config):
            return snapshot

    app = FastAPI()
    app.state.graph = FakeGraph()
    app.include_router(triage.router)

    async def open_journal():
        return journal

    async def launch(graph, thread_id, command):
        assert command.resume["approval_id"] == "durable-approval"
        journal.events.append((2, "done", {"status": "recorded"}))

    monkeypatch.setattr(triage, "_journal", open_journal)
    monkeypatch.setattr(triage, "_launch", launch)
    monkeypatch.setattr(triage, "stage_approval", lambda *_: "durable-approval")
    monkeypatch.setenv("DATABASE_URL", "test-dsn")
    monkeypatch.setattr(triage, "_running", {})
    monkeypatch.setattr(triage, "_claim_contract_version", lambda *_: _async_value(7))
    monkeypatch.setattr(
        triage, "_proposal_for_checkpoint",
        lambda *_: _async_value((2, 7, "a" * 64)),
    )
    monkeypatch.setattr(triage, "_latest_proposal_version", lambda *_: _async_value(2))

    class ReadClient:
        async def call(self, tool, arguments):
            assert (tool, arguments) == ("get_claim", {"claim_id": "claim-1"})
            return {"claim_version": "a" * 64}

    monkeypatch.setattr(triage, "_mcp_read", ReadClient())
    monkeypatch.setenv("SIMULATED_REVIEWER_IDS", "handler")
    monkeypatch.setenv("SIMULATED_CLAIM_IDS", "claim-1")
    monkeypatch.setenv("SIMULATED_AUTH_ENABLED", "true")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            endpoint = "/approvals/thread-1"
            payload = {
                "reviewer_id": "handler",
                "choice": "approve",
                "expected_claim_version": 7,
                "expected_proposal_version": 2,
            }
            headers = {"Idempotency-Key": "key-1"}
            missing = await client.post(endpoint, headers=headers, json=payload)
            assert missing.status_code == 403
            headers["X-Reviewer-ID"] = "other"
            denied = await client.post(endpoint, headers=headers, json=payload)
            assert denied.status_code == 403
            headers["X-Reviewer-ID"] = "handler"
            accepted = await client.post(endpoint, headers=headers, json=payload)
            return accepted

    response = asyncio.run(exercise())
    assert response.status_code == 200
    assert "event: done" in response.text
    assert '"status": "recorded"' in response.text


async def _async_value(value):
    return value


def test_replay_rejects_claim_switch(monkeypatch):
    journal = FakeJournal([])

    async def open_journal():
        return journal

    monkeypatch.setattr(triage, "_journal", open_journal)

    async def exercise():
        await triage.replay("claim-2", "thread-1", "", "key-1",
                            request=_authorized_request(monkeypatch))

    with pytest.raises(HTTPException) as error:
        asyncio.run(exercise())
    assert getattr(error.value, "status_code", None) == 403
