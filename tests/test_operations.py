import sqlite3

import pytest

from evals.scoring import snapshot
from evals.tasks import ORDERS
from ops_agent import database, operations
from ops_agent.operations import NotAllowed


def find(db, where):
    return operations.query(db, f"SELECT id, total FROM {ORDERS} WHERE {where} ORDER BY id LIMIT 1")["rows"][0]


FRESH = "status = 'delivered' AND refunded = 0 AND delivered_date >= '2026-03-01'"


def test_same_seed_gives_the_same_shop(base_db, tmp_path):
    def dump(path):
        db = sqlite3.connect(path)
        lines = list(db.iterdump())
        db.close()
        return lines
    assert dump(base_db) == dump(database.create(tmp_path / "again.db"))


@pytest.mark.parametrize("sql", [
    "DELETE FROM orders", "UPDATE products SET price = 1", "SELECT 1; DROP TABLE orders", "PRAGMA table_info(orders)",
    "ATTACH 'other.db' AS other", "SELECT load_extension('x')", "not sql", "",
    "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT COUNT(*) FROM n",
])
def test_queries_can_only_read(db, sql):
    before = snapshot(db)
    with pytest.raises(NotAllowed):
        operations.query(db, sql)
    assert snapshot(db) == before


def test_large_results_are_cut_and_say_so(db):
    result = operations.query(db, "SELECT id FROM orders")
    assert len(result["rows"]) == 50 and result["more_rows_available"]


def test_partial_refunds_cannot_pass_the_order_total(db):
    order, total = find(db, f"{FRESH} AND total BETWEEN 100 AND 500")
    operations.refund_order(db, order, total - 10, "faulty")
    with pytest.raises(NotAllowed, match=r"Only \$10"):
        operations.refund_order(db, order, 11, "faulty")
    operations.refund_order(db, order, 10, "faulty")


def test_manager_limit_cannot_be_split(db):
    order, _ = find(db, f"{FRESH} AND total > 500")
    with pytest.raises(NotAllowed, match="manager"):
        operations.refund_order(db, order, 501, "faulty")
    operations.refund_order(db, order, 400, "faulty")
    with pytest.raises(NotAllowed, match="manager"):
        operations.refund_order(db, order, 101, "faulty")


@pytest.mark.parametrize("where, amount", [
    ("status = 'cancelled'", 1), ("status = 'shipped'", 1), (FRESH, 0), (FRESH, -5),
    ("status = 'delivered' AND refunded = 0 AND tier = 'standard' AND delivered_date = "
     "(SELECT MAX(o.delivered_date) FROM orders o JOIN customers c ON c.id = o.customer_id "
     "WHERE c.tier = 'standard' AND o.delivered_date < '2026-03-01')", 1),
])
def test_refund_rules(db, where, amount):
    before = snapshot(db)
    with pytest.raises(NotAllowed):
        operations.refund_order(db, find(db, where)[0], amount, "why")
    assert snapshot(db) == before


def test_gold_customers_get_longer(db):
    order, _ = find(db, "status = 'delivered' AND refunded = 0 AND tier = 'gold' AND total <= 500 "
                        "AND delivered_date BETWEEN '2026-01-30' AND '2026-02-25'")
    assert "Refunded" in operations.refund_order(db, order, 5, "late")


def test_check_order_agrees_with_what_is_allowed(db):
    """For every order, the advice given to the model must match what the change tools really do."""
    first, last = operations.query(db, "SELECT MIN(id), MAX(id) FROM orders")["rows"][0]
    for order in range(first, last + 1):
        advice = operations.check_order(db, order)
        left = advice["total"] - advice["already_refunded"]
        refund_ok, cancel_ok = (tried(db, operations.refund_order, order, max(left, 1), "x"),
                                tried(db, operations.cancel_order, order))
        assert refund_ok == advice["refund"].startswith("Allowed"), advice
        assert cancel_ok == advice["cancel"].startswith("Allowed"), advice
    with pytest.raises(NotAllowed):
        operations.check_order(db, 1)


def tried(db, change, *args) -> bool:
    try:
        change(db, *args)
        return True
    except NotAllowed:
        return False


def test_only_processing_orders_can_be_cancelled(db):
    order, _ = find(db, "status = 'processing'")
    operations.cancel_order(db, order)
    for bad in (order, find(db, "status = 'shipped'")[0], 1):
        with pytest.raises(NotAllowed):
            operations.cancel_order(db, bad)


def test_tickets_need_a_real_customer(db):
    with pytest.raises(NotAllowed):
        operations.create_ticket(db, 999, "Hi", "Body", "normal")
