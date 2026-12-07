from __future__ import annotations

from datetime import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from kb_core.config import MissingSettingError, Settings

REPO = Path(__file__).resolve().parents[2]
URL = "postgresql://kb:pw@localhost:5433/kb"


def make() -> Settings:
    return Settings(_env_file=None, database_url=URL)  # type: ignore[call-arg]


def test_defaults(clean_env: None) -> None:
    s = make()
    assert s.freshdesk_calls_per_minute == 30
    assert s.tz == "Asia/Colombo" and s.daily_sync_time == time(2, 0) and s.log_level == "INFO"
    assert s.masking_client_patterns_file is None
    assert s.weknora_base_url is None and s.weknora_api_key is None
    assert s.weknora_kb_id is None and s.weknora_agent_id is None
    assert s.draft_lookback_days == 30 and s.ui_port == 8000
    assert s.auto_companies == () and s.auto_draft_interval_minutes == 15
    assert s.auto_draft_window_hours == 24


def test_env_example_lists_exactly_the_settings_fields(clean_env: None) -> None:
    keys = {
        line.split("=", 1)[0]
        for line in (REPO / ".env.example").read_text(encoding="utf-8").splitlines()
        if line[:1].isupper() and "=" in line
    }
    assert keys == {f.upper() for f in Settings.model_fields}


def test_env_example_loads(clean_env: None) -> None:
    s = Settings(_env_file=REPO / ".env.example")  # type: ignore[call-arg]
    assert s.database_url == "postgresql://kb:@localhost:5432/kb"
    assert s.weknora_base_url == "http://localhost:8080"


def test_masking_client_patterns_file_is_a_path_and_empty_means_none(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MASKING_CLIENT_PATTERNS_FILE", "")
    assert make().masking_client_patterns_file is None
    monkeypatch.setenv("MASKING_CLIENT_PATTERNS_FILE", "./config/client_patterns.json")
    assert make().masking_client_patterns_file == Path("./config/client_patterns.json")


def test_crlf_env_file(clean_env: None, tmp_path: Path) -> None:
    env = tmp_path / "crlf.env"
    env.write_bytes(b"DATABASE_URL=postgresql://x\r\nLOG_LEVEL=debug\r\n")
    s = Settings(_env_file=env)  # type: ignore[call-arg]
    assert (s.database_url, s.log_level) == ("postgresql://x", "DEBUG")


@pytest.mark.parametrize(
    ("env", "value", "fragment"),
    [
        ("TZ", "Mars/Base", "tz"),
        ("DAILY_SYNC_TIME", "25:00", "daily_sync_time"),
        ("FRESHDESK_CALLS_PER_MINUTE", "0", "freshdesk_calls_per_minute"),
        ("WEKNORA_BASE_URL", "localhost:8080", "WEKNORA_BASE_URL"),
        ("WEKNORA_BASE_URL", "ftp://x", "WEKNORA_BASE_URL"),
        ("DRAFT_LOOKBACK_DAYS", "0", "draft_lookback_days"),
        ("UI_PORT", "70000", "ui_port"),
        ("AUTO_DRAFT_INTERVAL_MINUTES", "4", "auto_draft_interval_minutes"),
        ("AUTO_DRAFT_WINDOW_HOURS", "0", "auto_draft_window_hours"),
    ],
)
def test_invalid_values_rejected(
    clean_env: None, monkeypatch: pytest.MonkeyPatch, env: str, value: str, fragment: str
) -> None:
    monkeypatch.setenv(env, value)
    with pytest.raises(ValidationError) as exc:
        make()
    assert fragment in str(exc.value)


def test_database_url_required(clean_env: None) -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)  # type: ignore[call-arg]
    assert "database_url" in str(exc.value)


def test_empty_values_are_unset(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEKNORA_API_KEY", "")
    monkeypatch.setenv("WEKNORA_BASE_URL", "")
    s = make()
    assert s.weknora_api_key is None and s.weknora_base_url is None


def test_require_missing_names_env_key(clean_env: None) -> None:
    with pytest.raises(MissingSettingError, match="WEKNORA_API_KEY is not set"):
        make().require("weknora_api_key")


def test_require_returns_plain_secret(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEKNORA_API_KEY", "sk-test")
    s = make()
    assert s.require("weknora_api_key") == "sk-test"
    assert s.require("database_url") == URL


def test_weknora_base_url_accepts_http(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEKNORA_BASE_URL", "http://weknora.internal:8080")
    assert make().weknora_base_url == "http://weknora.internal:8080"


def test_automation_agents_is_a_trimmed_list(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert make().automation_agents == ()
    monkeypatch.setenv("FRESHDESK_AUTOMATION_AGENTS", " auto@support.example , 905,, ")
    assert make().automation_agents == ("auto@support.example", "905")


def test_auto_companies_is_a_trimmed_list(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTO_DRAFT_COMPANIES", " Acme Lanka (Pvt) Ltd ,, Beta Holdings PLC ")
    assert make().auto_companies == ("Acme Lanka (Pvt) Ltd", "Beta Holdings PLC")
