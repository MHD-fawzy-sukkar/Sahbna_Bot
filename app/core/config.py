"""Application configuration loaded and validated via pydantic-settings."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class Settings(BaseSettings):
    """Validated runtime settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    bot_token: SecretStr = Field(
        ...,
        description="Telegram Bot API token obtained from @BotFather.",
    )
    port: int = Field(
        default=7860,
        ge=1,
        le=65535,
        description="HTTP port for the health check server (default 7860).",
    )
    env: Environment = Field(
        default="development",
        description="Deployment environment (development, staging, production).",
    )
    log_level: LogLevel = Field(
        default="INFO",
        description="Minimum log severity level.",
    )
    yt_cookies_path: str | None = Field(
        default=None,
        description="Optional path to a Netscape cookies.txt file for yt-dlp (e.g. /etc/secrets/cookies.txt).",
    )
    database_url: SecretStr | None = Field(
        default=None,
        description="Optional PostgreSQL DSN for the Telegram audio cache.",
    )

    @field_validator("bot_token")
    @classmethod
    def validate_bot_token(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("BOT_TOKEN must be a non-empty string.")
        return value

    @field_validator("env", mode="before")
    @classmethod
    def normalize_env(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @property
    def is_production(self) -> bool:
        return self.env == "production"


def load_settings() -> Settings:
    """Load and validate application settings, failing fast on missing required values."""
    return Settings()  # type: ignore[call-arg]
