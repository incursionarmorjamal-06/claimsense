# TDD 07 — Packaging, operations and release

**Approved by Jamal · R7 · Seat D · [Issue #11](https://github.com/incursionarmorjamal-06/claimsense/issues/11) · Named owner pending.** [Ownership and shared contracts](README.md)

## Scope and design

Own the BRD's containerized delivery and clean-clone verification. Update
Compose, CI, API image dependencies, example environment and the operations
note. Bring up frontend, API, private MCP and PostgreSQL with pgvector and
persistent state. Add the self-hosted Langfuse observability profile per
[TDD 08](08-observability.md), with separate persistence, private networking,
health checks and loopback-published UI. Use R3's migration entrypoint before
readiness and R2's repeatable policy import. Use runtime secrets and component
readiness from service owners. Keep a key-free model verification path. Collect
cost/latency and health evidence from R4/R5 and review rollback criteria with
R3. Full VM backup/restore, multi-replica and async judging remain stretch.

## Acceptance and handoff

From a clean clone, run `docker compose config --quiet`, `docker compose up --build -d` and `docker compose ps` with the documented runtime settings. Verify health/readiness, a complete handler run, SSE reconnect after service restart and an approval refusal with no new outcome. Align CI working directories to the repository root structure, and record CI results for the tested revision. Document migration failure recovery, rollback compatibility, and a safe stop if prior code cannot read the current schema. Attach verification output and image/commit identifiers to the design checkpoint when available.

## Build and failure boundaries

Use repository-root build contexts for shared modules. Run database readiness → 03 migration → 02 policy manifest/import → 03 dataset import → private MCP and API readiness → frontend. Run the
[TDD 11 triage worker](11-redis-triage-dispatch.md) with access to PostgreSQL,
MCP and the private application Redis service. Start the 03C dispatcher with a separate command and credential. Give the isolated evaluation profile read-only mounts and roles. Keep customer and label files outside runtime images and mounts. Run non-root services, pin dependencies and tag images by commit. CI checks Python tests, frontend tests and build, schema compatibility, secret and fixture isolation, and a key-free Compose smoke run.

Inject migration failure and verify readiness stays closed. Stop dispatch before rollback, reconcile UNKNOWN rows before reactivation and retain the prior compatible image. Capture /health, /readyz and /metrics plus a replay after restart. R7 owns the release record and timed demo rehearsal with all six presenters.
