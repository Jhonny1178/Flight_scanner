"""Rainbow Tours (r.pl) - bilety czarterowe.

Dwa publiczne API tej samej strony:

* ``wyszukiwanie/v4.1/wyszukaj`` - lista "najtańszy lot na każdy kierunek".
  Daje ceny w dwie strony (bez dat powrotu) i adresy stron kierunków.
* ``destynacja/v4.1/wyszukaj-wylot`` - wszystkie pojedyncze loty w oknie dat,
  z lotniskiem wylotu, godzinami i przewoźnikiem. Stąd biorą się loty w jedną stronę.

API działa bez ciasteczek; ``dataUrodzenia`` to wiek fikcyjnego dorosłego pasażera.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from ..core import geo
from ..core.models import Offer, OfferKind, SourceResult, TripType
from .base import FlightSource, ScanContext, chunked

logger = logging.getLogger(__name__)

#: Rainbow wpisuje 9998/9999 zł tam, gdzie nie ma już miejsc - to nie jest cena
PLACEHOLDER_PRICE = 9990.0

SEARCH_BASE = "https://r.pl/api/czartery/wyszukiwanie/v4.1"
DETAIL_BASE = "https://r.pl/api/czartery/destynacja/v4.1"
SITE = "https://r.pl/bilety-czarterowe"
HEADERS = {"accept": "*/*", "x-source": "r.pl"}
IATA_PAIR = re.compile(r"\b([A-Z]{3})\s*-\s*([A-Z]{3})\b")
CODES_PER_CALL = 25


def _adult_birthdate(today: date) -> str:
    """Data urodzenia fikcyjnego 30-latka (API wymaga jej do wyceny)."""
    return date(today.year - 30, 1, 1).isoformat()


def _hours(raw: Any) -> Optional[float]:
    """'15:40' albo '10:5' -> godziny."""
    match = re.fullmatch(r"\s*(\d+):(\d+)\s*", str(raw or ""))
    if not match:
        return None
    return round(int(match.group(1)) + int(match.group(2)) / 60.0, 1)


class RainbowSource(FlightSource):
    name = "rainbow"
    label = "Rainbow"

    def scan(self, ctx: ScanContext) -> SourceResult:
        result = SourceResult(source=self.name)
        birth = _adult_birthdate(ctx.today)
        prefs = ctx.watchlist.search

        # adresy stron kierunków (kod lotniska -> /kraj/miasto) + awaryjne oferty one-way
        listing_one_way = self._listing(ctx, birth, one_way=True)
        slugs: Dict[str, str] = {}
        fallback: List[Offer] = []
        if listing_one_way is None:
            result.errors.append("lista kierunków (w jedną stronę): brak odpowiedzi")
        else:
            for item in listing_one_way:
                code = str(item.get("Klucz") or "").upper()
                country, city = item.get("PanstwoUrl"), item.get("NazwaUrl")
                if code and country and city:
                    slugs[code] = f"{SITE}/{str(country).strip('/')}/{str(city).strip('/')}"
                offer = self._listing_offer(item, TripType.ONE_WAY, slugs.get(code, SITE))
                if offer is not None:
                    fallback.append(offer)

        if prefs.round_trip:
            listing_round = self._listing(ctx, birth, one_way=False)
            if listing_round is None:
                result.errors.append("lista kierunków (w dwie strony): brak odpowiedzi")
            else:
                for item in listing_round:
                    code = str(item.get("Klucz") or "").upper()
                    offer = self._listing_offer(item, TripType.ROUND_TRIP, slugs.get(code, SITE))
                    if offer is not None:
                        result.offers.append(offer)

        if prefs.one_way:
            flights = self._all_flights(ctx, birth, slugs)
            if flights is None:
                result.errors.append("lista lotów: brak odpowiedzi - używam listy kierunków")
                result.offers.extend(fallback)
            else:
                result.offers.extend(flights)
        return result

    # ------------------------------------------------------------ lista kierunków
    def _listing(self, ctx: ScanContext, birth: str, one_way: bool) -> Optional[List[Any]]:
        body = ctx.fetcher.fetch_json(
            f"{SEARCH_BASE}/wyszukaj",
            params={
                "oneWay": "true" if one_way else "false",
                "dataUrodzenia": birth,
                "sortowanie": "cena",
            },
            headers=HEADERS,
            send_cookies=False,
        )
        if body is None:
            return None
        items = body.get("Destynacje")
        return items if isinstance(items, list) else []

    def _listing_offer(self, item: Any, trip_type: TripType, url: str) -> Optional[Offer]:
        if not isinstance(item, dict):
            return None
        try:
            price = float(item["Cena"])
            departure = date.fromisoformat(str(item["TerminWyjazdu"])[:10])
        except (KeyError, TypeError, ValueError):
            return None
        if price <= 0 or price >= PLACEHOLDER_PRICE:
            return None

        data_layer = item.get("DataLayer") if isinstance(item.get("DataLayer"), dict) else {}
        destination = str(item.get("Klucz") or "").upper()
        origin = ""
        pair = IATA_PAIR.search(str(data_layer.get("name") or ""))
        if pair:
            origin, destination = pair.group(1), pair.group(2)
        if str(item.get("Panstwo") or "") == "Polska":
            return None  # powrotny odcinek do Polski, nie wylot

        brand = str(data_layer.get("brand") or "").strip()
        return Offer(
            source=self.name,
            kind=OfferKind.CHARTER,
            trip_type=trip_type,
            origin=origin,
            destination=destination,
            price=price,
            currency="PLN",
            departure_date=departure,
            origin_name=geo.airport_city(origin),
            destination_name=str(item.get("Nazwa") or geo.airport_city(destination)),
            destination_country=str(item.get("Panstwo") or ""),
            stops=0,
            route_text=f"{origin} → {destination}" if origin else "",
            carriers=[brand] if brand else [],
            operator="Rainbow",
            booking_url=url,
            note="cena od, termin powrotu do wyboru na stronie"
            if trip_type is TripType.ROUND_TRIP
            else "",
        )

    # ---------------------------------------------------------------- lista lotów
    def _wanted_codes(self, ctx: ScanContext) -> Optional[List[Tuple[str, str, str]]]:
        """(kod, miasto, kraj) kierunków wartych sprawdzenia: dalekie, z watchlisty,
        a przy ``charter_radar.all_charters`` - wszystkie."""
        body = ctx.fetcher.fetch_json(
            f"{SEARCH_BASE}/filtry/lokalizacje",
            params={"czyDokad": "true"},
            headers=HEADERS,
            send_cookies=False,
        )
        if body is None:
            return None
        wanted: List[Tuple[str, str, str]] = []
        for country in body.get("results") or []:
            country_name = str(country.get("Nazwa") or "")
            for city in country.get("Miasta") or []:
                code = str(city.get("Klucz") or "").upper()
                city_name = str(city.get("Nazwa") or "")
                if len(code) != 3 or country_name == "Polska":
                    continue    # "Polska" na liście kierunków to odcinki powrotne
                region = geo.region_of(code, city_name, country_name)
                watched = ctx.watchlist.find_destination(code, city_name, country_name)
                if watched is not None or ctx.watchlist.wants_charter_to(region):
                    wanted.append((code, city_name, country_name))
        return wanted

    def _all_flights(
        self, ctx: ScanContext, birth: str, slugs: Dict[str, str]
    ) -> Optional[List[Offer]]:
        wanted = self._wanted_codes(ctx)
        if wanted is None:
            return None
        if not wanted:
            return []
        names = {code: (city, country) for code, city, country in wanted}

        horizon = max(ctx.watchlist.search.days_to, ctx.watchlist.charter_radar.max_days_ahead)
        date_max = ctx.today + timedelta(days=horizon)
        offers: List[Offer] = []
        got_any_response = False

        for codes in chunked([code for code, _, _ in wanted], CODES_PER_CALL):
            body = ctx.fetcher.fetch_json(
                f"{DETAIL_BASE}/wyszukaj-wylot",
                params={
                    "dataUrodzenia": birth,
                    "iataDokad": codes,
                    "dataMin": ctx.today.isoformat(),
                    "dataMax": date_max.isoformat(),
                    "oneWay": "true",
                },
                headers=HEADERS,
                send_cookies=False,
                timeout=max(ctx.settings.request_timeout_seconds, 40),
            )
            if body is None:
                continue
            got_any_response = True
            for day in body.get("results") or []:
                for ticket in (day or {}).get("Bilety") or []:
                    offer = self._flight_offer(day, ticket, names, slugs)
                    if offer is not None:
                        offers.append(offer)
        return offers if got_any_response else None

    def _flight_offer(
        self,
        day: Dict[str, Any],
        ticket: Dict[str, Any],
        names: Dict[str, Tuple[str, str]],
        slugs: Dict[str, str],
    ) -> Optional[Offer]:
        try:
            departure_day = date.fromisoformat(str(day["Data"])[:10])
            price = float(ticket.get("CenaRazem") or ticket["Cena"])
            leave, arrive = ticket["Wylot"], ticket["Przylot"]
            origin = str(leave["Iata"]).upper()
            destination = str(arrive["Iata"]).upper()
        except (KeyError, TypeError, ValueError):
            return None
        if price <= 0 or price >= PLACEHOLDER_PRICE:
            return None

        departure_time = None
        try:
            hour, minute = str(leave.get("Godzina") or "").split(":")
            departure_time = datetime(
                departure_day.year, departure_day.month, departure_day.day, int(hour), int(minute)
            )
        except ValueError:
            pass

        city, country = names.get(destination, ("", ""))
        carrier = str(ticket.get("NazwaPrzewoznika") or "").strip()
        url = slugs.get(destination, SITE)
        if url != SITE:
            url += f"?oneWay=true&skad={origin}&data={departure_day.isoformat()}"

        return Offer(
            source=self.name,
            kind=OfferKind.CHARTER,
            trip_type=TripType.ONE_WAY,
            origin=origin,
            destination=destination,
            price=price,
            currency="PLN",
            departure_date=departure_day,
            origin_name=geo.airport_city(origin) or str(leave.get("Przystanek") or ""),
            destination_name=str(arrive.get("Przystanek") or city or geo.airport_city(destination)),
            destination_country=str(arrive.get("Panstwo") or country),
            departure_time=departure_time,
            duration_hours=_hours(ticket.get("CzasLotu")),
            stops=0,
            route_text=f"{origin} → {destination}",
            carriers=[carrier] if carrier else [],
            operator="Rainbow",
            booking_url=url,
            note=str(ticket.get("NumerLotu") or ""),
        )
