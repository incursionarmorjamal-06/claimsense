"""Run one outbox pass using the dispatcher's MCP credential."""

import asyncio
import os
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from mcp_server.dispatch import Dispatcher
from mcp_server.outbox import PostgresOutbox
from mcp_server.simulator import PayoutSimulator


async def main() -> None:
    token = os.environ["MCP_PAYOUT_TOKEN"]
    if not token or any(char.isspace() for char in token):
        raise ValueError("MCP_PAYOUT_TOKEN must be configured")
    outbox = PostgresOutbox(os.environ["DATABASE_URL"])
    simulator = PayoutSimulator(Path(os.environ["MCP_PAYOUT_SIMULATOR_DB"]), outbox.active_payout)
    dispatcher = Dispatcher(outbox, simulator)
    for payout in outbox.unknown_payouts():
        dispatcher.reconcile(payout)

    transport = StreamableHttpTransport(os.environ["MCP_URL"], auth=token)
    async with Client(transport) as client:
        payout = outbox.claim_due()
        if payout is not None:
            await client.call_tool(
                "issue_payout", {"action_id": payout.action_id, "lease_epoch": payout.lease_epoch},
            )


if __name__ == "__main__":
    asyncio.run(main())
