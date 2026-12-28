"""Wspólny model danych dla wszystkich źródeł.

Każde źródło (Kiwi, Ryanair, Rainbow, feedy z okazjami...) zamienia swoją
odpowiedź na listę ``Offer`` albo ``DealPost``. Reszta pipeline'u (dopasowanie
do watchlisty, deduplikacja, Telegram) zna tylko te dwa typy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, List, Optional


class TripType(str, Enum):
    """Rodzaj podróży - po tym dzielone są powiadomienia."""

    ONE_WAY = "one_way"
    ROUND_TRIP = "round_trip"

    @property
    def label(self) -> str:
        return "w jedną stronę" if self is TripType.ONE_WAY else "w dwie strony"


class OfferKind(str, Enum):
    """Skąd pochodzi oferta - wpływa tylko na etykietę w powiadomieniu."""

    CHARTER = "charter"        # bilety czarterowe biur podróży
    LOWCOST = "lowcost"        # bezpośrednio z taniej linii (Ryanair, Wizz...)
    SCHEDULED = "scheduled"    # wyszukiwarki / agregatory (Kiwi, Google Flights...)


@dataclass
class Offer:
    """Jedna konkretna oferta przelotu z ceną."""

    source: str
    kind: OfferKind
    trip_type: TripType
    origin: str                      # kod IATA lotniska wylotu ("" gdy nieznany)
    destination: str                 # kod IATA lotniska docelowego ("" gdy nieznany)
    price: float                     # cena za 1 osobę w ``currency``
    currency: str = "PLN"
    departure_date: Optional[date] = None
    return_date: Optional[date] = None
    origin_name: str = ""
    destination_name: str = ""
    destination_country: str = ""
    departure_time: Optional[datetime] = None
    arrival_time: Optional[datetime] = None
    duration_hours: Optional[float] = None         # łączny czas podróży tam
    return_duration_hours: Optional[float] = None  # łączny czas podróży z powrotem
    stops: Optional[int] = None                    # liczba przesiadek tam
    route_text: str = ""             # np. "WAW → IST → DOH → BKK"
    carriers: List[str] = field(default_factory=list)
    operator: str = ""
    booking_url: str = ""
    note: str = ""                   # dodatkowa uwaga źródła (np. "cena z cache'u")
    extra: Dict[str, Any] = field(default_factory=dict)

    # --- pola uzupełniane przez pipeline ---
    price_pln: Optional[float] = None
    watch_name: str = ""             # nazwa dopasowanego kierunku / reguły
    price_cap_pln: Optional[float] = None
    region: str = ""
    badges: List[str] = field(default_factory=list)

    @property
    def effective_price(self) -> float:
        """Cena w PLN, jeśli już przeliczona, w przeciwnym razie cena surowa."""
        return self.price_pln if self.price_pln is not None else self.price

    @property
    def fingerprint(self) -> str:
        """Klucz deduplikacji niezależny od źródła: ta sama trasa i daty."""
        dep = self.departure_date.isoformat() if self.departure_date else "?"
        ret = self.return_date.isoformat() if self.return_date else "-"
        origin = self.origin or self.origin_name.lower() or "?"
        dest = self.destination or self.destination_name.lower() or "?"
        return f"{self.trip_type.value}|{origin}|{dest}|{dep}|{ret}"

    @property
    def nights(self) -> Optional[int]:
        if self.departure_date and self.return_date:
            return (self.return_date - self.departure_date).days
        return None


@dataclass
class TripCombo:
    """Podróż złożona z dwóch osobnych lotów w jedną stronę (tam i z powrotem).

    Powrót może być z innego miasta niż przylot ("open-jaw") - środek trasy
    podróżny organizuje sam.
    """

    watch_name: str
    outbound: Offer
    inbound: Offer
    total_pln: float
    cap_pln: float
    source: str = "combo"
    badges: List[str] = field(default_factory=list)

    @property
    def effective_price(self) -> float:
        return self.total_pln

    @property
    def fingerprint(self) -> str:
        return f"combo|{self.outbound.fingerprint}|{self.inbound.fingerprint}"

    @property
    def departure_date(self) -> Optional[date]:
        return self.outbound.departure_date

    @property
    def nights(self) -> Optional[int]:
        if self.outbound.departure_date and self.inbound.departure_date:
            return (self.inbound.departure_date - self.outbound.departure_date).days
        return None

    @property
    def open_jaw(self) -> bool:
        """Czy powrót jest z innego lotniska niż przylot."""
        return self.outbound.destination != self.inbound.origin


@dataclass
class DealPost:
    """Wpis z bloga/serwisu z okazjami lotniczymi (bez gwarancji ceny)."""

    source: str
    title: str
    url: str
    published: Optional[datetime] = None
    summary: str = ""
    price: Optional[float] = None
    currency: str = ""
    watch_name: str = ""
    trip_type: Optional[TripType] = None
    from_poland: bool = False

    @property
    def fingerprint(self) -> str:
        return f"post|{self.url}"


@dataclass
class SourceResult:
    """Wynik pracy jednego źródła w jednym przebiegu."""

    source: str
    offers: List[Offer] = field(default_factory=list)
    posts: List[DealPost] = field(default_factory=list)
    #: loty powrotne (z kierunku do domu) - surowiec do składania podróży z dwóch biletów
    returns: List[Offer] = field(default_factory=list)
    requests_made: int = 0
    errors: List[str] = field(default_factory=list)
    skipped_reason: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors and not self.skipped_reason
