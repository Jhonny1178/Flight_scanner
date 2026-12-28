"""Itaka - bilety czarterowe w jedną i w dwie strony.

Itaka nie ma osobnego API: wyniki są wyrenderowane po stronie serwera w kodzie
strony (strumień ``self.__next_f.push`` Next.js). Strony ważą ok. 1 MB, więc
źródło pobiera ich tylko kilka: pierwszą bez filtra (żeby poznać listę kierunków),
a potem wyniki zawężone do kierunków dalekich i z watchlisty.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..core import geo
from ..core.models import Offer, OfferKind, SourceResult, TripType
from .base import FlightSource, ScanContext

logger = logging.getLogger(__name__)

URL = "https://www.itaka.pl/bilety-lotnicze/"
HEADERS = {"accept": "text/html", "accept-language": "pl-PL,pl;q=0.9"}
CHUNK_RE = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', re.DOTALL)
MAX_PAGES = 3


#: parametry linku rezerwacji, bez których strona nie wie, co pokazać;
#: reszta to filtry listy wyników, które tylko wydłużają adres
_BOOKING_KEEP = ("q", "adultsNumber", "tenant", "locale", "flightType")


def _short_booking_url(url: str) -> str:
    """Skraca link rezerwacji Itaki do niezbędnych parametrów."""
    if not url:
        return ""
    parts = urlsplit(url)
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k in _BOOKING_KEEP]
    if not any(k == "q" for k, _ in kept):
        return url
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), ""))


def decode_payload(page: str) -> str:
    """Skleja i odkodowuje kawałki strumienia Next.js w jeden tekst."""
    parts: List[str] = []
    for chunk in CHUNK_RE.findall(page):
        try:
            parts.append(json.loads('"' + chunk + '"'))
        except ValueError:
            continue
    return "".join(parts)


def _json_after(text: str, marker: str) -> Any:
    index = text.find(marker)
    if index < 0:
        return None
    start = index + len(marker) if not marker.startswith("{") else index
    try:
        return json.JSONDecoder().raw_decode(text[start:])[0]
    except ValueError:
        return None


def _price(raw: Any) -> Optional[float]:
    digits = re.sub(r"[^\d,.]", "", str(raw or "")).replace(",", ".")
    try:
        return float(digits) if digits else None
    except ValueError:
        return None


def _iso(raw: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(raw)[:10])
    except (TypeError, ValueError):
        return None


class ItakaSource(FlightSource):
    name = "itaka"
    label = "Itaka"

    def scan(self, ctx: ScanContext) -> SourceResult:
        result = SourceResult(source=self.name)
        trip_types = ctx.watchlist.search.trip_types()

        # pierwsza strona bez filtra: lista kierunków, które Itaka w ogóle sprzedaje
        first = self._fetch(ctx, trip_types[0], page=1, codes=[])
        if first is None:
            result.errors.append("strona wyników: brak odpowiedzi")
            return result
        payload, _, _ = first
        countries, codes, near_codes = self._interesting_codes(ctx, payload)
        if not codes and not near_codes:
            logger.info("[itaka] brak interesujących kierunków w ofercie.")
            return result

        # Dalekie i bliskie kierunki osobno: wyniki są sortowane od najtańszych,
        # więc w jednym zapytaniu tani Egipt wypchnąłby Zanzibar poza limit stron.
        for group in (codes, near_codes):
            if not group:
                continue
            for trip_type in trip_types:
                page = 1
                while page <= MAX_PAGES:
                    fetched = self._fetch(ctx, trip_type, page=page, codes=group)
                    if fetched is None:
                        result.errors.append(f"{trip_type.value}, strona {page}: brak odpowiedzi")
                        break
                    _, flights, pages = fetched
                    for item in flights:
                        offer = self._parse(item, countries)
                        if offer is not None:
                            result.offers.append(offer)
                    if page >= pages:
                        break
                    page += 1
        return result

    def _fetch(
        self, ctx: ScanContext, trip_type: TripType, page: int, codes: List[str]
    ) -> Optional[Tuple[str, List[Any], int]]:
        params: Dict[str, Any] = {
            "flightType": "oneWayTicket" if trip_type is TripType.ONE_WAY else "returnTicket",
            "participants[0][adults]": "1",
            "sortBy": "priceAsc",
            "page": str(page),
            "dateFrom": ctx.today.isoformat(),
            "dateTo": ctx.date_to.isoformat(),
        }
        if codes:
            params["arrivalRegion"] = ",".join(codes)
        html = ctx.fetcher.fetch_text(
            URL, params=params, headers=HEADERS,
            timeout=max(ctx.settings.request_timeout_seconds, 40), encoding="utf-8",
        )
        if html is None:
            return None
        payload = decode_payload(html)
        if not payload:
            logger.warning("[itaka] strona nie zawiera danych Next.js - zmienił się układ?")
            return None
        listing = _json_after(payload, '{"flightsList"')
        if not isinstance(listing, dict):
            return payload, [], 1
        flights = listing.get("flightsList")
        pages = listing.get("pagesCount")
        return (
            payload,
            flights if isinstance(flights, list) else [],
            int(pages) if isinstance(pages, int) else 1,
        )

    @staticmethod
    def _interesting_codes(
        ctx: ScanContext, payload: str
    ) -> Tuple[Dict[str, str], List[str], List[str]]:
        """Zwraca (kod -> kraj, kody dalekie lub z watchlisty, kody bliskie).

        Bliskie kierunki są zbierane tylko przy ``charter_radar.all_charters``.
        """
        entries = _json_after(payload, '"initialDestinationCodes":')
        countries: Dict[str, str] = {}
        codes: List[str] = []
        near_codes: List[str] = []
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title") or "")
            parent = str(entry.get("parent") or "")
            country = title if entry.get("isGroup") else parent
            for code in str(entry.get("id") or "").upper().split(","):
                code = code.strip()
                if len(code) != 3:
                    continue
                countries.setdefault(code, country)
                region = geo.region_of(code, title, country)
                watched = ctx.watchlist.find_destination(code)
                if code in codes or code in near_codes:
                    continue
                if watched is not None or region in geo.LONG_HAUL_REGIONS:
                    codes.append(code)
                elif ctx.watchlist.wants_charter_to(region):
                    near_codes.append(code)
        return countries, codes, near_codes

    def _parse(self, item: Any, countries: Dict[str, str]) -> Optional[Offer]:
        try:
            out = item["departureFlight"]
            origin = str(out["departure"]["airportCode"]).upper()
            destination = str(out["arrival"]["airportCode"]).upper()
            price = _price(item["pricePerPerson"])
            departure = _iso(out.get("dateIso") or out["departure"].get("dateIso"))
        except (KeyError, TypeError):
            return None
        if price is None or departure is None:
            return None
        if geo.airport_country(destination) == "Polska":
            return None  # odcinek powrotny do Polski

        back = item.get("returnFlight")
        return_date = _iso(back.get("dateIso")) if isinstance(back, dict) else None
        is_return = isinstance(back, dict) and return_date is not None

        duration = out.get("duration") if isinstance(out.get("duration"), dict) else {}
        hours = None
        try:
            hours = round(float(duration.get("hours", 0)) + float(duration.get("minutes", 0)) / 60, 1)
        except (TypeError, ValueError):
            pass

        carrier_info = out["departure"].get("flightCarrierInfo")
        carrier = str(carrier_info.get("name") or "") if isinstance(carrier_info, dict) else ""
        stops = out.get("numberOfStops")

        return Offer(
            source=self.name,
            kind=OfferKind.CHARTER,
            trip_type=TripType.ROUND_TRIP if is_return else TripType.ONE_WAY,
            origin=origin,
            destination=destination,
            price=price,
            currency="PLN",
            departure_date=departure,
            return_date=return_date,
            origin_name=geo.airport_city(origin) or str(out["departure"].get("city") or ""),
            destination_name=geo.airport_city(destination) or str(out["arrival"].get("city") or ""),
            destination_country=geo.airport_country(destination) or countries.get(destination, ""),
            duration_hours=hours or None,
            stops=stops if isinstance(stops, int) else 0,
            route_text=f"{origin} → {destination}",
            carriers=[carrier] if carrier and not carrier.startswith("$") else [],
            operator="Itaka",
            booking_url=_short_booking_url(str(item.get("url") or "")) or URL,
            note=str(out.get("flightNumber") or ""),
        )
