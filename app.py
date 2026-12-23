"""Chat with the agent and review its changes: streamlit run app.py"""

import asyncio
import os
import uuid
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from ops_agent import database, operations
from ops_agent.agent import as_text, make_model, open_agent

load_dotenv()
SHOP_DB = Path(os.getenv("OPS_DB", "data/shop.db"))
HISTORY_DB = os.getenv("HISTORY_DB", "data/conversations.db")
EXAMPLES = [
    "Which 3 products brought in the most revenue in March 2026, not counting cancelled orders?",
    "Which orders are still processing, and who placed them?",
    "Summarise the open tickets.",
]

st.set_page_config(page_title="Operations Agent", page_icon="🛠️")
if not SHOP_DB.exists():
    database.create(SHOP_DB)
# The conversation id is in the URL, so a page refresh keeps the chat and any pending approval.
thread = st.query_params.get("chat")
if not thread:
    thread = st.query_params["chat"] = uuid.uuid4().hex


def run(action=None, *args):
    """Do one step with the agent, then return the conversation and pending changes."""
    async def go():
        async with open_agent(make_model(), SHOP_DB, HISTORY_DB) as agent:
            if action:
                await getattr(agent, action)(thread, *args)
            return await agent.messages(thread), await agent.pending(thread)

    return asyncio.run(go())


def act(action, *args):
    try:
        with st.spinner("Working..."):
            st.session_state.view = run(action, *args)
    except Exception as e:
        st.session_state.error = f"The agent could not finish: {type(e).__name__}. Is the LLM gateway running?"
        st.session_state.pop("view", None)
    st.rerun()


def order_summary(order_id) -> str:
    """Facts from the database, so the reviewer does not have to trust the model's description."""
    row = operations.query(SHOP_DB, f"""
        SELECT c.name, c.tier, o.status, o.order_date, COALESCE(o.delivered_date, 'not delivered'),
               (SELECT SUM(quantity * unit_price) FROM order_items WHERE order_id = o.id),
               (SELECT COALESCE(SUM(amount), 0) FROM refunds WHERE order_id = o.id)
        FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.id = {int(order_id)}""")["rows"]
    if not row:
        return "This order does not exist."
    name, tier, status, ordered, delivered, total, refunded = row[0]
    return (f"{name} ({tier}) · {status} · ordered {ordered} · delivered: {delivered} · "
            f"total \\${total} · already refunded \\${refunded}")


st.title("🛠️ Operations Agent")
with st.sidebar:
    st.caption("Looks things up on its own. Asks you before it changes anything.")
    if st.button("New conversation", width="stretch"):
        st.query_params.clear()
        st.session_state.clear()
        st.rerun()
    with st.expander("Shop policies"):
        st.markdown(operations.policies().replace("$", "\\$"))

if "view" not in st.session_state:
    st.session_state.view = run()
messages, pending = st.session_state.view
if error := st.session_state.pop("error", None):
    st.error(error)

results = {m.tool_call_id: m for m in messages if m.type == "tool"}
for message in messages:
    if message.type == "human":
        st.chat_message("user").write(message.content)
    elif message.type == "ai":
        for call in message.tool_calls:
            result = results.get(call["id"])
            icon = "⏳" if result is None else "✅" if result.status == "success" else "⛔"
            with st.expander(f"{icon} {call['name']}"):
                st.code(call["args"].get("sql") or str(call["args"]), language="sql" if "sql" in call["args"] else None)
                if result:
                    st.text(result.content[:3000])
        if text := as_text(message.content).strip():
            st.chat_message("assistant").write(text.replace("$", "\\$"))

if pending:
    with st.form("review"):
        st.subheader("Review before this happens")
        choices = {}
        for change in pending:
            st.markdown(f"**{change['tool'].replace('_', ' ').capitalize()}**")
            st.json(change["args"])
            if "order_id" in change["args"]:
                st.caption(order_summary(change["args"]["order_id"]))
            choices[change["id"]] = st.radio(
                "Decision", ["Reject", "Approve"], key=change["id"], horizontal=True, label_visibility="collapsed"
            )
        if st.form_submit_button("Submit", type="primary"):
            act("decide", {key: choice == "Approve" for key, choice in choices.items()})
elif not messages:
    for example in EXAMPLES:
        if st.button(example):
            act("ask", example)

if question := st.chat_input("Ask about orders, refunds or tickets", disabled=bool(pending)):
    act("ask", question)
