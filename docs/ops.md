# Operations

## Local Compose

Docker Compose v2 is required. From a clean clone:

```sh
cp .env.example .env
```

Set `POSTGRES_PASSWORD` and all five `MCP_*_TOKEN` values to different random values (for example, generate each with `openssl rand -hex 32`). Keep `.env` local; it is ignored by Git. Leave `OPENAI_API_KEY` empty for the deterministic, key-free mode. The default read grant is the generated demo claim `CLM-20260001`; set `MCP_READ_CLAIM_IDS` to a comma-separated allowlist to expose additional generated claims.

Validate and start the stack:

```sh
docker compose config --quiet
export CLAIMSENSE_IMAGE_TAG="$(git rev-parse HEAD)"
docker compose up --build -d
docker compose ps
curl -fsS http://localhost:8000/health
curl -fsS http://localhost:8000/metrics
curl -fsS http://localhost:5173/api/claims
```

The API is available on port 8000 and the frontend on port 5173, bound to loopback by default. Change the `*_BIND_ADDRESS` and `*_PUBLISHED_PORT` settings only when deploying behind an appropriately protected reverse proxy. PostgreSQL and MCP are private to the Compose network. API, MCP, bootstrap and frontend runtime containers run without root privileges. The frontend and API wait for health checks; API and MCP wait for the bootstrap job to complete successfully.

Bootstrap applies the versioned database migrations, generates the configured seed, imports the policy manifest and dataset, then publishes only `claims.json`, `policies.json`, `claim_history.json` and policy wordings into a read-only runtime volume. The generated `customers.json` and `ground_truth.jsonl` remain in the bootstrap container's temporary directory and are removed on exit; they are not copied into images or mounted into runtime services. The default Compose path needs no live model key.

The PostgreSQL, runtime-data and payout-simulator volumes persist across restarts. A different seed cannot replace an already-imported dataset. For a disposable local environment only, stop the stack and explicitly remove its volumes before changing seeds:

```sh
docker compose down --volumes
```

Run one payout dispatch pass separately from the API and MCP services:

```sh
docker compose --profile dispatch run --rm dispatcher
```

The worker uses only `MCP_PAYOUT_TOKEN` and shares the simulator volume with MCP. Do not start it as part of the API process.

## Release and recovery

Use the full commit ID as `CLAIMSENSE_IMAGE_TAG` for release builds, then record the tag, source commit, Compose revision, CI run and verification output in the release record. Never use `local` as a release tag. Keep runtime secrets in the deployment secret store and out of image build arguments, logs and committed files.

Schema migrations are forward-only in this release path. If bootstrap or a migration fails, it exits non-zero and Compose does not start MCP or API; inspect `docker compose logs bootstrap` and resolve the migration issue before retrying. Do not make the API ready by bypassing bootstrap.

For rollback, stop the dispatcher first and keep it stopped while investigating any `UNKNOWN` delivery intents. Reconcile each intent against its persisted delivery events before re-enabling dispatch. Keep the prior compatible image tag and database volume; do not roll back by deleting the database or applying an older schema. If the previous image cannot read the migrated schema, stop API and MCP, preserve the current database for investigation, and restore only from a separately verified compatible backup. This Compose workflow does not claim to provide a VM backup/restore drill.

## CI

CI runs the Python suite against an isolated PostgreSQL service, frontend tests and build, and a Docker Compose smoke test with fake bearer credentials and no model key. The smoke test verifies service readiness, the frontend proxy, read-only runtime data without customer/label files, non-root runtime users, an approval-required handler flow, SSE replay after an API restart, and that rejecting the proposal creates no outcome. It also injects a bootstrap migration connection failure and verifies that neither MCP nor the API starts.

Regenerate the Python 3.12 hash locks after changing either input file with:

```sh
uv pip compile api/requirements.in --python-version 3.12 --universal --generate-hashes --output-file api/requirements.txt
uv pip compile mcp_server/requirements.in --python-version 3.12 --universal --generate-hashes --output-file mcp_server/requirements.txt
```
