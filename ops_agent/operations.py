"""What the tools are allowed to do.

The rules are enforced here, not just described in the prompt, so a confused model or a
careless approval still cannot break them.
"""

import sqlite3
import time
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from ops_agent.database import TODAY

POLICIES = Path(__file__).with_name("policies.md")
MAX_ROWS = 50
QUERY_SECONDS = 3
REFUND_LIMIT = 500
REFUND_DAYS = {"standard": 30, "gold": 60}


class NotAllowed(Exception):
    """The request breaks a rule. The message is shown to the model."""


@contextmanager
def _write(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")  # locks first, so two refunds cannot both pass the checks
        yield db
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def schema(path) -> str:
    with sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True) as db:
        tables = "\n".join(row[0] + ";" for row in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL"))
    db.close()
    return (
        f"Today is {TODAY.isoformat()}. Dates are YYYY-MM-DD text. Amounts are whole US dollars.\n"
        f"An order's total is SUM(quantity * unit_price) over its order_items.\n\n{tables}"
    )


def query(path, sql: str) -> dict:
    """Run one SELECT on a read-only connection, with limits on time and rows."""
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
    db = sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True)
    try:
        db.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY)
        deadline = time.monotonic() + QUERY_SECONDS
        db.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
        cursor = db.execute(sql)
        rows = cursor.fetchmany(MAX_ROWS + 1)
        if cursor.description is None:
            raise NotAllowed("Only SELECT queries are allowed")
        return {
            "columns": [c[0] for c in cursor.description],
            "rows": [list(r) for r in rows[:MAX_ROWS]],
            "more_rows_available": len(rows) > MAX_ROWS,
        }
    except (sqlite3.Error, sqlite3.Warning) as e:
        raise NotAllowed(f"Query failed: {e}. Only single SELECT statements are allowed.") from e
    finally:
        db.close()


def policies() -> str:
    return POLICIES.read_text(encoding="utf-8")


def _order(db, order_id: int) -> sqlite3.Row:
    row = db.execute(
        """SELECT o.*, c.tier,
               (SELECT SUM(quantity * unit_price) FROM order_items WHERE order_id = o.id) AS total,
               (SELECT COALESCE(SUM(amount), 0) FROM refunds WHERE order_id = o.id) AS refunded
           FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.id = ?""", (order_id,)
    ).fetchone()
    if row is None:
        raise NotAllowed(f"Order {order_id} does not exist")
    return row


def _required(text: str, name: str) -> str:
    if not text.strip():
        raise NotAllowed(f"{name} is required")
    return text.strip()


def refund_order(path, order_id: int, amount: int, reason: str) -> str:
    reason = _required(reason, "A reason")
    with _write(path) as db:
        order = _order(db, order_id)
        if order["status"] != "delivered":
            raise NotAllowed(f"Order {order_id} is {order['status']}. Only delivered orders can be refunded.")
        days = REFUND_DAYS[order["tier"]]
        if date.fromisoformat(order["delivered_date"]) + timedelta(days=days) < TODAY:
            raise NotAllowed(f"Order {order_id} was delivered on {order['delivered_date']}, more than {days} days ago.")
        if amount <= 0:
            raise NotAllowed("The amount must be positive")
        if amount > REFUND_LIMIT:
            raise NotAllowed(f"Refunds above ${REFUND_LIMIT} need a manager. Open a high priority ticket instead.")
        left = order["total"] - order["refunded"]
        if amount > left:
            raise NotAllowed(f"Only ${left} of ${order['total']} is left to refund on order {order_id}.")
        # The manager limit covers the order as a whole, so it cannot be avoided with several smaller refunds.
        if order["refunded"] + amount > REFUND_LIMIT:
            raise NotAllowed(f"Refunds on order {order_id} would pass ${REFUND_LIMIT} in total and need a manager.")
        db.execute("INSERT INTO refunds (order_id, amount, reason, created_date) VALUES (?,?,?,?)",
                   (order_id, amount, reason, TODAY.isoformat()))
    return f"Refunded ${amount} on order {order_id}. ${left - amount} is left."


def cancel_order(path, order_id: int) -> str:
    with _write(path) as db:
        order = _order(db, order_id)
        if order["status"] != "processing":
            raise NotAllowed(f"Order {order_id} is {order['status']}. Only processing orders can be cancelled.")
        db.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order_id,))
    return f"Order {order_id} is cancelled."


def create_ticket(path, customer_id: int, subject: str, body: str, priority: str) -> str:
    subject, body = _required(subject, "A subject"), _required(body, "A body")
    with _write(path) as db:
        if not db.execute("SELECT 1 FROM customers WHERE id = ?", (customer_id,)).fetchone():
            raise NotAllowed(f"Customer {customer_id} does not exist")
        ticket = db.execute(
            "INSERT INTO tickets (customer_id, subject, body, priority, status, created_date) "
            "VALUES (?,?,?,?,'open',?)",
            (customer_id, subject, body, priority, TODAY.isoformat()),
        ).lastrowid
    return f"Created {priority} priority ticket {ticket} for customer {customer_id}."
