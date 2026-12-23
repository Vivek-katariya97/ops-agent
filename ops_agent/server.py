"""MCP server exposing the shop's tools. Any MCP client can use it: python -m ops_agent.server"""

import os
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from ops_agent import operations

DB = os.getenv("OPS_DB", "data/shop.db")
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
CHANGE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)

mcp = FastMCP("shop-operations", log_level="WARNING")


@mcp.tool(annotations=READ)
def get_schema() -> str:
    """Get the database tables, today's date and how amounts are stored. Call this before writing SQL."""
    return operations.schema(DB)


@mcp.tool(annotations=READ)
def run_query(sql: str) -> dict:
    """Run one read-only SQLite SELECT and get up to 50 rows. Use SQL to total and count."""
    return operations.query(DB, sql)


@mcp.tool(annotations=READ)
def check_order(order_id: int) -> dict:
    """Get an order's customer, status and total, and whether it can be refunded or cancelled.
    Always call this, and wait for the result, before refund_order or cancel_order."""
    return operations.check_order(DB, order_id)


@mcp.tool(annotations=READ)
def read_policies() -> str:
    """Read the rules for refunds, cancellations and tickets. Check them before suggesting a change."""
    return operations.policies()


@mcp.tool(annotations=CHANGE)
def refund_order(order_id: int, amount: int, reason: str) -> str:
    """Refund part or all of a delivered order, in whole US dollars. A person must approve it first."""
    return operations.refund_order(DB, order_id, amount, reason)


@mcp.tool(annotations=CHANGE)
def cancel_order(order_id: int) -> str:
    """Cancel an order that is still processing. A person must approve it first."""
    return operations.cancel_order(DB, order_id)


@mcp.tool(annotations=CHANGE)
def create_ticket(customer_id: int, subject: str, body: str, priority: Literal["normal", "high"] = "normal") -> str:
    """Open a support ticket for a customer. A person must approve it first."""
    return operations.create_ticket(DB, customer_id, subject, body, priority)


if __name__ == "__main__":
    mcp.run()
