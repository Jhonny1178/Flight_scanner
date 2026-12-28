"""Air Arabia - tanie przeloty z Polski do Azji i Afryki przez Szardżę.

Linia lata z kilku polskich lotnisk do Szardży (SHJ) i sprzedaje na jednym
bilecie przesiadkowe połączenia dalej: Tajlandia, Sri Lanka, Nepal, Malediwy,
Malezja, Indie, Kenia... Publiczne API "best offers" strony airarabia.com
zwraca najtańsze ceny w jedną stronę na każdy dzień miesiąca.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Set

from ..core import geo
from ..core.models import Offer, OfferKind, SourceResult, TripType
from .base import FlightSource, ScanContext

logger = logging.getLogger(__name__)

BASE = "https://www.airarabia.com/api"
BOOKING_URL = "https://www.airarabia.com/pl"
MAX_MONTHS = 3          # ile kolejnych miesięcy sprawdzać na trasę
MAX_ROUTE_CALLS = 60    # bezpiecznik na liczbę zapytań w jednym przebiegu


def _parse_dt(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value)[:19])
    except (TypeError, ValueError):
        return None


class AirArabiaSource(FlightSource):
    name = "airarabia"
    label = "Air Arabia"

    def scan(self, ctx: ScanContext) -> SourceResult:
        result = SourceResult(source=self.name)
        months = self._months(ctx)

        # 1) Okazje "z Polski dokądkolwiek" - jedno zapytanie na miesiąc
        for month in months:
            body = ctx.fetcher.fetch_json(
                f"{BASE}/bestoffers/FeaturedOffers",
                params={
                    "currency": "PLN",
                    "includeTaxSurcharge": "true",
                    "countryCode": "PL",
                    "month": str(month),
                    "count": "20",
                },
            )
            if body is None:
                result.errors.append(f"FeaturedOffers miesiąc {month}: brak odpowiedzi")
                continue
            for group in body.get("BestOffersGroups") or []:
                result.offers.extend(self._parse_group(group))

        # 2) Kalendarz cen dla obserwowanych kierunków
        wanted: List[str] = []
        for dest in ctx.watchlist.destinations:
            if dest.one_way_max is None:
                continue
            for code in dest.airports:
                if code not in wanted:
                    wanted.append(code)
        if not wanted:
            return result

        network = self._network(ctx)
        if network is None:
            result.errors.append("lista lotnisk: brak odpowiedzi")
            return result
        polish = network.get("PL", set())
        all_airports = set().union(*network.values()) if network else set()
        origins = [code for code in ctx.watchlist.origins if code in polish]
        targets = [code for code in wanted if code in all_airports]
        if not origins or not targets:
            logger.info("[airarabia] żaden obserwowany kierunek nie jest w siatce linii.")
            return result

        calls = 0
        for target in targets:
            for origin in origins:
                for month in months:
                    if calls >= MAX_ROUTE_CALLS:
                        logger.warning("[airarabia] osiągnięto limit %d zapytań.", MAX_ROUTE_CALLS)
                        return result
                    calls += 1
                    body = ctx.fetcher.fetch_json(
                        f"{BASE}/bestoffers/list",
                        method="POST",
                        json_data={
                            "currency": "PLN",
                            "countryOfOrigin": "PL",
                            "originAirport": origin,
                            "destinationAirport": target,
                            "month": str(month),
                            "includeTax": True,
                            "bypassCmsFiltering": True,
                        },
                        headers={"Content-Type": "application/json"},
                    )
                    if body is None:
                        result.errors.append(f"{origin}-{target} miesiąc {month}: brak odpowiedzi")
                        continue
                    groups = body.get("BestOffersGroups") or []
                    if groups:
                        # grupa 0 zawiera cały miesiąc; kolejne to duplikaty pojedynczych dni
                        result.offers.extend(self._parse_group(groups[0]))
        return result

    @staticmethod
    def _months(ctx: ScanContext) -> List[int]:
        months: List[int] = []
        cursor = date(ctx.date_from.year, ctx.date_from.month, 1)
        while cursor <= ctx.date_to and len(months) < MAX_MONTHS:
            months.append(cursor.month)
            cursor = date(cursor.year + cursor.month // 12, cursor.month % 12 + 1, 1)
        return months

    @staticmethod
    def _network(ctx: ScanContext) -> Optional[Dict[str, Set[str]]]:
        body = ctx.fetcher.fetch_json(f"{BASE}/masterdata/GetCountryAndAirports")
        if body is None:
            return None
        network: Dict[str, Set[str]] = {}
        for country in body.get("results") or []:
            codes = {
                str(a.get("AirportCode", "")).upper()
                for a in country.get("Airports") or []
                if a.get("AirportCode")
            }
            network[str(country.get("CountryCode", "")).upper()] = codes
        return network

    def _parse_group(self, group: Any) -> List[Offer]:
        offers: List[Offer] = []
        if not isinstance(group, dict):
            return offers
        origin = str(group.get("OriginAirportCode") or "").upper()
        destination = str(group.get("DestinationAirportCode") or "").upper()
        if not origin or not destination:
            return offers

        for row in group.get("BestOffers") or []:
            try:
                total = float(row.get("Total") or 0)
            except (TypeError, ValueError):
                continue
            if total <= 0 or not row.get("FlightNumber"):
                continue  # wiersz-zaślepka dla dnia bez lotu
            departure = _parse_dt(row.get("DepartureDateTimeLocal"))
            if departure is None:
                continue

            segments = row.get("ObConnectingSegments") or []
            points = [origin]
            flights: List[str] = []
            arrival = _parse_dt(row.get("ArrivalDateTimeLocal"))
            for seg in segments:
                code = str((seg.get("Destination") or {}).get("airportcode") or "").upper()
                if code:
                    points.append(code)
                if seg.get("FlightNumber"):
                    flights.append(str(seg["FlightNumber"]))
                arrival = _parse_dt(seg.get("ArrivalDateTimeLocal")) or arrival
            if not segments:
                points.append(destination)
                flights.append(str(row["FlightNumber"]))

            offers.append(
                Offer(
                    source=self.name,
                    kind=OfferKind.LOWCOST,
                    trip_type=TripType.ONE_WAY,
                    origin=origin,
                    destination=destination,
                    price=total,
                    currency=str(row.get("CurrencyCode") or "PLN").upper(),
                    departure_date=departure.date(),
                    origin_name=geo.airport_city(origin) or str(group.get("OriginAirportName") or ""),
                    destination_name=geo.airport_city(destination)
                    or str(group.get("DestinationAirportName") or ""),
                    destination_country=geo.airport_country(destination),
                    departure_time=departure,
                    arrival_time=arrival,
                    stops=max(0, len(points) - 2),
                    route_text=" → ".join(points),
                    carriers=["Air Arabia"],
                    operator="Air Arabia",
                    booking_url=BOOKING_URL,
                    note="rezerwacja na airarabia.com - loty " + ", ".join(flights),
                )
            )
        return offers
