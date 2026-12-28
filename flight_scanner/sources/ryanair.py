"""Ryanair - najtańsze taryfy bezpośrednio z publicznego API wyszukiwarki taryf.

Jedno zapytanie na lotnisko wylotu zwraca najtańszy lot na każdy kierunek
w zadanym oknie dat. Ryanair nie lata daleko, więc źródło ma sens tylko wtedy,
gdy na watchliście jest kierunek w Europie albo w bliskim zasięgu.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set

from ..core import geo
from ..core.models import Offer, OfferKind, SourceResult, TripType
from .base import FlightSource, ScanContext

logger = logging.getLogger(__name__)

BASE = "https://www.ryanair.com/api/farfnd/v4"
SHORT_HAUL = {geo.EUROPE, geo.NEAR, ""}


def _parse_dt(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value)[:19])
    except (TypeError, ValueError):
        return None


def _booking_url(origin: str, destination: str, out: datetime, back: Optional[datetime]) -> str:
    url = (
        "https://www.ryanair.com/pl/pl/trip/flights/select?adults=1&teens=0&children=0&infants=0"
        f"&dateOut={out.date().isoformat()}&originIata={origin}&destinationIata={destination}"
    )
    if back:
        return url + f"&dateIn={back.date().isoformat()}&isReturn=true"
    return url + "&isReturn=false"


class RyanairSource(FlightSource):
    name = "ryanair"
    label = "Ryanair"
    needs_destinations = True

    def _targets(self, ctx: ScanContext) -> Set[str]:
        """Lotniska z watchlisty, na które Ryanair w ogóle mógłby latać."""
        return {
            code
            for dest in ctx.watchlist.destinations
            for code in dest.airports
            if geo.region_of(code) in SHORT_HAUL
        }

    def skip_reason(self, ctx: ScanContext) -> str:
        reason = super().skip_reason(ctx)
        if reason:
            return reason
        if not self._targets(ctx):
            return "brak kierunków w zasięgu Ryanaira (same dalekie trasy)"
        return ""

    def scan(self, ctx: ScanContext) -> SourceResult:
        result = SourceResult(source=self.name)
        targets = self._targets(ctx)
        prefs = ctx.watchlist.search
        common = {"currency": "PLN", "market": "pl-pl"}

        for origin in ctx.watchlist.all_origins:
            served: Optional[Set[str]] = None     # None = nie wiemy, dokąd lata z tego lotniska
            if prefs.one_way:
                body = ctx.fetcher.fetch_json(
                    f"{BASE}/oneWayFares",
                    params={
                        **common,
                        "limit": "200",
                        "departureAirportIataCode": origin,
                        "outboundDepartureDateFrom": ctx.date_from.isoformat(),
                        "outboundDepartureDateTo": ctx.date_to.isoformat(),
                    },
                )
                if body is None:
                    result.errors.append(f"{origin} w jedną stronę: brak odpowiedzi")
                else:
                    found = self._parse(body, targets)
                    result.offers.extend(found)
                    served = {offer.destination for offer in found}

            if not prefs.round_trip:
                continue
            # Zapytanie w dwie strony oddaje najwyżej 16 tras, więc pytamy o każdy
            # kierunek osobno - i tylko tam, gdzie Ryanair w ogóle lata z tego lotniska.
            for target in sorted(targets if served is None else targets & served):
                body = ctx.fetcher.fetch_json(
                    f"{BASE}/roundTripFares",
                    params={
                        **common,
                        "departureAirportIataCode": origin,
                        "arrivalAirportIataCode": target,
                        "outboundDepartureDateFrom": ctx.date_from.isoformat(),
                        "outboundDepartureDateTo": ctx.date_to.isoformat(),
                        "inboundDepartureDateFrom": (
                            ctx.date_from + timedelta(days=prefs.nights_min)
                        ).isoformat(),
                        "inboundDepartureDateTo": (
                            ctx.date_to + timedelta(days=prefs.nights_max)
                        ).isoformat(),
                        "durationFrom": str(prefs.nights_min),
                        "durationTo": str(prefs.nights_max),
                    },
                )
                if body is None:
                    result.errors.append(f"{origin}-{target} w dwie strony: brak odpowiedzi")
                else:
                    result.offers.extend(self._parse(body, targets))
        return result

    def _parse(self, body: Dict[str, Any], targets: Set[str]) -> List[Offer]:
        offers: List[Offer] = []
        for fare in body.get("fares") or []:
            try:
                outbound = fare["outbound"]
                origin = str(outbound["departureAirport"]["iataCode"]).upper()
                destination = str(outbound["arrivalAirport"]["iataCode"]).upper()
                if destination not in targets:
                    continue
                inbound = fare.get("inbound")
                price_node = (fare.get("summary") or {}).get("price") if inbound else None
                price_node = price_node or outbound["price"]
                price = float(price_node["value"])
                currency = str(price_node.get("currencyCode") or "PLN").upper()
            except (KeyError, TypeError, ValueError):
                continue

            departure = _parse_dt(outbound.get("departureDate"))
            if departure is None:
                continue
            arrival = _parse_dt(outbound.get("arrivalDate"))
            back = _parse_dt((inbound or {}).get("departureDate"))
            arrival_airport = outbound["arrivalAirport"]

            offers.append(
                Offer(
                    source=self.name,
                    kind=OfferKind.LOWCOST,
                    trip_type=TripType.ROUND_TRIP if inbound else TripType.ONE_WAY,
                    origin=origin,
                    destination=destination,
                    price=price,
                    currency=currency,
                    departure_date=departure.date(),
                    return_date=back.date() if back else None,
                    origin_name=geo.airport_city(origin)
                    or str((outbound["departureAirport"].get("city") or {}).get("name") or ""),
                    destination_name=geo.airport_city(destination)
                    or str((arrival_airport.get("city") or {}).get("name") or ""),
                    destination_country=str(arrival_airport.get("countryName") or ""),
                    departure_time=departure,
                    arrival_time=arrival,
                    stops=0,
                    route_text=f"{origin} → {destination}",
                    carriers=["Ryanair"],
                    operator="Ryanair",
                    booking_url=_booking_url(origin, destination, departure, back),
                    note=str(outbound.get("flightNumber") or ""),
                )
            )
        return offers
