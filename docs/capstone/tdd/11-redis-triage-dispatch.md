# TDD 11 — Redis Streams for interactive triage

Status: design and calibration approved by Jamal in this session. The
review baseline was repository revision `4de240f` plus the working tree.

## Review findings

1. Both Compose stacks set `AGENT_EXECUTION=queue`, but `backend/app/worker.py`
   calls `jobs.claim_next()`, which polls PostgreSQL. The worker and graph
   already exist. The missing link is Redis delivery for interactive triage.
2. The start route commits `triage_starts` before `_launch()` inserts
   `triage_jobs`. A crash between those commits leaves an idempotency record
   with no job. The approval route similarly stages an approval before enqueue.
3. The worker creates a resume command before checking the checkpoint. After
   a crash during resume, replay must inspect whether the original approval
   interrupt still exists before supplying the handler decision again.

## Design

```text
Interactive API -> PostgreSQL job intent -> Redis Stream -> agent worker
                                                        -> LangGraph -> MCP -> claim data
UI <- API SSE <- PostgreSQL run events
```

- Make Redis the delivery path for interactive starts and approval resumes
  in both Compose stacks. Keep the synchronous read-only assessment endpoint
  used by the evaluation harness. Keep payout dispatch on its existing stream.
- Use the existing `triage_jobs` table as the transactional outbox. Insert
  a start job in the same transaction as its idempotency record. For resume,
  atomically record the handler decision, the expected checkpoint, and the
  job intent. Stage the approval ledger entry in that transaction for approve,
  using the existing ledger validations. Key the resume intent by thread and
  checkpoint so retries cannot submit a second decision.
- Run a relay alongside the worker. Publish committed intents with
  `XADD` to `claimsense:triage` and use consumer group `triage-workers`.
  Send only the opaque job ID. Resolve the thread, claim and decision payload
  from PostgreSQL. Use blocking consumer reads with a bounded wait. The
  existing `load_claim` node fetches claim, policy and history through MCP.
- Track relay attempts and last successful publish in PostgreSQL. Reconcile
  pending and expired jobs on a bounded schedule, including jobs whose Redis
  entry disappeared. A crash after publish and before recording publication
  can yield a duplicate message. Claim by job ID in PostgreSQL, serialize
  graph execution per thread with a database lock held while running, and
  renew the lease throughout execution. Guard completion with the current lease.
  A worker that loses its lock or lease must stop before continuing execution.
- On recovery, compare the checkpoint with the recorded start or resume
  intent. Apply the saved decision once at its matching interrupt. Continue
  from a later checkpoint if that decision already advanced the graph. If the
  job already reached a committed approval pause or terminal outcome, reconcile
  the corresponding SSE event and skip graph execution. Record the job's
  final event and status in one transaction before acknowledgment. Treat a
  transient infrastructure fault as retryable under bounded attempts and the
  original run budget. Reserve the live assessment before calling the provider.
  If the worker loses an uncheckpointed result, stop safely instead of charging
  a second call. Expired or stale approvals fail through existing rules.
- Republish eligible jobs after 30 seconds. Reclaim stale Redis pending entries
  after the configured lease threshold (300 seconds by default).
  Acknowledge only after PostgreSQL records a recoverable pause or terminal
  result. Duplicates for finished jobs can be acknowledged immediately.
  Remove settled entries after acknowledgment with the single consumer group
  contract. Sweep orphaned acknowledged entries and monitor backlog, Redis
  writes, retry counts and oldest undispatched job. Use the application Redis
  service and a separate stream from payouts, with private networking, AOF,
  a persistent volume and no eviction. During a Redis outage, committed work
  remains queued in PostgreSQL and is relayed when Redis returns.

## Proposed calibration and review evidence

Promote Redis delivery for interactive start and resume from stretch to the
requested scope. Keep the BRD, scorecard and approval policy in force. The
organizer brief and original scorecard were unavailable; the approved BRD and
baseline calibration supply the requirements for this change.

| Group | Requirement and evidence |
| --- | --- |
| Product | Preserve the existing handler start, review, cancel and reconnect flow. Verify the normal frontend route and approval interaction. |
| Architecture | Reuse the worker and PostgreSQL as the system of record. Update the workflow and operations TDDs after approval. Verify the separate triage and payout message contracts. |
| Development | Add atomic intent writes, the relay, the Redis consumer and Compose wiring. Coordinate API and approval transaction edits with their existing owners. |
| Evaluation | Exercise start, pause, resume, duplicate deliveries, worker crash before ack, Redis outage and restart, and stale approval. Check stable run IDs, SSE replay, no claim data in Redis and one durable MCP outcome. |
| Delivery | Verify both Compose definitions and run an interactive smoke test on the queue topology. For rollback, stop the Redis relay and consumers before returning to the PostgreSQL worker mode, which must be able to drain unfinished job rows. |

## Verification

- The full Python suite against isolated PostgreSQL and Redis passed
  (208 passed, one separately invoked Compose smoke test skipped).
  The recovery test covers a lost stream entry, a simulated worker failure
  after checkpointing, pending entry reclaim, and duplicate acknowledgment.
  The approval action runs once and PostgreSQL contains one final SSE event.
- The key-free Compose smoke test passed. It stopped Redis, submitted triage,
  observed the pending PostgreSQL intent, then restarted Redis and verified
  claim lookup, approval pause, SSE replay, approval resume, and one simulated
  payout. An earlier attempt failed during Compose startup before exercising
  the outage scenario.
- Ruff, mypy and the diff whitespace check passed. Production Compose
  configuration was checked; deployment and VM verification are pending.

Apply migration `012_redis_triage.sql` before launching the updated API and
worker. The local Compose bootstrap applies migrations automatically.

## Approved automatic scheduling and tracing

Jamal approved server-side auto-triage for the enabled reviewer's authorized
queue, a two-run concurrency limit, duplicate-start protection, and Redis
observations on the LangGraph run trace.

Migration `013_auto_triage.sql` adds the account-level preference and records
the source version of each new start. While enabled, the worker schedules open
claims from PostgreSQL, including later arrivals. It admits up to two automatic
starts at once and runs two stream consumers per worker process. Admission
shares a transaction lock with manual starts and preference changes. An older
unversioned start counts as a prior attempt. The worker rechecks version, claim
status, and access before starting an automatic job. The existing approval
interrupt still requires an authorized reviewer. The claim detail can reopen
the latest run for the current claim version.

Langfuse records `triage.redis.publish`, `triage.redis.pickup` (including reclaim),
and `triage.redis.ack` under the same opaque trace ID as the run. Redis messages
continue to contain only the job ID. Acknowledgment follows committed run state.
After upgrading, enable the account-level preference from the Claims workspace.
