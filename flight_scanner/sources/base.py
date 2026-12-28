"""Kontrakt dla źródeł danych.

Źródło dostaje ``ScanContext`` (watchlista, klient HTTP, ustawienia) i zwraca
``SourceResult`` z ofertami i/lub wpisami. Źródło nie filtruje po cenie i nie
wysyła powiadomień - tym zajmuje się pipeline. Wyjątki nie mogą wyciekać:
błąd jednego źródła nie może zatrzymać pozostałych (pilnuje tego ``run``).
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterator, List, Tuple

from ..config.settings import Settings
from ..config.watchlist import Watchlist
from ..core.fetcher import HTTPFetcher
from ..core.models import SourceResult

logger = logging.getLogger(__name__)


@dataclass
class ScanContext:
    """Wszystko, czego źródło potrzebuje do pracy."""

    watchlist: Watchlist
    fetcher: HTTPFetcher
    settings: Settings
    today: date = field(default_factory=date.today)

    @property
    def date_from(self) -> date:
        return self.today + timedelta(days=self.watchlist.search.days_from)

    @property
    def date_to(self) -> date:
        return self.today + timedelta(days=self.watchlist.search.days_to)

    def date_windows(self) -> Iterator[Tuple[date, date]]:
        """Dzieli okno wyszukiwania na kawałki po ``window_days`` dni."""
        step = max(1, self.watchlist.search.window_days)
        start = self.date_from
        while start <= self.date_to:
            end = min(start + timedelta(days=step - 1), self.date_to)
            yield start, end
            start = end + timedelta(days=1)


class FlightSource(ABC):
    """Bazowa klasa źródła."""

    #: klucz używany w ``watchlist.yaml -> sources`` i w ``--sources``
    name: str = ""
    #: nazwa pokazywana w logach i powiadomieniach
    label: str = ""
    #: czy źródło jest włączone, gdy watchlista go nie wymienia
    enabled_by_default: bool = True
    #: czy źródło potrzebuje listy kierunków (bez niej nie ma czego szukać)
    needs_destinations: bool = False

    def skip_reason(self, ctx: ScanContext) -> str:
        """Powód pominięcia źródła (pusty napis = źródło może działać)."""
        if self.needs_destinations and not ctx.watchlist.destinations:
            return "brak kierunków w watchliście"
        return ""

    @abstractmethod
    def scan(self, ctx: ScanContext) -> SourceResult:
        """Pobiera dane i zwraca znormalizowane oferty."""

    def run(self, ctx: ScanContext) -> SourceResult:
        """Bezpieczne wywołanie ``scan`` - nigdy nie rzuca wyjątku."""
        reason = self.skip_reason(ctx)
        if reason:
            logger.info("[%s] pomijam: %s", self.name, reason)
            return SourceResult(source=self.name, skipped_reason=reason)

        before = ctx.fetcher.request_count
        try:
            result = self.scan(ctx)
        except Exception as err:  # noqa: BLE001 - źródło nie może wywrócić całego skanu
            logger.exception("[%s] nieoczekiwany błąd źródła", self.name)
            result = SourceResult(source=self.name, errors=[f"{type(err).__name__}: {err}"])
        result.requests_made = ctx.fetcher.request_count - before
        logger.info(
            "[%s] ofert: %d, wpisów: %d, zapytań: %d%s",
            self.name,
            len(result.offers),
            len(result.posts),
            result.requests_made,
            f", błędy: {len(result.errors)}" if result.errors else "",
        )
        return result


def chunked(items: List[str], size: int) -> Iterator[List[str]]:
    for start in range(0, len(items), max(1, size)):
        yield items[start : start + size]
