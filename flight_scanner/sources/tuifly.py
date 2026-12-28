"""TUI fly (Holandia, Belgia, Niemcy) - wyprzedaż miejsc w samolotach czarterowych.

Publiczne API ofert lotów TUI (to samo, z którego korzysta widżet na tuifly.be)
zwraca najtańszy bilet w jedną stronę na każdy kierunek. Z Amsterdamu, Brukseli
i Düsseldorfu bywają tu bardzo tanie loty na Karaiby i do Afryki.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Dict, List, Optional

from ..core import geo
from ..core.models import Offer, OfferKind, SourceResult, TripType
from .base import FlightSource, ScanContext

logger = logging.getLogger(__name__)

API = "https://sdx7nmjqg7.execute-api.eu-central-1.amazonaws.com/prod/api/FlightOffers"
GERMAN_ORIGINS = ["DUS", "FRA", "MUC", "HAM", "BER", "HAJ", "STR", "LEJ", "DRS", "CGN", "NUE"]
# dalekie kierunki obsługiwane przez TUI fly (rynek niemiecki wymaga podania listy)
TUI_LONG_HAUL = [
    "PUJ", "CUN", "MBJ", "CUR", "BON", "AUA", "POP", "VRA", "SJO", "LIR", "BGI",
    "MRU", "ZNZ", "MBA", "SID", "BVC", "BJL", "DXB", "CMB", "MLE", "HKT", "BKK",
]


def _iso(raw: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(raw)[:10])
    except (TypeError, ValueError):
        return None


class TuiFlySource(FlightSource):
    name = "tuifly"
    label = "TUI fly (NL/BE/DE)"

    def skip_reason(self, ctx: ScanContext) -> str:
        if not ctx.watchlist.search.one_way:
            return "źródło podaje tylko loty w jedną stronę"
        return ""

    def scan(self, ctx: ScanContext) -> SourceResult:
        result = SourceResult(source=self.name)
        window = {"start": ctx.today.isoformat(), "end": ctx.date_to.isoformat()}

        # Holandia + Belgia: wyszukiwanie "dokądkolwiek"
        body = ctx.fetcher.fetch_json(
            API,
            params={
                "origin": "NL,BE",
                "currency": "EUR",
                "locale": "en-GB",
                "groupby": "Destination",
                "triptype": "oneway",
                "limit": "200",
                "theme": "tuifly",
                **window,
            },
        )
        if body is None:
            result.errors.append("rynek NL/BE: brak odpowiedzi")
        else:
            result.offers.extend(self._parse(body, market="BE"))

        # Niemcy: API wymaga jawnej listy lotnisk wylotu i kierunków
        destinations = list(TUI_LONG_HAUL)
        for dest in ctx.watchlist.destinations:
            for code in dest.airports:
                if code not in destinations:
                    destinations.append(code)
        body = ctx.fetcher.fetch_json(
            API,
            params={
                "market": "DE",
                "origin": ",".join(GERMAN_ORIGINS),
                "destination": ",".join(destinations),
                "currency": "EUR",
                "locale": "de-DE",
                "groupby": "Destination",
                "triptype": "oneway",
                "limit": "300",
                "theme": "tui-light",
                **window,
            },
        )
        if body is None:
            result.errors.append("rynek DE: brak odpowiedzi")
        else:
            result.offers.extend(self._parse(body, market="DE"))
        return result

    def _parse(self, body: Dict[str, Any], market: str) -> List[Offer]:
        offers: List[Offer] = []
        for item in body.get("flightOffers") or []:
            if not isinstance(item, dict) or item.get("isFallbackOffer"):
                continue
            try:
                origin = str(item["origin"]["code"]).upper()
                destination = str(item["dest"]["code"]).upper()
                price = float(item["price"])
            except (KeyError, TypeError, ValueError):
                continue
            departure = _iso(item.get("depDate"))
            if departure is None or price <= 0:
                continue

            if market == "DE":
                url = (
                    "https://www.tui.com/flug/flugauswahl/"
                    f"?origin={origin}&destination={destination}"
                    f"&depDate={departure.isoformat()}&adult=1&journeyType=ONEWAY"
                )
            else:
                url = (
                    "https://www.tuifly.be/en/last-minute/"
                    f"{item['origin'].get('slug') or origin.lower()}/"
                    f"{item['dest'].get('slug') or destination.lower()}"
                    f"?departure={departure.isoformat()}"
                )

            offers.append(
                Offer(
                    source=self.name,
                    kind=OfferKind.CHARTER,
                    trip_type=TripType.ONE_WAY,
                    origin=origin,
                    destination=destination,
                    price=price,
                    currency="EUR",
                    departure_date=departure,
                    origin_name=geo.airport_city(origin) or str(item["origin"].get("name") or ""),
                    destination_name=geo.airport_city(destination)
                    or str(item["dest"].get("name") or ""),
                    destination_country=geo.airport_country(destination),
                    stops=0,
                    route_text=f"{origin} → {destination}",
                    carriers=["TUI fly"],
                    operator="TUI fly",
                    booking_url=url,
                )
            )
        return offers
