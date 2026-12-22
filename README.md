# ClaimSense — Insurance Claims Triage Copilot

Full-stack agentic copilot that triages Aster General Insurance claims: coverage
decision with clause citations, deterministic payout calculation, fraud referral,
missing-document detection, and a human approval gate before anything is written.

## Quick start

```bash
cd claimsense
python3 scripts/generate_claims_data.py --seed 42 --claims 60 --out data
cp .env.example .env   # fill OPENAI_API_KEY if you want live LLM rationale
```

### Docker (recommended)

```bash
docker compose up --build
# frontend: http://localhost:5173   api: http://localhost:8000
```

### Local dev

Run from the repository root. Set `DATABASE_URL` in both backend terminals to the same PostgreSQL database with pgvector installed. The API creates the runtime tables and initializes LangGraph persistence on startup. Use a separate database for tests.

```bash
# Install backend dependencies in a virtual environment
python3 -m pip install -r api/requirements.txt -r mcp_server/requirements.txt

# Terminal 1
export DATABASE_URL=postgresql://claimsense:claimsense-local@localhost:5432/claimsense
python3 -m uvicorn mcp_server.server:app --port 8001

# Terminal 2
export DATABASE_URL=postgresql://claimsense:claimsense-local@localhost:5432/claimsense
python3 -m uvicorn api.main:app --port 8000

# Terminal 3
cd frontend && npm install && npm run dev
```

## Test

Set `TEST_DATABASE_URL` to a PostgreSQL database with pgvector installed that permits creating and dropping isolated test schemas to run the persistence integration tests.

```bash
cd claimsense
python3 eval/build_golden_set.py
pytest tests -q
python3 eval/harness.py --base-url http://localhost:8000 --out eval/reports/baseline.json
```

## Demo script

1. Open http://localhost:5173, pick a claim, click **Start triage**.
2. Watch the SSE stream: load → screen → fraud → retrieve → assess → validate.
3. For COVERED/NOT_COVERED an approval card appears — approve, edit-with-note, or reject.
4. `data/outbox/*.jsonl` shows the audit trail; duplicate idempotency keys write once.

## Layout

- `scripts/generate_claims_data.py` — given data generator
- `mcp_server/` — claims-mcp (read/write tools, scoped bearer tokens, idempotent outbox)
- `api/app/contracts.py` — frozen shared contracts
- `api/app/agent/` — LangGraph triage graph + deterministic rules
- `api/app/retrieval/` — clause splitter + BM25 `search_clauses`
- `api/app/guards/` — PII redaction, injection flagging, output validation, budgets
- `api/app/routes/` — REST + SSE endpoints
- `frontend/` — React 19 + TS + Vite client
- `eval/` — golden set builder + scoring harness
- [Architecture](docs/architecture.md) — PostgreSQL and pgvector target design, workflow, and checkout baseline
- `docs/` — framing, decisions, eval report, and red-team notes

## Configuration

See `.env.example`. `DATA_DIR` makes the whole stack regenerable with any seed —
the trainer can run `generate_claims_data.py --seed <secret>` and point us at it.

## Design note

The agent graph follows the brief's Figure 2: deterministic code for fraud
indicators, settlement math and output validation; one structured-output LLM
call in `assess` for judgement (exclusions in free text, citations, rationale),
with deterministic reconciliation of pure rules afterwards. Claimant statements
are untrusted: PII is redacted and instruction-like text flagged before the
model sees them. Without `OPENAI_API_KEY` a deterministic offline assess keeps
the stack runnable; live mode is server-config only.

## License

ClaimSense is released under the [MIT License](LICENSE).
