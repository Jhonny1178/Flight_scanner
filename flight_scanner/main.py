"""Wiersz poleceń skanera lotów.

Przykłady::

    python -m flight_scanner                  # pełny przebieg + Telegram
    python -m flight_scanner --dry-run        # pokaż, co by poszło, nic nie wysyłaj
    python -m flight_scanner --sources kiwi,rainbow
    python -m flight_scanner --list-sources
    python -m flight_scanner --test-telegram
    python -m flight_scanner --site-dir site  # zapisz też stronę z wynikami
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from pathlib import Path
from typing import List, Optional

if __package__ in (None, ""):
    # uruchomienie jako skrypt: python flight_scanner/main.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "flight_scanner"

from .config.settings import Settings, load_settings
from .config.watchlist import Watchlist, WatchlistError, load_watchlist
from .core.engine import RunReport, ScanEngine
from .core.fetcher import HTTPFetcher
from .core.state import StateStore
from .notifiers.telegram_bot import (
    CHANNEL_ONE_WAY,
    CHANNEL_POSTS,
    CHANNEL_ROUND_TRIP,
    Destination,
    TelegramNotifier,
)
from .sources import SOURCES_BY_NAME, FlightSource, build_sources
from .web import build_payload, write_site

logger = logging.getLogger("flight_scanner")


def setup_logging(log_level: str = "INFO") -> None:
    """Logi na konsolę: czas, poziom, moduł."""
    logging.basicConfig(
        level=getattr(logging, log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    # biblioteki HTTP na poziomie DEBUG wypisują pełne adresy (z tokenem bota)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def build_notifier(settings: Settings) -> TelegramNotifier:
    """Tworzy notifier z opcjonalnymi osobnymi czatami/wątkami dla kanałów."""
    routes = {
        CHANNEL_ONE_WAY: Destination(settings.chat_id_one_way, settings.thread_id_one_way),
        CHANNEL_ROUND_TRIP: Destination(settings.chat_id_round_trip, settings.thread_id_round_trip),
        CHANNEL_POSTS: Destination(settings.chat_id_posts, settings.thread_id_posts),
    }
    return TelegramNotifier(token=settings.telegram_token, chat_id=settings.chat_id, routes=routes)


def select_sources(watchlist: Watchlist, only: Optional[List[str]] = None) -> List[FlightSource]:
    """Źródła do uruchomienia: jawnie wskazane albo włączone w watchliście."""
    if only:
        unknown = [name for name in only if name not in SOURCES_BY_NAME]
        if unknown:
            raise WatchlistError(
                f"Nieznane źródła: {', '.join(unknown)}. Dostępne: {', '.join(SOURCES_BY_NAME)}"
            )
        return [SOURCES_BY_NAME[name]() for name in only]
    unknown = [name for name in watchlist.sources if name not in SOURCES_BY_NAME]
    if unknown:
        logger.warning("watchlist.yaml: nieznane źródła w sekcji 'sources': %s", ", ".join(unknown))
    return [
        source
        for source in build_sources()
        if watchlist.source_enabled(source.name, source.enabled_by_default)
    ]


def print_previews(report: RunReport) -> None:
    """Wypisuje wiadomości, które poszłyby na Telegram (bez znaczników HTML)."""
    if not report.previews:
        print("\nBrak nowych okazji do wysłania.")
        return
    for text in report.previews:
        plain = re.sub(r'<a href="([^"]+)">([^<]*)</a>', r"\2: \1", text)
        plain = re.sub(r"</?[a-z]+>", "", plain)
        for entity, char in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"')):
            plain = plain.replace(entity, char)
        print("\n" + "═" * 64 + "\n" + plain)
    print("═" * 64)


def main(argv: Optional[List[str]] = None) -> int:
    """Punkt wejścia CLI. Zwraca kod wyjścia procesu."""
    parser = argparse.ArgumentParser(
        prog="flight_scanner",
        description="Skaner tanich lotów: czartery, tanie linie, wyszukiwarki i blogi z okazjami.",
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Nie wysyłaj nic na Telegram i nie zapisuj stanu - wypisz wynik.")
    parser.add_argument("--sources", default="",
                        help="Lista źródeł po przecinku (domyślnie: włączone w watchliście).")
    parser.add_argument("--list-sources", action="store_true", help="Pokaż dostępne źródła.")
    parser.add_argument("--test-telegram", action="store_true",
                        help="Wyślij wiadomość testową i zakończ.")
    parser.add_argument("--watchlist", type=Path, default=None,
                        help="Ścieżka do pliku watchlisty (domyślnie watchlist.yaml).")
    parser.add_argument("--env-file", type=Path, default=None, help="Ścieżka do pliku .env.")
    parser.add_argument("--state-file", type=Path, default=None,
                        help="Plik stanu (domyślnie state/seen.json).")
    parser.add_argument("--site-dir", type=Path, default=None,
                        help="Katalog, do którego zapisać stronę z wynikami (index.html). "
                             "Można też ustawić zmienną SITE_DIR.")
    parser.add_argument("--workers", type=int, default=4,
                        help="Ile źródeł odpytywać równolegle (domyślnie 4; 1 = po kolei).")
    parser.add_argument("--verbose", "-v", action="store_true", help="Szczegółowe logi.")
    args = parser.parse_args(argv)

    if args.list_sources:
        for cls in SOURCES_BY_NAME.values():
            print(f"{cls.name:<12} {cls.label}")
        return 0

    try:
        settings = load_settings(env_file=args.env_file)
        setup_logging("DEBUG" if args.verbose else settings.log_level)
        watchlist = load_watchlist(args.watchlist)
        only = [name.strip().lower() for name in args.sources.split(",") if name.strip()]
        sources = select_sources(watchlist, only)
    except (ValueError, WatchlistError) as err:
        logging.basicConfig(level=logging.ERROR)
        logger.error("Błąd konfiguracji: %s", err)
        return 2

    notifier = build_notifier(settings)

    if args.test_telegram:
        if not notifier.is_configured():
            logger.error("Brak TELEGRAM_TOKEN / CHAT_ID w .env - nie mam dokąd wysłać.")
            return 2
        ok = notifier.send_message("✅ Skaner lotów: połączenie z Telegramem działa.")
        return 0 if ok else 1

    if not watchlist.destinations:
        logger.warning(
            "Watchlista nie ma żadnych kierunków - działa tylko radar dalekich okazji. "
            "Dodaj kierunki w watchlist.yaml."
        )
    if not notifier.is_configured() and not args.dry_run:
        logger.warning("Telegram nie jest skonfigurowany - przebieg zadziała jak --dry-run.")

    logger.info(
        "Start: %d kierunków, %d lotnisk wylotu, źródła: %s",
        len(watchlist.destinations), len(watchlist.all_origins),
        ", ".join(source.name for source in sources),
    )

    dry_run = args.dry_run or not notifier.is_configured()
    state_path = args.state_file or settings.state_file
    with HTTPFetcher(
        timeout=settings.request_timeout_seconds,
        max_retries=settings.max_retries,
        retry_backoff_factor=settings.retry_backoff_factor,
        min_interval_per_host=settings.min_request_interval,
    ) as fetcher:
        state = StateStore(state_path, price_drop_percent=watchlist.alerts.price_drop_percent)
        engine = ScanEngine(
            sources=sources,
            watchlist=watchlist,
            settings=settings,
            fetcher=fetcher,
            notifier=notifier,
            state=state,
            max_workers=args.workers,
        )
        report = engine.run(dry_run=dry_run)

    site_dir = args.site_dir or (Path(os.environ["SITE_DIR"]) if os.environ.get("SITE_DIR") else None)
    if site_dir is not None:
        try:
            labels = {name: cls.label for name, cls in SOURCES_BY_NAME.items()}
            write_site(site_dir, build_payload(report, watchlist, engine.today, source_labels=labels))
        except (OSError, ValueError) as err:      # strona to dodatek - nie psuje przebiegu
            logger.error("Nie udało się zapisać strony w %s: %s", site_dir, err)

    if dry_run:
        print_previews(report)
    return 0 if report.success else 1


if __name__ == "__main__":
    sys.exit(main())
