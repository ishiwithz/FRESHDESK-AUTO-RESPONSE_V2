"""Typed settings for every key in the spec §9 ``.env`` block."""

from __future__ import annotations

import re
from datetime import time
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class MissingSettingError(RuntimeError):
    """A setting needed by the running service is not configured."""


def _split(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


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
    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None
    embedding_model: str = "text-embedding-3-large"
    embedding_dimensions: int = Field(default=1024, ge=1)
    llm_model: str = "gpt-6-luna"
    vision_model: str = "gpt-6-luna"
    use_batch_api: bool = True
    freshdesk_domain: str | None = None
    freshdesk_api_key: SecretStr | None = None
    freshdesk_calls_per_minute: int = Field(default=30, ge=1)
    ticket_statuses: Annotated[list[int], NoDecode] = [5]
    ticket_include_private_notes: bool = False
    ticket_kb_scope: Literal["same_company", "same_company_first", "all"] = "same_company"
    ticket_max_age_years: int = Field(default=5, ge=1)
    guides_dir: Path = Path("./data/user-guides")
    images_dir: Path = Path("./data/images")
    guide_file_pattern: str = (
        r"^(?:HBS-HRM|HRM-HBS)[-–](?P<module>[A-Za-z]+)"  # noqa: RUF001 (en dash is intended)
        r"(?:[-–](?P<country>PHIL|IDN|SL)\b)?"  # noqa: RUF001
    )
    max_chunk_tokens: int = Field(default=800, ge=1)
    tz: str = "Asia/Colombo"
    daily_sync_time: time = time(2, 0)
    guide_scan_time: time = time(1, 30)
    cleanup_day_of_month: int = Field(default=1, ge=1, le=28)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    guide_request_poll_seconds: int = Field(default=30, ge=5)
    masking_client_patterns_file: Path | None = None
    admin_ui_bind: str = "127.0.0.1"
    admin_ui_port: int = Field(default=8080, ge=1, le=65535)
    admin_default_password: SecretStr | None = None
    admin_ui_allowed_domains: Annotated[list[str], NoDecode] = ["peopleshr.com", "hsenidbiz.com"]
    admin_ui_max_upload_mb: int = Field(default=100, ge=1)
    admin_ui_secure_cookies: bool = True
    admin_ui_session_idle_minutes: int = Field(default=60, ge=1)
    admin_ui_session_max_hours: int = Field(default=12, ge=1)
    admin_ui_lockout_attempts: int = Field(default=5, ge=1)
    admin_ui_lockout_minutes: int = Field(default=15, ge=1)
    admin_ui_trusted_proxies: Annotated[list[str], NoDecode] = []
    # Reply assistant (management demo; docs/superpowers/specs/2026-10-11-reply-assistant-design.md)
    draft_model: str | None = None
    draft_price_input_per_mtok: float | None = Field(default=None, ge=0)
    draft_price_output_per_mtok: float | None = Field(default=None, ge=0)
    reply_ui_port: int = Field(default=8090, ge=1, le=65535)
    reply_companies: Annotated[list[str], NoDecode] = []
    reply_data_dir: Path = Path("./data/reply_assistant")

    @field_validator("openai_base_url")
    @classmethod
    def _check_openai_base_url(cls, v: str | None) -> str | None:
        if v is None:
            return v
        parsed = urlparse(v)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("OPENAI_BASE_URL must be an http(s):// URL such as https://host/v1")
        return v

    @field_validator("ticket_statuses", mode="before")
    @classmethod
    def _statuses(cls, value: object) -> object:
        parts = _split(value)
        if isinstance(parts, list):
            parts = [int(p) if isinstance(p, str) else p for p in parts]
        return parts

    @field_validator("ticket_statuses")
    @classmethod
    def _only_closed(cls, value: list[int]) -> list[int]:
        if value != [5]:
            raise ValueError("only Closed (5) tickets may be ingested; TICKET_STATUSES must be 5")
        return value

    @field_validator("ticket_include_private_notes")
    @classmethod
    def _no_private(cls, value: bool) -> bool:
        if value:
            raise ValueError("private notes must never be ingested; keep this false")
        return value

    @field_validator("ticket_kb_scope", mode="before")
    @classmethod
    def _scope(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("log_level", mode="before")
    @classmethod
    def _level(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("admin_ui_allowed_domains", mode="before")
    @classmethod
    def _domains(cls, value: object) -> object:
        parts = _split(value)
        if isinstance(parts, list):
            return [p.lower() if isinstance(p, str) else p for p in parts]
        return parts

    @field_validator("admin_ui_trusted_proxies", mode="before")
    @classmethod
    def _proxies(cls, value: object) -> object:
        return _split(value)

    @field_validator("reply_companies", mode="before")
    @classmethod
    def _companies(cls, value: object) -> object:
        return _split(value)

    @field_validator("guide_file_pattern")
    @classmethod
    def _pattern(cls, value: str) -> str:
        try:
            compiled = re.compile(value)
        except re.error as exc:
            raise ValueError(f"not a valid regular expression: {exc}") from exc
        if "module" not in compiled.groupindex:
            raise ValueError("pattern must contain the named group (?P<module>...)")
        return value

    @field_validator("tz")
    @classmethod
    def _tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except Exception as exc:
            raise ValueError(f"unknown time zone: {value}") from exc
        return value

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
