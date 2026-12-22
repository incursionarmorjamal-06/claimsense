import hashlib
import json

import pytest
from starlette.testclient import TestClient

from mcp_server.dispatch import DeliveryState, LeasedPayout
from mcp_server.server import (
    CREDENTIALS,
    ApprovalDenied,
    ClaimEvidence,
    CommitReceipt,
    create_server,
)

TOKENS = {variable: f"fixture-{scope}" for variable, scope in CREDENTIALS.items()}


class FakeApprovals:
    def __init__(self):
        self.committed = []

    def authorize(self, approval_id, action_kind, *, expected_claim_id):
        if expected_claim_id != "C1":
            raise ApprovalDenied("claim_mismatch")
        if approval_id != f"approved:{action_kind}":
            raise ApprovalDenied("wrong_action")

    def commit(self, approval_id, action_kind, *, expected_claim_id):
        self.authorize(approval_id, action_kind, expected_claim_id=expected_claim_id)
        self.committed.append((approval_id, action_kind, expected_claim_id))
        return CommitReceipt(outcome_id="outcome-1", action_ids=["a1"])


class FakePayoutService:
    state = DeliveryState.SUCCEEDED
    payout = LeasedPayout("a1", 2, 1, 5000, "reviewed-destination")

    def __init__(self):
        self.delivered = []

    def active_payout(self, action_id, lease_epoch):
        if (action_id, lease_epoch) == (self.payout.action_id, self.payout.lease_epoch):
            return self.payout
        return None

    def deliver(self, payout):
        self.delivered.append(payout)
        return self.state


@pytest.fixture
def mcp_client(tmp_path):
    (tmp_path / "claims.json").write_text(json.dumps([
        {"claim_id": "C1", "status": "open", "policy_number": "P1",
         "customer_id": "U1", "product": "MOTOR", "incident_date": "2026-10-02",
         "claimant_statement": "Contact me at person@example.test",
         "vehicle": {"age_years": 2, "registration": "private"}},
        {"claim_id": "C2", "status": "open", "policy_number": "P2", "customer_id": "U2"},
    ]))
    version = hashlib.sha256(b"motor\nwording\0general wording").hexdigest()
    (tmp_path / "policies.json").write_text(json.dumps([
        {"policy_number": "P1", "product": "MOTOR", "sum_insured": 50000, "customer_id": "U1",
         "policy_version": version},
        {"policy_number": "P2", "product": "MOTOR", "sum_insured": 99999, "customer_id": "U2"},
    ]))
    (tmp_path / "claim_history.json").write_text(json.dumps([
        {"customer_id": "U1", "date": "2026-10-01", "status": "paid"},
        {"customer_id": "U2", "date": "2026-09-01"},
        {"customer_id": "U1", "date": "2026-10-02"},
        {"customer_id": "U1", "date": "2025-10-02"},
        {"customer_id": "U1", "date": "2025-10-01"},
    ]))
    root = tmp_path / "policy_wordings"
    root.mkdir()
    (root / "MOTOR.md").write_bytes(b"motor\r\nwording")
    (root / "GENERAL.md").write_text("general wording")
    evidence = ClaimEvidence(tmp_path, frozenset({"C1"}))
    approvals, payouts = FakeApprovals(), FakePayoutService()
    server = create_server(tokens=TOKENS, evidence=evidence, approvals=approvals,
                           outbox=payouts, dispatcher=payouts)
    with TestClient(server.http_app(path="/mcp", stateless_http=True, json_response=True)) as client:
        yield client, approvals, payouts


def call(client, tool, arguments, credential="MCP_READ_TOKEN"):
    headers = {"Accept": "application/json, text/event-stream"}
    if credential is not None:
        headers["Authorization"] = f"Bearer {TOKENS[credential]}"
    response = client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    })
    if credential is None:
        return response.status_code
    assert response.status_code == 200, response.text
    return response.json()["result"]


def error_code(result):
    assert result["isError"]
    return json.loads(result["content"][0]["text"])["code"]


def test_credentials_must_be_explicit_and_distinct(tmp_path):
    evidence = ClaimEvidence(tmp_path, frozenset())
    with pytest.raises(ValueError, match="configured"):
        create_server(tokens={}, evidence=evidence)
    with pytest.raises(ValueError, match="distinct"):
        create_server(tokens=dict.fromkeys(TOKENS, "same"), evidence=evidence)


def test_all_claims_includes_approved_without_expanding_scope(tmp_path):
    (tmp_path / "claims.json").write_text(json.dumps([
        {"claim_id": "C1", "status": "approved"},
        {"claim_id": "C2", "status": "open"},
    ]))
    evidence = ClaimEvidence(tmp_path, frozenset({"C1"}))
    assert evidence.open_claims() == []
    assert evidence.all_claims() == [{"claim_id": "C1", "status": "approved"}]


def test_reads_are_scoped_and_projected(mcp_client):
    client, _, _ = mcp_client
    assert call(client, "get_claim", {"claim_id": "C1"}, None) == 401
    listed = call(client, "list_open_claims", {})["structuredContent"]["result"]
    assert [row["claim_id"] for row in listed] == ["C1"]
    assert [row["claim_id"] for row in call(client, "list_claims", {})["structuredContent"]["result"]] == ["C1"]
    claim = call(client, "get_claim", {"claim_id": "C1"})["structuredContent"]
    assert claim["vehicle"] == {"age_years": 2}
    assert claim["claimant_statement"] == "Contact me at [EMAIL]"
    assert "policy_number" not in claim and "customer_id" not in claim
    policy = call(client, "get_policy", {"claim_id": "C1"})["structuredContent"]
    assert policy["sum_insured"] == 50000
    assert policy["claim_id"] == "C1" and policy["policy_number"] == "P1"
    assert "customer_id" not in policy
    history = call(client, "get_claim_history", {"claim_id": "C1"})["structuredContent"]
    assert history == {"prior_claim_count": 2}
    for tool in ("get_claim", "get_policy", "get_claim_history"):
        assert error_code(call(client, tool, {"claim_id": "C2"})) == "claim_unavailable"
    assert error_code(call(client, "get_claim", {"claim_id": "C1"}, "MCP_DECIDE_TOKEN")) == "forbidden"


@pytest.mark.parametrize(("tool", "credential"), [
    ("record_decision", "MCP_DECIDE_TOKEN"),
    ("request_documents", "MCP_DOCUMENT_TOKEN"),
    ("refer_to_siu", "MCP_SIU_TOKEN"),
])
def test_approval_binding_precedes_effect(mcp_client, tool, credential):
    client, approvals, _ = mcp_client
    request = {"claim_id": "C1", "approval_id": f"approved:{tool}"}
    assert error_code(call(client, tool, request)) == "forbidden"
    assert error_code(call(client, tool, {**request, "claim_id": "C2"}, credential)) == "claim_mismatch"
    assert error_code(call(client, tool, {**request, "approval_id": ""}, credential)) == "missing_approval"
    assert error_code(call(client, tool, {**request, "approval_id": "other"}, credential)) == "wrong_action"
    assert approvals.committed == []
    response = call(client, tool, request, credential)
    if tool == "record_decision":
        assert response["structuredContent"] == {"outcome_id": "outcome-1", "action_ids": ["a1"]}
        assert len(approvals.committed) == 1
    else:
        assert error_code(response) == "policy_disabled"
        assert approvals.committed == []


def test_dispatcher_uses_active_intent_and_its_amount(mcp_client):
    client, _, payouts = mcp_client
    payout = {"action_id": "a1", "lease_epoch": 2}
    assert error_code(call(client, "issue_payout", payout)) == "forbidden"
    assert error_code(call(client, "issue_payout", {**payout, "lease_epoch": 1},
                           "MCP_PAYOUT_TOKEN")) == "intent_unavailable"
    assert error_code(call(client, "issue_payout", {**payout, "action_id": "unknown"},
                           "MCP_PAYOUT_TOKEN")) == "intent_unavailable"
    assert call(client, "issue_payout", {**payout, "amount": 1}, "MCP_PAYOUT_TOKEN")["isError"]
    assert payouts.delivered == []
    result = call(client, "issue_payout", payout, "MCP_PAYOUT_TOKEN")
    assert result["structuredContent"] == {"action_id": "a1", "delivery_state": "SUCCEEDED"}
    assert payouts.delivered == [payouts.payout]


@pytest.mark.parametrize("state", [DeliveryState.PENDING, DeliveryState.UNKNOWN, DeliveryState.FAILED])
def test_payout_returns_actual_delivery_state(mcp_client, state):
    client, _, payouts = mcp_client
    payouts.state = state
    result = call(client, "issue_payout", {"action_id": "a1", "lease_epoch": 2}, "MCP_PAYOUT_TOKEN")
    assert result["structuredContent"] == {"action_id": "a1", "delivery_state": state.value}


@pytest.mark.parametrize("binding", [{"policy_version": None}, {"customer_id": "U2"}, {"product": "HOME"}])
def test_policy_requires_bound_version_customer_and_product(mcp_client, tmp_path, binding):
    client, _, _ = mcp_client
    file = tmp_path / "policies.json"
    rows = json.loads(file.read_text())
    rows[0].update(binding)
    file.write_text(json.dumps(rows))
    assert error_code(call(client, "get_policy", {"claim_id": "C1"})) == "policy_wording_unavailable"
