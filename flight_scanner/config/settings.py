"""Ustawienia techniczne i sekrety wczytywane ze zmiennych środowiskowych.

To, *czego* skaner szuka (kierunki, limity cen, źródła), jest w
``watchlist.yaml``. Tutaj są tylko rzeczy, które nie powinny trafiać do
repozytorium (token Telegrama, klucze API) oraz strojenie klienta HTTP.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]
DEFAULT_STATE_FILE: Path = PROJECT_ROOT / "state" / "seen.json"


def _load_dotenv(env_file: Optional[Path] = None, override: bool = False) -> None:
    """Wczytuje .env (z podanej ścieżki, katalogu projektu albo bieżącego)."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        logger.debug("python-dotenv nie jest zainstalowany - czytam tylko os.environ.")
        return
    if env_file is not None:
        if env_file.exists():
            load_dotenv(dotenv_path=env_file, override=override)
        return
    for candidate in (PROJECT_ROOT / ".env", PROJECT_ROOT / "flight_scanner" / ".env"):
        if candidate.exists():
            load_dotenv(dotenv_path=candidate, override=override)
            return
    load_dotenv(override=override)


@dataclass(frozen=True)
class Settings:
    """Niezmienne ustawienia jednego przebiegu skanera."""

    telegram_token: str = ""
    chat_id: str = ""
    # opcjonalne osobne czaty / wątki dla typów powiadomień
    chat_id_one_way: str = ""
    chat_id_round_trip: str = ""
    chat_id_posts: str = ""
    thread_id_one_way: str = ""
    thread_id_round_trip: str = ""
    thread_id_posts: str = ""
    # klient HTTP
    request_timeout_seconds: int = 20
    max_retries: int = 2
    retry_backoff_factor: float = 1.0
    min_request_interval: float = 1.0
    # pozostałe
    state_file: Path = DEFAULT_STATE_FILE
    log_level: str = "INFO"

    def is_telegram_configured(self) -> bool:
        """Czy podano token bota i domyślny czat."""
        return bool(self.telegram_token.strip() and self.chat_id.strip())

    def validate(self) -> None:
        """Sprawdza zakresy wartości liczbowych.

        Raises:
            ValueError: gdy któraś wartość jest poza dopuszczalnym zakresem.
        """
        if self.request_timeout_seconds <= 0:
            raise ValueError(
                f"REQUEST_TIMEOUT_SECONDS must be positive, got {self.request_timeout_seconds}"
            )
        if self.max_retries < 0:
            raise ValueError(f"MAX_RETRIES cannot be negative, got {self.max_retries}")
        if self.retry_backoff_factor < 0:
            raise ValueError(
                f"RETRY_BACKOFF_FACTOR cannot be negative, got {self.retry_backoff_factor}"
            )
        if self.min_request_interval < 0:
            raise ValueError(
                f"MIN_REQUEST_INTERVAL cannot be negative, got {self.min_request_interval}"
            )


def _env(*names: str, default: str = "") -> str:
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip():
            return value.strip()
    return default


def _env_int(name: str, default: int) -> int:
    raw = _env(name, default=str(default))
    try:
        return int(raw)
    except ValueError as err:
        raise ValueError(f"Invalid integer for {name}: '{raw}'") from err


def _env_float(name: str, default: float) -> float:
    raw = _env(name, default=str(default))
    try:
        return float(raw)
    except ValueError as err:
        raise ValueError(f"Invalid float for {name}: '{raw}'") from err


def load_settings(env_file: Optional[Path] = None) -> Settings:
    """Buduje ``Settings`` ze zmiennych środowiskowych (i opcjonalnego pliku .env).

    Raises:
        ValueError: gdy zmienna ma nieparsowalną lub niedozwoloną wartość.
    """
    _load_dotenv(env_file, override=env_file is not None)

    state_raw = _env("STATE_FILE")
    settings = Settings(
        telegram_token=_env("TELEGRAM_BOT_TOKEN", "TELEGRAM_TOKEN"),
        chat_id=_env("TELEGRAM_CHAT_ID", "CHAT_ID"),
        chat_id_one_way=_env("TELEGRAM_CHAT_ID_ONE_WAY"),
        chat_id_round_trip=_env("TELEGRAM_CHAT_ID_ROUND_TRIP"),
        chat_id_posts=_env("TELEGRAM_CHAT_ID_POSTS"),
        thread_id_one_way=_env("TELEGRAM_THREAD_ID_ONE_WAY"),
        thread_id_round_trip=_env("TELEGRAM_THREAD_ID_ROUND_TRIP"),
        thread_id_posts=_env("TELEGRAM_THREAD_ID_POSTS"),
        request_timeout_seconds=_env_int("REQUEST_TIMEOUT_SECONDS", 20),
        max_retries=_env_int("MAX_RETRIES", 2),
        retry_backoff_factor=_env_float("RETRY_BACKOFF_FACTOR", 1.0),
        min_request_interval=_env_float("MIN_REQUEST_INTERVAL", 1.0),
        state_file=Path(state_raw).expanduser() if state_raw else DEFAULT_STATE_FILE,
        log_level=_env("LOG_LEVEL", default="INFO").upper(),
    )
    settings.validate()
    return settings
