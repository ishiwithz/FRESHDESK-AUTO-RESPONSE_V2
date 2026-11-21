"""Typed settings for every key in the ``.env`` block (docs/design.md)."""

from __future__ import annotations

from datetime import time
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class MissingSettingError(RuntimeError):
    """A setting needed by the running service is not configured."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        case_sensitive=False,
    )

    postgres_password: SecretStr | None = None
    database_url: str
    weknora_base_url: str | None = None
    weknora_api_key: SecretStr | None = None
    weknora_kb_id: str | None = None  # phase 1: one knowledge base for every ticket
    weknora_agent_id: str | None = None  # the reply agent every draft is asked from
    draft_lookback_days: int = Field(default=30, ge=1)
    ui_port: int = Field(default=8000, ge=1, le=65535)
    freshdesk_domain: str | None = None
    freshdesk_api_key: SecretStr | None = None
    freshdesk_calls_per_minute: int = Field(default=30, ge=1)
    # agents whose public replies are automated and do not count as an agent reply:
    # e-mail addresses or numeric Freshdesk agent IDs, separated by commas
    freshdesk_automation_agents: str = ""
    # automatic private notes (decision 20): Freshdesk company names, separated by commas;
    # empty means automatic drafting is off
    auto_draft_companies: str = ""
    auto_draft_interval_minutes: int = Field(default=15, ge=5)
    auto_draft_window_hours: int = Field(default=24, ge=1)  # only tickets created this recently
    tz: str = "Asia/Colombo"
    daily_sync_time: time = time(2, 0)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    masking_client_patterns_file: Path | None = None

    @field_validator("weknora_base_url")
    @classmethod
    def _check_weknora_base_url(cls, v: str | None) -> str | None:
        if v is None:
            return v
        parsed = urlparse(v)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("WEKNORA_BASE_URL must be an http(s):// URL such as http://host:8080")
        return v

    @field_validator("log_level", mode="before")
    @classmethod
    def _level(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("tz")
    @classmethod
    def _tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except Exception as exc:
            raise ValueError(f"unknown time zone: {value}") from exc
        return value

    @property
    def automation_agents(self) -> tuple[str, ...]:
        """`FRESHDESK_AUTOMATION_AGENTS` as a list: trimmed, empty entries dropped."""
        entries = (entry.strip() for entry in self.freshdesk_automation_agents.split(","))
        return tuple(entry for entry in entries if entry)

    @property
    def auto_companies(self) -> tuple[str, ...]:
        """`AUTO_DRAFT_COMPANIES` as a list: trimmed, empty entries dropped."""
        entries = (entry.strip() for entry in self.auto_draft_companies.split(","))
        return tuple(entry for entry in entries if entry)

    def require(self, field: str) -> str:
        value = getattr(self, field)
        if value is None:
            raise MissingSettingError(f"{field.upper()} is not set")
        if isinstance(value, SecretStr):
            return value.get_secret_value()
        return str(value)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
