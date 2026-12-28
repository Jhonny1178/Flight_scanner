"""TUI Poland - bilety czarterowe (tylko w dwie strony).

TUI nie sprzedaje pojedynczych odcinków: każda oferta to przelot tam i z powrotem.
Najpierw pobierane jest zestawienie "najtaniej na kierunek", a szczegółowe loty
tylko dla kierunków, które nas interesują (dalekie albo z watchlisty).
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime
from typing import Any, List, Optional

from ..core import geo
from ..core.models import Offer, OfferKind, SourceResult, TripType
from .base import FlightSource, ScanContext

logger = logging.getLogger(__name__)

BASE = "https://www.tui.pl/api/www"
HEADERS = {"content-type": "application/json", "accept": "application/json"}
PAGE_SIZE = 100
MAX_PAGES = 5


def _date(raw: Any) -> Optional[date]:
    try:
        return datetime.strptime(str(raw), "%d.%m.%Y").date()
    except (TypeError, ValueError):
        return None


def _price(raw: Any) -> Optional[float]:
    digits = re.sub(r"[^\d,.]", "", str(raw or "")).replace(",", ".")
    try:
        return float(digits) if digits else None
    except ValueError:
        return None


class TuiSource(FlightSource):
    name = "tui"
    label = "TUI"

    def skip_reason(self, ctx: ScanContext) -> str:
        if not ctx.watchlist.search.round_trip:
            return "TUI sprzedaje tylko bilety w dwie strony, a te są wyłączone"
        return ""

    def scan(self, ctx: ScanContext) -> SourceResult:
        result = SourceResult(source=self.name)
        prefs = ctx.watchlist.search
        date_from = ctx.today.strftime("%d.%m.%Y")
        date_to = ctx.date_to.strftime("%d.%m.%Y")

        summary = ctx.fetcher.fetch_json(
            f"{BASE}/multiCharters",
            method="POST",
            json_data={
                "adultsCt": 1,
                "arrivalAirportCodes": [],
                "childrenBirthDates": [],
                "dateFrom": date_from,
                "dateTo": date_to,
                "departureAirportCodes": [],
                "duration": f"{prefs.nights_min}-{prefs.nights_max}",
            },
            headers=HEADERS,
        )
        if summary is None:
            result.errors.append("zestawienie kierunków: brak odpowiedzi")
            return result

        codes: List[str] = []
        near_codes: List[str] = []
        for row in summary.get("results") or []:
            code = str(row.get("airportCode") or "").upper()
            if len(code) != 3 or code in codes or code in near_codes:
                continue
            region = geo.region_of(code, str(row.get("destinationName") or ""),
                                   str(row.get("countryName") or ""))
            watched = ctx.watchlist.find_destination(code)
            if watched is not None or region in geo.LONG_HAUL_REGIONS:
                codes.append(code)
            elif ctx.watchlist.wants_charter_to(region):
                near_codes.append(code)

        # Dalekie i bliskie kierunki osobno: wyniki są sortowane od najtańszych,
        # więc w jednym zapytaniu tani Egipt wypchnąłby Zanzibar poza limit stron.
        for group in (codes, near_codes):
            if group:
                self._fetch_group(ctx, group, date_from, date_to, result)
        return result

    def _fetch_group(
        self, ctx: ScanContext, codes: List[str], date_from: str, date_to: str,
        result: SourceResult,
    ) -> None:
        prefs = ctx.watchlist.search
        page = 0
        while page < MAX_PAGES:
            body = ctx.fetcher.fetch_json(
                f"{BASE}/search/offers/charter",
                method="POST",
                json_data={
                    "offerType": "CHARTER",
                    "childrenBirthdays": [],
                    "departuresCodes": [],
                    "destinationsCodes": [f"{code}_CTR" for code in codes],
                    "numberOfAdults": 1,
                    "departureDateFrom": date_from,
                    "departureDateTo": date_to,
                    "durationFrom": prefs.nights_min,
                    "durationTo": prefs.nights_max,
                    "site": "wyszukiwarka-lotow",
                    "metaData": {"page": page, "pageSize": PAGE_SIZE, "sorting": "price"},
                    "filters": [],
                },
                headers=HEADERS,
            )
            if body is None:
                result.errors.append(f"lista lotów, strona {page + 1}: brak odpowiedzi")
                break
            for item in body.get("offers") or []:
                offer = self._parse(item)
                if offer is not None:
                    result.offers.append(offer)
            pages = (body.get("pagination") or {}).get("pagesCount") or 1
            page += 1
            if page >= int(pages):
                break

    def _parse(self, item: Any) -> Optional[Offer]:
        try:
            out = item["departureFlight"]
            back = item["returnFlight"]
            origin = str(out["departure"]["airportCode"]).upper()
            destination = str(out["arrival"]["airportCode"]).upper()
            price = _price(item["price"]["discountPerPersonPrice"])
            departure = _date(out["departure"]["date"])
            return_date = _date(back["departure"]["date"])
        except (KeyError, TypeError):
            return None
        if price is None or departure is None or return_date is None:
            return None

        carrier = str(out.get("carrierName") or "").strip()
        flight_no = f"{out.get('airLineCode') or ''}{out.get('flightNumber') or ''}"
        return Offer(
            source=self.name,
            kind=OfferKind.CHARTER,
            trip_type=TripType.ROUND_TRIP,
            origin=origin,
            destination=destination,
            price=price,
            currency="PLN",
            departure_date=departure,
            return_date=return_date,
            origin_name=geo.airport_city(origin) or str(out["departure"].get("airportName") or ""),
            destination_name=geo.airport_city(destination)
            or str(out["arrival"].get("airportName") or ""),
            destination_country=geo.airport_country(destination),
            stops=0,
            route_text=f"{origin} → {destination}",
            carriers=[carrier] if carrier else [],
            operator="TUI",
            booking_url=str(item.get("checkoutUrl") or "https://www.tui.pl/tanie-bilety-lotnicze"),
            note=f"{flight_no}, bagaż rejestrowany dodatkowo płatny".strip(", "),
        )
