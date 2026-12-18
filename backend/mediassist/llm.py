"""The LLM layer (ADR 0001): one factory supplies every agent's chat model.

    model = app.state.llm.get_chat_model(Purpose.COORDINATOR)
    reply = model.bind_tools(tools).invoke(messages)

The model is a LangChain chat model that tries each link of the fallback chain in turn
(Groq GPT-OSS 120B, Groq GPT-OSS 20B, Gemini Flash-Lite) and moves on only when a link is
unavailable: rate limit, quota, timeout, connection or 5xx error, or a tool call the
provider refused as malformed (a slip of that model, which the next may not make). Any
other error is a bug and propagates. When every link is unavailable it raises `AssistantBusy`, which the
chat turns into `BUSY_MESSAGE`; the screens never call an LLM, so they keep working.

With `EVAL_CACHE=1` every reply is cached on disk, keyed by the chain's models, the
prompt and the bound tools, so a second evaluation run makes no network calls.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelRateLimitError,
    ModelTimeoutError,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, message_to_dict, messages_from_dict
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from mediassist.config import Settings

log = logging.getLogger("mediassist.llm")

BUSY_MESSAGE = (
    "The assistant is busy right now, please use the screens instead. "
    "They do everything the chat does, or try the chat again in a few minutes."
)


class Purpose(StrEnum):
    """Which agent asks for a model; named in logs."""

    COORDINATOR = "coordinator"
    APPOINTMENTS = "appointments"
    CLINICAL_INFO = "clinical_info"
    SOAP_DRAFT = "soap_draft"
    BASELINE = "baseline"  # the evaluation's single-agent baseline (MA-24)


class AssistantBusy(Exception):
    """Every model in the fallback chain is unavailable (or none is configured)."""

    code = "assistant_busy"
    status = 503

    def __init__(self, unavailable: Sequence[str] = ()) -> None:
        super().__init__(BUSY_MESSAGE)
        self.message = BUSY_MESSAGE
        self.unavailable = list(unavailable)  # labels of the models that failed, in order


def register_error_handler(app: FastAPI) -> None:
    @app.exception_handler(AssistantBusy)
    async def _assistant_busy(_request: Request, error: AssistantBusy) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"detail": error.code, "message": error.message})


# --- Which errors move on to the next model ------------------------------------------

_UNAVAILABLE_TYPES: tuple[type[BaseException], ...] = (
    ModelRateLimitError,  # LangChain's own classes; Gemini raises these
    ModelTimeoutError,
    ModelConnectionError,
    ModelAPIError,  # 5xx and other server-side failures
    TimeoutError,
    httpx.TimeoutException,
    httpx.TransportError,
)
_UNAVAILABLE_NAMES = ("RateLimit", "Timeout", "Connection", "ResourceExhausted", "ServiceUnavailable", "InternalServer")
_QUOTA_WORDS = ("quota", "rate limit", "rate_limit", "too many requests")
# Groq checks a model's tool call against the tools sent and refuses a malformed one
# (a tool it was not given, arguments that break the schema): the model slipped.
_BAD_TOOL_CALL_WORDS = ("tool call validation failed", "tool_use_failed", "failed to call a function")


def _without_formats(schema: Any) -> Any:
    """A tool schema without its string formats ("date-time", "date"). Groq enforces them
    strictly and refuses "2026-12-25T17:15" for lacking seconds; the tool itself still
    validates every argument, and accepts that."""
    if isinstance(schema, dict):
        return {
            key: _without_formats(value)
            for key, value in schema.items()
            if not (key == "format" and isinstance(value, str))
        }
    if isinstance(schema, list):
        return [_without_formats(value) for value in schema]
    return schema


def _status(error: BaseException) -> int | None:
    for attribute in ("status_code", "code", "status"):
        value = getattr(error, attribute, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def is_unavailable(error: BaseException) -> bool:
    """True for errors that mean "try the next model": rate limit, quota, timeout,
    connection and 5xx errors, and a tool call the provider refused as malformed,
    wherever they sit in the exception's cause chain."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, _UNAVAILABLE_TYPES):
            return True
        status = _status(current)
        if status in (408, 429) or (status is not None and 500 <= status <= 599):
            return True
        if any(name in type(current).__name__ for name in _UNAVAILABLE_NAMES):
            return True
        if any(word in str(current).lower() for word in (*_QUOTA_WORDS, *_BAD_TOOL_CALL_WORDS)):
            return True
        current = current.__cause__ or current.__context__
    return False


# --- Evaluation cache -------------------------------------------------------------------


class EvalCache:
    """LLM replies on disk, one JSON file per key. Used only in evaluation mode."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    @staticmethod
    def key(models: Sequence[str], messages: Sequence[BaseMessage], tools: Any, params: dict[str, Any]) -> str:
        """Hash of model chain + prompt + tools. Message ids and response metadata vary
        between runs without changing the prompt, so they are left out."""
        prompt = [
            {
                "type": message.type,
                "content": message.content,
                "name": message.name,
                "tool_calls": getattr(message, "tool_calls", None),
                "tool_call_id": getattr(message, "tool_call_id", None),
            }
            for message in messages
        ]
        payload = {"models": list(models), "prompt": prompt, "tools": tools, "params": params}
        return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def get(self, key: str) -> BaseMessage | None:
        path = self._path(key)
        if not path.exists():
            return None
        return messages_from_dict([json.loads(path.read_text(encoding="utf-8"))["message"]])[0]

    def put(self, key: str, answered_by: str, message: BaseMessage) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(key)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"answered_by": answered_by, "message": message_to_dict(message)}), encoding="utf-8"
        )
        os.replace(temporary, path)


# --- The fallback chat model ---------------------------------------------------------------


# Members run without callbacks: the caller's callbacks (LangGraph's token streaming)
# already see the fallback model's own run, and would otherwise get every token twice.
_MEMBER_CONFIG: dict[str, Any] = {"callbacks": []}


def _has_output(message: BaseMessage) -> bool:
    """True once a chunk carries reply content or a tool call, which the user may already see."""
    return bool(message.content) or bool(getattr(message, "tool_call_chunks", None) or getattr(message, "tool_calls", None))


def _as_chunk(message: BaseMessage) -> AIMessageChunk:
    """A whole reply as one stream chunk (models that can't stream yield whole messages)."""
    if isinstance(message, AIMessageChunk):
        return message
    tool_call_chunks = [
        {"name": call["name"], "args": json.dumps(call["args"]), "id": call.get("id"), "index": index}
        for index, call in enumerate(getattr(message, "tool_calls", None) or [])
    ]
    return AIMessageChunk(
        content=message.content,
        additional_kwargs=message.additional_kwargs,
        response_metadata=message.response_metadata,
        tool_call_chunks=tool_call_chunks,
        id=message.id,
    )


class FallbackChatModel(BaseChatModel):
    """Tries each model in order; see the module docstring. Built by `LLMFactory`."""

    purpose: str
    labels: list[str]
    models: list[Any]  # chat models, tried in this order
    bound_tools: list[dict[str, Any]] | None = None
    tool_choice: Any = None
    eval_cache: EvalCache | None = Field(default=None, exclude=True)

    @property
    def _llm_type(self) -> str:
        return "mediassist-fallback"

    def bind_tools(self, tools: Sequence[Any], *, tool_choice: Any = None, **_kwargs: Any) -> FallbackChatModel:
        """Bind the tools on whichever model answers. Tools are stored in OpenAI format,
        which Groq and Gemini both accept, without string formats (see _without_formats)."""
        return self.model_copy(
            update={
                "bound_tools": [_without_formats(convert_to_openai_tool(tool)) for tool in tools],
                "tool_choice": tool_choice,
            }
        )

    def _link(self, model: Any) -> Any:
        if self.bound_tools is None:
            return model
        if self.tool_choice is None:
            return model.bind_tools(self.bound_tools)
        return model.bind_tools(self.bound_tools, tool_choice=self.tool_choice)

    def _cache_key(self, messages: list[BaseMessage], stop: list[str] | None, kwargs: dict[str, Any]) -> str:
        params = {"stop": stop, "tool_choice": self.tool_choice, **kwargs}
        return EvalCache.key(self.labels, messages, self.bound_tools, params)

    def _cached(self, key: str | None) -> ChatResult | None:
        if key is None or self.eval_cache is None:
            return None
        message = self.eval_cache.get(key)
        return None if message is None else ChatResult(generations=[ChatGeneration(message=message)])

    def _unavailable(self, label: str, error: BaseException, failed: list[str]) -> None:
        if not is_unavailable(error):
            raise error
        log.warning(
            "llm_fallback",
            extra={"purpose": self.purpose, "model": label, "error": type(error).__name__, "detail": str(error)[:200]},
        )
        failed.append(label)

    def _busy(self, failed: list[str]) -> AssistantBusy:
        log.error("llm_busy", extra={"purpose": self.purpose, "unavailable": failed})
        return AssistantBusy(failed)

    def _answered(self, key: str | None, label: str, message: BaseMessage) -> ChatResult:
        if key is not None and self.eval_cache is not None:
            self.eval_cache.put(key, label, message)
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        key = self._cache_key(messages, stop, kwargs) if self.eval_cache else None
        if (cached := self._cached(key)) is not None:
            return cached
        failed: list[str] = []
        for label, model in zip(self.labels, self.models):
            try:
                message = self._link(model).invoke(messages, _MEMBER_CONFIG, stop=stop, **kwargs)
            except Exception as error:
                self._unavailable(label, error, failed)
                continue
            return self._answered(key, label, message)
        raise self._busy(failed)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        key = self._cache_key(messages, stop, kwargs) if self.eval_cache else None
        if (cached := self._cached(key)) is not None:
            return cached
        failed: list[str] = []
        for label, model in zip(self.labels, self.models):
            try:
                message = await self._link(model).ainvoke(messages, _MEMBER_CONFIG, stop=stop, **kwargs)
            except Exception as error:
                self._unavailable(label, error, failed)
                continue
            return self._answered(key, label, message)
        raise self._busy(failed)

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        """Falls back only before the reply's first text or tool call; a model that fails
        mid-reply makes the whole reply busy, since half an answer can't be finished by
        another model. Empty chunks (Groq's first names only the role) don't count."""
        if self.eval_cache is not None:
            result = self._generate(messages, stop, run_manager, **kwargs)
            yield ChatGenerationChunk(message=_as_chunk(result.generations[0].message))
            return
        failed: list[str] = []
        for label, model in zip(self.labels, self.models):
            started = False
            try:
                for chunk in self._link(model).stream(messages, _MEMBER_CONFIG, stop=stop, **kwargs):
                    started = started or _has_output(chunk)
                    yield ChatGenerationChunk(message=_as_chunk(chunk))
                return
            except Exception as error:
                if started and is_unavailable(error):
                    raise self._busy([*failed, label]) from error
                if started:
                    raise
                self._unavailable(label, error, failed)
        raise self._busy(failed)

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        if self.eval_cache is not None:
            result = await self._agenerate(messages, stop, run_manager, **kwargs)
            yield ChatGenerationChunk(message=_as_chunk(result.generations[0].message))
            return
        failed: list[str] = []
        for label, model in zip(self.labels, self.models):
            started = False
            try:
                async for chunk in self._link(model).astream(messages, _MEMBER_CONFIG, stop=stop, **kwargs):
                    started = started or _has_output(chunk)
                    yield ChatGenerationChunk(message=_as_chunk(chunk))
                return
            except Exception as error:
                if started and is_unavailable(error):
                    raise self._busy([*failed, label]) from error
                if started:
                    raise
                self._unavailable(label, error, failed)
        raise self._busy(failed)


# --- The factory ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelLink:
    """One model of the fallback chain: a label for logs and the cache key, and how to build it."""

    label: str
    build: Callable[[], BaseChatModel]


class LLMFactory:
    """Supplies every agent's chat model. The app keeps one at `app.state.llm`."""

    def __init__(self, links: Sequence[ModelLink], eval_cache: EvalCache | None = None) -> None:
        self.links = list(links)
        self.eval_cache = eval_cache
        self._models: list[BaseChatModel] | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> LLMFactory:
        """The chain from ADR 0001. A provider without an API key in `.env` is left out;
        with neither key every chat reply is the busy message."""
        timeout = settings.llm_timeout_seconds
        links: list[ModelLink] = []
        if settings.groq_api_key is not None and settings.groq_api_key.get_secret_value():
            key = settings.groq_api_key
            for model in (settings.groq_main_model, settings.groq_backup_model):
                links.append(ModelLink(f"groq:{model}", _groq_builder(model, key, timeout)))
        if settings.gemini_api_key is not None and settings.gemini_api_key.get_secret_value():
            links.append(
                ModelLink(f"gemini:{settings.gemini_model}", _gemini_builder(settings.gemini_model, settings.gemini_api_key, timeout))
            )
        return cls(links, EvalCache(settings.eval_cache_path) if settings.eval_cache else None)

    @classmethod
    def from_models(cls, *models: BaseChatModel, eval_cache: EvalCache | None = None) -> LLMFactory:
        """A chain of ready-made models, in order (tests pass scripted fakes)."""
        links = [ModelLink(model.name or f"model-{index}", lambda model=model: model) for index, model in enumerate(models)]
        return cls(links, eval_cache)

    @property
    def labels(self) -> list[str]:
        return [link.label for link in self.links]

    def get_chat_model(self, purpose: Purpose | str) -> FallbackChatModel:
        if self._models is None:
            self._models = [link.build() for link in self.links]
        return FallbackChatModel(
            purpose=str(purpose), labels=self.labels, models=list(self._models), eval_cache=self.eval_cache
        )


def _groq_builder(model: str, api_key: Any, timeout: float) -> Callable[[], BaseChatModel]:
    def build() -> BaseChatModel:
        from langchain_groq import ChatGroq

        # Qwen3 thinks out loud unless told not to; GPT-OSS keeps its reasoning out of the reply.
        extra = {"reasoning_format": "hidden"} if model.startswith("qwen/qwen3") else {}
        # No SDK retries: on a rate limit the next model answers at once.
        return ChatGroq(model=model, api_key=api_key, temperature=0, max_retries=0, timeout=timeout, **extra)

    return build


def _gemini_builder(model: str, api_key: Any, timeout: float) -> Callable[[], BaseChatModel]:
    def build() -> BaseChatModel:
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(model=model, api_key=api_key, temperature=0, max_retries=0, timeout=timeout)

    return build
