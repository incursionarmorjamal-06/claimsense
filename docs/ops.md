# Operations

## Local Compose

Docker Compose v2 is required. From a clean clone:

```sh
cp .env.example .env
```

Set `POSTGRES_PASSWORD`, all five `MCP_*_TOKEN` values and each `LANGFUSE_*`
secret to different random values (for example, generate each with
`openssl rand -hex 32`). Use the `pk-lf-` and `sk-lf-` prefixes for the initial
Langfuse project keys, and set a private initial operator password. Keep `.env`
local; it is ignored by Git. Leave `OPENAI_API_KEY` empty for the deterministic,
key-free model mode. The default read grant is the generated demo claim
`CLM-20260001`; set `MCP_READ_CLAIM_IDS` to a comma-separated allowlist to
expose additional generated claims.

Validate and start the stack:

```sh
docker compose config --quiet
docker compose --profile observability config --quiet
export CLAIMSENSE_IMAGE_TAG="$(git rev-parse HEAD)"
docker compose --profile observability up --build -d
docker compose ps
curl -fsS http://localhost:8000/health
curl -fsS http://localhost:8000/metrics
curl -fsS http://localhost:5173/api/claims
```

Langfuse UI is available at http://localhost:3000. The observability profile
uses separate PostgreSQL, ClickHouse, Redis and MinIO services; it does not
share ClaimSense's database. It is a multi-container Compose deployment, not a
single-container image. Langfuse recommends at least 4 CPU cores and 16 GiB
RAM. Keep its credentials in `.env`, use loopback-only published ports, and do
not expose the MinIO console to untrusted networks.

The API is available on port 8000 and the frontend on port 5173, bound to loopback by default. Change the `*_BIND_ADDRESS` and `*_PUBLISHED_PORT` settings only when deploying behind an appropriately protected reverse proxy. PostgreSQL and MCP are private to the Compose network. API, MCP, bootstrap, agent-worker and frontend runtime containers run without root privileges. The frontend and API wait for health checks; API, agent-worker and MCP wait for the bootstrap job to complete successfully.

Triage runs execute on the `agent-worker` service by default (`AGENT_EXECUTION=queue`). The API enqueues `triage_jobs` rows; workers claim them with `FOR UPDATE SKIP LOCKED` and fenced leases, renew the lease between node updates, and publish SSE-visible events to `triage_events`. Scale with `docker compose up -d --scale agent-worker=N`. To run the graph inside the API process instead (local development, debugging), set `AGENT_EXECUTION=inline` and do not start `agent-worker`.

Bootstrap applies the versioned database migrations, generates the configured seed, imports the policy manifest and dataset, then publishes only `claims.json`, `policies.json`, `claim_history.json` and policy wordings into a read-only runtime volume. The generated `customers.json` and `ground_truth.jsonl` remain in the bootstrap container's temporary directory and are removed on exit; they are not copied into images or mounted into runtime services. The default Compose path needs no live model key.

The PostgreSQL, runtime-data and payout-simulator volumes persist across restarts. A different seed cannot replace an already-imported dataset. For a disposable local environment only, stop the stack and explicitly remove its volumes before changing seeds:

```sh
docker compose --profile observability down --volumes
```

This removes ClaimSense and Langfuse databases, uploaded trace data, runtime
evidence and the payout simulator. Do not use it to preserve local evaluation
or trace history.

Run one payout dispatch pass separately from the API and MCP services:

```sh
docker compose --profile dispatch run --rm dispatcher
```

The worker uses only `MCP_PAYOUT_TOKEN` and shares the simulator volume with MCP. Do not start it as part of the API process.

In Langfuse, open a new `claimsense-triage` trace. The `llm.assessment`
span reports whether the adapter attempted the provider. When it does,
`llm.provider.complete` records the model, latency and available provider token
counts in a generation. Langfuse receives the USD total calculated from
reported usage and the configured price table when both are available.
Offline and pre-call budget stops produce no generation.

Run the dispatcher with both the `dispatch` and `observability` profiles
and `LANGFUSE_ENABLED=true` to see `payout.redis.publish`,
`payout.redis.pickup` and `payout.redis.ack` after an approved simulated
payout. Pickup identifies a fresh read or a reclaim. These spans share one
opaque trace ID per payout lease, separate from the triage trace.

ClaimSense exports allowlisted status, timing, usage and scores. Claim and
person identifiers, statements, policy text, prompts, model output and graph
state stay out of these observations. SDK delivery failures are logged, and
the API exposes its local instrumentation/configuration error count in
`/metrics`. `LANGFUSE_ENABLED=false` disables export.

## Release and recovery

Use the full commit ID as `CLAIMSENSE_IMAGE_TAG` for release builds, then record the tag, source commit, Compose revision, CI run and verification output in the release record. Never use `local` as a release tag. Keep runtime secrets in the deployment secret store and out of image build arguments, logs and committed files.

Schema migrations are forward-only in this release path. If bootstrap or a migration fails, it exits non-zero and Compose does not start MCP or API; inspect `docker compose logs bootstrap` and resolve the migration issue before retrying. Do not make the API ready by bypassing bootstrap.

For rollback, stop the dispatcher first and keep it stopped while investigating any `UNKNOWN` delivery intents. Reconcile each intent against its persisted delivery events before re-enabling dispatch. Keep the prior compatible image tag and database volume; do not roll back by deleting the database or applying an older schema. If the previous image cannot read the migrated schema, stop API and MCP, preserve the current database for investigation, and restore only from a separately verified compatible backup. This Compose workflow does not claim to provide a VM backup/restore drill.

## CI

CI runs Ruff and mypy, the Python suite with coverage against an isolated
PostgreSQL service, frontend type checking, tests with coverage and a production
build, and a Docker Compose smoke test with fake bearer credentials and no
model key. The smoke test validates the observability-profile Compose
configuration but does not start Langfuse, avoiding the full self-hosted memory
footprint in ordinary CI. Coverage reports are uploaded as workflow artifacts
without minimum thresholds. The smoke test verifies service readiness, the frontend proxy,
read-only runtime data without customer/label files, non-root runtime users, an
approval-required handler flow, SSE replay after an API restart, and that
rejecting the proposal creates no outcome. It also injects a bootstrap
migration connection failure and verifies that neither MCP nor the API starts.

Python dependencies are managed by uv. API and MCP runtime dependencies remain
separate workspace members while `uv.lock` pins the complete workspace. After
changing a dependency or tool:

```sh
uv lock
uv sync --locked --all-packages
```

Run Python quality checks and backend coverage with `uv run --locked ruff check`,
`uv run --locked mypy`, and
`uv run --locked pytest tests -q --cov --cov-report=term-missing`.
The React project uses npm with `npm ci`, `npm run typecheck`, `npm run build`,
and `npm run test:coverage`. CI publishes the Python XML and frontend LCOV
coverage reports.

## Single-VM production profile

Use [compose.production.yml](../compose.production.yml) for the release.
It runs the API, frontend, MCP server, the LangGraph agent-worker, the Redis
Streams worker, and the payout simulator. The release uses existing PostgreSQL, Langfuse, and host HTTPS
ingress. The frontend binds to loopback for the ingress proxy. Keep MCP,
Redis, and the API service on private container networks and preserve the
request timeout and streaming behavior at the HTTPS proxy.

Provide these settings through the VM secret store or a protected Compose
environment file.

| Settings | Purpose |
| --- | --- |
| `CLAIMSENSE_IMAGE_TAG`, `REDIS_IMAGE` | Reviewed Git commit and approved Redis image reference |
| `API_DATABASE_URL`, `EVIDENCE_DATABASE_URL`, `DECISION_DATABASE_URL`, `POSTGRES_CA_FILE` | Separate runtime logins for the same PostgreSQL database and the trusted CA file. Include `sslmode=verify-full` in each URL. |
| `MIGRATION_DATABASE_URL` and optional `*_DB_USER` / `*_DB_PASSWORD` | Schema and runtime login provisioning for the maintenance job |
| `POLICY_DATA_DIR`, `MCP_READ_CLAIM_IDS` | Read-only policy wording directory with `policy_wordings/`, plus the claim allowlist |
| `JWT_SECRET`, all five `MCP_*_TOKEN` values, `REDIS_PASSWORD` | Distinct authentication secrets. Use a URL-safe Redis password. |
| `OPENAI_API_KEY`, `LLM_MODEL`, `EMBEDDING_MODEL` | Live assessment and policy embeddings, configured separately |
| `LANGFUSE_BASE_URL`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | Existing observability project |

Provision the approved claim records, policy wording index, and scoped
reviewers before starting the application. Use the same embedding model for
the index import and runtime. Provision reviewers with the application's
existing `ensure_bootstrap_reviewer` job in a dedicated operator session and
scope each account to the required claims. The long-lived API validates the
migration checksums and opens only its scoped checkpoint schema. It receives
no migration DSN or reviewer bootstrap password. The MCP service reads
production claim evidence through the PostgreSQL evidence login.

Run schema migrations separately and record the release and backup reference.

```sh
docker compose -f compose.production.yml --env-file /path/to/release.env config --quiet
docker compose -f compose.production.yml --env-file /path/to/release.env run --build --rm migrate
docker compose -f compose.production.yml --env-file /path/to/release.env up --build -d --wait
```

Before switching ingress to the release, run one approved test claim through
live assessment, reviewer approval, and the simulated payout. Confirm the
receipt, the Langfuse observation, and the PostgreSQL and Redis backup policy
for this VM. Keep a previous compatible image and follow the rollback steps
above if a readiness or recovery check fails.
