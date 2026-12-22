import asyncio
import json
import os
from pathlib import Path

import pytest
from starlette.requests import Request

from backend.app.agent import graph
from backend.app.auth import AuthReviewer
from backend.app.retrieval.manifest import default_manifest
from backend.app.routes import triage
from eval.harness import aggregate, score_case


def test_referral_and_primary_scores_use_the_correct_denominators():
    expected = {"claim_id": "C1", "decision": "REFER_SIU", "primary_clause": "GEN-3.1",
                "fraud_indicators": ["a", "b"]}
    actual = {"decision": "COVERED", "primary_clause": "MOTOR-2.1",
              "cited_clauses": ["MOTOR-2.1", "GEN-3.1"], "fraud_indicators": ["a"]}
    report = aggregate([score_case(expected, actual)])
    assert report["primary_clause_accuracy"] == 0
    assert report["fraud_recall"] == 0
    assert report["fraud_indicator_recall"] == 0.5


def test_assessment_uses_read_tools_without_creating_a_checkpoint(monkeypatch, tmp_path):
    data_dir = Path(graph.DATA_DIR)
    claim = json.loads((data_dir / "claims.json").read_text())[0]
    policy = next(row for row in json.loads((data_dir / "policies.json").read_text())
                  if row["policy_number"] == claim["policy_number"])
    policy["claim_id"] = claim["claim_id"]
    touched = []

    async def read(self, tool, args=None):
        assert args == {"claim_id": claim["claim_id"]}
        touched.append(tool)
        return {
            "get_claim": {
                **{key: value for key, value in claim.items()
                   if key not in {"policy_number", "customer_id"}},
                "claim_version": "a" * 64,
            },
            "get_policy": {key: value for key, value in policy.items()
                           if key != "customer_id"},
            "get_claim_history": {"prior_claim_count": 0},
        }[tool]

    monkeypatch.setattr(graph.McpClient, "call", read)
    monkeypatch.setattr(graph.llm, "API_KEY", "")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("CLAIMSENSE_PROFILE", "evaluation")

    async def current_reviewer(_request):
        return AuthReviewer(
            "handler", "Aster", "reviewer", True, frozenset({claim["claim_id"]}),
            frozenset({"record_decision"}), 500000,
        )

    async def contract_version(_claim_id, _fingerprint):
        return 1

    monkeypatch.setattr(triage, "get_current_reviewer", current_reviewer)
    monkeypatch.setattr(triage, "_claim_contract_version", contract_version)
    request = Request({"type": "http", "headers": []})
    result = asyncio.run(triage.triage_run(claim["claim_id"], request))
    assert result.status == "assessed"
    assert result.claim_version == 1
    assert touched == ["get_claim", "get_policy", "get_claim_history"]
    assert not list(tmp_path.iterdir())


def test_start_replay_and_review_bind_to_one_version(postgres_url, monkeypatch):
    import httpx
    import psycopg
    from fastapi import FastAPI
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from backend.app.approval.postgres import PostgresApprovalBackend

    data_dir = Path(graph.DATA_DIR)
    claims = json.loads((data_dir / "claims.json").read_text())
    policies = {row["policy_number"]: row for row in json.loads((data_dir / "policies.json").read_text())}
    truth = [json.loads(line) for line in (data_dir / "ground_truth.jsonl").read_text().splitlines()]
    claim_id = next(row["claim_id"] for row in truth if row["decision"] == "COVERED"
                    and row["payout_amount"] > 0)
    claim = next(row for row in claims if row["claim_id"] == claim_id)
    monkeypatch.setenv("SIMULATED_AUTH_ENABLED", "true")
    monkeypatch.setenv("SIMULATED_CLAIM_IDS", claim_id)
    claim["claim_version"] = "a" * 64
    revision = next(entry["revision"] for entry in default_manifest(data_dir / "policy_wordings")["entries"]
                    if entry["product"] == claim["product"])
    policy = {**policies[claim["policy_number"]], "claim_id": claim_id, "policy_version": revision}
    commits = []
    backend = PostgresApprovalBackend(postgres_url)
    with psycopg.connect(postgres_url) as db:
        db.execute("INSERT INTO claims (claim_id, claim_version) VALUES (%s,%s)",
                   (claim_id, claim["claim_version"]))
        db.execute(
            """INSERT INTO reviewers
                   (reviewer_id, password_hash, organization, role, claim_ids, action_kinds, payout_limit)
               VALUES ('handler','fixture','Aster','reviewer',%s,ARRAY['record_decision'],500000)""",
            ([claim_id],),
        )

    async def tools(self, name, args=None):
        if name == "record_decision":
            commits.append(args)
            receipt = await asyncio.to_thread(
                backend.commit, args["approval_id"], name, expected_claim_id=args["claim_id"],
            )
            return {"outcome_id": receipt.outcome_id, "action_ids": list(receipt.action_ids)}
        return {"get_claim": claim, "get_policy": policy,
                "get_claim_history": {"prior_claim_count": 0}}[name]

    monkeypatch.setattr(graph.McpClient, "call", tools)
    monkeypatch.setattr(graph.llm, "API_KEY", "")
    app = FastAPI()
    app.include_router(triage.router)

    def approval(stream):
        for frame in stream.split("\n\n"):
            lines = frame.splitlines()
            if len(lines) == 3 and lines[1] == "event: approval_required":
                return json.loads(lines[2].removeprefix("data: "))
        raise AssertionError(stream)

    async def exercise(saver):
        app.state.graph = graph.build_graph(checkpointer=saver)
        headers = {"Idempotency-Key": "test-start", "X-Reviewer-ID": "handler"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            start_url = f"/claims/{claim_id}/triage"
            start = await client.post(start_url, headers=headers)
            reviewed = approval(start.text)
            thread = reviewed["thread_id"]
            assert (await client.post(start_url, headers=headers)).text == start.text
            replay = await client.get(f"/claims/{claim_id}/events/{thread}", headers=headers)
            start_frames = [frame.splitlines() for frame in start.text.strip().split("\n\n")]
            expected_events = [
                {"seq": int(event_id.rsplit(".", 1)[1]),
                 "event": event.removeprefix("event: "),
                 "data": json.loads(data.removeprefix("data: "))}
                for event_id, event, data in start_frames
            ]
            event_id, event, data = replay.text.strip().splitlines()
            assert event_id == start_frames[-1][0]
            assert event == "event: snapshot"
            assert json.loads(data.removeprefix("data: ")) == {
                "thread_id": thread,
                "watermark": expected_events[-1]["seq"],
                "events": expected_events,
            }
            endpoint = f"/approvals/{thread}"
            payload = {
                "reviewer_id": "handler",
                "choice": "approve",
                "expected_claim_version": reviewed["claim_version"],
                "expected_proposal_version": reviewed["proposal_version"],
            }
            edited = await client.post(endpoint, headers=headers, json={
                **payload, "choice": "edit", "payout_override": 1,
                "note": "Corrected amount"})
            revised = approval(edited.text)
            assert revised["payload"]["payout_amount"] == 1
            assert not commits
            stale = await client.post(endpoint, headers=headers, json=payload)
            assert stale.status_code == 409
            approve_revision = {**payload, "expected_proposal_version": revised["proposal_version"]}
            accepted = await client.post(endpoint, headers=headers, json=approve_revision)
            assert '"status": "recorded"' in accepted.text
            retry = await client.post(endpoint, headers=headers, json=approve_revision)
            assert '"status": "recorded"' in retry.text
            assert len(commits) == 1 and set(commits[0]) == {"claim_id", "approval_id"}
            first_id = commits[0]["approval_id"]
            assert backend.commit(first_id, "record_decision", expected_claim_id=claim_id).action_ids
            with psycopg.connect(postgres_url) as db:
                assert db.execute("SELECT amount FROM payout_outbox").fetchall() == [(1,)]
                assert db.execute("SELECT status FROM claims WHERE claim_id=%s", (claim_id,)).fetchone() == ("approved",)

    async def run():
        async with AsyncPostgresSaver.from_conn_string(postgres_url) as saver:
            await saver.setup()
            await exercise(saver)

    asyncio.run(run())


@pytest.fixture
def postgres_url(monkeypatch):
    import uuid

    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    from db.migrate import migrate

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration")
    schema = "test_" + uuid.uuid4().hex
    identifier = sql.Identifier(schema)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
        try:
            isolated_url = make_conninfo(url, options=f"-c search_path={schema}")
            monkeypatch.setenv("DATABASE_URL", isolated_url)
            migrate()
            yield isolated_url
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(identifier))


def test_decision_tool_denies_writes_without_the_approval_service(postgres_url):
    import psycopg
    from starlette.testclient import TestClient

    from mcp_server.server import CREDENTIALS, ClaimEvidence, create_server

    claim = json.loads((Path(graph.DATA_DIR) / "claims.json").read_text())[0]
    tokens = {key: f"fixture-{scope}" for key, scope in CREDENTIALS.items()}
    evidence = ClaimEvidence(Path(graph.DATA_DIR), frozenset({claim["claim_id"]}))
    server = create_server(tokens=tokens, evidence=evidence)
    with TestClient(server.http_app(path="/mcp", stateless_http=True, json_response=True)) as client:
        response = client.post("/mcp", headers={
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {tokens['MCP_DECIDE_TOKEN']}",
        }, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "record_decision", "arguments": {
                "claim_id": claim["claim_id"], "approval_id": "approval-unavailable",
            }},
        })
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"]
    assert json.loads(result["content"][0]["text"]) == {
        "code": "approval_service_unavailable", "retryable": True,
    }
    with psycopg.connect(postgres_url) as db:
        assert db.execute("SELECT action_id FROM outcomes").fetchall() == []
        assert db.execute("SELECT action_id FROM payout_intents").fetchall() == []
