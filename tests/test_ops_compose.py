import json
import os
import runpy
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _available_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _compose(
    project: str, env_file: Path, *args: str, check: bool = True,
    env: dict[str, str] | None = None,
):
    command = ["docker", "compose", "--project-name", project, "--env-file", str(env_file), *args]
    attempts = 2 if check and "config" in args else 1
    for attempt in range(attempts):
        try:
            return subprocess.run(
                command,
                cwd=ROOT,
                check=check,
                capture_output=True,
                text=True,
                timeout=900,
                env=env,
            )
        except subprocess.CalledProcessError:
            if attempt == attempts - 1:
                raise


def _approval_claim() -> str:
    generate = runpy.run_path(str(ROOT / "scripts" / "generate_claims_data.py"))["generate"]
    with tempfile.TemporaryDirectory() as temp_dir:
        output = Path(temp_dir)
        generate(42, 60, output)
        for line in (output / "ground_truth.jsonl").read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["requires_approval"]:
                return row["claim_id"]
    raise AssertionError("smoke fixture has no approval-required claims")


def _request(url: str, *, method: str = "GET", headers: dict | None = None, body: bytes | None = None):
    request = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise AssertionError(f"HTTP {exc.code} for {url}: {detail}") from exc


def _wait_for(url: str, *, expect_json: bool = False) -> str:
    deadline = time.monotonic() + 180
    last_error = None
    while time.monotonic() < deadline:
        try:
            _, body = _request(url)
            if expect_json:
                if json.loads(body).get("status") != "ok":
                    raise AssertionError(f"service is not ready: {body}")
            return body
        except (OSError, ValueError, AssertionError) as exc:
            last_error = exc
            time.sleep(2)
    raise AssertionError(f"service did not become ready at {url}: {last_error}")


def _frames(stream: str) -> list[tuple[str, dict, str]]:
    frames = []
    for frame in stream.split("\n\n"):
        event = None
        event_id = ""
        data = None
        for line in frame.splitlines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("id: "):
                event_id = line[4:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if event and data is not None:
            frames.append((event, data, event_id))
    return frames


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Compose is required")
def test_observability_profile_compose_configuration():
    project = f"claimsense-config-{uuid.uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory() as temp_dir:
        env_file = Path(temp_dir) / "compose.env"
        env_file.write_text(
            "\n".join(
                [
                    "POSTGRES_PASSWORD=claimsense-config-password",
                    "MCP_READ_TOKEN=claimsense-config-read",
                    "MCP_DECIDE_TOKEN=claimsense-config-decide",
                    "MCP_DOCUMENT_TOKEN=claimsense-config-document",
                    "MCP_SIU_TOKEN=claimsense-config-siu",
                    "MCP_PAYOUT_TOKEN=claimsense-config-payout",
                    "JWT_SECRET=" + "a" * 48,
                    "AUTH_BOOTSTRAP_PASSWORD=config-bootstrap-password",
                    "SIMULATED_AUTH_ENABLED=false",
                    "LANGFUSE_ENABLED=false",
                    "LANGFUSE_SALT=config-salt",
                    "LANGFUSE_ENCRYPTION_KEY=" + "a" * 64,
                    "LANGFUSE_NEXTAUTH_SECRET=config-nextauth",
                    "LANGFUSE_POSTGRES_PASSWORD=config-postgres",
                    "LANGFUSE_CLICKHOUSE_PASSWORD=config-clickhouse",
                    "LANGFUSE_REDIS_AUTH=config-redis",
                    "LANGFUSE_MINIO_ROOT_PASSWORD=config-minio",
                    "LANGFUSE_INIT_ORG_ID=config-org",
                    "LANGFUSE_INIT_PROJECT_ID=config-project",
                    "LANGFUSE_INIT_PROJECT_PUBLIC_KEY=pk-lf-config",
                    "LANGFUSE_INIT_PROJECT_SECRET_KEY=sk-lf-config",
                    "LANGFUSE_INIT_USER_EMAIL=config@example.invalid",
                    "LANGFUSE_INIT_USER_PASSWORD=config-user-password",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        _compose(project, env_file, "config", "--quiet")
        services = _compose(
            project, env_file, "--profile", "observability", "config", "--services"
        ).stdout.splitlines()
        assert {
            "langfuse-postgres",
            "langfuse-clickhouse",
            "langfuse-minio",
            "langfuse-redis",
            "langfuse-worker",
            "langfuse-web",
        }.issubset(services)


@pytest.mark.skipif(
    os.environ.get("CLAIMSENSE_COMPOSE_SMOKE") != "1" or shutil.which("docker") is None,
    reason="set CLAIMSENSE_COMPOSE_SMOKE=1 on a Docker-enabled runner",
)
def test_key_free_compose_startup_and_safe_replay():
    project = f"claimsense-smoke-{uuid.uuid4().hex[:8]}"
    claim_id = _approval_claim()
    api_port = _available_port()
    frontend_port = _available_port()
    mobile_port = _available_port()
    while len({api_port, frontend_port, mobile_port}) < 3:
        frontend_port = _available_port()
        mobile_port = _available_port()
    with tempfile.TemporaryDirectory() as temp_dir:
        env_file = Path(temp_dir) / "compose.env"
        env_file.write_text(
            "\n".join(
                [
                    "POSTGRES_PASSWORD=claimsense-smoke-only",
                    f"CLAIMSENSE_IMAGE_TAG={project}",
                    "DATA_SEED=42",
                    "DATA_CLAIMS=60",
                    "API_BIND_ADDRESS=127.0.0.1",
                    f"API_PUBLISHED_PORT={api_port}",
                    "FRONTEND_BIND_ADDRESS=127.0.0.1",
                    f"FRONTEND_PUBLISHED_PORT={frontend_port}",
                    "MOBILE_BIND_ADDRESS=127.0.0.1",
                    f"MOBILE_PUBLISHED_PORT={mobile_port}",
                    f"MCP_READ_CLAIM_IDS={claim_id}",
                    f"AUTH_BOOTSTRAP_CLAIM_IDS={claim_id}",
                    "AUTH_BOOTSTRAP_PAYOUT_LIMIT=1000000000",
                    "MCP_READ_TOKEN=claimsense-smoke-read",
                    "MCP_DECIDE_TOKEN=claimsense-smoke-decide",
                    "MCP_DOCUMENT_TOKEN=claimsense-smoke-document",
                    "MCP_SIU_TOKEN=claimsense-smoke-siu",
                    "MCP_PAYOUT_TOKEN=claimsense-smoke-payout",
                    "JWT_SECRET=" + "b" * 48,
                    "AUTH_BOOTSTRAP_PASSWORD=smoke-bootstrap-password",
                    "SIMULATED_AUTH_ENABLED=false",
                    "OPENAI_API_KEY=",
                    "LANGFUSE_ENABLED=false",
                    "LANGFUSE_VERSION=4.75.0",
                    "LANGFUSE_SALT=smoke-langfuse-salt",
                    "LANGFUSE_ENCRYPTION_KEY=" + "a" * 64,
                    "LANGFUSE_NEXTAUTH_SECRET=smoke-nextauth-secret",
                    "LANGFUSE_POSTGRES_PASSWORD=smoke-langfuse-postgres",
                    "LANGFUSE_CLICKHOUSE_PASSWORD=smoke-clickhouse-password",
                    "LANGFUSE_REDIS_AUTH=smoke-redis-password",
                    "LANGFUSE_MINIO_ROOT_USER=langfuse",
                    "LANGFUSE_MINIO_ROOT_PASSWORD=smoke-minio-password",
                    "LANGFUSE_INIT_ORG_ID=smoke-org",
                    "LANGFUSE_INIT_PROJECT_ID=smoke-project",
                    "LANGFUSE_INIT_PROJECT_PUBLIC_KEY=pk-lf-smoke-public",
                    "LANGFUSE_INIT_PROJECT_SECRET_KEY=sk-lf-smoke-secret",
                    "LANGFUSE_INIT_USER_EMAIL=smoke@example.invalid",
                    "LANGFUSE_INIT_USER_PASSWORD=smoke-user-password",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        env_file.chmod(0o600)
        try:
            _compose(project, env_file, "config", "--quiet")
            _compose(project, env_file, "--profile", "observability", "config", "--quiet")
            _compose(project, env_file, "--profile", "dispatch", "up", "--build", "-d")
            api_url = f"http://127.0.0.1:{api_port}"
            frontend_url = f"http://127.0.0.1:{frontend_port}"
            _wait_for(f"{api_url}/health", expect_json=True)
            _wait_for(f"{frontend_url}/")

            _, login_body = _request(
                f"{frontend_url}/api/auth/login",
                method="POST",
                headers={"Content-Type": "application/json"},
                body=json.dumps({
                    "reviewer_id": "handler",
                    "password": "smoke-bootstrap-password",
                }).encode(),
            )
            token = json.loads(login_body)["access_token"]
            auth_headers = {"Authorization": f"Bearer {token}"}
            _, claims_body = _request(
                f"{frontend_url}/api/claims", headers=auth_headers
            )
            assert claim_id in {row["claim_id"] for row in json.loads(claims_body)}
            _, metrics = _request(f"{api_url}/metrics")
            assert "claimsense_uptime_seconds" in metrics

            for service in ("backend", "claims-mcp", "frontend"):
                uid = _compose(project, env_file, "exec", "-T", service, "id", "-u").stdout.strip()
                assert uid != "0", f"{service} must run as non-root"
            for service in ("backend", "claims-mcp"):
                _compose(
                    project,
                    env_file,
                    "exec",
                    "-T",
                    service,
                    "python",
                    "-c",
                    "from pathlib import Path; root=Path('/data'); "
                    "assert (root/'claims.json').is_file(); "
                    "assert not (root/'customers.json').exists(); "
                    "assert not (root/'ground_truth.jsonl').exists()",
                )

            request_key = f"compose-smoke-{uuid.uuid4().hex}"
            _compose(project, env_file, "stop", "claimsense-redis")
            with ThreadPoolExecutor(max_workers=1) as pool:
                start = pool.submit(
                    _request,
                    f"{api_url}/claims/{claim_id}/triage",
                    method="POST",
                    headers={
                        **auth_headers,
                        "Accept": "text/event-stream",
                        "Idempotency-Key": request_key,
                    },
                    body=b"",
                )
                try:
                    deadline = time.monotonic() + 10
                    pending = ""
                    while time.monotonic() < deadline:
                        pending = _compose(
                            project, env_file, "exec", "-T", "postgres",
                            "psql", "-U", "claimsense", "-d", "claimsense", "-Atc",
                            "SELECT count(*) FROM triage_jobs "
                            "WHERE status='pending' AND published_at IS NULL",
                        ).stdout.strip()
                        if pending == "1":
                            break
                        time.sleep(0.2)
                    assert pending == "1"
                    assert not start.done(), "triage executed before Redis delivery"
                finally:
                    _compose(project, env_file, "start", "claimsense-redis")
                _, stream = start.result(timeout=30)
            initial_frames = _frames(stream)
            approvals = [data for event, data, _ in initial_frames if event == "approval_required"]
            assert approvals, f"triage did not reach the approval gate: {stream}"
            approval = approvals[-1]
            assert isinstance(approval["claim_version"], int) and approval["claim_version"] > 0
            assert isinstance(approval["proposal_version"], int) and approval["proposal_version"] > 0
            thread_id = approval["thread_id"]

            _compose(project, env_file, "restart", "backend")
            _wait_for(f"{api_url}/health", expect_json=True)
            _, replay = _request(
                f"{api_url}/claims/{claim_id}/events/{thread_id}",
                headers={**auth_headers, "X-Reviewer-ID": "handler"},
            )
            replay_frames = _frames(replay)
            snapshots = [data for event, data, _ in replay_frames if event == "snapshot"]
            assert snapshots
            assert any(event["event"] == "approval_required" for event in snapshots[-1]["events"])

            before = _compose(
                project,
                env_file,
                "exec",
                "-T",
                "postgres",
                "psql",
                "-U",
                "claimsense",
                "-d",
                "claimsense",
                "-Atc",
                "SELECT COUNT(*) FROM outcomes",
            ).stdout.strip()
            edit_body = json.dumps(
                {
                    "reviewer_id": "handler",
                    "choice": "edit",
                    "expected_claim_version": approval["claim_version"],
                    "expected_proposal_version": approval["proposal_version"],
                    "payout_override": 1,
                    "note": "Smoke-test correction",
                }
            ).encode()
            _, edit_stream = _request(
                f"{api_url}/approvals/{thread_id}",
                method="POST",
                headers={
                    "Accept": "text/event-stream",
                    "Content-Type": "application/json",
                    "Idempotency-Key": request_key,
                    "X-Reviewer-ID": "handler",
                    **auth_headers,
                },
                body=edit_body,
            )
            revised_approvals = [
                data for event, data, _ in _frames(edit_stream)
                if event == "approval_required"
            ]
            assert revised_approvals, f"edit did not create a new proposal: {edit_stream}"
            revised = revised_approvals[-1]
            assert revised["proposal_version"] > approval["proposal_version"]
            reject_body = json.dumps(
                {
                    "reviewer_id": "handler",
                    "choice": "reject",
                    "expected_proposal_version": revised["proposal_version"],
                    "expected_claim_version": revised["claim_version"],
                }
            ).encode()
            _, rejection_stream = _request(
                f"{api_url}/approvals/{thread_id}",
                method="POST",
                headers={
                    "Accept": "text/event-stream",
                    "Content-Type": "application/json",
                    "Idempotency-Key": request_key,
                    "X-Reviewer-ID": "handler",
                    **auth_headers,
                },
                body=reject_body,
            )
            assert any(event == "done" for event, _, _ in _frames(rejection_stream))
            after = _compose(
                project,
                env_file,
                "exec",
                "-T",
                "postgres",
                "psql",
                "-U",
                "claimsense",
                "-d",
                "claimsense",
                "-Atc",
                "SELECT COUNT(*) FROM outcomes",
            ).stdout.strip()
            assert after == before

            payout_key = f"compose-payout-{uuid.uuid4().hex}"
            _, payout_triage = _request(
                f"{api_url}/claims/{claim_id}/triage", method="POST",
                headers={**auth_headers, "Idempotency-Key": payout_key}, body=b"",
            )
            payout_proposal = next(data for event, data, _ in _frames(payout_triage)
                                   if event == "approval_required")
            _, outcome_stream = _request(
                f"{api_url}/approvals/{payout_proposal['thread_id']}", method="POST",
                headers={**auth_headers, "Idempotency-Key": payout_key,
                         "Content-Type": "application/json"},
                body=json.dumps({
                    "reviewer_id": "handler", "choice": "approve",
                    "expected_claim_version": payout_proposal["claim_version"],
                    "expected_proposal_version": payout_proposal["proposal_version"],
                }).encode(),
            )
            done = [data for event, data, _ in _frames(outcome_stream) if event == "done"]
            assert done and done[-1]["status"] == "recorded", outcome_stream
            action_id = done[-1]["action_id"]
            assert action_id
            for _ in range(30):
                _, delivery = _request(
                    f"{frontend_url}/api/claims/{claim_id}/payouts/{action_id}", headers=auth_headers,
                )
                receipt = json.loads(delivery)
                if receipt["delivery_state"] == "SUCCEEDED":
                    break
                time.sleep(1)
            assert receipt["delivery_state"] == "SUCCEEDED", receipt
            assert receipt["receipt"]
            stream_size = _compose(
                project, env_file, "exec", "-T", "claimsense-redis",
                "redis-cli", "XLEN", "claimsense:payouts",
            ).stdout.strip()
            assert stream_size == "1"
            _compose(project, env_file, "restart", "claimsense-redis")
            for _ in range(20):
                persisted = _compose(
                    project, env_file, "exec", "-T", "claimsense-redis",
                    "redis-cli", "XLEN", "claimsense:payouts", check=False,
                )
                if persisted.stdout.strip() == "1":
                    break
                time.sleep(1)
            assert persisted.stdout.strip() == "1", persisted.stderr
            duplicate = _compose(
                project, env_file, "exec", "-T", "claimsense-redis", "redis-cli", "XADD",
                "claimsense:payouts", "*", "action_id", action_id, "lease_epoch", "1",
            ).stdout.strip()
            for _ in range(20):
                group = json.loads(_compose(
                    project, env_file, "exec", "-T", "claimsense-redis",
                    "redis-cli", "--json", "XINFO", "GROUPS", "claimsense:payouts",
                ).stdout)[0]
                if group["last-delivered-id"] == duplicate and group["pending"] == 0:
                    break
                time.sleep(1)
            assert group["last-delivered-id"] == duplicate and group["pending"] == 0
            payout_count = _compose(
                project, env_file, "exec", "-T", "claims-mcp", "python", "-c",
                "import sqlite3; db = sqlite3.connect('/simulator/payouts.sqlite'); "
                "print(db.execute('SELECT COUNT(*) FROM simulated_payouts').fetchone()[0])",
            ).stdout.strip()
            assert payout_count == "1"

            failure_project = f"{project}-migration-failure"
            failure_api_port = _available_port()
            failure_frontend_port = _available_port()
            failure_mobile_port = _available_port()
            while len({failure_api_port, failure_frontend_port, failure_mobile_port}) < 3:
                failure_frontend_port = _available_port()
                failure_mobile_port = _available_port()
            failure_env = Path(temp_dir) / "migration-failure.env"
            failure_env.write_text(
                env_file.read_text(encoding="utf-8")
                .replace(f"CLAIMSENSE_IMAGE_TAG={project}",
                         f"CLAIMSENSE_IMAGE_TAG={failure_project}")
                .replace(f"API_PUBLISHED_PORT={api_port}",
                         f"API_PUBLISHED_PORT={failure_api_port}")
                .replace(f"FRONTEND_PUBLISHED_PORT={frontend_port}",
                         f"FRONTEND_PUBLISHED_PORT={failure_frontend_port}")
                .replace(f"MOBILE_PUBLISHED_PORT={mobile_port}",
                         f"MOBILE_PUBLISHED_PORT={failure_mobile_port}"),
                encoding="utf-8",
            )
            failure_override = Path(temp_dir) / "migration-failure.yml"
            failure_override.write_text(
                "services:\n"
                "  bootstrap:\n"
                "    environment:\n"
                "      DATABASE_URL: postgresql://claimsense:wrong-password@postgres:5432/claimsense\n",
                encoding="utf-8",
            )
            try:
                failed_start = _compose(
                    failure_project,
                    failure_env,
                    "-f",
                    "docker-compose.yml",
                    "-f",
                    str(failure_override),
                    "up",
                    "--build",
                    "-d",
                    check=False,
                )
                assert failed_start.returncode != 0, "invalid migration credentials must fail bootstrap"
                for service in ("backend", "claims-mcp"):
                    containers = _compose(
                        failure_project,
                        failure_env,
                        "-f",
                        "docker-compose.yml",
                        "-f",
                        str(failure_override),
                        "ps",
                        "-q",
                        service,
                    ).stdout.strip()
                    assert not containers, f"{service} ran despite failed bootstrap"
            finally:
                _compose(
                    failure_project,
                    failure_env,
                    "-f",
                    "docker-compose.yml",
                    "-f",
                    str(failure_override),
                    "down",
                    "--volumes",
                    "--remove-orphans",
                    check=False,
                )
        except Exception as exc:
            logs = _compose(project, env_file, "--profile", "dispatch", "logs", "--no-color", check=False)
            raise AssertionError(f"{exc}\nCompose logs:\n{logs.stdout}\n{logs.stderr}") from exc
        finally:
            _compose(project, env_file, "--profile", "dispatch", "down", "--volumes", "--remove-orphans", check=False)


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Compose is required")
def test_production_compose_uses_separate_runtime_logins_without_seed(tmp_path):
    names = (
        "CLAIMSENSE_IMAGE_TAG", "API_DATABASE_URL", "DECISION_DATABASE_URL",
        "EVIDENCE_DATABASE_URL", "POSTGRES_CA_FILE", "POLICY_DATA_DIR", "JWT_SECRET",
        "MCP_READ_CLAIM_IDS", "MCP_READ_TOKEN", "MCP_DECIDE_TOKEN", "MCP_DOCUMENT_TOKEN",
        "MCP_SIU_TOKEN", "MCP_PAYOUT_TOKEN", "OPENAI_API_KEY", "LLM_MODEL",
        "EMBEDDING_MODEL", "LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY", "REDIS_IMAGE", "REDIS_PASSWORD",
    )
    env_file = tmp_path / "production.env"
    env_file.write_text("".join(f"{name}=test-{name.lower()}\n" for name in names))
    clean_env = {key: value for key, value in os.environ.items() if key not in names}
    result = _compose(
        "claimsense-production-config", env_file, "-f", "compose.production.yml",
        "config", "--format", "json", check=False, env=clean_env,
    )
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    assert set(services) == {"agent-worker", "backend", "claims-mcp", "dispatcher", "frontend", "redis"}
    assert {name for name, service in services.items() if service.get("ports")} == {"frontend"}
    assert services["frontend"]["ports"][0]["host_ip"] == "127.0.0.1"
    api = services["backend"]["environment"]
    worker = services["agent-worker"]["environment"]
    mcp = services["claims-mcp"]["environment"]
    assert api["CLAIMSENSE_ENV"] == "production"
    assert api["AGENT_EXECUTION"] == "queue"
    assert api["DATABASE_URL"] == "test-api_database_url"
    assert worker["DATABASE_URL"] == "test-api_database_url"
    assert worker["AGENT_REDIS_URL"] == "redis://:test-redis_password@redis:6379/0"
    assert "queue" in services["agent-worker"]["networks"]
    assert mcp["DATABASE_URL"] == "test-decision_database_url"
    assert mcp["EVIDENCE_DATABASE_URL"] == "test-evidence_database_url"
    assert {"MIGRATION_DATABASE_URL", "AUTH_BOOTSTRAP_PASSWORD", "DATA_SEED"}.isdisjoint(api)
