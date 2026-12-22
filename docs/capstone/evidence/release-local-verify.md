# Release evidence — local Compose verification

- **Candidate commit:** `1af256e` on `work/observability-tracing`
- **Date:** 2026-12-22 (local machine, Docker Desktop 29.10.1, Compose v5.8.1)
- **Scope:** local verification only. **VM deployment: NOT DONE — requires VM access.**

## Environment notes

- `.env` already existed (not copied from `.env.example`); secrets are real
  local values, `OPENAI_API_KEY` set, `LLM_PROVIDER` live, `LANGFUSE_ENABLED=true`.
- **Dataset mismatch found and worked around:** the persistent Postgres volume
  already contained the seed-7 / 80-claim dataset (dataset_revision
  `eeb02069…`, matching `data-seed7/`). `.env` specifies `DATA_SEED=42`,
  `DATA_CLAIMS=60`, so a plain `docker compose … up` makes bootstrap fail with
  `DatasetConflictError: database already contains another active seed`.
  All successful runs below used `DATA_SEED=7 DATA_CLAIMS=80` env overrides to
  match the existing volume. **No volumes were deleted.** For the documented
  seed-42 demo, the volume must be reset with `down -v` (destructive; deferred
  to rehearsal/VM).
- First `up --build` attempt failed transiently: `langfuse-minio` exited (0)
  before its healthcheck; a plain retry brought it up healthy. No code issue.

## Commands and outcomes

| # | Command | Result |
| --- | --- | --- |
| 1 | `docker compose config --quiet` | PASS |
| 2 | `docker compose --profile observability config --quiet` | PASS |
| 3 | `docker compose --profile observability up --build -d` | FAIL (env): minio dependency flake, then `DatasetConflictError` on bootstrap (seed mismatch, see above) |
| 4 | `DATA_SEED=7 DATA_CLAIMS=80 docker compose --profile observability up -d` | PASS — all services healthy |
| 5 | `docker compose --profile observability ps` | PASS — backend, claims-mcp, agent-worker, frontend, mobile, postgres, 6× langfuse services, claimsense-redis all Up (healthy) |
| 6 | `curl http://localhost:8000/health` | PASS — `{"status":"ok",…,"llm_mode":"live"}` |
| 7 | `curl http://localhost:8000/metrics` | PASS — HTTP 200 |
| 8 | `curl http://localhost:5173/` | PASS — HTTP 200 |
| 9 | `curl http://localhost:3000/api/public/health` | PASS — `{"status":"OK","version":"4.75.0"}` |
| 10 | `POST /auth/login` (bootstrap admin) | PASS — JWT issued (300 s TTL) |
| 11 | `GET /claims` | PASS — 1 claim visible to bootstrap reviewer: `CLM-20260004` (TRAVEL, open); scope-limited by `AUTH_BOOTSTRAP_CLAIM_IDS` |
| 12 | `POST /claims/CLM-20260004/triage` (SSE, Idempotency-Key `evidence-triage-1797962871`) | PASS — live SSE events; decision `COVERED`, `awaiting_approval`, payout 128000, tokens 5362, cost $0.000848, graph latency 3508 ms, thread `20d5f1b5a39d4e37` |
| 13 | `POST /approvals/20d5f1b5a39d4e37` stale `expected_proposal_version=99` | PASS (expected rejection) — HTTP 409 `review the current proposal`, no write |
| 14 | `POST /approvals/20d5f1b5a39d4e37` valid approve (claim v1 / proposal v1) | PASS — HTTP 200 SSE; status `recorded`, action_id `7971011cf26e4f4090ae69482c5c9ce5`, `delivery_state: PENDING` |
| 15 | `GET /claims/CLM-20260004/payouts/7971011cf26e4f4090ae69482c5c9ce5` | Initially `PENDING` |
| 16 | `DATA_SEED=7 DATA_CLAIMS=80 docker compose --profile dispatch --profile observability up -d` (starts `dispatcher` + `claimsense-redis`) | PASS — dispatcher consumed outbox |
| 17 | payout status re-check | PASS — `delivery_state: SUCCEEDED`, receipt `simulated:7971011cf26e4f4090ae69482c5c9ce5` |

Note: `docker compose --profile dispatch … run --rm dispatcher` failed with
`dispatcher is missing dependency claims-mcp` and disturbed the claims-mcp
container (recreated it; stack restored healthy). Use `up -d` with both
profiles instead; recorded here so the panel doesn't hit it live.

## Live Langfuse trace evidence — VERIFIED

Langfuse v4 runs in `events_only` mode: `/api/public/traces` and
`/api/public/observations` return "endpoint not available"; verification was
done by querying ClickHouse `default.events_full` inside the
`langfuse-clickhouse` container.

**Triage trace** — trace_id `be18db4ed7ca7cc17487de2314c70db6`
(UI: http://localhost:3000 → project `claimsense` / "ClaimSense-Triage"):

- 11 events, `claimsense-triage` root span, 2026-12-22 18:07:51.668–18:07:55.146 UTC
- Spans: `load_claim`, `screen_input`, `fraud_check`, `retrieve_clauses`,
  `assess` → `llm.assessment` → `llm.provider.complete` (**GENERATION**),
  `settle`, `validate_output`, `approval_gate`
- Generation detail: model `gpt-4o-mini`, usage `{input: 5265, output: 97,
  total: 5362}`, cost `$0.000848` — identical to the SSE decision payload.

**Payout trace** — trace_id `6134f0393c14aee2ac0f7a6c05c791dc`:
`payout.redis.publish` → `payout.redis.pickup` → `payout.redis.ack`
(18:10:17 UTC), matching SETUP.md's expected span names.

## Demo-flow dry run (read-only where possible)

Performed the documented demo journey via API against the running stack:
login → claims queue → triage (live SSE) → stale-approval rejection →
approve → payout dispatch → `SUCCEEDED`. Timings: graph decision latency
3508 ms; approval commit 172 ms; payout delivery within ~10 s of dispatcher
start. The only scope limitation: the bootstrap admin sees just
`CLM-20260004`; a failure-demo claim (NEEDS_INFO/SIU) requires a reviewer
scoped to one — see `rehearsal-checklist.md`.

## Addendum — Compose smoke re-verification (2026-12-22, later same day)

`CLAIMSENSE_COMPOSE_SMOKE=1 uv run --locked pytest
tests/test_ops_compose.py::test_key_free_compose_startup_and_safe_replay`
was re-run against candidate `1af256e`:

- **First two runs FAILED** at `compose up --build -d` with
  `Bind for 127.0.0.1:8091 failed: port is already allocated` — the smoke
  project's `mobile` service collides with the already-running observability
  stack's `claimsense-mobile-1` (fixed default `MOBILE_PUBLISHED_PORT=8091`,
  not set by the smoke env). Environment conflict, not a code defect.
- **Third run PASSED** (1 passed in ~72 s) after `docker stop
  claimsense-mobile-1` freed the port; mobile was restarted afterwards and
  the full observability stack re-verified healthy (`/health` 200,
  `llm_mode: live`, frontend 200).

**Test robustness finding:** the smoke test allocates free ports for the API
and frontend but not for `mobile`; it fails whenever any local stack already
holds 8091. Recommend adding a `MOBILE_PUBLISHED_PORT` free-port allocation
to `tests/test_ops_compose.py` (small test-only change, needs owner review).

## Remaining gaps (human/VM only)

- **VM deployment: NOT DONE — requires VM access.** `compose.production.yml`
  path in `docs/ops.md` is documented but unexecuted.
- Seed-42 default dataset requires a destructive `down -v` reset or a fresh VM.
- Live human rehearsal and Jamal readiness approval: pending.
