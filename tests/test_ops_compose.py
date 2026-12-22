import json
import os
import runpy
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _available_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _compose(project: str, env_file: Path, *args: str, check: bool = True):
    return subprocess.run(
        ["docker", "compose", "--project-name", project, "--env-file", str(env_file), *args],
        cwd=ROOT,
        check=check,
        capture_output=True,
        text=True,
        timeout=900,
    )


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
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.status, response.read().decode("utf-8")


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


@pytest.mark.skipif(
    os.environ.get("CLAIMSENSE_COMPOSE_SMOKE") != "1" or shutil.which("docker") is None,
    reason="set CLAIMSENSE_COMPOSE_SMOKE=1 on a Docker-enabled runner",
)
def test_key_free_compose_startup_and_safe_replay():
    project = f"claimsense-smoke-{uuid.uuid4().hex[:8]}"
    claim_id = _approval_claim()
    api_port = _available_port()
    frontend_port = _available_port()
    while frontend_port == api_port:
        frontend_port = _available_port()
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
                    f"MCP_READ_CLAIM_IDS={claim_id}",
                    "MCP_READ_TOKEN=claimsense-smoke-read",
                    "MCP_DECIDE_TOKEN=claimsense-smoke-decide",
                    "MCP_DOCUMENT_TOKEN=claimsense-smoke-document",
                    "MCP_SIU_TOKEN=claimsense-smoke-siu",
                    "MCP_PAYOUT_TOKEN=claimsense-smoke-payout",
                    "OPENAI_API_KEY=",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        env_file.chmod(0o600)
        try:
            _compose(project, env_file, "config", "--quiet")
            _compose(project, env_file, "up", "--build", "-d")
            api_url = f"http://127.0.0.1:{api_port}"
            frontend_url = f"http://127.0.0.1:{frontend_port}"
            _wait_for(f"{api_url}/health", expect_json=True)
            _wait_for(f"{frontend_url}/")

            _, claims_body = _request(f"{frontend_url}/api/claims")
            assert claim_id in {row["claim_id"] for row in json.loads(claims_body)}
            _, metrics = _request(f"{api_url}/metrics")
            assert "claimsense_uptime_seconds" in metrics

            for service in ("api", "claims-mcp", "frontend"):
                uid = _compose(project, env_file, "exec", "-T", service, "id", "-u").stdout.strip()
                assert uid != "0", f"{service} must run as non-root"
            for service in ("api", "claims-mcp"):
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
            _, stream = _request(
                f"{api_url}/claims/{claim_id}/triage",
                method="POST",
                headers={"Accept": "text/event-stream", "Idempotency-Key": request_key},
                body=b"",
            )
            initial_frames = _frames(stream)
            approvals = [data for event, data, _ in initial_frames if event == "approval_required"]
            assert approvals, f"triage did not reach the approval gate: {stream}"
            approval = approvals[-1]
            thread_id = approval["thread_id"]

            _compose(project, env_file, "restart", "api")
            _wait_for(f"{api_url}/health", expect_json=True)
            _, replay = _request(
                f"{api_url}/claims/{claim_id}/events/{thread_id}",
                headers={"X-Reviewer-ID": "handler"},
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
            reject_body = json.dumps(
                {
                    "approve": False,
                    "reviewer": "handler",
                    "proposal_version": approval["proposal_version"],
                    "claim_version": approval["claim_version"],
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

            failure_project = f"{project}-migration-failure"
            failure_api_port = _available_port()
            failure_frontend_port = _available_port()
            while failure_frontend_port == failure_api_port:
                failure_frontend_port = _available_port()
            failure_env = Path(temp_dir) / "migration-failure.env"
            failure_env.write_text(
                env_file.read_text(encoding="utf-8")
                .replace(f"CLAIMSENSE_IMAGE_TAG={project}",
                         f"CLAIMSENSE_IMAGE_TAG={failure_project}")
                .replace(f"API_PUBLISHED_PORT={api_port}",
                         f"API_PUBLISHED_PORT={failure_api_port}")
                .replace(f"FRONTEND_PUBLISHED_PORT={frontend_port}",
                         f"FRONTEND_PUBLISHED_PORT={failure_frontend_port}"),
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
                for service in ("api", "claims-mcp"):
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
            logs = _compose(project, env_file, "logs", "--no-color", check=False)
            raise AssertionError(f"{exc}\nCompose logs:\n{logs.stdout}\n{logs.stderr}") from exc
        finally:
            _compose(project, env_file, "down", "--volumes", "--remove-orphans", check=False)
