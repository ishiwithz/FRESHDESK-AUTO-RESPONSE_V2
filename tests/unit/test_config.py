from __future__ import annotations

import re
from datetime import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from kb_core.config import MissingSettingError, Settings

REPO = Path(__file__).resolve().parents[2]
URL = "postgresql://kb:pw@localhost:5433/kb"
GUIDE_PATTERN = r"^(?:HBS-HRM|HRM-HBS)[-–](?P<module>[A-Za-z]+)(?:[-–](?P<country>PHIL|IDN|SL)\b)?"  # noqa: RUF001
KEY_RE = re.compile(r"^([A-Z][A-Z0-9_]*)=", re.MULTILINE)


def env_keys(path: Path) -> list[str]:
    return KEY_RE.findall(path.read_text(encoding="utf-8"))


def spec_env_keys() -> list[str]:
    text = (REPO / "docs/design.md").read_text(encoding="utf-8")
    after = text.split("## 9.", 1)[1]
    block = after.split("```", 2)[1]
    return KEY_RE.findall(block)


def test_defaults_match_spec(clean_env: None) -> None:
    s = Settings(_env_file=None, database_url=URL)  # type: ignore[call-arg]
    assert s.embedding_model == "text-embedding-3-large"
    assert s.embedding_dimensions == 1024
    assert (s.llm_model, s.vision_model) == ("gpt-6-luna", "gpt-6-luna")
    assert s.use_batch_api is True
    assert s.freshdesk_calls_per_minute == 30
    assert s.ticket_statuses == [5]
    assert s.ticket_include_private_notes is False
    assert s.ticket_kb_scope == "same_company"
    assert s.ticket_max_age_years == 5
    assert s.guides_dir == Path("./data/user-guides") and s.images_dir == Path("./data/images")
    assert s.guide_file_pattern == GUIDE_PATTERN
    assert s.max_chunk_tokens == 800
    assert s.tz == "Asia/Colombo"
    assert (s.daily_sync_time, s.guide_scan_time) == (time(2, 0), time(1, 30))
    assert s.cleanup_day_of_month == 1 and s.log_level == "INFO"
    assert s.guide_request_poll_seconds == 30
    assert (s.admin_ui_bind, s.admin_ui_port) == ("127.0.0.1", 8080)
    assert s.admin_ui_allowed_domains == ["peopleshr.com", "hsenidbiz.com"]
    assert s.admin_ui_max_upload_mb == 100 and s.admin_ui_secure_cookies is True
    assert (s.admin_ui_session_idle_minutes, s.admin_ui_session_max_hours) == (60, 12)
    assert (s.admin_ui_lockout_attempts, s.admin_ui_lockout_minutes) == (5, 15)
    assert s.admin_ui_trusted_proxies == []
    assert s.masking_client_patterns_file is None
    assert (
        s.openai_api_key is None and s.openai_base_url is None and s.admin_default_password is None
    )


def test_settings_fields_are_exactly_the_spec_keys(clean_env: None) -> None:
    assert {f.upper() for f in Settings.model_fields} == set(spec_env_keys())


def test_env_example_lists_spec_keys_in_order(clean_env: None) -> None:
    example_keys = [k for k in env_keys(REPO / ".env.example") if k != "POSTGRES_PORT"]
    assert example_keys == spec_env_keys()


def test_env_example_loads(clean_env: None) -> None:
    s = Settings(_env_file=REPO / ".env.example")  # type: ignore[call-arg]
    assert s.database_url == "postgresql://kb:@localhost:5432/kb"
    assert s.guides_dir == Path("./data/user-guides") and s.images_dir == Path("./data/images")
    assert s.guide_file_pattern == Settings.model_fields["guide_file_pattern"].default
    assert s.openai_base_url is None and s.admin_ui_trusted_proxies == []
    assert s.admin_default_password is not None
    assert s.admin_default_password.get_secret_value() == "admin123"


def test_masking_client_patterns_file_is_a_path_and_empty_means_none(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MASKING_CLIENT_PATTERNS_FILE", "")
    assert Settings(_env_file=None, database_url=URL).masking_client_patterns_file is None  # type: ignore[call-arg]
    monkeypatch.setenv("MASKING_CLIENT_PATTERNS_FILE", "./config/client_patterns.json")
    s = Settings(_env_file=None, database_url=URL)  # type: ignore[call-arg]
    assert s.masking_client_patterns_file == Path("./config/client_patterns.json")


def test_guide_pattern_allows_country_group(clean_env: None) -> None:
    s = Settings(_env_file=None, database_url=URL)  # type: ignore[call-arg]
    compiled = re.compile(s.guide_file_pattern)
    assert {"module", "country"} <= set(compiled.groupindex)
    base = compiled.search("HBS-HRM-ABS-UGD V 2.5.1.pdf")
    assert base is not None and base.group("module") == "ABS" and base.group("country") is None
    dash = compiled.search("HRM-HBS–Payroll–PHIL User Guide.pdf")  # noqa: RUF001
    assert dash is not None and dash.groupdict() == {"module": "Payroll", "country": "PHIL"}
    app = compiled.search("HRM-HBS-MobileApp-QuickGuide.pdf")
    assert app is not None and app.group("module") == "MobileApp" and app.group("country") is None
    word = compiled.search("HRM-HBS-Payroll-SLIP.pdf")  # \b keeps 'SLIP' from reading as SL
    assert word is not None and word.group("country") is None


def test_crlf_env_file(clean_env: None, tmp_path: Path) -> None:
    env = tmp_path / "crlf.env"
    env.write_bytes(b"DATABASE_URL=postgresql://x\r\nTICKET_KB_SCOPE=all\r\nLOG_LEVEL=DEBUG\r\n")
    s = Settings(_env_file=env)  # type: ignore[call-arg]
    assert (s.database_url, s.ticket_kb_scope, s.log_level) == ("postgresql://x", "all", "DEBUG")


def test_whitespace_and_case_are_normalised(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADMIN_UI_ALLOWED_DOMAINS", " PeoplesHR.com , hsenidbiz.com ,")
    monkeypatch.setenv("USE_BATCH_API", "TRUE")
    monkeypatch.setenv("TICKET_KB_SCOPE", " Same_Company ")
    monkeypatch.setenv("LOG_LEVEL", "info")
    monkeypatch.setenv("TICKET_STATUSES", " 5 ")
    s = Settings(_env_file=None, database_url=URL)  # type: ignore[call-arg]
    assert s.admin_ui_allowed_domains == ["peopleshr.com", "hsenidbiz.com"]
    assert s.use_batch_api is True and s.ticket_kb_scope == "same_company"
    assert s.log_level == "INFO" and s.ticket_statuses == [5]


@pytest.mark.parametrize(
    ("env", "value", "fragment"),
    [
        ("TICKET_STATUSES", "4", "Closed (5)"),
        ("TICKET_STATUSES", "5,4", "Closed (5)"),
        ("TICKET_INCLUDE_PRIVATE_NOTES", "true", "private notes"),
        ("TICKET_KB_SCOPE", "everyone", "ticket_kb_scope"),
        ("GUIDE_FILE_PATTERN", "HBS-HRM-[A-Z]+-UGD", "module"),
        ("GUIDE_FILE_PATTERN", "(", "guide_file_pattern"),
        ("TZ", "Mars/Base", "tz"),
        ("DAILY_SYNC_TIME", "25:00", "daily_sync_time"),
        ("CLEANUP_DAY_OF_MONTH", "29", "cleanup_day_of_month"),
        ("GUIDE_REQUEST_POLL_SECONDS", "1", "guide_request_poll_seconds"),
    ],
    ids=[
        "resolved",
        "mixed",
        "private",
        "scope",
        "no-group",
        "bad-regex",
        "tz",
        "time",
        "day",
        "poll",
    ],
)
def test_invalid_values_rejected(
    clean_env: None, monkeypatch: pytest.MonkeyPatch, env: str, value: str, fragment: str
) -> None:
    monkeypatch.setenv(env, value)
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None, database_url=URL)  # type: ignore[call-arg]
    assert fragment in str(exc.value)


def test_database_url_required(clean_env: None) -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)  # type: ignore[call-arg]
    assert "database_url" in str(exc.value)


def test_empty_values_are_unset(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("OPENAI_BASE_URL", "")
    s = Settings(_env_file=None, database_url=URL)  # type: ignore[call-arg]
    assert s.openai_api_key is None and s.openai_base_url is None


def test_require_missing_names_env_key(clean_env: None) -> None:
    s = Settings(_env_file=None, database_url=URL)  # type: ignore[call-arg]
    with pytest.raises(MissingSettingError, match="OPENAI_API_KEY is not set"):
        s.require("openai_api_key")


def test_require_returns_plain_secret(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    s = Settings(_env_file=None, database_url=URL)  # type: ignore[call-arg]
    assert s.require("openai_api_key") == "sk-test"
    assert s.require("database_url") == URL


@pytest.mark.parametrize(
    "value", ["# regional endpoint later (Singapore project)", "eu.api.openai.com", "ftp://x"]
)
def test_openai_base_url_must_be_http_url(clean_env, monkeypatch, value) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", value)
    with pytest.raises(ValidationError, match="OPENAI_BASE_URL"):
        Settings(_env_file=None, database_url=URL)


def test_openai_base_url_accepts_https(clean_env, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://eu.api.openai.com/v1")
    settings = Settings(_env_file=None, database_url=URL)
    assert settings.openai_base_url == "https://eu.api.openai.com/v1"
