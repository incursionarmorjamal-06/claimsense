# Draft TDD 09 — Redis Streams for payout dispatch

**Status:** Approved by Jamal on 2026-12-22 under issue #24.
**Scope:** Promote only the optional payout-dispatch transport from stretch.

## Requirement and boundary

The approved BRD and TDD 03C keep PostgreSQL as the system of record for
approved payout intents, lease epochs, retry state, receipts and delivery
events. This proposal adds Redis Streams only as a transport for dispatching
those intents. It does not add a queue for FastAPI/LangGraph start or resume,
multi-replica workflow execution, caching, or real payments.

The dispatch stream contains only an `action_id` and its `lease_epoch`.
Amounts, destination references, claim/person data, approval details and
payload text stay out of Redis. MCP `issue_payout` remains the only delivery
entry point; it validates the active PostgreSQL lease and commits the delivery
state through the existing dispatcher.

## Proposed flow

```text
PostgreSQL payout_outbox
  -> claim due intent and increment lease_epoch
  -> XADD {action_id, lease_epoch}
  -> consumer group reads or reclaims the job
  -> MCP issue_payout validates the lease and performs idempotent delivery
  -> PostgreSQL commits receipt/state/audit/event
  -> worker verifies the result and XACKs the stream entry
```

PostgreSQL remains authoritative if Redis is unavailable or loses an entry.
The existing expiry and simulator reconciliation path returns uncertain work
to a safe state. On Redis publish failure, the worker must handle the *same*
claimed intent explicitly: either dispatch it through MCP under the same active
lease or leave it for lease expiry and PostgreSQL reconciliation; it must not
silently abandon it while claiming unrelated work.

The worker must inspect MCP tool errors and the structured `PayoutDelivery`
result rather than treating a returned call as success. It may acknowledge a
stale stream entry only after PostgreSQL confirms that its epoch has been
superseded or its delivery is already committed. A current, unresolved lease
must remain recoverable. The exact acknowledgment and retry transitions must
be covered by tests before integration.

## Runtime and operations

- Keep the dispatcher behind the existing `dispatch` Compose profile; default
  API/MCP startup and readiness do not depend on Redis.
- Put Redis on a dispatch-only internal network shared with the dispatcher,
  not the general application network. Do not publish a Redis host port.
- Persist Redis AOF data on a named volume and use `noeviction`. Keep this
  queue Redis separate from Langfuse's Redis service.
- PostgreSQL leases, attempt counts, backoff, simulator idempotency and
  reconciliation remain the recovery mechanism; Redis durability is not a
  replacement for them.

## Acceptance and verification

1. Queue messages contain only the opaque action ID and lease epoch.
2. A tool error is never acknowledged as success. Stale entries are
   acknowledged only after an authoritative PostgreSQL check; unresolved
   current leases remain pending/recoverable.
3. Kill the worker after the simulator accepts a payout but before Redis
   acknowledgment. After restart/reclaim, verify one simulated payout, one
   committed outbox result and no stale-lease write.
4. Verify duplicate delivery, concurrent consumers, Redis outage during
   publish, Redis restart with its volume, and recovery after an ambiguous
   publish result. Assert no duplicate payout and no lost intent.
5. Verify the default stack starts without Redis and the optional dispatch
   profile uses the isolated, persistent queue service.
6. Run wrapper unit tests, PostgreSQL/Redis worker integration tests, the
   existing MCP/outbox suites, and Compose validation/smoke checks. Record
   exact commands and results on issue #24.

## Alternative and risk

The approved PostgreSQL lease-polling dispatcher is the simpler alternative
and already provides durable intent, idempotency and reconciliation. Redis
adds consumer-group distribution and recovery complexity without changing the
BRD's scorecard; this proposal makes no throughput or scaling claim. If the
team cannot complete the worker crash, duplicate and outage checks without
displacing committed evaluation or release work, retain Redis as stretch.

## Design review

The current uncommitted queue wrapper tests cover stream publish/read/ack and
reclaim, but do not exercise the outbox-to-MCP worker boundary. The worker must
also make MCP error/result handling and stale-entry acknowledgment explicit.
These are blocking design/acceptance gaps, not approved implementation details.

The current implementation candidate now publishes only `action_id` and
`lease_epoch`. The worker validates the structured MCP result and checks the
PostgreSQL delivery state before acknowledging; a stale epoch is acknowledged
only after PostgreSQL confirms supersession or a committed state. If stream
publication fails, it dispatches the same claimed lease directly rather than
claiming a different payout. Unit tests cover duplicate/stale entries, tool
errors, result validation and publish-outage fallback. Live worker crash,
Redis persistence/restart, and PostgreSQL/MCP/Redis integration checks remain
pending; these unit results do not satisfy the full acceptance set.

**Jamal's decision:** Approved 2026-12-22. TDD-owner review and the acceptance
checks above remain required before integration is complete.
