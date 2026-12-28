"""Ustawienia ze zmiennych środowiskowych i pliku .env."""

from pathlib import Path

import pytest

from flight_scanner.config.settings import DEFAULT_STATE_FILE, Settings, load_settings

ENV_NAMES = [
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "CHAT_ID",
    "TELEGRAM_CHAT_ID_ONE_WAY", "TELEGRAM_CHAT_ID_ROUND_TRIP", "TELEGRAM_CHAT_ID_POSTS",
    "TELEGRAM_THREAD_ID_ONE_WAY", "TELEGRAM_THREAD_ID_ROUND_TRIP", "TELEGRAM_THREAD_ID_POSTS",
    "REQUEST_TIMEOUT_SECONDS", "MAX_RETRIES", "RETRY_BACKOFF_FACTOR", "MIN_REQUEST_INTERVAL",
    "STATE_FILE", "LOG_LEVEL",
]


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    """Czyste środowisko + pusty plik .env (prawdziwy .env projektu nie jest czytany)."""
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / ".env"
    path.write_text("")
    return path


def test_defaults(env_file):
    settings = load_settings(env_file)
    assert settings == Settings()
    assert not settings.is_telegram_configured()
    assert settings.state_file == DEFAULT_STATE_FILE
    assert settings.request_timeout_seconds == 20 and settings.max_retries == 2


def test_values_from_env_file(env_file):
    env_file.write_text(
        "TELEGRAM_TOKEN=123:abc\nCHAT_ID=42\nTELEGRAM_CHAT_ID_ONE_WAY=-1001\n"
        "TELEGRAM_THREAD_ID_POSTS=7\nREQUEST_TIMEOUT_SECONDS=33\nLOG_LEVEL=debug\nSTATE_FILE=/tmp/x/seen.json\n"
    )
    settings = load_settings(env_file)
    assert settings.telegram_token == "123:abc" and settings.chat_id == "42"
    assert settings.is_telegram_configured()
    assert settings.chat_id_one_way == "-1001" and settings.thread_id_posts == "7"
    assert settings.request_timeout_seconds == 33
    assert settings.log_level == "DEBUG"
    assert settings.state_file == Path("/tmp/x/seen.json")


def test_new_variable_names_win_over_legacy_ones(env_file, monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "stary")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "nowy")
    monkeypatch.setenv("CHAT_ID", "1")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "2")
    settings = load_settings(env_file)
    assert (settings.telegram_token, settings.chat_id) == ("nowy", "2")


def test_blank_values_fall_back_to_defaults(env_file, monkeypatch):
    monkeypatch.setenv("MAX_RETRIES", "   ")
    assert load_settings(env_file).max_retries == 2


@pytest.mark.parametrize(
    "name, value, message",
    [
        ("REQUEST_TIMEOUT_SECONDS", "szybko", "Invalid integer"),
        ("REQUEST_TIMEOUT_SECONDS", "0", "must be positive"),
        ("MAX_RETRIES", "-1", "cannot be negative"),
        ("RETRY_BACKOFF_FACTOR", "x", "Invalid float"),
        ("MIN_REQUEST_INTERVAL", "-2", "cannot be negative"),
    ],
)
def test_invalid_numbers_are_rejected(env_file, monkeypatch, name, value, message):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=message):
        load_settings(env_file)


def test_settings_are_immutable():
    with pytest.raises(Exception):
        Settings().chat_id = "x"   # type: ignore[misc]
