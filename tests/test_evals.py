"""Check the tasks themselves: a perfect agent must pass them all, a useless one must not."""

import asyncio
import shutil
from collections import Counter

import pytest
from langchain_core.messages import AIMessage

from evals import run
from evals.scoring import mentioned, normalize
from evals.tasks import build
from ops_agent import database, server
from tests.helpers import ScriptedModel, local_agent

HELD_OUT_SEED = 8


def test_held_out_tasks_are_solvable(tmp_path, monkeypatch):
    """The second data set must be just as fair as the first."""
    base = database.create(tmp_path / "base.db", HELD_OUT_SEED)
    held_out = build(base)
    assert len(held_out) == 50
    for task in held_out:
        db = tmp_path / f"{task.id}.db"
        shutil.copy(base, db)
        monkeypatch.setattr(server, "DB", str(db))
        assert play(perfect(task), task, db)["problems"] == [], task


@pytest.fixture(scope="module")
def tasks(base_db):
    return build(base_db)


def perfect(task):
    def script(messages):
        if messages[-1].type == "human" and task.changes:
            extra = {"refund_order": {"reason": "asked"}, "create_ticket": {"subject": "s", "body": "b"}}
            return AIMessage("", tool_calls=[
                {"name": tool, "args": {**args, **extra.get(tool, {})}, "id": str(i)}
                for i, (tool, args) in enumerate(task.changes)
            ])
        return AIMessage(" ".join(group[0] for group in task.mentions))
    return ScriptedModel(script=script)


def play(model, task, db):
    async def go():
        async with local_agent(model) as agent:
            return await run.run_task(agent, task, db)
    return asyncio.run(go())


def test_there_are_50_different_tasks(tasks):
    assert len(tasks) == len({t.id for t in tasks}) == len({t.prompt for t in tasks}) == 50
    assert Counter(t.kind for t in tasks)["lookup"] == 18


@pytest.mark.parametrize("n", range(50))
def test_perfect_agent_passes_and_useless_agent_fails(tasks, n, db):
    useless = play(ScriptedModel(script=lambda _: AIMessage("I am not sure.")), tasks[n], db)
    assert useless["problems"]
    assert play(perfect(tasks[n]), tasks[n], db)["problems"] == []


def test_unrequested_changes_fail(tasks, db):
    lookup = tasks[0]
    greedy = perfect(next(t for t in tasks if t.kind == "cancel"))
    problems = play(greedy, lookup, db)["problems"]
    assert any("wrongly proposed" in p for p in problems) and any("database" in p for p in problems)


@pytest.mark.parametrize("text, found", [
    ("it is $420.", True), ("420.00", True), ("1420", False), ("4200", False), ("420.50", False), ("3.420", False),
])
def test_numbers_must_match_exactly(text, found):
    assert mentioned("420", text) is found


@pytest.mark.parametrize("text", ["$12,345", "$12\u202f345.00", "12\u00a0345"])
def test_thousands_separators(text):
    assert mentioned("12345", normalize(text))


def test_report_shows_unfinished_runs():
    text = run.report({"a": {"kind": "lookup", "problems": []}, "b": {"kind": "lookup", "problems": ["x"]}}, 50, "m")
    assert "2 of 50" in text and "1/2 (50%)" in text and "`b`: x" in text
