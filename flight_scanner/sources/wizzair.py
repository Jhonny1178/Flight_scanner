"""Wizz Air - najtańsze loty w jedną stronę z wyszukiwarki "dokądkolwiek".

Backend Wizza ma numer wersji w adresie (``be.wizzair.com/29.33.0/Api``),
który zmienia się co kilka tygodni - źródło odczytuje go przy każdym przebiegu
ze strony głównej. Jedno zapytanie na lotnisko wylotu zwraca najtańszy lot na
każdy kierunek w całym rozkładzie; okno dat filtrujemy sami.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, List, Optional

from ..core import geo
from ..core.models import Offer, OfferKind, SourceResult, TripType
from .base import FlightSource, ScanContext

logger = logging.getLogger(__name__)

HOME_URL = "https://www.wizzair.com/pl-pl"
VERSION_RE = re.compile(r"be\.wizzair\.com/(\d+\.\d+\.\d+)/Api")
# lotniska z naszej listy, z których Wizz realnie lata
WIZZ_BASES = {
    "WAW", "WMI", "KTW", "KRK", "GDN", "WRO", "POZ", "LUZ", "RZE", "SZZ", "SZY", "RDO",
    "BUD", "VIE", "PRG", "BER", "BTS", "VNO", "KUN", "RIX",
}


def _parse_dt(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value)[:19])
    except (TypeError, ValueError):
        return None


class WizzAirSource(FlightSource):
    name = "wizzair"
    label = "Wizz Air"

    def skip_reason(self, ctx: ScanContext) -> str:
        if not ctx.watchlist.search.one_way:
            return "źródło podaje tylko loty w jedną stronę"
        return ""

    def scan(self, ctx: ScanContext) -> SourceResult:
        result = SourceResult(source=self.name)

        page = ctx.fetcher.fetch_text(HOME_URL, timeout=max(ctx.settings.request_timeout_seconds, 40))
        match = VERSION_RE.search(page or "")
        if not match:
            result.errors.append("nie udało się ustalić wersji API (strona główna)")
            return result
        api = f"https://be.wizzair.com/{match.group(1)}/Api"

        for origin in ctx.watchlist.all_origins:
            if origin not in WIZZ_BASES:
                continue
            body = ctx.fetcher.fetch_json(
                f"{api}/search/SmartSearchCheapFlights",
                method="POST",
                json_data={
                    "arrivalStations": None,
                    "departureStations": [origin],
                    "tripDuration": "anytime",
                    "isReturnFlight": False,
                    "stdPlan": None,
                    "pax": 1,
                    "dateFilterType": "Flexible",
                    "departureDate": None,
                    "returnDate": None,
                },
                headers={"Content-Type": "application/json"},
            )
            if body is None:
                result.errors.append(f"{origin}: brak odpowiedzi")
                continue
            result.offers.extend(self._parse(ctx, body.get("items") or []))
        return result

    def _parse(self, ctx: ScanContext, items: List[Any]) -> List[Offer]:
        offers: List[Offer] = []
        for item in items:
            try:
                origin = str(item["departureStation"]).upper()
                destination = str(item["arrivalStation"]).upper()
                price_node = item["regularPrice"]
                price = float(price_node["amount"])
                currency = str(price_node.get("currencyCode") or item.get("currencyCode") or "PLN")
            except (KeyError, TypeError, ValueError):
                continue
            departure = _parse_dt(item.get("std"))
            if departure is None or price <= 0:
                continue
            if not ctx.date_from <= departure.date() <= ctx.date_to:
                continue

            minutes = item.get("flightDurationMinutes")
            offers.append(
                Offer(
                    source=self.name,
                    kind=OfferKind.LOWCOST,
                    trip_type=TripType.ONE_WAY,
                    origin=origin,
                    destination=destination,
                    price=price,
                    currency=currency.upper(),
                    departure_date=departure.date(),
                    origin_name=geo.airport_city(origin),
                    destination_name=geo.airport_city(destination),
                    destination_country=geo.airport_country(destination),
                    departure_time=departure,
                    duration_hours=round(float(minutes) / 60.0, 1) if minutes else None,
                    stops=0,
                    route_text=f"{origin} → {destination}",
                    carriers=["Wizz Air"],
                    operator="Wizz Air",
                    booking_url=(
                        "https://www.wizzair.com/pl-pl/booking/select-flight/"
                        f"{origin}/{destination}/{departure.date().isoformat()}/null/1/0/0/null"
                    ),
                )
            )
        return offers
