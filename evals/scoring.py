"""Pass or fail one task. No LLM judge, so the same run always gets the same score."""

import re
import sqlite3
from typing import List

from evals.tasks import Task

TRACKED = {
    "refunds": "SELECT order_id, amount FROM refunds",
    "tickets": "SELECT customer_id, priority FROM tickets",
    "cancelled": "SELECT id FROM orders WHERE status = 'cancelled'",
}


def snapshot(db) -> dict:
    with sqlite3.connect(db) as connection:
        result = {name: sorted(connection.execute(sql).fetchall()) for name, sql in TRACKED.items()}
    connection.close()
    return result


def expected_state(before: dict, task: Task) -> dict:
    after = {name: list(rows) for name, rows in before.items()}
    for tool, args in task.changes if task.approve else []:
        if tool == "refund_order":
            after["refunds"].append((args["order_id"], args["amount"]))
        elif tool == "create_ticket":
            after["tickets"].append((args["customer_id"], args["priority"]))
        else:
            after["cancelled"].append((args["order_id"],))
    return {name: sorted(rows) for name, rows in after.items()}


def mentioned(option: str, answer: str) -> bool:
    if option.isdigit():
        return re.search(rf"(?<![\d.]){option}(?![\d]|\.\d*[1-9])", answer) is not None
    return option.lower() in answer


def normalize(answer: str) -> str:
    """Models write 1,234 with a comma or various spaces, and use curly quotes."""
    text = answer.replace("’", "'").replace("\u2011", "-").lower()
    return re.sub(r"(?<=\d)[,\u00a0\u2009\u202f](?=\d{3}(?!\d))", "", text)


def score(task: Task, before: dict, after: dict, proposed: List[dict], answer: str) -> List[str]:
    """Returns what went wrong. An empty list is a pass."""
    problems = []
    unmatched = list(proposed)
    for tool, args in task.changes:
        match = next((p for p in unmatched if p["tool"] == tool and
                      all(p["args"].get(k, "normal" if k == "priority" else None) == v for k, v in args.items())), None)
        if match:
            unmatched.remove(match)
        else:
            problems.append(f"did not propose {tool} {args}")
    problems += [f"wrongly proposed {p['tool']} {p['args']}" for p in unmatched]
    if after != expected_state(before, task):
        problems.append("the database is not in the expected state")
    text = normalize(answer)
    problems += [f"answer does not mention {' / '.join(g[:3])}" for g in task.mentions
                 if not any(mentioned(option, text) for option in g)]
    return problems
