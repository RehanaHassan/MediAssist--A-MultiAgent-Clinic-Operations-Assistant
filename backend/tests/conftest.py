"""Shared fixtures: the app runs against a fresh temporary SQLite database per test."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from mediassist.config import Settings
from mediassist.main import create_app
from tests.fakes import FakeMailer, FakeTokenVerifier, ScriptedLLM


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # _env_file=None: tests never read the developer's real .env
    return Settings(
        _env_file=None,
        app_env="test",
        log_level="WARNING",
        database_path=tmp_path / "test.db",
        chroma_path=tmp_path / "chroma",
        eval_cache_path=tmp_path / "eval_cache",
        clinic_phone="+92 300 0000000",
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
def app(settings: Settings, token_verifier: FakeTokenVerifier) -> FastAPI:
    # Later tickets pass the other fakes into create_app too (llm, mailer).
    return create_app(settings, token_verifier=token_verifier)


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
