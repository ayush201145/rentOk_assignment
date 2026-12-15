"""Application configuration and environment validation."""

import json
from functools import lru_cache
from typing import Annotated
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


def normalize_database_url(url: str) -> str:
    """Normalize PostgreSQL URLs to use the psycopg v3 SQLAlchemy dialect."""
    stripped = url.strip()
    if stripped.startswith("postgres://"):
        return "postgresql+psycopg://" + stripped.removeprefix("postgres://")
    if stripped.startswith("postgresql://"):
        return "postgresql+psycopg://" + stripped.removeprefix("postgresql://")
    return stripped


def mask_database_url(url: str) -> str:
    """Return a database URL safe for logs with any password redacted."""
    try:
        parts = urlsplit(url)
        if parts.password is None:
            return url
        netloc = parts.hostname or ""
        if parts.username:
            netloc = f"{parts.username}:***@{netloc}"
        if parts.port:
            netloc = f"{netloc}:{parts.port}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    except Exception:
        return "<redacted-database-url>"


class Settings(BaseSettings):
    """Typed gateway settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
    )

    GEMINI_API_KEY: SecretStr | None = None
    GEMINI_MODEL: str = DEFAULT_GEMINI_MODEL
    ALLOWED_GEMINI_MODELS: Annotated[list[str], NoDecode] = Field(default_factory=list)
    DATABASE_URL: str = "postgresql+psycopg://postgres:postgres@localhost:5432/llm_gateway"
    ADMIN_API_KEY: SecretStr = Field(default=SecretStr(""))

    PROVIDER_TIMEOUT_SECONDS: float = Field(default=20.0, gt=0, le=120)
    PROVIDER_MAX_RETRIES: int = Field(default=1, ge=0, le=3)
    PROVIDER_MAX_CONCURRENCY: int = Field(default=10, ge=1, le=100)

    MAX_OUTPUT_TOKENS: int = Field(default=512, ge=1, le=8192)
    MAX_INPUT_CHARACTERS: int = Field(default=12000, ge=1, le=100000)

    LOG_LEVEL: str = "INFO"
    APP_ENV: str = "development"
    CORS_ALLOWED_ORIGINS: Annotated[list[str], NoDecode] = Field(default_factory=list)

    @field_validator("DATABASE_URL")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        normalized = normalize_database_url(value)
        if not normalized:
            raise ValueError("DATABASE_URL must not be empty.")
        return normalized

    @field_validator("GEMINI_MODEL")
    @classmethod
    def _validate_model(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("GEMINI_MODEL must not be empty.")
        return cleaned

    @field_validator("ALLOWED_GEMINI_MODELS", "CORS_ALLOWED_ORIGINS", mode="before")
    @classmethod
    def _parse_csv_list(cls, value: object) -> list[str]:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in stripped.split(",") if item.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        raise ValueError("Expected comma-separated string or list.")

    @field_validator("LOG_LEVEL")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        level = value.strip().upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"Unsupported LOG_LEVEL: {value}")
        return level

    @field_validator("APP_ENV")
    @classmethod
    def _validate_app_env(cls, value: str) -> str:
        env = value.strip().lower()
        if env not in {"development", "test", "staging", "production"}:
            raise ValueError(f"Unsupported APP_ENV: {value}")
        return env

    @model_validator(mode="after")
    def _validate_runtime_invariants(self) -> "Settings":
        if not self.ALLOWED_GEMINI_MODELS:
            self.ALLOWED_GEMINI_MODELS = [self.GEMINI_MODEL]
        elif self.GEMINI_MODEL not in self.ALLOWED_GEMINI_MODELS:
            self.ALLOWED_GEMINI_MODELS = [self.GEMINI_MODEL, *self.ALLOWED_GEMINI_MODELS]

        admin_secret = self.ADMIN_API_KEY.get_secret_value().strip()
        if not admin_secret:
            raise ValueError("ADMIN_API_KEY must be set and non-empty.")

        if self.APP_ENV == "production":
            if admin_secret in {"change-me", "replace-with-a-long-random-admin-secret"}:
                raise ValueError("ADMIN_API_KEY must not use a placeholder value in production.")
            gemini_secret = (
                self.GEMINI_API_KEY.get_secret_value().strip() if self.GEMINI_API_KEY else ""
            )
            if not gemini_secret or gemini_secret == "your-google-ai-studio-api-key":
                raise ValueError("GEMINI_API_KEY must be set to a valid secret in production.")

        return self

    @property
    def allowed_models_set(self) -> set[str]:
        """Return the explicit allowlist of client-selectable models."""
        return set(self.ALLOWED_GEMINI_MODELS)

    @property
    def has_gemini_api_key(self) -> bool:
        """Return whether a non-placeholder Gemini API key is configured."""
        if self.GEMINI_API_KEY is None:
            return False
        val = self.GEMINI_API_KEY.get_secret_value().strip()
        return bool(val) and val != "your-google-ai-studio-api-key"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load and cache application settings from environment variables."""
    return Settings()
