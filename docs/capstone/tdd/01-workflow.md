# TDD 01 — Workflow and decision logic

**Approved by Jamal · R1 · Seat A · [Issue #1](https://github.com/incursionarmorjamal-06/claimsense/issues/1) · Named owner pending.** [Ownership and shared contracts](README.md)

## Scope and design

Implement BRD §2/GEN-2.2 and §2.4 in `backend/app/agent/`. The graph owns transitions, rules, settlement, checkpoint consumption and the adapter call site. R2 supplies evidence retrieval, R3 supplies durable review/action services and R6 supplies guards.

1. Accept an opaque run identity and claim reference. Load screened evidence and apply the R6 intake check before it enters graph state. Keep identifiers, versions, screened rule inputs, citation snapshots, counters and usage in typed state.
2. Apply fraud → policy period → exclusion or failed cover condition → missing docs → covered. Keep facts, precedence and nearest-rupee settlement deterministic. Use the [01B adapter](01b-model.md) for exclusion judgment and rationale. Preserve the offline fallback and reconcile its output with the same rules.
3. Validate citations, amount, PII and budget before emitting a reviewable proposal. Every consequential recommendation takes the same approval-controlled path. A proposal carries the claim version and citation hashes. A resumed thread loads the saved proposal and review disposition without rerunning assessment.
4. Commit only through R3's transaction boundary after an approved current proposal. On guard failure, stale work, rejection or denied action, terminate with a screened reason and no outcome write. Provider failure follows the approved offline or terminal path; report unavailable usage explicitly.

## Graph and recovery

Use LangGraph StateGraph conditional edges. Load → screen → compute fraud and period facts → retrieve applicable clauses for every branch → assess remaining conditions if needed → settle → validate. Hard failures route directly to halt. Even early fraud and period decisions need a deciding clause. Assess-only mode returns here with an in-memory state and read tools. Interactive mode saves the proposal and interrupts. On Command(resume=...) resolve the stored review through 03B. A revised proposal interrupts again. An approved decision goes through MCP record_decision once. Remove direct payout calls from the graph. Check durable status before replaying any node after restart. Interactive starts
and approval resumes are delivered to the dedicated worker through the
[TDD 11 triage stream](11-redis-triage-dispatch.md).

Use the BRD thresholds in [business rules](../templates/brief.md). Cover day 15/16, prior count 2/3, reporting delay 30/31, both inclusive policy boundaries, all depreciation tiers, caps, deductibles and baggage delay just below and at 12 hours. Include mixed cases where several branches match. Use a fixed retrieval double and saved model responses.

## Acceptance and handoff

Run `python -m pytest tests/test_rules.py -q` and add graph tests under `tests/test_workflow*.py`. Verify first-match precedence, single fraud indicator, payout thresholds, terminal guards, no-key operation, paused-thread restart and no preapproval writes. Supply saved-proposal, progress and measured usage fixtures to R3/R4/R5.
