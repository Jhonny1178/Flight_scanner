"""Skiplagged - druga wyszukiwarka tras łączonych (oficjalny publiczny serwer MCP).

Skiplagged skleja bilety różnych linii ("virtual interlining") i często znajduje
długie, bardzo tanie połączenia, których nie pokazują inne wyszukiwarki.
Wyszukiwanie działa na pojedynczą datę, więc źródło robi to dwuetapowo:

1. kalendarz najniższych cen (ok. 60 dni na zapytanie) wskazuje najtańsze dni,
2. dla 2 najtańszych dni wykonywane jest prawdziwe wyszukiwanie z potwierdzoną ceną.

Źródło obsługuje tylko loty w jedną stronę; ceny w PLN są przeliczane przez
Skiplagged z USD, więc mogą się różnić o kilka złotych od ceny końcowej.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from ..core import geo
from ..core.models import Offer, OfferKind, SourceResult, TripType
from .base import FlightSource, ScanContext

logger = logging.getLogger(__name__)

MCP_URL = "https://mcp.skiplagged.com/mcp"
CALENDAR_ORIGINS = 3      # z ilu lotnisk sprawdzać kalendarz dla jednego kierunku
CONFIRM_DATES = 2         # ile najtańszych dni potwierdzać pełnym wyszukiwaniem
MAX_CALLS = 45            # bezpiecznik na jeden przebieg
CALENDAR_SPAN_DAYS = 60   # ile dni pokrywa jedno zapytanie o kalendarz


#: Skiplagged myli kilka kodów linii - poprawiamy znane przypadki
CARRIER_FIXES = {"Spirit of Manila Airlines": "Air Cairo"}


BUSY_RETRY_SECONDS = 6.0
BUSY_ATTEMPTS = 3


def _route_from_deeplink(deep_link: str) -> List[str]:
    """Wyciąga lotniska przesiadkowe z linku rezerwacyjnego (pole ``trip`` to JSON z odcinkami)."""
    try:
        trip = parse_qs(urlsplit(deep_link).query).get("trip", [""])[0]
        legs = json.loads(trip.partition("|")[2]).get("legs") or []
        route: List[str] = []
        for leg in legs:
            start, end = str(leg[1]).upper(), str(leg[3]).upper()
            if not route:
                route.append(start)
            elif route[-1] != start:
                route.append(start)      # zmiana lotniska w tym samym mieście
            route.append(end)
        return route if len(route) >= 2 else []
    except (ValueError, IndexError, TypeError, AttributeError):
        return []


def _duration_hours(text: Any) -> Optional[float]:
    match = re.fullmatch(r"\s*(?:(\d+)h)?\s*(?:(\d+)m)?\s*", str(text or ""))
    if not match or not (match.group(1) or match.group(2)):
        return None
    return round(int(match.group(1) or 0) + int(match.group(2) or 0) / 60.0, 1)


def _parse_dt(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


class SkiplaggedSource(FlightSource):
    name = "skiplagged"
    label = "Skiplagged"
    needs_destinations = True

    def __init__(self) -> None:
        self._calls = 0

    def skip_reason(self, ctx: ScanContext) -> str:
        reason = super().skip_reason(ctx)
        if reason:
            return reason
        if not ctx.watchlist.search.one_way:
            return "źródło podaje tylko loty w jedną stronę"
        return ""

    # ------------------------------------------------------------------ scan
    def scan(self, ctx: ScanContext) -> SourceResult:
        result = SourceResult(source=self.name)
        self._calls = 0
        wl = ctx.watchlist
        origins = self._distinct_city_origins(wl.all_origins)[:CALENDAR_ORIGINS]

        for dest in wl.destinations:
            if dest.one_way_max is None:
                continue
            target = dest.airports[0]

            # 1) kalendarz: najtańsze dni z kilku lotnisk
            candidates: List[Tuple[float, date]] = []
            for origin in origins:
                for center in self._calendar_centers(ctx):
                    if self._calls >= MAX_CALLS:
                        break
                    content = self._call(ctx, "sk_flex_departure_calendar", {
                        "origin": origin,
                        "destination": target,
                        "departureDate": center.isoformat(),
                        "currency": "PLN",
                        "sort": "price",
                    })
                    if content is None:
                        result.errors.append(f"kalendarz {origin}-{target}: brak odpowiedzi")
                        continue
                    for point in (content.get("chart") or {}).get("points") or []:
                        try:
                            day = date.fromisoformat(str(point["departure"])[:10])
                            price = float(point["price"])
                        except (KeyError, TypeError, ValueError):
                            continue
                        if ctx.date_from <= day <= ctx.date_to and price > 0:
                            candidates.append((price, day))

            # 2) potwierdzenie: pełne wyszukiwanie dla najtańszych dni
            best_days: List[date] = []
            for _, day in sorted(candidates):
                if day not in best_days:
                    best_days.append(day)
                if len(best_days) >= CONFIRM_DATES:
                    break
            for day in best_days:
                if self._calls >= MAX_CALLS:
                    logger.warning("[skiplagged] osiągnięto limit %d zapytań.", MAX_CALLS)
                    return result
                arguments: Dict[str, Any] = {
                    "origin": origins[0],
                    "destination": target,
                    "departureDate": day.isoformat(),
                    "currency": "PLN",
                    "sort": "price",
                    "limit": 10,
                    "includeHiddenCity": False,
                    "includeVirtualInterlining": True,
                    "maxStops": "many",
                }
                if origins[1:]:
                    arguments["additionalOrigins"] = origins[1:3]
                if dest.airports[1:]:
                    arguments["additionalDestinations"] = dest.airports[1:3]
                content = self._call(ctx, "sk_flights_search", arguments)
                if content is None:
                    result.errors.append(f"wyszukiwanie {target} {day:%d.%m}: brak odpowiedzi")
                    continue
                for card in content.get("flights") or []:
                    offer = self._parse(card)
                    if offer is not None:
                        result.offers.append(offer)
        return result

    @staticmethod
    def _distinct_city_origins(origins: List[str]) -> List[str]:
        """Jedno lotnisko na miasto (WAW i WMI to dla wyszukiwarki ta sama Warszawa)."""
        seen: List[str] = []
        picked: List[str] = []
        for code in origins:
            city = (geo.airport_city(code) or code).split("-")[0]
            if city not in seen:
                seen.append(city)
                picked.append(code)
        return picked

    @staticmethod
    def _calendar_centers(ctx: ScanContext) -> List[date]:
        centers: List[date] = []
        cursor = ctx.date_from + timedelta(days=CALENDAR_SPAN_DAYS // 2)
        while cursor - timedelta(days=CALENDAR_SPAN_DAYS // 2) <= ctx.date_to and len(centers) < 2:
            centers.append(min(cursor, ctx.date_to))
            cursor += timedelta(days=CALENDAR_SPAN_DAYS)
        return centers

    # ------------------------------------------------------------------- MCP
    def _call(self, ctx: ScanContext, tool: str, arguments: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Wywołuje narzędzie MCP; gdy serwer odpowiada "busy", czeka i ponawia."""
        for attempt in range(BUSY_ATTEMPTS):
            content, wait = self._call_once(ctx, tool, arguments)
            if content is not None or wait is None:
                return content
            if attempt < BUSY_ATTEMPTS - 1:
                time.sleep(wait)
        return None

    def _call_once(
        self, ctx: ScanContext, tool: str, arguments: Dict[str, Any]
    ) -> Tuple[Optional[Dict[str, Any]], Optional[float]]:
        """Zwraca (wynik, ile sekund odczekać) - drugie pole jest ustawione, gdy serwer jest zajęty."""
        self._calls += 1
        text = ctx.fetcher.fetch_text(
            MCP_URL,
            method="POST",
            json_data={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            },
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            timeout=max(ctx.settings.request_timeout_seconds, 60),
            encoding="utf-8",
        )
        if text is None:
            return None, None
        raw = text.strip()
        data_lines = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
        if data_lines:
            raw = data_lines[-1]
        try:
            envelope = json.loads(raw)
        except ValueError:
            logger.warning("[skiplagged] nieczytelna odpowiedź: %s", raw[:200])
            return None, None
        result = envelope.get("result") if isinstance(envelope, dict) else None
        if not isinstance(result, dict) or result.get("isError"):
            message = str(envelope)
            if "busy" in message.lower():
                hint = re.search(r"in (\d+) seconds?", message)
                wait = min(float(hint.group(1)) if hint else BUSY_RETRY_SECONDS, 15.0) + 1.0
                logger.debug("[skiplagged] serwer zajęty, ponawiam za %.0f s", wait)
                return None, wait
            logger.warning("[skiplagged] błąd narzędzia %s: %s", tool, message[:200])
            return None, None
        content = result.get("structuredContent")
        return (content if isinstance(content, dict) else None), None

    def _parse(self, card: Any) -> Optional[Offer]:
        try:
            origin = str(card["departure"]["airport"]).upper()
            destination = str(card["arrival"]["airport"]).upper()
            price = float(card["price"]["amount"])
            currency = str(card["price"].get("currency") or "PLN").upper()
            departure = _parse_dt(card["departure"]["dateTime"])
        except (KeyError, TypeError, ValueError):
            return None
        if departure is None or price <= 0:
            return None
        attributes = [str(a) for a in card.get("attributes") or []]
        if any("hidden" in a for a in attributes):
            return None  # "hidden city" to nie jest prawdziwy bilet do celu

        # numery lotów są zaszyte w id: "...-trip=W41445-HU7992-HU423"
        flights = str(card.get("id") or "").partition("trip=")[2].split("-")
        carriers = [c.strip() for c in str(card.get("airlines") or "").split(",") if c.strip()]
        carriers = [CARRIER_FIXES.get(c, c) for c in carriers]
        stops = card.get("layovers")
        route = _route_from_deeplink(str(card.get("deepLink") or "")) or [origin, destination]

        return Offer(
            source=self.name,
            kind=OfferKind.SCHEDULED,
            trip_type=TripType.ONE_WAY,
            origin=origin,
            destination=destination,
            price=price,
            currency=currency,
            departure_date=departure.date(),
            origin_name=geo.airport_city(origin),
            destination_name=geo.airport_city(destination),
            destination_country=geo.airport_country(destination),
            departure_time=departure,
            arrival_time=_parse_dt(card["arrival"].get("dateTime")),
            duration_hours=_duration_hours(card.get("duration")),
            stops=stops if isinstance(stops, int) else None,
            route_text=" → ".join(route),
            carriers=carriers,
            operator="Skiplagged",
            booking_url=(
                f"https://skiplagged.com/flights/{origin}/{destination}/"
                f"{departure.date().isoformat()}"
            ),
            note="loty " + ", ".join(f for f in flights if f) if flights and flights[0] else "",
            extra={"self_transfer": "virtual-interline" in attributes},
        )
