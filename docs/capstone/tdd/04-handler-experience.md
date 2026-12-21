# TDD 04 — HTTP API and replay

**Approved by Jamal · R4 · Seat E · [Issue #7](https://github.com/incursionarmorjamal-06/claimsense/issues/7) · Named owner pending.** [Ownership and contracts](README.md)

## Proposed v1 transport

Keep FastAPI routes and Pydantic contracts in the API. Publish OpenAPI and example frames for [04B](04b-browser.md). Require a server-validated simulated reviewer for interactive calls via X-Reviewer-ID. Match any body reviewer to that identity. Authorize claim and thread ownership on every request. Use Idempotency-Key for commands. Persist the command result for identical retries and reject conflicting reuse.

| Request | Behavior |
| --- | --- |
| GET /claims and /claims/{id} | Return scoped queue and screened detail from durable state. |
| POST /claims/{id}/triage | Persist start before streaming. Return run and thread IDs in the first status. The API owns execution independently of the stream. Recover interrupted runs from 03. |
| POST /claims/{id}/triage/run | Isolated evaluation profile only. Return JSON from the read-only assessment branch with read-only credentials and ephemeral state. Disable on interactive deployments. |
| POST /approvals/{thread_id} | Validate expected versions and pass to 03B. Resume the stored thread and stream its disposition. |
| GET /claims/{id}/events | Read-only reconnect. Replay after Last-Event-ID or return an authorized snapshot with watermark on missing, invalid, foreign or expired cursor. Continue reading strictly above the watermark. |
| POST /runs/{run_id}/cancel | Fence further work and halt an active run under claim lock. If already committed return the recorded state. |
| GET /health, /readyz, /metrics | Liveness, component readiness and aggregate Prometheus counters and latency histograms. Keep claim IDs and free text out of labels. |

## Payloads and failure cases

Extend TriageResult with run_id, claim_version, proposal_version, usage_status and citation snapshots. Preserve payout_amount in INR, primary_clause and cited_clauses. Allow null tokens and cost_usd when unavailable. Add an assessed status for evaluation. Keep delivery state separate. Extend ClauseHit with policy_version and content_hash. ApprovalIn adds reviewer_id, choice and expected claim/proposal versions. Normalize legacy reviewer and approve fields only when unambiguous and version-bound. An override means edit and requires a note. Reject unversioned submissions with a fresh-review response. Coordinate the change to the frozen contract with all consumers.

Use a claim-bound opaque cursor encoding claim and sequence. Heartbeats are SSE comments every 15 seconds. Persist screened status, evidence, guard, decision, approval_required, done and error frames through 03. Include run_id and sequence. A pause ends the subscription with approval_required. A terminal done includes usage. Map denied access to 403, stale state to 409 and invalid input to 422 before streaming. After headers send sanitized error codes. Suppress exception text.

Test JSON and SSE result parity on identical inputs, replay during concurrent append, snapshot consistency, claim switching, forbidden reconnect, dropped POST response, duplicate start and cancellation racing commit. Confirm the evaluation profile cannot reach review, dispatch or durable writes.
