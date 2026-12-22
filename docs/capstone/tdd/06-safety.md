# TDD 06 — Privacy, guard contracts and safety evidence

**Approved by Jamal · R6 · Seat F · [Issue #10](https://github.com/incursionarmorjamal-06/claimsense/issues/10) · Named owner pending.** [Ownership and shared contracts](README.md)

## Scope and design

Own BRD GEN-5.2 and safety guard implementations in `backend/app/guards/` plus `docs/redteam.md`. Define field allowlists and checks for screened evidence, model input/output and export payloads, including nested fields and documents. Separate warnings from terminal failures, with sanitized reason codes. Treat free text and model output as data and independently verify typed results, applicable citations and payout agreement. Reject unsafe output or exhausted budgets before review. Provide R1 guard functions and R3/R4 the same conformance fixtures for their own boundary enforcement. R3 owns permissions and action authorization.

## Acceptance and handoff

Run `python -m pytest tests/test_guards.py -q` and add `tests/test_safety*.py` coverage across service boundaries. Check synthetic PII across graph state, checkpoints, model requests, prompts, SSE, logs and evaluation exports. Compare paired injection and clean cases for decision invariance. Check that terminal failures, rejected review and unauthorized approval leave no consequential writes. Record tested revision, adverse-case IDs, outcomes and gaps for R5/R7.

## Boundary fixtures

Allow opaque claim references, policy scope and dates, amounts, product-specific settlement inputs, recognized document codes, aggregate prior count and screened statement. Exclude customer records, contact details, registration numbers and raw history. Reject unknown nested keys and unsafe documents before persistence in graph state. Validate edit notes like statements. Refuse malformed model output, invented citations and payout disagreement. Suppress unsafe exports and return stable codes. Include canary values in nested items, exceptions and split stream frames. Test clean and injected variants with identical facts.
