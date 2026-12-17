"""Shared fixtures: the app runs against a fresh temporary SQLite database per test."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from mediassist.config import Settings
from mediassist.llm import LLMFactory
from mediassist.main import create_app
from tests.fakes import FakeAccounts, FakeEmbedder, FakeMailer, FakeTokenVerifier, ScriptedLLM


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # _env_file=None: tests never read the developer's real .env
    return Settings(
        _env_file=None,
        app_env="test",
        log_level="WARNING",
        database_path=tmp_path / "test.db",
        chroma_path=tmp_path / "chroma",
        reference_documents_path=tmp_path / "reference_documents",
        eval_cache_path=tmp_path / "eval_cache",
        clinic_phone="+92 300 0000000",
        email_worker_enabled=False,  # tests send queued emails with app.state.email_worker.run_once()
    )


@pytest.fixture
def token_verifier() -> FakeTokenVerifier:
    return FakeTokenVerifier()


@pytest.fixture
def scripted_llm() -> ScriptedLLM:
    return ScriptedLLM()


@pytest.fixture
def mailer() -> FakeMailer:
    return FakeMailer()


@pytest.fixture
def accounts() -> FakeAccounts:
    return FakeAccounts()


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder()


@pytest.fixture
def app(
    settings: Settings,
    token_verifier: FakeTokenVerifier,
    mailer: FakeMailer,
    accounts: FakeAccounts,
    scripted_llm: ScriptedLLM,
    embedder: FakeEmbedder,
) -> FastAPI:
    # The whole LLM chain is the one scripted model: tests script its replies.
    llm = LLMFactory.from_models(scripted_llm)
    return create_app(
        settings, token_verifier=token_verifier, mailer=mailer, accounts=accounts, llm=llm, embedder=embedder
    )


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """httpx-based test client; the context manager runs startup/shutdown."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db_session(app: FastAPI) -> Iterator[Session]:
    session = app.state.session_factory()
    try:
        yield session
    finally:
        session.close()
