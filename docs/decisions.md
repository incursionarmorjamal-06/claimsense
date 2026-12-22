# Decisions

## ADR-1: Faithful starting architecture (accepted)
The graph follows brief Figure 2 exactly: `fraud_check` and `settle` are pure
code; `assess` is a single structured-output LLM call that sees only retrieved
clauses and the PII-redacted statement; `validate_output` enforces citation
validity, PII-free rationale and calculator-consistent amounts; `approval_gate`
interrupts before any write; `act` alone holds the decide token.

Deterministic reconciliation sits AFTER the model call: pure facts (policy
period, required documents, baggage-delay threshold, fraud count) override model
slips so GEN-2.2 order cannot be violated by a bad sample. This is the "rules in
code, judgement in the model" split the brief asks for — the model still owns
exclusion detection in free text and the rationale.

**Rejected:** pure-LLM assessment — loses payout accuracy on arithmetic and is
harder to audit (brief 2.4 design hint).

## ADR-2: Retrieval keeps the full product + GENERAL clause set
BM25 ranks clauses for the evidence stream, but `retrieved_ids` also includes
every clause of the claim's product and GENERAL.md, because GEN-2.2 legitimately
cites clauses (GEN-1.1, GEN-2.1, GEN-2.2, exclusions, settlement) that keyword
search may not surface. `validate_output` still rejects any citation outside
this set. Embeddings/hybrid reranking remain the upgrade path.

## ADR-3: Offline assess fallback
With no `OPENAI_API_KEY`, `assess` uses a deterministic fallback that mirrors
GEN-2.2 (period, keyword exclusion signals, missing docs) so the stack runs in
CI and demos without spend. Live mode is enabled only by server-side env config;
HTTP input cannot switch it on.

## ADR-4: Pure rule precedence owns the terminal decision
The graph reconciles every model result through `evaluate_claim`: fraud referral,
policy period, exclusion or failed cover condition, missing documents, then
coverage. The assessor can identify exclusions and conditions in the applicable
product wording. Baggage delay uses the recorded duration and returns
`NEEDS_INFO` when the duration is unavailable and all required documents are
present. Settlement uses half-up nearest-rupee rounding and is never negative.

A live provider failure emits `provider_unavailable` and uses offline assessment
with the screened evidence and offline rule hints. Usage for the failed live
request is recorded as unknown. The approved transaction boundary remains
`record_decision`.

## ADR-5: Dedicated agent-worker executes LangGraph runs from a Postgres queue
API run requests enqueue `triage_jobs` rows; `agent-worker` containers claim them
with `FOR UPDATE SKIP LOCKED` and fenced leases, execute the shared graph, and
publish events to `triage_events` exactly as inline execution did. SSE replay,
approval resume, cancellation (a cooperative flag checked between node updates),
and idempotent starts are unchanged at the HTTP boundary.
`AGENT_EXECUTION=inline` preserves the previous in-process mode for local
development and tests.

This supersedes the architecture note deferring an execution pool until
measured necessary: Jamal directed worker isolation for the demo so API
replicas stay request-scoped and worker crashes are recoverable through lease
reclaim plus Postgres checkpoints. Redis Streams remains payout-dispatch only.
