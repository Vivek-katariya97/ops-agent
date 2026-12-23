import asyncio
import json

import pytest
from langchain_core.messages import AIMessage

from evals.scoring import snapshot
from evals.tasks import ORDERS
from ops_agent import agent as agent_module
from ops_agent.agent import open_agent
from ops_agent.operations import query
from tests.helpers import ScriptedModel, call, local_agent, replies

DONE = AIMessage("Done.")


def processing(db, n=1):
    rows = query(db, f"SELECT id FROM {ORDERS} WHERE status = 'processing' ORDER BY id LIMIT {n}")["rows"]
    return [row[0] for row in rows]


def status(db, order):
    return query(db, f"SELECT status FROM orders WHERE id = {order}")["rows"][0][0]


def use(model, steps):
    async def go():
        async with local_agent(model) as agent:
            return await steps(agent)
    return asyncio.run(go())


def test_reading_needs_no_approval(db):
    async def steps(agent):
        assert await agent.ask("t", "How many?") == []
        return await agent.messages("t")
    messages = use(replies(call("run_query", sql="SELECT 41 + 1 AS n"), AIMessage("42")), steps)
    assert json.loads(messages[2].content)["rows"] == [[42]] and messages[-1].content == "42"


@pytest.mark.parametrize("decision, expected", [
    ({"c1": True}, "cancelled"), ({"c1": False}, "processing"), ({}, "processing"), ({"c1": "yes"}, "processing"),
])
def test_changes_wait_for_an_explicit_yes(db, decision, expected):
    order, = processing(db)

    async def steps(agent):
        pending = await agent.ask("t", "Cancel it")
        assert pending == [{"id": "c1", "tool": "cancel_order", "args": {"order_id": order}}]
        assert status(db, order) == "processing"
        with pytest.raises(RuntimeError):
            await agent.ask("t", "Hurry up")
        assert await agent.decide("t", decision) == []
        with pytest.raises(RuntimeError):  # a second click does nothing
            await agent.decide("t", {"c1": True})
    use(replies(call("cancel_order", order_id=order), DONE), steps)
    assert status(db, order) == expected


def test_each_change_is_decided_separately(db):
    first, second = processing(db, 2)
    both = AIMessage("", tool_calls=[
        {"name": "cancel_order", "args": {"order_id": first}, "id": "a"},
        {"name": "read_policies", "args": {}, "id": "b"},
        {"name": "cancel_order", "args": {"order_id": second}, "id": "c"},
    ])

    async def steps(agent):
        assert [p["id"] for p in await agent.ask("t", "Cancel both")] == ["a", "c"]
        with pytest.raises(ValueError):
            await agent.decide("t", {"other": True})
        await agent.decide("t", {"a": False, "c": True})
        return await agent.messages("t")
    messages = use(replies(both, DONE), steps)
    assert (status(db, first), status(db, second)) == ("processing", "cancelled")
    assert "rejected" in messages[2].content and "Refunds" in messages[3].content


def test_rules_hold_even_when_a_person_approves(db):
    before = snapshot(db)
    order = query(db, "SELECT id FROM orders WHERE status = 'shipped'")["rows"][0][0]

    async def steps(agent):
        await agent.ask("t", "Cancel it")
        await agent.decide("t", {"c1": True})
        return await agent.messages("t")
    messages = use(replies(call("cancel_order", order_id=order), DONE), steps)
    assert messages[2].status == "error" and "shipped" in messages[2].content
    assert snapshot(db) == before


def test_bad_calls_go_back_to_the_model(db):
    async def steps(agent):
        await agent.ask("t", "Hi")
        return await agent.messages("t")
    messages = use(replies(call("launch_rocket"), call("run_query", "c2", sql="DROP TABLE orders"),
                           call("run_query", "c3"), DONE), steps)
    assert [m.status for m in messages if m.type == "tool"] == ["error"] * 3
    assert messages[-1].content == "Done."


def test_stops_a_model_that_loops(db):
    async def steps(agent):
        await agent.ask("t", "Hi")
        return await agent.messages("t")
    messages = use(ScriptedModel(script=lambda m: call("read_policies", f"c{len(m)}")), steps)
    assert "too many steps" in messages[-1].content
    assert sum(m.type == "ai" for m in messages) == agent_module.MAX_MODEL_CALLS + 1


def test_empty_replies_are_explained(db):
    async def steps(agent):
        await agent.ask("t", "Hi")
        return await agent.messages("t")
    assert "rephrasing" in use(replies(AIMessage("")), steps)[-1].content


def test_unlabelled_tools_need_approval():
    from langchain_core.tools import tool

    @tool
    def mystery():
        """No label."""
    assert not agent_module.is_read_only(mystery) and not agent_module.is_read_only(None)


def test_approval_survives_a_restart(db, tmp_path):
    """Uses the real server process and history file, as the app does."""
    order, = processing(db)
    history = str(tmp_path / "history.db")

    async def before():
        async with open_agent(replies(call("cancel_order", order_id=order)), db, history) as agent:
            assert len(await agent.ask("t", "Cancel it")) == 1

    async def after():
        async with open_agent(replies(DONE), db, history) as agent:
            assert len(await agent.pending("t")) == 1
            assert await agent.decide("t", {"c1": True}) == []
    asyncio.run(before())
    assert status(db, order) == "processing"
    asyncio.run(after())
    assert status(db, order) == "cancelled"
