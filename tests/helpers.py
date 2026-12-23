from contextlib import asynccontextmanager
from typing import Any, Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.checkpoint.memory import InMemorySaver
from mcp.shared.memory import create_connected_server_and_client_session

from ops_agent import server
from ops_agent.agent import Agent, build_graph


class ScriptedModel(BaseChatModel):
    """Stands in for the LLM. `script` receives the messages and returns the next reply."""

    script: Callable[[list], AIMessage]

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=self.script(messages))])


def replies(*messages) -> ScriptedModel:
    remaining = iter(messages)
    return ScriptedModel(script=lambda _: next(remaining))


def call(name: str, call_id: str = "c1", **args) -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": call_id}])


@asynccontextmanager
async def local_agent(model):
    """The real MCP server and protocol, without starting a separate process."""
    async with create_connected_server_and_client_session(server.mcp._mcp_server) as session:
        yield Agent(build_graph(model, await load_mcp_tools(session), InMemorySaver()))
