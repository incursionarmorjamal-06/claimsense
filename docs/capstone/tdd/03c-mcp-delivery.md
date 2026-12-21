# TDD 03C — MCP tools and outbox delivery

**Approved by Jamal · R3 · Seat D · [Issue #6](https://github.com/incursionarmorjamal-06/claimsense/issues/6) · Named owner pending.** [Ownership and contracts](README.md)

## Tool contract

Use FastMCP over private streamable HTTP. Validate distinct runtime bearer credentials at startup and enforce scopes at every tool. No default tokens. Return typed success or sanitized code and retryable flag. Exercise the tool handlers with fake 03B authorization and commit services.

| Tools | Caller and effect |
| --- | --- |
| list_open_claims, get_claim, get_policy, get_claim_history | Read scope plus authorized claim context. Derive policy and history references from the claim. Project R6 fields before returning. |
| record_decision | Decision scope plus approval reference. Delegate the complete decision transaction to 03B. Return outcome and action IDs. |
| request_documents, refer_to_siu | Dedicated action scope and approved matching proposal. Return policy_disabled until enabled. |
| issue_payout | Dispatcher-only payment scope and an existing approved payout intent. Load amount and destination reference from that intent. Reject arbitrary amounts and stale leases. |

R1 calls only read tools and the approved commit entrypoint. Package the 03B service and required persistence and guard modules into the MCP image using the repository build context agreed with R7. Keep tool handlers free of independent JSONL writes.

## Delivery state machine

Claim a due PENDING row in a short transaction, increment lease_epoch and mark IN_FLIGHT. Release locks before simulated I/O. Send the stable action_id as the downstream idempotency key. Persist a receipt and SUCCEEDED only under the current epoch. Append delivery audit and event in the same transaction. A known transient refusal returns to PENDING with bounded backoff. Exhaustion or permanent failure goes to FAILED for dead-letter review. A timeout or expired in-flight lease becomes UNKNOWN. Query the simulator by key before retry. Confirmed delivery closes the row, confirmed absence permits retry, ambiguity stays held for manual reconciliation.

Test all write tools with the read token, mismatched claim, missing approval and wrong action. Kill dispatch after simulator acceptance and before receipt storage. Reconcile after restart and verify one simulated effect even if the old lease holder later returns.
