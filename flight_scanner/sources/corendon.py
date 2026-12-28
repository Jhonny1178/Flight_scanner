"""Corendon Airlines - lista najniższych cen w jedną stronę.

Linia czarterowa latająca z Niemiec, Holandii, Belgii, Austrii i kilku polskich
lotnisk. Większość siatki to Turcja, Egipt i Kanary, ale z Düsseldorfu
i Amsterdamu lata też na Curaçao i Bonaire. Strona zwraca fragment HTML z kartami ofert.
"""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime
from typing import List, Optional
from urllib.parse import parse_qs

from ..core import geo
from ..core.models import Offer, OfferKind, SourceResult, TripType
from .base import FlightSource, ScanContext

logger = logging.getLogger(__name__)

URL = "https://www.corendonairlines.com/en/lowestprice/flight"
BOOKING = "https://www.corendonairlines.com/en/flight/list"
CARD_RE = re.compile(
    r'data-redirect="(?P<query>[^"]+)".*?card-price">\s*(?:<small>[^<]*</small>)?\s*(?P<price>[^<]+)',
    re.DOTALL,
)
MAX_PAGES = 4
PAGE_SIZE = 40
PRICE_ABOVE_149_EUR = 8   # maska "priceRange": tylko droższe (czyli dalsze) trasy


class CorendonSource(FlightSource):
    name = "corendon"
    label = "Corendon Airlines"

    def skip_reason(self, ctx: ScanContext) -> str:
        if not ctx.watchlist.search.one_way:
            return "źródło podaje tylko loty w jedną stronę"
        return ""

    def scan(self, ctx: ScanContext) -> SourceResult:
        result = SourceResult(source=self.name)
        for page in range(1, MAX_PAGES + 1):
            fragment = ctx.fetcher.fetch_text(
                URL,
                method="POST",
                data={
                    "pageNumber": str(page),
                    "pageSize": str(PAGE_SIZE),
                    "sortColumnName": "FromPrice",
                    "priceRange": str(PRICE_ABOVE_149_EUR),
                },
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "X-Requested-With": "XMLHttpRequest",
                },
                encoding="utf-8",
            )
            if fragment is None:
                result.errors.append(f"strona {page}: brak odpowiedzi")
                break
            result.offers.extend(self.parse_fragment(fragment))
            if 'data-has-more-pages="true"' not in fragment:
                break
        return result

    def parse_fragment(self, fragment: str) -> List[Offer]:
        offers: List[Offer] = []
        for card in CARD_RE.finditer(fragment):
            query = parse_qs(html.unescape(card.group("query")))
            origin = (query.get("Origin") or [""])[0].upper()
            destination = (query.get("Destination") or [""])[0].upper()
            price = self._price(card.group("price"))
            try:
                departure = datetime.strptime((query.get("Departure") or [""])[0], "%d.%m.%Y").date()
            except ValueError:
                continue
            if not origin or not destination or price is None:
                continue
            currency = (query.get("CurrencyCode") or ["EUR"])[0].upper()
            offers.append(
                Offer(
                    source=self.name,
                    kind=OfferKind.CHARTER,
                    trip_type=TripType.ONE_WAY,
                    origin=origin,
                    destination=destination,
                    price=price,
                    currency=currency,
                    departure_date=departure,
                    origin_name=geo.airport_city(origin),
                    destination_name=geo.airport_city(destination),
                    destination_country=geo.airport_country(destination),
                    stops=0,
                    route_text=f"{origin} → {destination}",
                    carriers=["Corendon"],
                    operator="Corendon Airlines",
                    booking_url=f"{BOOKING}?{html.unescape(card.group('query'))}",
                )
            )
        return offers

    @staticmethod
    def _price(raw: str) -> Optional[float]:
        digits = re.sub(r"[^\d.,]", "", html.unescape(raw or ""))
        if not digits:
            return None
        if "," in digits and "." in digits:
            digits = digits.replace(",", "")
        else:
            digits = digits.replace(",", ".")
        try:
            return float(digits)
        except ValueError:
            return None
