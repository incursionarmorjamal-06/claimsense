# TDD 03B — Reviewer authorization and atomic commit

**Approved by Jamal · R3 · Seat C · [Issue #5](https://github.com/incursionarmorjamal-06/claimsense/issues/5) · Named owner pending.** [Ownership and contracts](README.md)

## Service boundary

Use the 03 transaction interface and a fake reviewer registry for development. Resolve reviewer_id in a server-controlled registry for role, organization, claim access and action limits on read, review and commit. This simulated identity permits impersonation of a known ID. Record that limitation in the demo. Reject absent, disabled or unauthorized identities. Use server time for expiry.

`save_proposal(run_id, expected_claim_version, result, citations)` freezes the screened result, cited wording versions and hashes, action kind, exact payload and any edit note. Assign a monotonically increasing proposal version per claim. Compute action_hash over canonical, schema-versioned JSON of the frozen action and evidence references. Publish approval_required with the same transaction. An identical node retry returns the same version.

`review(thread_id, request_id, ApprovalIn)` checks the thread, current proposal and expected versions under lock. Bind approval to claim ID, claim version, proposal version, action hash, reviewer and expiry. Reject mixed or invalid choices. Rejection closes review. An edit requires a screened nonblank note and a valid override within policy. Revalidate with R1 and R6, supersede the prior version, revoke its approval and request fresh review. A denied request changes no business state. Keep overrides disabled until limits are agreed.

## Commit and race tests

Only the scoped MCP action handler calls `commit(approval_id, action_kind)`. Lock claim then proposal, check caller permission and return the prior receipt for an identical authorized completed retry. Otherwise recheck run fence, current versions, expiry, authority, action kind and recomputed hash. Atomically consume approval, insert the unique outcome, advance claim version/status, complete the run, append timeline and audit, and enqueue each required simulated action. Store before/after status, IDs, versions, reviewer, hash, expiry, decision, screened rationale, corpus revision and time. Link delivery receipts by action ID.

For COVERED record one decision and enqueue payout only for a positive amount. NOT_COVERED records a decision alone. Document and SIU actions remain disabled pending policy. Race edit against approve, cancel against commit and two runs against one version. Inject failure after each insert. Verify rollback or one complete set, stale approval refusal, and a stable receipt after a lost response.
