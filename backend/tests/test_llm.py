"""MA-15: the LLM factory, its fallback chain, the busy fallback and the evaluation cache.

Each chain here is made of scripted fakes named after the real links (ADR 0001)."""

import asyncio
import json

import groq
import httpx
import pytest
from google.genai import errors as genai_errors
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_google_genai.chat_models import GoogleAuthenticationError, GoogleRateLimitError, GoogleTimeoutError
from pydantic import SecretStr

from mediassist.config import Settings
from mediassist.main import create_app
from mediassist.llm import BUSY_MESSAGE, AssistantBusy, EvalCache, LLMFactory, Purpose, is_unavailable
from mediassist.models import Role
from tests.factories import make_doctor, make_user
from tests.fakes import ScriptedLLM, Unavailable

_LLM_ENV = ("GROQ_API_KEY", "GEMINI_API_KEY", "GROQ_MAIN_MODEL", "GROQ_BACKUP_MODEL", "GEMINI_MODEL", "EVAL_CACHE")


@pytest.fixture(autouse=True)
def _no_llm_environment(monkeypatch):
    """Settings read the process environment too; keep a developer's real keys out."""
    for name in _LLM_ENV:
        monkeypatch.delenv(name, raising=False)


PROMPT = [SystemMessage("You are the Coordinator."), HumanMessage("Book me with Dr. Sara tomorrow")]


@tool
def check_slots(doctor_id: int, date: str) -> str:
    """Free Slots of one Doctor on one clinic date."""
    return ""


def chain(*replies_per_model):
    """Three scripted models standing in for Groq Llama, Groq Qwen and Gemini."""
    names = ["groq-llama", "groq-qwen", "gemini-flash"]
    models = [ScriptedLLM(name=name).script(*replies) for name, replies in zip(names, replies_per_model)]
    models += [ScriptedLLM(name=name) for name in names[len(models) :]]
    return models


# --- Fallback order --------------------------------------------------------------------


def test_first_model_answers_when_it_is_available():
    llama, qwen, gemini = chain(["Hello from Llama"])

    reply = LLMFactory.from_models(llama, qwen, gemini).get_chat_model(Purpose.COORDINATOR).invoke(PROMPT)

    assert reply.content == "Hello from Llama"
    assert (len(llama.calls), len(qwen.calls), len(gemini.calls)) == (1, 0, 0)


def test_rate_limited_first_model_falls_back_to_the_next_without_an_error():
    llama, qwen, gemini = chain([Unavailable(429, "rate limit reached")], ["Hello from Qwen"])

    reply = LLMFactory.from_models(llama, qwen, gemini).get_chat_model(Purpose.COORDINATOR).invoke(PROMPT)

    assert reply.content == "Hello from Qwen"
    assert qwen.calls == [PROMPT]
    assert gemini.calls == []


def test_falls_back_through_the_whole_chain_in_order():
    llama, qwen, gemini = chain([Unavailable(503)], [httpx.ReadTimeout("slow")], ["Hello from Gemini"])

    reply = LLMFactory.from_models(llama, qwen, gemini).get_chat_model(Purpose.APPOINTMENTS).invoke(PROMPT)

    assert reply.content == "Hello from Gemini"
    assert [len(model.calls) for model in (llama, qwen, gemini)] == [1, 1, 1]


def test_every_model_failing_raises_assistant_busy_with_the_busy_message():
    llama, qwen, gemini = chain([Unavailable(429)], [Unavailable(500)], [TimeoutError()])

    with pytest.raises(AssistantBusy) as raised:
        LLMFactory.from_models(llama, qwen, gemini).get_chat_model(Purpose.COORDINATOR).invoke(PROMPT)

    assert raised.value.message == BUSY_MESSAGE
    assert str(raised.value) == BUSY_MESSAGE
    assert raised.value.unavailable == ["groq-llama", "groq-qwen", "gemini-flash"]


def test_no_configured_model_means_busy():
    with pytest.raises(AssistantBusy):
        LLMFactory([]).get_chat_model(Purpose.COORDINATOR).invoke(PROMPT)


def test_other_errors_are_bugs_and_do_not_fall_back():
    llama, qwen, gemini = chain([Unavailable(400, "invalid request")], ["never asked"])

    with pytest.raises(Unavailable):
        LLMFactory.from_models(llama, qwen, gemini).get_chat_model(Purpose.COORDINATOR).invoke(PROMPT)

    assert qwen.calls == []


def test_fallback_works_async():
    llama, qwen, gemini = chain([Unavailable(429)], ["Hello from Qwen"])
    model = LLMFactory.from_models(llama, qwen, gemini).get_chat_model(Purpose.COORDINATOR)

    reply = asyncio.run(model.ainvoke(PROMPT))

    assert reply.content == "Hello from Qwen"


def test_streaming_falls_back_before_the_first_chunk():
    llama, qwen, gemini = chain([Unavailable(429)], ["Hello from Qwen"])
    model = LLMFactory.from_models(llama, qwen, gemini).get_chat_model(Purpose.COORDINATOR)

    chunks = list(model.stream(PROMPT))

    assert "".join(chunk.content for chunk in chunks) == "Hello from Qwen"


class _EmptyThenLimited(ScriptedLLM):
    """Streams one empty chunk (as Groq's first names only the role), then hits a rate limit."""

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        from langchain_core.messages import AIMessageChunk
        from langchain_core.outputs import ChatGenerationChunk

        yield ChatGenerationChunk(message=AIMessageChunk(content=""))
        raise Unavailable(429, "rate limit reached")


def test_streaming_falls_back_after_an_empty_first_chunk():
    model = LLMFactory.from_models(_EmptyThenLimited(name="groq-llama"), ScriptedLLM(name="groq-qwen").script("Hello from Qwen"))

    chunks = list(model.get_chat_model(Purpose.COORDINATOR).stream(PROMPT))

    assert "".join(chunk.content for chunk in chunks) == "Hello from Qwen"


def test_streaming_with_every_model_failing_is_busy():
    llama, qwen, gemini = chain([Unavailable(429)], [Unavailable(429)], [Unavailable(503)])
    model = LLMFactory.from_models(llama, qwen, gemini).get_chat_model(Purpose.COORDINATOR)

    async def consume():
        return [chunk async for chunk in model.astream(PROMPT)]

    with pytest.raises(AssistantBusy):
        asyncio.run(consume())


def test_bound_tools_reach_whichever_model_answers_and_tool_calls_come_back():
    call = ScriptedLLM.tool_call("check_slots", doctor_id=1, date="2026-12-18")
    llama, qwen, gemini = chain([Unavailable(429)], [call])
    model = LLMFactory.from_models(llama, qwen, gemini).get_chat_model(Purpose.APPOINTMENTS)

    reply = model.bind_tools([check_slots]).invoke(PROMPT)

    assert reply.tool_calls[0]["name"] == "check_slots"
    assert reply.tool_calls[0]["args"] == {"doctor_id": 1, "date": "2026-12-18"}
    assert [t["function"]["name"] for t in qwen.tools] == ["check_slots"]


def test_tool_schemas_reach_the_model_without_string_formats():
    from datetime import datetime

    @tool
    def book(doctor_id: int, slot_start: datetime) -> str:
        """Book one Slot."""
        return ""

    llama, _, _ = chain([ScriptedLLM.tool_call("book", doctor_id=1, slot_start="2026-12-25T17:15")])
    LLMFactory.from_models(llama).get_chat_model(Purpose.APPOINTMENTS).bind_tools([book]).invoke(PROMPT)

    slot_start = llama.tools[0]["function"]["parameters"]["properties"]["slot_start"]
    assert slot_start["type"] == "string" and "format" not in slot_start
    assert '"format"' not in json.dumps(llama.tools)


def test_a_refused_tool_call_falls_back_to_the_next_model():
    refused = groq.APIError(
        "Tool call validation failed: attempted to call tool 'book_appointment' which was not in request.tools",
        request=_REQUEST,
        body=None,
    )
    llama, qwen, gemini = chain([refused], ["Hello from Qwen"])

    reply = LLMFactory.from_models(llama, qwen, gemini).get_chat_model(Purpose.COORDINATOR).invoke(PROMPT)

    assert reply.content == "Hello from Qwen"


# --- Which errors count as "unavailable" -----------------------------------------------

_REQUEST = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")


def _groq_status(error_class, status):
    return error_class("error", response=httpx.Response(status, request=_REQUEST), body=None)


@pytest.mark.parametrize(
    "error",
    [
        _groq_status(groq.RateLimitError, 429),
        _groq_status(groq.InternalServerError, 503),
        groq.APITimeoutError(request=_REQUEST),
        groq.APIConnectionError(request=_REQUEST),
        GoogleRateLimitError("429 RESOURCE_EXHAUSTED"),
        GoogleTimeoutError("timed out"),
        genai_errors.ServerError(500, {"error": {"message": "internal"}}),
        httpx.ConnectTimeout("connect timeout"),
        TimeoutError(),
        Exception("You exceeded your current quota"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_rate_limit_quota_timeout_and_5xx_errors_are_unavailable(error):
    assert is_unavailable(error)


@pytest.mark.parametrize(
    "error",
    [
        _groq_status(groq.BadRequestError, 400),
        _groq_status(groq.AuthenticationError, 401),
        GoogleAuthenticationError("API key not valid"),
        ValueError("bad tool schema"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_bad_requests_and_bad_keys_are_not_unavailable(error):
    assert not is_unavailable(error)


def test_a_wrapped_rate_limit_still_counts():
    try:
        try:
            raise _groq_status(groq.RateLimitError, 429)
        except groq.RateLimitError as cause:
            raise RuntimeError("agent step failed") from cause
    except RuntimeError as error:
        assert is_unavailable(error)


# --- Evaluation cache --------------------------------------------------------------------


def test_second_evaluation_run_with_the_cache_makes_no_model_calls(tmp_path):
    cache = EvalCache(tmp_path / "eval_cache")
    call = ScriptedLLM.tool_call("check_slots", doctor_id=1, date="2026-12-18")
    first_run = chain([Unavailable(429)], [call])
    model = LLMFactory.from_models(*first_run, eval_cache=cache).get_chat_model(Purpose.APPOINTMENTS)
    first = model.bind_tools([check_slots]).invoke(PROMPT)

    second_run = chain()  # no scripted replies: any call fails the test
    model = LLMFactory.from_models(*second_run, eval_cache=cache).get_chat_model(Purpose.APPOINTMENTS)
    second = model.bind_tools([check_slots]).invoke(PROMPT)

    assert second.tool_calls == first.tool_calls
    assert all(model.calls == [] for model in second_run)
    [entry] = list((tmp_path / "eval_cache").glob("*.json"))
    assert json.loads(entry.read_text())["answered_by"] == "groq-qwen"


def test_cache_ignores_message_ids_but_not_the_prompt_or_tools(tmp_path):
    cache = EvalCache(tmp_path)
    LLMFactory.from_models(ScriptedLLM(name="m").script("cached"), eval_cache=cache).get_chat_model("x").invoke(
        [HumanMessage("hi", id="run-1")]
    )
    empty = ScriptedLLM(name="m")
    model = LLMFactory.from_models(empty, eval_cache=cache).get_chat_model("x")

    assert model.invoke([HumanMessage("hi", id="run-2")]).content == "cached"
    with pytest.raises(AssertionError, match="ran out"):
        model.invoke([HumanMessage("hello")])
    with pytest.raises(AssertionError, match="ran out"):
        model.bind_tools([check_slots]).invoke([HumanMessage("hi")])


def test_cached_replies_stream_too(tmp_path):
    cache = EvalCache(tmp_path)
    call = ScriptedLLM.tool_call("check_slots", doctor_id=2, date="2026-12-19")
    LLMFactory.from_models(ScriptedLLM(name="m").script(call), eval_cache=cache).get_chat_model("x").invoke(PROMPT)
    model = LLMFactory.from_models(ScriptedLLM(name="m"), eval_cache=cache).get_chat_model("x")

    chunks = list(model.stream(PROMPT))
    merged = chunks[0]
    for chunk in chunks[1:]:
        merged += chunk

    assert merged.tool_calls[0]["args"] == {"doctor_id": 2, "date": "2026-12-19"}


def test_without_the_cache_nothing_is_written(tmp_path, settings):
    LLMFactory.from_models(ScriptedLLM(name="m").script("hi")).get_chat_model("x").invoke(PROMPT)

    assert not settings.eval_cache_path.exists()


# --- Built from settings -------------------------------------------------------------------


def _settings(tmp_path, **values):
    return Settings(_env_file=None, eval_cache_path=tmp_path / "cache", **values)


def test_chain_from_settings_is_groq_main_then_groq_backup_then_gemini(tmp_path):
    factory = LLMFactory.from_settings(_settings(tmp_path, groq_api_key="gsk-test", gemini_api_key="gem-test"))

    assert factory.labels == ["groq:openai/gpt-oss-120b", "groq:openai/gpt-oss-20b", "gemini:gemini-3.5-flash-lite"]
    model = factory.get_chat_model(Purpose.COORDINATOR)
    main, backup, gemini = model.models
    assert (type(main).__name__, main.model_name, main.max_retries) == ("ChatGroq", "openai/gpt-oss-120b", 0)
    assert (type(backup).__name__, backup.model_name, backup.reasoning_format) == ("ChatGroq", "openai/gpt-oss-20b", None)
    assert (type(gemini).__name__, gemini.model, gemini.max_retries) == ("ChatGoogleGenerativeAI", "gemini-3.5-flash-lite", 0)
    assert isinstance(main.groq_api_key, SecretStr) and main.groq_api_key.get_secret_value() == "gsk-test"
    assert factory.eval_cache is None


def test_a_qwen3_model_hides_its_reasoning(tmp_path):
    factory = LLMFactory.from_settings(_settings(tmp_path, groq_api_key="gsk-test", groq_backup_model="qwen/qwen3-32b"))

    assert factory.get_chat_model(Purpose.COORDINATOR).models[1].reasoning_format == "hidden"


def test_a_provider_without_a_key_is_left_out(tmp_path):
    assert LLMFactory.from_settings(_settings(tmp_path, gemini_api_key="gem-test")).labels == ["gemini:gemini-3.5-flash-lite"]
    assert LLMFactory.from_settings(_settings(tmp_path, groq_api_key="")).labels == []


def test_eval_cache_setting_turns_the_cache_on(tmp_path):
    factory = LLMFactory.from_settings(_settings(tmp_path, eval_cache=True))

    assert factory.eval_cache is not None
    assert factory.eval_cache.directory == tmp_path / "cache"


def test_eval_cache_reads_1_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_CACHE", "1")

    assert _settings(tmp_path).eval_cache is True


# --- Through the app -----------------------------------------------------------------------


@pytest.fixture
def chat_probe(app):
    """A stand-in for the chat endpoint (MA-18): one LLM call through the app's factory."""

    @app.post("/test/chat")
    def _chat() -> dict:
        reply = app.state.llm.get_chat_model(Purpose.COORDINATOR).invoke(PROMPT)
        return {"reply": reply.content}


def test_app_uses_the_injected_chain(client, chat_probe, scripted_llm):
    scripted_llm.script("Hello")

    assert client.post("/test/chat").json() == {"reply": "Hello"}


def test_busy_chain_gives_the_busy_message_and_the_screens_keep_working(
    client, chat_probe, scripted_llm, db_session, token_verifier
):
    scripted_llm.script(Unavailable(429))
    make_doctor(db_session)
    patient = make_user(db_session, Role.PATIENT)
    db_session.commit()

    response = client.post("/test/chat")

    assert response.status_code == 503
    assert response.json() == {"detail": "assistant_busy", "message": BUSY_MESSAGE}
    screens = client.get("/doctors", headers=token_verifier.headers(patient.firebase_uid))
    assert screens.status_code == 200
    assert [doctor["name"] for doctor in screens.json()] == ["Dr. Sara Khan"]


def test_app_without_llm_keys_starts_and_chat_is_busy(settings, token_verifier, mailer, accounts):
    app = create_app(settings, token_verifier=token_verifier, mailer=mailer, accounts=accounts)

    assert app.state.llm.labels == []
    with pytest.raises(AssistantBusy):
        app.state.llm.get_chat_model(Purpose.COORDINATOR).invoke(PROMPT)
