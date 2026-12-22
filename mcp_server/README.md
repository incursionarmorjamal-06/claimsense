# ClaimSense MCP and payout dispatcher

Build from the repository root with `docker build -f mcp_server/Dockerfile .`. The ASGI entry point is `mcp_server.server:app` with lifespan enabled. Serve `/mcp` over the private service network. `/health` reports process liveness.

Configure distinct bearer values for `MCP_READ_TOKEN`, `MCP_DECIDE_TOKEN`, `MCP_DOCUMENT_TOKEN`, `MCP_SIU_TOKEN` and `MCP_PAYOUT_TOKEN`. Set `MCP_READ_CLAIM_IDS` to the comma-separated claim IDs granted to the runtime read credential when using the fixture evidence provider. An empty grant denies claim access. Call `get_policy` and `get_claim_history` with a claim ID.

Run a dispatch pass with `python -m mcp_server.worker`. Give the worker `MCP_URL` ending in `/mcp`, `MCP_PAYOUT_TOKEN`, `DATABASE_URL`, and `MCP_PAYOUT_SIMULATOR_DB`. The server and worker must use the same durable simulator file. Each pass reconciles unknown intents, then claims at most one due intent and submits the resulting action ID and lease epoch to the MCP payout tool.

Set `REDIS_URL` to enable the payout Redis Streams relay. The relay publishes only the
PostgreSQL-committed `action_id` and `lease_epoch`; Redis never owns receipt or lease state.
Use `REDIS_PAYOUT_STREAM`, `REDIS_PAYOUT_GROUP`, and `REDIS_PAYOUT_CONSUMER` to
override the stream defaults. The worker reclaims stale pending messages, acknowledges
only after the MCP delivery call returns or a stale intent is safely rejected, and falls
back to direct PostgreSQL leasing if Redis is unavailable. Set Redis persistence and
`noeviction` in deployment; queue entries are recreatable from PostgreSQL due intents.

The PostgreSQL adapter expects `payout_outbox`, `payout_delivery_audit`, and `payout_delivery_events` as exercised in `tests/test_dispatch_postgres.py`. The deployment migration and atomic enqueue belong to TDD‑03 and TDD‑03B. Wire the TDD‑03B service into `create_server(approvals=...)` when its commit transaction is available. The transaction must bind the requested claim ID and action kind to the approval. The default entry point denies decision commits while that provider is absent. The graph uses claim-scoped read tools. TDD‑01 owns the graph's adoption of the approval-reference commit contract. TDD‑07 owns scheduling the separate dispatcher process. The payout tool returns the persisted delivery state, and only `SUCCEEDED` confirms delivery.

Run the component tests with `uv run --locked pytest tests/test_mcp_tools.py tests/test_dispatch.py tests/test_dispatch_postgres.py`. Set `TEST_DATABASE_URL` to a disposable PostgreSQL database to run the restart and transaction checks. The tests create and remove an isolated schema.
