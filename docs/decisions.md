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
policy period, assessed exclusion or baggage-delay condition, missing documents,
then coverage. Exclusion detection remains model judgement; the offline assessor
uses deterministic phrase signals. Settlement uses half-up nearest-rupee
rounding and is never negative.
Provider failure emits `provider_unavailable` and falls back to offline assessment;
the approved transaction boundary remains `record_decision`.
