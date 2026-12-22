# ClaimSense

ClaimSense is a full-stack insurance claims triage copilot for Aster General
Insurance. It screens evidence, applies deterministic coverage and fraud rules,
retrieves policy clauses, calculates payouts, streams progress, and requires a
human approval before consequential actions are recorded.

## Product flow

1. Open the claims queue and select a claim.
2. Start triage and follow live status, evidence, guard and decision events.
3. Review the decision, cited clauses, rationale, payout breakdown and guard
   findings.
4. Approve, edit with a required note, or reject the proposal.
5. Inspect the recorded outcome and delivery state.

The default mode is deterministic and key-free. An optional OpenAI-compatible
model is used only for bounded structured assessment; fraud rules, settlement
math and final validation remain deterministic.

## Current capabilities

- FastAPI REST/SSE backend and React 19/Vite frontend
- LangGraph workflow with PostgreSQL checkpoints
- Scoped FastMCP tools and five distinct bearer credentials
- PII screening and prompt-injection flagging
- BM25 policy-clause retrieval and citation validation
- Deterministic MOTOR, HOME and TRAVEL settlement calculations
- Approval gate for covered and not-covered decisions
- Transactional outcome, audit and outbox persistence
- Idempotent action keys and a separate payout dispatcher
- SSE replay and snapshot fallback after API restart
- Generated, configurable synthetic data and golden-set evaluation
- Self-hosted Langfuse traces with model attempts, token usage, cost and
  deterministic evaluation scores
- Optional Redis Streams payout dispatch with publish, pickup and acknowledgment traces

The demo runs on PostgreSQL with pgvector and uses generated evidence files
and BM25 retrieval. The API saves each interactive triage job in PostgreSQL
and relays its ID through the `claimsense:triage` Redis Stream. The agent
worker starts or resumes LangGraph, which fetches claim data through MCP.
The optional dispatch profile uses a separate stream for approved payout jobs.

## Quick start

Requirements: Docker with Compose v2.

```bash
cp .env.example .env
```

Set `POSTGRES_PASSWORD`, five distinct `MCP_*_TOKEN` values and the
`LANGFUSE_*` secrets in `.env` as described in [SETUP.md](SETUP.md). Set
`LANGFUSE_ENABLED=true` to export traces. Leave `OPENAI_API_KEY` empty for
offline mode.

```bash
docker compose config --quiet
docker compose --profile observability --profile dispatch config --quiet
docker compose --profile observability --profile dispatch up --build -d --wait
```

- Frontend: http://localhost:5173
- API: http://localhost:8000
- Langfuse: http://localhost:3000
- API docs: http://localhost:8000/docs
- Health: http://localhost:8000/health
- Metrics: http://localhost:8000/metrics

Langfuse uses its own PostgreSQL, ClickHouse, Redis and MinIO storage under the
`observability` profile. The `dispatch` profile adds the payout worker and its
separate Redis instance. See [SETUP.md](SETUP.md#3-start-with-docker) for the
full rebuild command, health checks and how to read the new traces.

## Safety and approval model

App-owned JWT login is backed by the durable `reviewers` registry with
reviewer, leader, dev, and admin roles. Admins create users and assign roles,
claim scopes, action kinds, and payout limits from the admin console; the
public sign-in screen is login-only. The API rechecks the reviewer, enabled
state, claim scope, action scope, payout limit, claim version and proposal
version at approval.
`SIMULATED_AUTH_ENABLED=true` is available only for local test fixtures;
production Compose requires `JWT_SECRET`, `AUTH_BOOTSTRAP_PASSWORD` and
`SIMULATED_AUTH_ENABLED=false`.
Every write is separate from the model and is authorized only by the MCP
service using scoped credentials.

Synthetic fixtures exclude `customers.json` and `ground_truth.jsonl` from
runtime containers. Claimant statements are screened for PII and instruction-like
text before entering workflow state, prompts or streamed results.

## Evaluation evidence

The repository contains a 22-case offline baseline in
`eval/reports/baseline_offline.json`. The baseline reports 100% for the recorded
offline decision, payout, primary-clause, missing-document and fraud measures.
It is baseline evidence, not a claim of unseen-seed performance.

For a host-run harness, load the local `.env` so the SDK can publish scores to
the configured Langfuse project:

```bash
set -a
. ./.env
set +a
uv run --locked python eval/build_golden_set.py
uv run --locked pytest tests -q
uv run --locked python eval/harness.py --base-url http://localhost:8000 \
  --out eval/reports/baseline.json
```

When `LANGFUSE_ENABLED=true`, the harness also sends per-run boolean scores to
the corresponding opaque Langfuse trace ID. The local JSON report remains the
evaluation source of record.

## Development checks

Python 3.12 dependencies and quality tools are managed from the repository root
with uv; the React app uses npm and its committed lockfile.

```bash
uv sync --locked --all-packages
uv run --locked ruff check
uv run --locked mypy
uv run --locked pytest tests -q --cov --cov-report=term-missing

cd frontend
npm ci
npm run typecheck
npm run build
npm run test:coverage
```

Set `TEST_DATABASE_URL` to a disposable PostgreSQL+pgvector database to include
the database integration tests. CI publishes backend XML and frontend LCOV
coverage reports; coverage is reported without a minimum threshold.

## Repository map

| Path | Purpose |
| --- | --- |
| `frontend/src/` | Claims queue, triage stream, result view and approval UI |
| `backend/app/` | Contracts, LangGraph workflow, guards, retrieval and API routes |
| `mcp_server/` | FastMCP tools, scopes, outbox and payout dispatcher |
| `db/` | Versioned PostgreSQL migrations |
| `scripts/` | Synthetic claim generation and policy import |
| `eval/` | Golden-set builder and HTTP evaluation harness |
| `tests/` | Backend, MCP, safety, persistence and Compose smoke tests |
| `docs/architecture.md` | Canonical architecture and current target |
| `docs/capstone/` | Approved brief, calibration and technical designs |

Other useful references:

- [SETUP.md](SETUP.md) — complete setup and operations guide
- [docs/architecture.md](docs/architecture.md) — system design and runtime boundaries
- [docs/ops.md](docs/ops.md) — Compose operations and rollback
- [docs/eval_report.md](docs/eval_report.md) — evaluation protocol
- [docs/redteam.md](docs/redteam.md) — red-team findings
- [mcp_server/README.md](mcp_server/README.md) — MCP service and dispatcher

## Acknowledgments

Thank you to Ahmed Jamal, Soundararajan Mani, Praveen Potdar, Tamil Selvam,
Mahesh, and Swagat.

## License

ClaimSense is released under the [MIT License](LICENSE).
