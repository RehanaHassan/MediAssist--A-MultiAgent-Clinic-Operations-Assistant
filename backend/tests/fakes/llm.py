from collections import deque
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ScriptedLLM:
    """A chat model that returns pre-scripted replies in order.

    Tests script routing decisions and tool calls instead of calling Groq or
    Gemini. Made LangChain-compatible in MA-15.
    """

    replies: deque[Any] = field(default_factory=deque)
    calls: list[Any] = field(default_factory=list)

    def script(self, *replies: Any) -> "ScriptedLLM":
        self.replies.extend(replies)
        return self

    def invoke(self, messages: Any) -> Any:
        self.calls.append(messages)
        if not self.replies:
            raise AssertionError("ScriptedLLM ran out of scripted replies")
        return self.replies.popleft()
