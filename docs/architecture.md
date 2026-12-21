# Architecture

```
React client ──SSE/REST──> FastAPI ──> LangGraph agent ──> claims-mcp ──> data/
                                │            │
                                │            ├─ retrieval (BM25 over clauses)
                                │            ├─ guards (PII, injection, budgets)
                                │            └─ SQLite checkpointer (resume)
```

## Agent graph
`load_claim → screen_input → fraud_check → (REFER_SIU? act) → retrieve_clauses →
assess → settle → validate_output → approval_gate ⇢ act | halt`

- `load_claim`: reads claim/policy/history via MCP **read token**.
- `screen_input`: PII redaction + instruction-like flagging; model never sees raw text.
- `fraud_check`: GEN-3.1 indicators a/b/c in code; ≥2 short-circuits to REFER_SIU.
- `retrieve_clauses`: BM25 over ~40 clause chunks; hits kept in state for citation checks.
- `assess`: ONE structured-output LLM call (decision, primary clause, cited
  clauses, missing docs, rationale) over retrieved clauses + redacted statement;
  deterministic reconciliation then enforces GEN-2.2 facts.
- `settle`/`assess`: payout via pure functions (depreciation, sub-limits, caps, deductibles).
- `validate_output`: cited clauses ⊆ retrieved, rationale PII-free, amount consistent.
- `approval_gate`: `interrupt()` with exact action payload; resume = approve / edit+note / reject.
- `act`: only node holding the **decide token**; writes `record_decision` +
  `issue_payout` (COVERED/NOT_COVERED, post-approval only) or `request_documents` /
  `refer_to_siu` (read token, claims:write). Idempotency key = `thread_id:action`.
- `halt`: safe partial result with stop_reason; never writes.

## Trust boundaries
- `customers.json` is never exposed by any MCP tool (least privilege).
- Two bearer tokens: read (claims:read, policies:read, claims:write) and decide
  (claims:decide, payments:write). The read token cannot record decisions or pay out.
- Writes land in `data/outbox/*.jsonl` — the audit trail.

## Change from starting architecture
None structural — the graph is Figure 2 as specified. Enhancements: BM25 clause
retrieval, deterministic post-model reconciliation of pure rules, offline assess
fallback, idempotent outbox writes. See `docs/decisions.md`.
