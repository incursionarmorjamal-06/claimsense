# TDD 08 — Privacy-minimized Langfuse observability

**Scope:** Committed by Jamal on 2026-12-22. **Architecture:** Approved by Jamal
on 2026-12-22. **Owner:** R7 / Seat D; named owner pending.

## Requirement and design

Provide self-hosted run traces and deterministic evaluation scores in the
ClaimSense clean-clone Compose deployment. Use the supported Langfuse v4
Docker Compose topology: web, worker, PostgreSQL, ClickHouse, Redis and MinIO.
Keep Langfuse storage separate from ClaimSense's PostgreSQL and connect the API
to Langfuse through a dedicated internal network. The optional AI Gateway and
asynchronous LLM judge are not part of this task.

The API uses the Langfuse Python SDK's manual observation API. Do not install
automatic LangGraph callbacks or decorators that capture full inputs, outputs
or exceptions. Each run gets a stable opaque trace ID derived from its
randomized run ID. Trace metadata is limited to workflow/mode, configured model,
completion status, usage status, latency, token count and cost. Each executed
triage stage has a timed observation with an allowlisted outcome. Approval
interrupts appear as `awaiting_approval`. Retrieval shows the ranking mode
(`hybrid`, `bm25`, or `legacy_bm25`), outcome, and returned hit count on success.
The assessment span records whether the adapter attempted the provider and the
assessment status. The nested native generation records the model,
provider-reported input/output tokens and the application-calculated USD cost
when available. Offline and pre-call stops generate no provider observation.
Default exports exclude retrieval queries, claimant
inputs, model outputs, claim/person IDs, policy text, prompts, tool payloads
and graph state.
The local API and agent worker can opt in with
`LANGFUSE_CAPTURE_MODEL_CONTENT=true`. The generation then records the system
and user messages sent to the model and the assistant response content. Enable
this only in a Langfuse project approved to store claim and policy text.

The payout dispatcher traces Redis publish, worker pickup or reclaim, and
acknowledgment with an opaque trace ID derived from the payout action ID and
lease epoch. This links the dispatcher observations without changing the Redis
payload in TDD 09. Direct MCP fallback uses the same payout-lease trace ID.

The evaluation harness adds only fixed-name boolean scores
(`decision_correct`, `response_valid`, `primary_clause_correct`,
`citation_valid`, `payout_correct`, `missing_docs_match`) to the matching
opaque trace. It sends no claim ID, case tag, expected answer, free-text comment
or dataset payload. The JSON evaluation report remains the source of record.

## Boundaries and failure behavior

- `backend/app/observability.py` owns Langfuse configuration, opaque trace IDs,
  allowlisted metadata/scores, flush and instrumentation-error counting.
- `backend/app/routes/triage.py` starts observations for interactive and
  read-only assessment runs; trace creation/completion errors cannot change
  the triage result.
- `eval/harness.py` sends the allowlisted deterministic case scores when
  Langfuse is enabled.
- `docker-compose.yml` runs Langfuse under the `observability` profile. The
  UI and MinIO are bound to loopback; storage services remain private.
- `/metrics` exposes `claimsense_langfuse_enabled` and
  `claimsense_langfuse_instrumentation_errors_total`. The SDK logs delivery
  failures; a Langfuse outage is not an API readiness dependency.
- Runtime secrets and headless organization/project initialization are set
  only in `.env`; never commit them or place them in image build arguments.

## Acceptance and verification

1. `docker compose --profile observability config --quiet` succeeds with the
   documented environment.
2. Tests assert a trace carries only allowlisted metadata and an opaque ID, and
   that scores contain only fixed names, booleans and the matching trace ID.
3. Synthetic canary values for claimant text, claim ID and policy number are
   absent from the captured trace/score payload.
4. Disabled or unavailable Langfuse does not prevent triage; instrumentation
   errors are counted and SDK delivery failures are logged.
5. A Docker-enabled verification starts the observability profile, waits for
   `/api/public/health`, runs a synthetic assessment, and confirms the trace
   and scores are visible in Langfuse without canary values.

Commands: `uv run --locked pytest tests/test_observability.py
tests/test_ops_compose.py -q`, `uv run --locked ruff check`,
`uv run --locked mypy`. Full container verification uses the
`observability` Compose profile and the documented local secrets.

## Verification state

Local Compose validation passed with the observability and dispatch profiles.
A smoke check against the running Langfuse API confirmed a synthetic
generation with 145 tokens and USD 0.000033, and all three Redis observations
on one trace after the worker acknowledged an entry on an isolated test
stream. The canary values were absent from the exported observations. The
smoke used a mocked model response and did not execute a payout.
