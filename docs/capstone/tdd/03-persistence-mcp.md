# TDD 03 — PostgreSQL and recovery

**Approved by Jamal · R3 · Seat C · [Issue #4](https://github.com/incursionarmorjamal-06/claimsense/issues/4) · Named owner pending.** [Ownership and contracts](README.md)

## Storage and migration

Own the schema, migrations, run store, event ledger and PostgreSQL LangGraph checkpointer factory. Apply numbered migrations once under a migration lock. Install pgvector before R2's clause tables. Publish the schema to 03B and 03C as a disposable database fixture. R3 owns all DDL, including indexes suggested by other owners.

Import claims, policies and history from DATA_DIR into a restricted schema. Validate references, dates, amounts and duplicate IDs in staging before publishing a dataset revision. Match the revision to R2's policy manifest. An identical reimport preserves versions and statuses. Reject conflicting replacements of active data. Use isolated databases for different seeds because claim IDs can repeat. Serve queue status from committed claims. Give the evidence service restricted read access. Exclude customers.json and ground truth from runtime mounts.

## Durable interfaces

- `start(claim_id, request_id)` locks the claim and creates a run with the current version and unique thread ID. Repeated identical requests return that run. Reject key reuse with different inputs and concurrent active runs for the claim. Persist running, awaiting_approval, halted, rejected or completed state.
- `append(tx, claim_id, run_id, event_key, payload)` increments a per-claim counter under row lock in the caller transaction. Enforce uniqueness on (claim_id, sequence) and (run_id, event_key). Replaying a node returns its original event for identical input. Reject conflicting payloads.
- `read_after(claim_id, cursor)` returns ascending committed events. `snapshot(claim_id)` reads current state and watermark in one consistent snapshot. The API checks access first.
- 03B uses versioned proposals, approvals, outcomes and audit rows. Enforce one outcome per (claim_id, source_claim_version) and one outbox row per (outcome_id, action_kind). 03C uses action_id as primary key, lease_epoch, lease_until, attempt_count, next_attempt_at, delivery_state and receipt. Index pending work by state and due time.

## Recovery checks

On restart reconcile the run with business state before loading a checkpoint. Return an existing outcome, resume a saved review, or continue from the latest safe node under a new fenced run lease. A stale lease cannot publish events or change state. Quarantine incompatible checkpoints. Rehearse historical run and outcome import on copies, map historical keys to outcomes, hold uncertain deliveries for reconciliation and compare counts and identifiers before cutover. Preserve a rollback copy. Legacy cutover policy remains open.

Run persistence tests against migrated PostgreSQL with repeated imports, two starts, inverted event commit attempts, rollback, lost acknowledgement and a paused restart. Verify one run per request, no skipped committed event and no duplicate intent.
