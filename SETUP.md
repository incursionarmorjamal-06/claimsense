# ClaimSense Setup

This guide covers Docker, local development, configuration, tests and common
setup failures. Run commands from the `claimsense/` repository directory.

## 1. Prerequisites

### Docker setup

- Docker Engine or Docker Desktop
- Docker Compose v2 (`docker compose version`)
- An optional OpenAI-compatible API key

Docker is the supported clean-clone setup.

### Local development

- Python 3.12
- uv (version pinned by `.python-version`)
- Node.js 22 and npm
- PostgreSQL 16 with pgvector
- Docker or a separate PostgreSQL instance for integration tests

## 2. Configure environment

```bash
cp .env.example .env
```

Generate one distinct random value for each credential:

```bash
openssl rand -hex 32
```

Set these required Compose values:

| Variable | Purpose |
| --- | --- |
| `POSTGRES_PASSWORD` | PostgreSQL superuser password for the Compose database |
| `MCP_READ_TOKEN` | `list_open_claims`, `list_claims`, `get_claim`, `get_policy`, `get_claim_history` |
| `MCP_DECIDE_TOKEN` | Approved `record_decision` actions |
| `MCP_DOCUMENT_TOKEN` | Document-request tool |
| `MCP_SIU_TOKEN` | SIU-referral tool |
| `MCP_PAYOUT_TOKEN` | Payout dispatcher tool |

The read token should use `MCP_READ_CLAIM_IDS` as a comma-separated allowlist.
The default allowlist contains `CLM-20260001`.

For the loopback-only demo, set `JWT_SECRET` to a distinct random value,
`JWT_TTL_SECONDS=300`, and `AUTH_DEFAULT_ADMIN_ENABLED=true`. Set the bootstrap
reviewer to `admin` with role `admin` and password `admin123` in your ignored
`.env`; keep the default claim allowlist restricted to `CLM-20260001`. Public
sign-up is disabled: the first admin creates reviewer, leader, dev, and admin
accounts from the Admin console, where claim scopes, action kinds, and payout
limits are assigned. The bootstrap credentials are for local demonstration only:
keep Compose bound to 127.0.0.1 and never reuse them outside this demo. The
checked-in `.env.example` keeps default-admin provisioning disabled.

The Langfuse profile is included in the demo stack. Fill every `LANGFUSE_*`
secret in `.env` with a distinct value and use 64 hexadecimal characters for
`LANGFUSE_ENCRYPTION_KEY`. The initial project keys must keep the `pk-lf-` and
`sk-lf-` prefixes. Langfuse initializes its local operator and project from
these settings; keep the operator password private. ClaimSense and Langfuse use
separate PostgreSQL instances and named volumes.
Set `LANGFUSE_ENABLED=true` to export from the API, agent worker and payout
dispatcher.

Optional values:

| Variable | Default | Purpose |
| --- | --- | --- |
| `OPENAI_API_KEY` | empty | Enables live structured assessment |
| `LLM_MODEL` | `gpt-4o-mini` | Live model name |
| `LLM_BASE_URL` | provider default | OpenAI-compatible provider base URL |
| `MAX_COST_USD_PER_CLAIM` | `0.02` | Per-run model cost budget |
| `DATA_SEED` | `42` | Synthetic fixture seed |
| `DATA_CLAIMS` | `5` | Initial synthetic claims for Docker Compose |
| `API_PUBLISHED_PORT` | `8000` | Host API port |
| `FRONTEND_PUBLISHED_PORT` | `5173` | Host frontend port |

Never commit `.env`. It is excluded by `.gitignore`.

## 3. Start with Docker

```bash
docker compose config --quiet
docker compose --profile observability --profile dispatch config --quiet
docker compose --profile observability --profile dispatch up --build -d --wait
docker compose --profile observability --profile dispatch ps --all
```

To rebuild all three application images and recreate the full stack while
preserving named volumes, run:

```bash
docker compose --profile observability --profile dispatch build --no-cache bootstrap claims-mcp frontend
docker compose --profile observability --profile dispatch up -d --no-build --force-recreate --wait
```

Bootstrap, the API and the agent worker share the backend image. The payout
dispatcher shares the MCP image. Compose recreates PostgreSQL, Redis and
Langfuse services from their configured images.

Then open http://localhost:5173 for ClaimSense and http://localhost:3000 for
Langfuse. Sign in to ClaimSense with the local bootstrap account (`admin` /
`admin123`), or create a reviewer account and sign in after creation. Its
five-minute JWT survives page refreshes but expires server-side; sign in again
after expiration. The profile runs Langfuse web, worker, PostgreSQL, ClickHouse, Redis
and MinIO services. It is not a single container; Langfuse recommends at least
4 CPU cores and 16 GiB RAM for its Docker Compose deployment. Its services use
a private network, with the UI and MinIO endpoints published on loopback.

Open a new `claimsense-triage` trace in Langfuse. The `llm.assessment` span
shows whether the adapter attempted a provider call. The
`llm.provider.complete` generation shows provider-reported tokens and cost
calculated from the configured price table when available. Offline and
pre-call budget stops have no generation.

After an approved simulated payout, look for `payout.redis.publish`,
`payout.redis.pickup` and `payout.redis.ack` on the separate payout-lease
trace. Pickup shows whether the worker read or reclaimed the stream entry.
By default, ClaimSense exports allowlisted metadata and evaluation scores.
Set `LANGFUSE_ENABLED=false` to disable export.
Check logs for SDK delivery failures and `/metrics` for API instrumentation
and configuration errors.

For app traces, set `LANGFUSE_CAPTURE_MODEL_CONTENT=true` alongside
`LANGFUSE_ENABLED=true` and recreate the API and agent worker. Start a new
triage run in the app with a live model configured. In Langfuse, select
`llm.provider.complete` to see the system and user prompts under Input and
the provider response under Output. Enable capture only in a project approved
to store claim and policy text.

Useful health checks:

```bash
curl -fsS http://localhost:8000/health
curl -fsS http://localhost:8000/metrics
curl -fsS http://localhost:5173/api/health
curl -fsS http://localhost:3000/api/public/health
```

The bootstrap service applies migrations, generates fixtures, imports the
policy data and creates the runtime evidence volume. API and MCP services wait
for it to finish successfully.

PostgreSQL, runtime evidence and the payout simulator use named volumes. Seed
changes do not replace an imported volume. For a disposable reset:

```bash
docker compose --profile observability --profile dispatch down --volumes
docker compose --profile observability --profile dispatch up --build -d --wait
```

This deletes local ClaimSense and Langfuse databases, traces and runtime data.
Langfuse's initial account/project settings are applied only when its data
volume is first initialized; changing them later does not reset existing users,
keys or trace data.

## 4. Run locally

Sync the API, MCP and development tools from the committed uv lock. Install
frontend dependencies from its npm lockfile.

```bash
uv sync --locked --all-packages
cd frontend && npm ci && cd ..
```

Start and configure PostgreSQL 16 with pgvector, then set a database URL:

```bash
export DATABASE_URL=postgresql://claimsense:claimsense-local@localhost:5432/claimsense
export DATA_DIR=./data
export MCP_READ_CLAIM_IDS=CLM-20260001
export MCP_READ_TOKEN=local-read-token
export MCP_DECIDE_TOKEN=local-decide-token
export MCP_DOCUMENT_TOKEN=local-document-token
export MCP_SIU_TOKEN=local-siu-token
export MCP_PAYOUT_TOKEN=local-payout-token
```

Generate fixtures and migrate the database:

```bash
uv run --locked python scripts/generate_claims_data.py --seed 42 --claims 60 --out data
uv run --locked python scripts/import_policy.py --data-dir data --emit-manifest
uv run --locked python scripts/import_policy.py --data-dir data
uv run --locked python -m db.migrate
uv run --locked python -c 'from backend.app.persistence.datasets import import_dataset; import os; print(import_dataset(os.environ["DATA_DIR"], os.environ["DATABASE_URL"]))'
```

Run each service in a separate terminal:

```bash
# Terminal 1
uv run --locked python -m uvicorn mcp_server.server:app --host 127.0.0.1 --port 8001 --lifespan on

# Terminal 2
uv run --locked python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000

# Optional Terminal 3 — only needed when AGENT_EXECUTION=queue
uv run --locked python -m backend.app.worker

# Terminal 4
cd frontend
npm ci
npm run dev
```

Local development defaults to `AGENT_EXECUTION=inline`, which executes the
graph inside the API process, so the worker terminal is optional. Set
`AGENT_EXECUTION=queue` when running `backend.app.worker`. Both Compose
stacks set `AGENT_REDIS_URL` for the worker. For a standalone Redis worker,
set that variable to your Redis URL. Committed jobs wait in PostgreSQL
during a Redis outage and are republished when Redis returns. Inspect pending
rows, `created_at`, `publish_attempts`, `published_at` and `last_error` in
`triage_jobs` when investigating backlog. Inspect the `triage-workers` group
on `claimsense:triage` for unacknowledged deliveries.

To roll back delivery, stop all Redis triage workers, then run the worker
with `AGENT_REDIS_URL` unset or empty. The worker will drain durable job rows
by polling PostgreSQL. Keep the API in queue mode and keep migrations applied
so in-flight jobs and approval checkpoints remain available.

The frontend development server runs at http://localhost:5173 and expects the
API through the Nginx proxy only in the Docker frontend. For direct local Vite
development, configure or adjust the frontend API base and proxy as needed.

### Inspect MCP tools

Open **Dev diagnostics → MCP tools** to see the live catalog and expand each
tool's schemas. Select **Run tool** on a read tool to see its response. Tools
that change claim or payout state run through their approval or delivery
workflow. To run calls in the standalone MCP Inspector, the local
Uvicorn command above already binds the MCP endpoint to loopback. For a
local Docker stack, start Compose with the Inspector override to publish the
same endpoint to your machine:

```bash
docker compose -f docker-compose.yml -f compose.inspector.yml up -d --wait
```

Using a Node.js version supported by the [official MCP Inspector](https://modelcontextprotocol.io/docs/tools/inspector), run `npx @modelcontextprotocol/inspector` and open the URL it prints. Add
`http://127.0.0.1:8001/mcp` as a Streamable HTTP server and set its
`Authorization` header to `Bearer <MCP_READ_TOKEN>` using the value from your
local fixture environment. Connect and open **Tools** to see the live catalog
and schemas. Start with `list_open_claims`, then use a claim from your
`MCP_READ_CLAIM_IDS` grant to check `get_claim`, `get_policy`, and
`get_claim_history`.

Each tool enforces its own scope when called. Use a disposable database for
write checks and choose the matching local token from the table above.
`record_decision` requires a matching approval, `issue_payout` requires an active
payout lease, and `request_documents` and `refer_to_siu` currently return
`policy_disabled` after approval validation. Inspector can persist custom
headers in its local catalog. Use fixture credentials there.

## 5. Generate and evaluate data

Generate a new seed:

```bash
uv run --locked python scripts/generate_claims_data.py --seed 7 --claims 80 --out data-seed7
```

Build the golden set and run the HTTP harness:

```bash
set -a
. ./.env
set +a
uv run --locked python eval/build_golden_set.py
uv run --locked python eval/harness.py --base-url http://localhost:8000 \
  --out eval/reports/baseline.json
```

Never expose `customers.json` or `ground_truth.jsonl` to runtime API, MCP or
model environments.

## 6. Run tests

Set `TEST_DATABASE_URL` to a disposable PostgreSQL database that permits
creating and dropping isolated test schemas:

```bash
export TEST_DATABASE_URL=postgresql://claimsense:claimsense-test@localhost:5432/claimsense
uv run --locked ruff check
uv run --locked mypy
uv run --locked pytest tests -q --cov --cov-report=term-missing --cov-report=xml:coverage.xml
```

Run focused suites:

```bash
uv run --locked pytest tests/test_mcp_tools.py tests/test_dispatch.py tests/test_dispatch_postgres.py -q
cd frontend
npm ci
npm run typecheck
npm run build
npm test
npm run test:coverage
```

Run the Compose smoke test only on a Docker-enabled CI runner:

```bash
export CLAIMSENSE_COMPOSE_SMOKE=1
uv run --locked pytest tests/test_ops_compose.py -q
```

The smoke test checks Compose configuration with the observability profile but
does not start Langfuse, avoiding its full memory footprint in ordinary CI.

## 7. Rehearse the final demo

For a live provider run, add these values to the ignored local `.env` or
inject them through the deployment's secret store.

```dotenv
OPENAI_API_KEY=
LLM_PROVIDER=openai-compatible
LLM_MODEL=gpt-4o-mini
EMBEDDING_MODEL=text-embedding-3-small
LANGFUSE_ENABLED=true
MCP_READ_CLAIM_IDS=CLM-20260003
AUTH_BOOTSTRAP_CLAIM_IDS=CLM-20260003
AUTH_BOOTSTRAP_PAYOUT_LIMIT=1000000
```

Fill the OpenAI key locally. Compose omits `CLM-20260004` from new fixtures
and generates a replacement to preserve the requested count. The key-free
Compose smoke test uses `CLM-20260003` with the default seed. When selecting
another chat model, use one that supports strict
structured outputs on Chat Completions. Unless the selected model has
bundled pricing, set both `LLM_INPUT_USD_PER_1M` and
`LLM_OUTPUT_USD_PER_1M` from your provider's rates so the budget check can
reserve the cost of a call. The chat cost shown in the UI covers assessment.
Embedding calls are billed separately.

The embedding model must support a 256-dimensional float response. Bootstrap
indexes the policy wording with that model, and the API uses the same model
for queries. A model change requires rerunning bootstrap before serving
queries. Runtime embedding requests use the product and claim type plus fixed
retrieval terms. Claimant statements are excluded from embedding requests.

```bash
docker compose --profile dispatch --profile observability up --build -d --wait
docker compose --profile dispatch --profile observability ps
```

Sign in, triage the synthetic claim and approve the proposal. The decision
is recorded first. Watch the payout status until it reads `SUCCEEDED` and
shows a simulator receipt. Then confirm the LLM generation and the payout
stream observations in Langfuse. For a key-free rehearsal set `LLM_PROVIDER=offline`,
`EMBEDDING_MODEL=hash-embedding-v1`, and leave the key blank.

## 8. Troubleshooting

### Compose reports missing environment variables

Ensure `.env` exists and contains a value for `POSTGRES_PASSWORD` and all five
MCP tokens. Confirm that token values are non-empty and distinct.

### API or MCP exits during startup

Inspect migration and bootstrap logs:

```bash
docker compose logs bootstrap
docker compose logs claims-mcp
docker compose logs backend
```

Do not bypass bootstrap: it owns schema migration and runtime evidence
publication.

### Frontend cannot reach the API

Confirm the API and frontend health checks:

```bash
docker compose ps
curl -fsS http://localhost:8000/health
curl -fsS http://localhost:5173/api/claims
```

The Nginx proxy is `/api/` to the private API service.

### Live assessment is not used

Leave `OPENAI_API_KEY` empty for deterministic offline mode. Set a key and model
only in the API environment; do not expose it to the frontend or MCP container.

### Database migration drift

Migration files are checksummed. Do not edit an already-applied SQL migration;
add a new numbered migration instead.

## 9. Dependency updates

```bash
uv lock
uv sync --locked --all-packages
```

Edit the API or MCP dependencies in its `pyproject.toml`; add shared test and
quality tools to the root `dev` dependency group. Commit `uv.lock` with those
changes. Update frontend dependencies with npm and commit
`frontend/package-lock.json`.
