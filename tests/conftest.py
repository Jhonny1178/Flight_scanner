"""Wspólne narzędzia testów: odtwarzanie nagranych odpowiedzi HTTP i fabryki obiektów."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from flight_scanner.config.settings import Settings
from flight_scanner.config.watchlist import Watchlist, parse_watchlist
from flight_scanner.core.models import Offer, OfferKind, TripType
from flight_scanner.sources.base import ScanContext

FIXTURES = Path(__file__).parent / "fixtures"

#: dzień, w którym nagrano fixtury - testy źródeł "żyją" w tej dacie
RECORDED_ON = date(2026, 12, 28)

#: parametry zapytania, które rozróżniają odpowiedzi tego samego adresu
_DISCRIMINATORS = ("oneWay", "flightType", "triptype", "market")


def request_key(kind: str, url: str, params: Any = None, body: Any = None) -> str:
    """Klucz, pod którym nagrana odpowiedź jest odnajdywana przy odtwarzaniu."""
    parts = [kind, url]
    if isinstance(params, dict):
        parts += [f"{name}={params[name]}" for name in _DISCRIMINATORS if name in params]
    if isinstance(body, dict) and isinstance(body.get("params"), dict):   # wywołanie MCP
        call = body["params"]
        arguments = call.get("arguments") or {}
        parts.append(str(call.get("name")))
        if any(str(name).startswith(("nights", "return", "inbound")) for name in arguments):
            parts.append("round_trip")
    return "|".join(parts)


class ReplayFetcher:
    """Udaje ``HTTPFetcher``: oddaje nagrane odpowiedzi zamiast łączyć się z siecią."""

    def __init__(self, calls: List[Dict[str, Any]]) -> None:
        self._by_key: Dict[str, List[Any]] = {}
        for call in calls:
            self._by_key.setdefault(call["key"], []).append(call["response"])
        self._cursor: Dict[str, int] = {}
        self.request_count = 0
        self.misses: List[str] = []

    def _next(self, kind: str, url: str, params: Any, body: Any) -> Any:
        self.request_count += 1
        key = request_key(kind, url, params, body)
        responses = self._by_key.get(key)
        if not responses:
            self.misses.append(key)
            return None
        index = min(self._cursor.get(key, 0), len(responses) - 1)   # po wyczerpaniu: ostatnia
        self._cursor[key] = index + 1
        return json.loads(json.dumps(responses[index]))             # kopia - źródło może ją zmieniać

    def fetch_json(self, url, method="GET", params=None, json_data=None, **kwargs):
        return self._next("json", url, params, json_data or kwargs.get("data"))

    def fetch_text(self, url, method="GET", params=None, json_data=None, **kwargs):
        return self._next("text", url, params, json_data or kwargs.get("data"))

    def clone(self) -> "ReplayFetcher":
        return self

    def close(self) -> None:
        pass

    def __enter__(self) -> "ReplayFetcher":
        return self

    def __exit__(self, *exc: Any) -> None:
        pass


def load_fixture(name: str) -> ReplayFetcher:
    """Wczytuje ``tests/fixtures/<name>.json`` jako odtwarzacz odpowiedzi."""
    calls = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return ReplayFetcher(calls)


#: watchlista, z którą nagrano fixtury
FIXTURE_WATCHLIST = {
    "origins": ["WAW", "KRK"],
    "nearby_origins": ["VIE"],
    "destinations": [
        {"name": "Tajlandia", "airports": ["BKK"], "one_way_max": 1500, "round_trip_max": 2800},
        {"name": "Zanzibar", "airports": ["ZNZ"], "one_way_max": 1500, "round_trip_max": 2800},
        {"name": "Barcelona", "airports": ["BCN"], "one_way_max": 300, "round_trip_max": 500},
    ],
    "search": {"days_to": 60, "window_days": 30},
}


@pytest.fixture
def watchlist() -> Watchlist:
    return parse_watchlist(FIXTURE_WATCHLIST)


@pytest.fixture
def settings() -> Settings:
    return Settings()


@pytest.fixture
def make_ctx(watchlist, settings):
    """Buduje kontekst skanu z odtwarzaczem nagranych odpowiedzi danego źródła."""

    def build(fixture: str, wl: Optional[Watchlist] = None) -> ScanContext:
        return ScanContext(
            watchlist=wl or watchlist,
            fetcher=load_fixture(fixture),
            settings=settings,
            today=RECORDED_ON,
        )

    return build


def make_offer(**overrides: Any) -> Offer:
    """Oferta z sensownymi wartościami domyślnymi - testy nadpisują tylko to, co istotne."""
    values: Dict[str, Any] = dict(
        source="test",
        kind=OfferKind.SCHEDULED,
        trip_type=TripType.ONE_WAY,
        origin="WAW",
        destination="BKK",
        price=1000.0,
        currency="PLN",
        departure_date=date(2027, 1, 20),
    )
    values.update(overrides)
    return Offer(**values)


class FakeConverter:
    """Przelicznik walut o stałych kursach (bez sieci)."""

    RATES = {"PLN": 1.0, "EUR": 4.0, "USD": 4.0}

    def to_pln(self, amount: float, currency: str) -> Optional[float]:
        rate = self.RATES.get((currency or "PLN").upper())
        return None if rate is None else round(float(amount) * rate, 2)
