"""Click through the real app with a scripted LLM."""

import pytest
from streamlit.testing.v1 import AppTest

from ops_agent import agent as agent_module
from ops_agent.operations import query
from tests.helpers import ScriptedModel, call


@pytest.fixture
def app(db, tmp_path, monkeypatch):
    order = query(db, "SELECT id FROM orders WHERE status = 'processing' ORDER BY id")["rows"][0][0]

    def script(messages):
        if messages[-1].type == "human":
            return call("cancel_order", order_id=order)
        from langchain_core.messages import AIMessage
        return AIMessage("Finished, it was worth $5 and $6.")

    monkeypatch.setenv("OPS_DB", str(db))
    monkeypatch.setenv("HISTORY_DB", str(tmp_path / "history.db"))
    monkeypatch.setattr(agent_module, "make_model", lambda **_: ScriptedModel(script=script))
    app = AppTest.from_file("../app.py", default_timeout=40).run()
    assert not app.exception
    return app, order


@pytest.mark.parametrize("choice, expected", [("Approve", "cancelled"), ("Reject", "processing")])
def test_review_in_the_app(app, db, choice, expected):
    app, order = app
    app.chat_input[0].set_value("Cancel it").run()
    assert not app.exception and app.chat_input[0].disabled
    assert app.radio[0].value == "Reject"  # nothing is approved by default
    assert "processing" in app.main.caption[-1].value

    app.radio[0].set_value(choice)
    next(b for b in app.button if b.label == "Submit").click().run()
    assert not app.exception and not app.chat_input[0].disabled
    assert query(db, f"SELECT status FROM orders WHERE id = {order}")["rows"] == [[expected]]


def test_app_explains_when_the_llm_is_down(app, monkeypatch):
    app, _ = app

    def broken(_):
        raise ConnectionError("secret detail")
    monkeypatch.setattr(agent_module, "make_model", lambda **_: ScriptedModel(script=broken))
    app.chat_input[0].set_value("Hi").run()
    assert not app.exception
    assert "gateway" in app.error[0].value and "secret" not in app.error[0].value
