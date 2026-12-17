from collections import deque
from itertools import count
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

_call_ids = count(1)


class ScriptedLLM(BaseChatModel):
    """A LangChain chat model that returns pre-scripted replies in order.

    Tests script routing decisions and tool calls instead of calling Groq or Gemini:

        scripted_llm.script(
            ScriptedLLM.tool_call("route", agent="appointments"),
            ScriptedLLM.tool_call("check_slots", doctor_id=1),
            "Dr. Sara Khan is free at 09:00.",
        )

    A reply is a string, an AIMessage, or an exception, which is raised instead (for
    example `Unavailable(429)` to fake a rate limit). Running out of replies fails the test.
    """

    replies: deque[Any] = Field(default_factory=deque)
    calls: list[list[BaseMessage]] = Field(default_factory=list)  # the messages of every call, in order
    tools: list[dict[str, Any]] = Field(default_factory=list)  # the tools last bound, in OpenAI format

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def script(self, *replies: Any) -> "ScriptedLLM":
        self.replies.extend(replies)
        return self

    @staticmethod
    def tool_call(name: str, **args: Any) -> AIMessage:
        """A reply that calls one tool."""
        return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call_{next(_call_ids)}"}])

    def bind_tools(self, tools: Any, *, tool_choice: Any = None, **_kwargs: Any) -> "ScriptedLLM":
        self.tools = [convert_to_openai_tool(tool) for tool in tools]
        return self

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        self.calls.append(list(messages))
        if not self.replies:
            raise AssertionError(f"ScriptedLLM {self.name or 'model'} ran out of scripted replies")
        reply = self.replies.popleft()
        if isinstance(reply, BaseException):
            raise reply
        message = AIMessage(content=reply) if isinstance(reply, str) else reply
        return ChatResult(generations=[ChatGeneration(message=message)])


class Unavailable(Exception):
    """A provider error with an HTTP status, e.g. Unavailable(429) for a rate limit or
    Unavailable(503) for a server error; Unavailable(400) is a plain bad request."""

    def __init__(self, status_code: int, message: str = "provider error") -> None:
        super().__init__(f"{status_code} {message}")
        self.status_code = status_code
