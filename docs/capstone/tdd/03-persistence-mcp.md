# TDD 03 — PostgreSQL and recovery

**Approved by Jamal · R3 · Seat C · [Issue #4](https://github.com/incursionarmorjamal-06/claimsense/issues/4) · Named owner pending.** [Ownership and contracts](README.md)

## Storage and migration

Own the schema, migrations, run store, event ledger and PostgreSQL LangGraph checkpointer factory. Apply numbered migrations once under a migration lock. Install pgvector before R2's clause tables. Publish the schema to 03B and 03C as a disposable database fixture. R3 owns all DDL, including indexes suggested by other owners.

Import claims, policies and history from DATA_DIR into a restricted schema. Validate references, dates, amounts and duplicate IDs in staging before publishing a dataset revision. Match the revision to R2's policy manifest. An identical reimport preserves versions and statuses. Reject conflicting replacements of active data. Use isolated databases for different seeds because claim IDs can repeat. Serve queue status from committed claims. Give the evidence service restricted read access. Exclude customers.json and ground truth from runtime mounts.

## Durable interfaces

- `start(claim_id, request_id)` locks the claim and creates a run with the current version and unique thread ID. Repeated identical requests return that run. Reject key reuse with different inputs and concurrent active runs for the claim. Persist running, awaiting_approval, halted, rejected or completed state.
- `acquire(run_id, worker_id, lease_seconds=60)` obtains an exclusive lease and increments `lease_epoch`. An unexpired lease cannot be acquired by another worker. `renew` succeeds only for its current owner and epoch. Resuming an approval pause requires an explicit resume acquisition.
- `append(tx, claim_id, run_id, event_key, payload, worker_id, lease_epoch)` increments a per-claim counter under row lock in the caller transaction. Reject writes from expired or superseded leases. Enforce uniqueness on (claim_id, sequence) and (run_id, event_key). Replaying a node returns its original event for identical input. Reject conflicting payloads.
- `set_status` is lease-fenced. Transitioning to awaiting_approval or a terminal state releases the lease. `recoverable_runs()` returns running runs whose leases have expired or were never acquired.
- `read_after(claim_id, cursor)` returns ascending committed events. `snapshot(claim_id)` reads current state and watermark in one consistent snapshot. The API checks access first.
- Before loading a recovered checkpoint, the caller checks for a committed outcome matching the run's claim version. Incompatible checkpoint identity/schema or unscreened evidence is recorded in `triage_checkpoint_quarantine`, and the run is halted.
- 03B uses versioned proposals, approvals, outcomes and audit rows. Enforce one outcome per (claim_id, source_claim_version) and one outbox row per (outcome_id, action_kind). 03C uses action_id as primary key, lease_epoch, lease_until, attempt_count, next_attempt_at, delivery_state and receipt. Index pending work by state and due time.

Runtime grants are split between `claimsense_api_runtime` (claim metadata and persistence operations, but no claim payload access), `claimsense_evidence_runtime` (read-only evidence access) and `claimsense_decision_runtime` (claim-version reads and outcome/payout-intent writes, but no evidence payload access). Migrations provision separate, non-superuser logins when all three `*_DB_USER`/`*_DB_PASSWORD` pairs are configured. The API, evidence and decision connections must use their matching login; never use the migration/admin URL for runtime work. The API checkpointer uses the dedicated `claimsense_checkpoints` schema.

`migrate()` uses `MIGRATION_DATABASE_URL` when configured and otherwise `DATABASE_URL`. `backend.app.persistence.recovery.recover_expired_runs` acquires expired leases, checks committed outcomes before loading checkpoints, and returns start/resume/approval/completed/halted/rejected/quarantined dispositions. The API runtime must launch or resume the returned runs and renew each lease while work is active.

## Recovery checks

On restart reconcile the run with business state before loading a checkpoint. Return an existing outcome, resume a saved review, or continue from the latest safe node under a new fenced run lease. A stale lease cannot publish events or change state. Quarantine incompatible checkpoints. Rehearse historical run and outcome import on copies, map historical keys to outcomes, hold uncertain deliveries for reconciliation and compare counts and identifiers before cutover. Preserve a rollback copy. Legacy cutover policy remains open.

Run persistence tests against migrated PostgreSQL with repeated imports, two starts, inverted event commit attempts, rollback, lost acknowledgement and a paused restart. Verify one run per request, no skipped committed event and no duplicate intent.
