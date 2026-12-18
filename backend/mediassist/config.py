"""Settings loaded from the environment and the gitignored `.env` at the repo root."""

from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",  # the shared .env also holds the frontend's VITE_* variables
    )

    # App
    app_env: str = "development"
    log_level: str = "INFO"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    # Storage
    database_path: Path = REPO_ROOT / "data" / "mediassist.db"
    chroma_path: Path = REPO_ROOT / "data" / "chroma"
    # Uploaded Reference Document files (the index holds their chunks)
    reference_documents_path: Path = REPO_ROOT / "data" / "reference_documents"
    eval_cache_path: Path = REPO_ROOT / "data" / "eval_cache"

    # Clinic
    clinic_name: str = "MediAssist Clinic"
    clinic_phone: str = ""
    clinic_timezone: str = "Asia/Karachi"

    # LLMs (ADR 0001): Groq main model, Groq backup model, then Gemini Flash-Lite
    groq_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    groq_main_model: str = "openai/gpt-oss-120b"
    groq_backup_model: str = "openai/gpt-oss-20b"
    gemini_model: str = "gemini-3.5-flash-lite"
    llm_timeout_seconds: float = 30
    # Evaluation mode: answer repeated LLM calls from the disk cache in eval_cache_path
    eval_cache: bool = False

    # Firebase (ADR 0003)
    firebase_service_account_path: Path | None = None

    # Gmail SMTP
    gmail_address: str = ""
    gmail_app_password: SecretStr | None = None
    # The background email worker: sends queued Notification Emails and day-before
    # reminders while the backend runs. Tests turn it off and call run_once().
    email_worker_enabled: bool = True
    email_poll_seconds: float = 60

    # Demo passwords used by the seed script
    demo_patient_password: SecretStr | None = None
    demo_doctor_password: SecretStr | None = None
    demo_receptionist_password: SecretStr | None = None
    demo_admin_password: SecretStr | None = None

    @field_validator(
        "database_path",
        "chroma_path",
        "reference_documents_path",
        "eval_cache_path",
        "firebase_service_account_path",
    )
    @classmethod
    def _resolve_from_repo_root(cls, value: Path | None) -> Path | None:
        if value is None or value.is_absolute():
            return value
        return REPO_ROOT / value

    @field_validator("clinic_timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"unknown timezone: {value}") from None
        return value

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.database_path.as_posix()}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
