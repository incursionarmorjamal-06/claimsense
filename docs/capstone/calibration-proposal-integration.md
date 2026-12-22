# Proposed calibration — full current worktree integration

**Status:** Approved by Jamal on 2026-12-22; adopted in
`docs/capstone/templates/calibration.md`.
**Worktree:** `feature/app-owned-jwt-auth` at `fe9f65a`, with the same base as
local branch `24-uv-quality-coverage`; all listed changes remain uncommitted.
**Decision:** Integrate all current worktree changes under issue #24 without
discarding or overwriting them, subject to TDD-owner review and verification.

## Baseline and proposed change

The approved calibration commits core workflow hardening, simulated-but-
validated reviewer identity, frozen API contracts, PostgreSQL-owned delivery,
and TDD-08 privacy-minimized Langfuse traces/scores. Redis Streams, production
authentication, shared caching, multi-replica execution and a full VM recovery
drill are stretch or deferred.

Jamal has now authorized issue #24 to include every current uncommitted
worktree change. That changes issue scope, but does not by itself approve
implementation details, a shared-contract revision, a TDD amendment, a PR or
release. Proposed included work:

- uv workspace/lock, separate API/MCP dependencies, Ruff, mypy, Python and
  React tests/coverage, CI and package/operations documentation.
- Prompt templates, model-adapter and evaluation updates, usage/cost controls,
  safety evidence and related React/API integration.
- TDD-08 Langfuse observability, already approved.
- App-owned reviewer login/JWT, PostgreSQL reviewer registry and React login,
  plus the related auth and API-contract changes.
- Redis Streams limited to optional MCP payout dispatch; PostgreSQL remains
  authoritative. No LangGraph start/resume queue or multi-replica workflow.

Jamal approved draft TDD 09/10 on 2026-12-22. Relevant TDD owners must still
review the cross-owner changes. TDD-01B already defines the model-budget
contract; the active graph still needs verification against it.

## Specialist-group guidance delta

| Group | Proposed guidance | Inputs and evidence | Checks, dependencies and gaps |
| --- | --- | --- | --- |
| Brief and product | Preserve the claim-handler journey, business rules and scorecard. App-owned login and queue transport are implementation choices, not new product outcomes. Do not claim production identity or scaling. | Approved BRD/calibration, current worktree, issue #24. | Jamal must decide whether the demo's app-owned password/JWT flow supersedes simulated reviewer IDs. Original organizer source files are unavailable in this checkout. |
| Architecture and design | Keep PostgreSQL as authority for reviewer status/scope, runs, approvals and payout intents. Authenticate each request, bind claim/thread access to the current reviewer record, and keep Redis as optional payout transport only. Model calls use the approved budget and screened-prompt boundary. | TDD 01B, 03B, 03C, 04, 07, 08; draft TDD 09 and 10; Pydantic addendum. | Approval required for the identity-model and shared-contract changes. Resolve evaluation-profile isolation, empty claim scope, token storage/revocation, Redis stale-message acknowledgment and active-graph budget wiring. |
| Implementation | Keep Python and React package checks reproducible; preserve current files and use focused fixes. Treat migration, auth, API DTOs, frontend session state, prompts, model adapter and worker queue as separate boundaries. | Current source and tests; draft TDDs; uv/npm locks. | Do not merge implementations before designs are approved. Current Ruff and mypy checks fail; current focused tests and frontend checks pass as recorded in issue #24. |
| Evaluation and safety | Require authorization failure tests, PII/injection canaries, contract parity, safe model-budget failure and outbox/Redis recovery. | `docs/redteam.md`, auth/API/model/worker tests, synthetic fixtures. | Latest exact evidence must supersede older red-team snapshots. Empty claim scope must deny access; interactive deployments must not expose evaluation-only operations. Red-team probes found format-variant PII and an instruction phrase missed by current guards; live model/SSE/log/export canaries and security scans remain outstanding. |
| Delivery and presentation | Keep the default key-free stack independent of optional Langfuse and dispatch profiles. Use a locked Python environment, npm lock, documented runtime secrets, persistent isolated services and runnable CI evidence. | CI, Compose, README/SETUP/ops docs, current verification results. | The full Langfuse stack was not started because the available Docker daemon was reported below its 16 GiB recommendation. Verify Redis recovery separately. Scanner availability and database-backed full-suite evidence remain open. |

## Current observed verification

On the current worktree, `uv lock --check` passed. The non-database suite
(`env -u TEST_DATABASE_URL -u CLAIMSENSE_COMPOSE_SMOKE uv run --locked pytest
-q`) passed **127 tests**, skipped **32**, and emitted one Authlib deprecation
warning. Frontend typecheck, production build, tests and coverage passed (**17
tests**; 78.39% statements, 68.69% branches, 78.66% functions and 82.01%
lines). `uv run --locked ruff check` failed with one import-order error in
`backend/app/main.py`; `uv run --locked mypy` failed with three optional-Request
typing errors in `backend/app/routes/triage.py`. PostgreSQL integration and
Compose smoke were intentionally excluded; live Langfuse or Redis recovery
verification has not been run.

`docs/redteam.md` contains an earlier run result and findings. Keep it intact;
append corrected candidate-specific evidence rather than rewriting the prior
record. Reconcile its auth-scope and contract findings with the current exact
source before making final claims.

## Exit gates

1. TDD owners review the approved design changes to reviewer identity, 01B model budget,
   03B/04 shared authorization/API contracts and 03C payout delivery.
3. Resolve the specific failures and security/evaluation gaps recorded on
   issue #24; update the evidence record without removing prior findings.
4. Run final locked Python/frontend checks, database integration and applicable
   Compose checks on the final candidate. Keep full Langfuse visibility as
   pending unless the required Docker resources are available.
5. Jamal reviews the PR before it advances; record only verified evidence.
