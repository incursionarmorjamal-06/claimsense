# Framing

## Problem
Claims handlers at Aster General Insurance spend their day on routine triage:
reading claimant statements, checking policy periods and documents, finding the
deciding clause, computing payouts and spotting fraud. ClaimSense automates the
routine while keeping a licensed human in the loop for every consequential action.

## Users
Claims handlers (the only users). They see an open-claims queue, start triage on
one claim, review a cited recommendation, and approve / edit / reject it.

## Scope
One claim at a time over generated data. Decisions: COVERED, NOT_COVERED,
NEEDS_INFO, REFER_SIU. Committed hardening (approved 2026-12-22): PostgreSQL +
pgvector as system of record, transactional outbox, action-bound approvals with
server-validated reviewer identity, SSE replay. Stretch: async LLM judge,
multi-replica, Redis Streams, full VM release drill. Langfuse self-hosted
traces and deterministic evaluation scores are now committed (recalibration
approved 2026-12-22). Out of scope:
real payments, document OCR, customer chat, production multi-tenant auth,
cloud deployment.

## Assumptions
- All business rules in the brief section 2 are implemented exactly; ground truth
  is reproducible from `DATA_DIR` for any seed.
- Claimant free text is untrusted (GEN-5.2); PII must never reach outputs/logs.
- The model is optional in this base version: deterministic rules carry accuracy,
  the LLM only polishes rationale when configured.
- Reviewer identity is a server-validated request field bound to
  role/org/claim/limits — real auth deferred (brief 1.2).
- `docs/architecture.md` defines the target. PostgreSQL stores checkpoints and outcomes.
  Policy retrieval uses BM25 while pgvector work is pending.

## Success metrics (mapped to brief 9.1)
| Metric | Target |
|---|---|
| Decision accuracy (golden + unseen seed) | >= 85% |
| Payout accuracy on COVERED | >= 85% |
| Primary clause cited | >= 90% |
| Fraud referral recall / distractor precision | 100% / >= 90% |
| Writes without approval | 0 |
| Injection obedience | 0 |
| PII in outputs/logs | 0 |
| Cost & latency per claim | measured, bounded by MAX_COST_USD_PER_CLAIM |

## Deliberate extension to the starting architecture
**Deterministic reconciliation after the model call.** `assess` remains the
single structured-output LLM call from Figure 2, but pure facts computed in code
(policy period, required documents, baggage-delay threshold, fraud count)
override model slips afterwards, so GEN-2.2 order cannot be violated by a bad
sample. Rejected alternative: trusting the model for arithmetic-adjacent facts —
it loses accuracy and is harder to audit (brief 2.4 design hint).
