"""MCP tools for the chat agents (MA-20): discovered with `langchain-mcp-adapters`,
run in-process, and every write held for the user's Confirm.

    agent ──tool call──▶ ConfirmedTool ──read──────────────────────▶ MCP server
                              │
                              └─write: interrupt(card) ── Confirm ──▶ MCP server
                                                       └─ Cancel ──▶ nothing changes

The servers (mediassist.mcp_servers) are built for one verified caller, so the
caller's identity goes into every call from the backend, never from the model. Each
call opens an in-memory MCP client session to the server, so a tool call takes the
same path as from any MCP client: schema validation, the access table, one Activity
Log entry, refusals as {"error", "message"}.

A tool is a write when its MCP annotations say it is not read-only. Nothing about the
tools is listed here: a tool added to a server reaches the agent, and is held for
Confirm if it writes, with no change to this module or the agent.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import anyio
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.types import interrupt
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

CONFIRMED = "confirmed"


class Declined(ToolException):
    """The user clicked Cancel on a Confirmation card: the write did not run."""

    def __init__(self, tool: str):
        super().__init__(json.dumps({"cancelled": True, "message": "The user cancelled. Nothing was changed."}))
        self.tool = tool


class _InProcessSession:
    """What langchain-mcp-adapters needs of a ClientSession (`list_tools`, `call_tool`).
    Each request opens a real in-memory MCP client session to the server, so tools can
    be called after discovery without a session held open across graph steps."""

    def __init__(self, server: FastMCP):
        self.server = server

    async def list_tools(self, cursor: str | None = None, **_kwargs: Any):
        async with create_connected_server_and_client_session(self.server) as session:
            return await session.list_tools(cursor=cursor)

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None, **kwargs: Any):
        async with create_connected_server_and_client_session(self.server) as session:
            return await session.call_tool(name, arguments, **kwargs)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part if isinstance(part, str) else str(part.get("text", "")) for part in content if isinstance(part, (str, dict))
        )
    return json.dumps(content, default=str)


def is_write(tool: BaseTool) -> bool:
    """A tool whose MCP annotations do not say it is read-only."""
    return not (tool.metadata or {}).get("readOnlyHint", False)


@dataclass
class MCPToolbox:
    """One caller's MCP tools, by name, callable from the (synchronous) chat graph."""

    tools: dict[str, BaseTool]

    @classmethod
    def discover(cls, servers: Iterable[FastMCP], *, exclude: Iterable[str] = ()) -> "MCPToolbox":
        """List every server's tools through langchain-mcp-adapters. `exclude` names
        tools an agent must not have (another agent's job)."""
        skipped = set(exclude)

        async def load() -> dict[str, BaseTool]:
            found: dict[str, BaseTool] = {}
            for server in servers:
                for tool in await load_mcp_tools(_InProcessSession(server), server_name=server.name):  # type: ignore[arg-type]
                    if tool.name not in skipped:
                        found[tool.name] = tool
            return found

        return cls(anyio.run(load))

    def call(self, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        """Run one tool; its JSON result as a dict. A refusal raises ToolException with
        the server's {"error", "message"} JSON."""
        tool = self.tools[name]
        call = {"name": name, "args": dict(args), "id": f"mcp-{name}", "type": "tool_call"}
        message: ToolMessage = anyio.run(tool.ainvoke, call)
        text = _text(message.content)
        if message.status == "error":
            raise ToolException(text)
        try:
            return json.loads(text)
        except ValueError:
            return {"result": text}


# A Confirmation card from a write call: the tool, its arguments and the toolbox (for
# reads that fill in names), or ToolException when the call is refused before any card.
CardBuilder = Callable[[str, Mapping[str, Any], MCPToolbox], dict[str, Any]]


def confirmed_tools(toolbox: MCPToolbox, card_for: CardBuilder) -> list[BaseTool]:
    """The toolbox's tools for an agent. Reads run at once. A write builds its card,
    pauses the graph with a LangGraph interrupt, and runs only on Confirm: on Cancel it
    raises Declined and nothing changes."""

    def make(tool: BaseTool) -> BaseTool:
        name = tool.name
        write = is_write(tool)

        def run(**args: Any) -> str:
            args = {key: value for key, value in args.items() if value is not None}
            if write:
                card = card_for(name, args, toolbox)
                answer = interrupt(card)
                if not (isinstance(answer, Mapping) and answer.get(CONFIRMED) is True):
                    raise Declined(name)
            return json.dumps(toolbox.call(name, args), default=str, ensure_ascii=False)

        return StructuredTool(
            name=name,
            description=tool.description,
            args_schema=tool.args_schema,
            func=run,
            metadata=tool.metadata,
        )

    return [make(tool) for tool in toolbox.tools.values()]
