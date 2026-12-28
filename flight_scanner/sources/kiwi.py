"""Kiwi.com - wyszukiwarka z lotami łączonymi i self-transferem.

Główna ścieżka to oficjalny, publiczny serwer MCP Kiwi (``https://mcp.kiwi.com/``):
bezstanowy POST JSON-RPC, bez klucza. Zwraca 15 najtańszych tras na zapytanie,
dlatego okno dat dzielone jest na kawałki. Gdy serwer MCP nie odpowiada,
źródło przełącza się na wewnętrzne API GraphQL strony kiwi.com.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from ..core import geo
from ..core.models import Offer, OfferKind, SourceResult, TripType
from .base import FlightSource, ScanContext

logger = logging.getLogger(__name__)

MCP_URL = "https://mcp.kiwi.com/"
GRAPHQL_URL = "https://api.skypicker.com/umbrella/v2/graphql"

_SEGMENT_FIELDS = (
    "duration sectorSegments { guarantee segment { "
    "source { localTime station { code city { name } } } "
    "destination { localTime station { code city { name } } } "
    "duration code carrier { code name } } layover { duration } }"
)
GQL_ONE_WAY = (
    "query SearchOneWayItinerariesQuery($search: SearchOnewayInput, "
    "$filter: ItinerariesFilterInput, $options: ItinerariesOptionsInput) { "
    "onewayItineraries(search: $search, filter: $filter, options: $options) { __typename "
    "... on AppError { error: message } ... on Itineraries { itineraries { __typename "
    "... on ItineraryOneWay { id price { amount } duration sector { " + _SEGMENT_FIELDS + " } } } } } }"
)
GQL_RETURN = (
    "query SearchReturnItinerariesQuery($search: SearchReturnInput, "
    "$filter: ItinerariesFilterInput, $options: ItinerariesOptionsInput) { "
    "returnItineraries(search: $search, filter: $filter, options: $options) { __typename "
    "... on AppError { error: message } ... on Itineraries { itineraries { __typename "
    "... on ItineraryReturn { id price { amount } duration outbound { " + _SEGMENT_FIELDS + " } "
    "inbound { " + _SEGMENT_FIELDS + " } } } } } }"
)


def _parse_dt(value: Any) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value[:19])
    except ValueError:
        return None


def _route_text(points: List[List[str]]) -> str:
    """Buduje 'WAW → BGY ⇢ MXP → DEL' z par (skąd, dokąd); ⇢ oznacza zmianę lotniska."""
    if not points:
        return ""
    text = points[0][0]
    previous_to = ""
    for origin, dest in points:
        if previous_to and origin != previous_to:
            text += f" ⇢ {origin}"
        text += f" → {dest}"
        previous_to = dest
    return text


class KiwiSource(FlightSource):
    name = "kiwi"
    label = "Kiwi.com"
    needs_destinations = True

    def __init__(self) -> None:
        self._mcp_failures = 0
        self._use_graphql = False

    # ------------------------------------------------------------------ scan
    def scan(self, ctx: ScanContext) -> SourceResult:
        result = SourceResult(source=self.name)
        wl = ctx.watchlist

        origin_groups: List[List[str]] = [wl.origins]
        nearby = [code for code in wl.active_nearby if code not in wl.origins]
        if nearby:
            origin_groups.append(nearby)

        for dest in wl.destinations:
            for trip_type in wl.search.trip_types():
                if dest.cap_for(trip_type) is None:
                    continue  # użytkownik nie chce tego typu podróży dla tego kierunku
                for origins in origin_groups:
                    for start, end in ctx.date_windows():
                        offers = self._search(ctx, origins, dest.airports, start, end, trip_type)
                        if offers is None:
                            result.errors.append(
                                f"{dest.name} {trip_type.value} {start:%d.%m}-{end:%d.%m}: brak odpowiedzi"
                            )
                            continue
                        result.offers.extend(offers)

            # Loty powrotne (kierunek -> dom): z nich i z lotów "tam" silnik składa
            # podróż z dwóch osobnych biletów, także z powrotem z innego miasta.
            if wl.search.combine_one_ways and dest.round_trip_max is not None:
                for start, end in self._return_windows(ctx):
                    legs = self._search(
                        ctx, dest.airports, wl.all_origins, start, end, TripType.ONE_WAY
                    )
                    if legs is None:
                        result.errors.append(
                            f"{dest.name} powroty {start:%d.%m}-{end:%d.%m}: brak odpowiedzi"
                        )
                        continue
                    result.returns.extend(legs)
        return result

    @staticmethod
    def _return_windows(ctx: ScanContext) -> List[Tuple[date, date]]:
        """Okna dat powrotu: od najkrótszego pobytu po pierwszym możliwym wylocie
        do najdłuższego pobytu po ostatnim."""
        prefs = ctx.watchlist.search
        first = ctx.date_from + timedelta(days=prefs.nights_min)
        last = ctx.date_to + timedelta(days=prefs.nights_max)
        step = max(1, prefs.window_days)
        windows: List[Tuple[date, date]] = []
        start = first
        while start <= last:
            end = min(start + timedelta(days=step - 1), last)
            windows.append((start, end))
            start = end + timedelta(days=1)
        return windows

    def _search(
        self,
        ctx: ScanContext,
        origins: List[str],
        destinations: List[str],
        start: date,
        end: date,
        trip_type: TripType,
    ) -> Optional[List[Offer]]:
        if not self._use_graphql:
            offers = self._search_mcp(ctx, origins, destinations, start, end, trip_type)
            if offers is not None:
                return offers
            self._mcp_failures += 1
            if self._mcp_failures >= 2:
                logger.warning("[kiwi] serwer MCP nie odpowiada - przełączam się na GraphQL.")
                self._use_graphql = True
        return self._search_graphql(ctx, origins, destinations, start, end, trip_type)

    # ------------------------------------------------------------------- MCP
    def _search_mcp(
        self,
        ctx: ScanContext,
        origins: List[str],
        destinations: List[str],
        start: date,
        end: date,
        trip_type: TripType,
    ) -> Optional[List[Offer]]:
        prefs = ctx.watchlist.search
        arguments: Dict[str, Any] = {
            "flyFrom": ",".join(origins),
            "flyTo": ",".join(destinations),
            "departureDate": start.strftime("%d/%m/%Y"),
            "departureDateTo": end.strftime("%d/%m/%Y"),
            "currency": "PLN",
            "locale": "pl",
            "sort": "price",
            "adults": 1,
            "max_sector_stopovers": prefs.max_stops,
            "max_fly_duration": prefs.max_duration_hours,
        }
        if trip_type is TripType.ROUND_TRIP:
            arguments["nights_in_dst_from"] = prefs.nights_min
            arguments["nights_in_dst_to"] = prefs.nights_max

        text = ctx.fetcher.fetch_text(
            MCP_URL,
            method="POST",
            json_data={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "search-flight", "arguments": arguments},
            },
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            timeout=max(ctx.settings.request_timeout_seconds, 45),
            encoding="utf-8",
        )
        if text is None:
            return None

        payload = self._decode_mcp(text)
        if payload is None:
            return None
        if payload.get("error"):
            logger.warning("[kiwi] MCP zwrócił błąd: %s", payload["error"])
            return None

        currency = str(payload.get("currency") or "PLN").upper()
        offers: List[Offer] = []
        for item in payload.get("itineraries") or []:
            offer = self._parse_mcp_itinerary(item, currency)
            if offer is not None:
                offers.append(offer)
        return offers

    @staticmethod
    def _decode_mcp(text: str) -> Optional[Dict[str, Any]]:
        """Wyciąga ``structuredContent`` z odpowiedzi SSE (albo zwykłego JSON-a)."""
        raw = text.strip()
        for line in text.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                break
        try:
            envelope = json.loads(raw)
        except ValueError:
            # brak deklaracji kodowania w SSE potrafi zepsuć polskie znaki - próba naprawy
            try:
                envelope = json.loads(raw.encode("latin-1").decode("utf-8"))
            except (ValueError, UnicodeError):
                logger.warning("[kiwi] nie umiem odczytać odpowiedzi MCP: %s", raw[:200])
                return None
        if not isinstance(envelope, dict):
            return None
        if envelope.get("error"):
            logger.warning("[kiwi] błąd JSON-RPC: %s", envelope["error"])
            return None
        result = envelope.get("result") or {}
        content = result.get("structuredContent")
        if isinstance(content, dict):
            return content
        try:  # starszy format: JSON jako tekst
            return json.loads(result["content"][0]["text"])
        except (KeyError, IndexError, TypeError, ValueError):
            return None

    def _parse_mcp_itinerary(self, item: Any, currency: str) -> Optional[Offer]:
        try:
            outbound = item["outbound"]
            price = float(item["price"])
            origin = str(outbound["from"]).upper()
            destination = str(outbound["to"]).upper()
        except (KeyError, TypeError, ValueError):
            return None

        inbound = item.get("inbound") or None
        segments = outbound.get("segments") or []
        dep_time = _parse_dt(outbound.get("departureTime"))
        if dep_time is None:
            return None

        carriers: List[str] = []
        for seg in segments + ((inbound or {}).get("segments") or []):
            carrier = str(seg.get("carrierName") or seg.get("carrier") or "").strip()
            if carrier and carrier not in carriers:
                carriers.append(carrier)

        last = segments[-1] if segments else {}
        first = segments[0] if segments else {}
        return_time = _parse_dt((inbound or {}).get("departureTime"))

        return Offer(
            source=self.name,
            kind=OfferKind.SCHEDULED,
            trip_type=TripType.ROUND_TRIP if inbound else TripType.ONE_WAY,
            origin=origin,
            destination=destination,
            price=price,
            currency=currency,
            departure_date=dep_time.date(),
            return_date=return_time.date() if return_time else None,
            origin_name=str(first.get("fromCity") or geo.airport_city(origin)),
            destination_name=str(last.get("toCity") or geo.airport_city(destination)),
            destination_country=str(last.get("toCountry") or geo.airport_country(destination)),
            departure_time=dep_time,
            arrival_time=_parse_dt(outbound.get("arrivalTime")),
            duration_hours=_hours(outbound.get("durationSeconds")),
            return_duration_hours=_hours((inbound or {}).get("durationSeconds")),
            stops=_int(outbound.get("stops"), max(0, len(segments) - 1)),
            route_text=_route_text(
                [[str(s.get("from", "")), str(s.get("to", ""))] for s in segments]
            ),
            carriers=carriers,
            operator="Kiwi.com",
            booking_url=str(item.get("bookingUrl") or ""),
            extra={
                "return_route": _route_text(
                    [
                        [str(s.get("from", "")), str(s.get("to", ""))]
                        for s in (inbound or {}).get("segments") or []
                    ]
                ),
                "self_transfer": len(carriers) > 1,
            },
        )

    # --------------------------------------------------------------- GraphQL
    def _search_graphql(
        self,
        ctx: ScanContext,
        origins: List[str],
        destinations: List[str],
        start: date,
        end: date,
        trip_type: TripType,
    ) -> Optional[List[Offer]]:
        prefs = ctx.watchlist.search
        is_return = trip_type is TripType.ROUND_TRIP
        itinerary: Dict[str, Any] = {
            "source": {"ids": [f"Station:airport:{code}" for code in origins]},
            "destination": {"ids": [f"Station:airport:{code}" for code in destinations]},
            "outboundDepartureDate": {
                "start": f"{start.isoformat()}T00:00:00",
                "end": f"{end.isoformat()}T23:59:59",
            },
        }
        if is_return:
            itinerary["nightsCount"] = {"start": prefs.nights_min, "end": prefs.nights_max}

        operation = "SearchReturnItinerariesQuery" if is_return else "SearchOneWayItinerariesQuery"
        body = ctx.fetcher.fetch_json(
            GRAPHQL_URL,
            method="POST",
            params={"featureName": operation},
            json_data={
                "query": GQL_RETURN if is_return else GQL_ONE_WAY,
                "variables": {
                    "search": {
                        "itinerary": itinerary,
                        "passengers": {
                            "adults": 1,
                            "children": 0,
                            "infants": 0,
                            "adultsHoldBags": [0],
                            "adultsHandBags": [0],
                        },
                        "cabinClass": {"cabinClass": "ECONOMY", "applyMixedClasses": False},
                    },
                    "filter": {
                        "allowDifferentStationConnection": True,
                        "enableSelfTransfer": True,
                        "enableThrowAwayTicketing": True,
                        "enableTrueHiddenCity": True,
                        "allowOvernightStopover": True,
                        "transportTypes": ["FLIGHT"],
                        "contentProviders": ["KIWI", "FRESH"],
                        "maxStopsCount": prefs.max_stops,
                        "limit": 30,
                    },
                    "options": {
                        "sortBy": "PRICE",
                        "currency": "pln",
                        "locale": "pl",
                        "partner": "skypicker",
                        "partnerMarket": "pl",
                        "affilID": "skypicker",
                        "storeSearch": False,
                    },
                },
            },
            headers={"Content-Type": "application/json"},
            timeout=max(ctx.settings.request_timeout_seconds, 45),
        )
        if body is None:
            return None

        root = (body.get("data") or {}).get(
            "returnItineraries" if is_return else "onewayItineraries"
        )
        if not isinstance(root, dict) or root.get("error"):
            logger.warning("[kiwi] GraphQL bez wyników: %s", str(root or body.get("errors"))[:200])
            return None

        offers: List[Offer] = []
        for item in root.get("itineraries") or []:
            offer = self._parse_graphql_itinerary(item, is_return, prefs.max_duration_hours)
            if offer is not None:
                offers.append(offer)
        return offers

    def _parse_graphql_itinerary(
        self, item: Any, is_return: bool, max_duration_hours: int
    ) -> Optional[Offer]:
        try:
            price = float(item["price"]["amount"])
            out_sector = item["outbound"] if is_return else item["sector"]
            out_segments = [s["segment"] for s in out_sector["sectorSegments"]]
            origin = str(out_segments[0]["source"]["station"]["code"]).upper()
            destination = str(out_segments[-1]["destination"]["station"]["code"]).upper()
            dep_time = _parse_dt(out_segments[0]["source"]["localTime"])
        except (KeyError, IndexError, TypeError, ValueError):
            return None
        if dep_time is None:
            return None

        duration = _hours(out_sector.get("duration"))
        if duration is not None and duration > max_duration_hours:
            return None

        in_sector = item.get("inbound") if is_return else None
        in_segments = [s["segment"] for s in (in_sector or {}).get("sectorSegments") or []]
        return_time = _parse_dt(in_segments[0]["source"]["localTime"]) if in_segments else None

        carriers: List[str] = []
        for seg in out_segments + in_segments:
            carrier = str((seg.get("carrier") or {}).get("name") or "").strip()
            if carrier and carrier not in carriers:
                carriers.append(carrier)

        def pairs(segments: List[Dict[str, Any]]) -> List[List[str]]:
            return [
                [
                    str(s["source"]["station"]["code"]),
                    str(s["destination"]["station"]["code"]),
                ]
                for s in segments
            ]

        search_url = (
            f"https://www.kiwi.com/deep?from={origin}&to={destination}"
            f"&departure={dep_time.date().isoformat()}&currency=PLN&lang=pl"
        )
        if return_time:
            search_url += f"&return={return_time.date().isoformat()}"

        city = lambda seg, side: str(  # noqa: E731
            ((seg.get(side) or {}).get("station") or {}).get("city", {}).get("name") or ""
        )
        return Offer(
            source=self.name,
            kind=OfferKind.SCHEDULED,
            trip_type=TripType.ROUND_TRIP if is_return else TripType.ONE_WAY,
            origin=origin,
            destination=destination,
            price=price,
            currency="PLN",
            departure_date=dep_time.date(),
            return_date=return_time.date() if return_time else None,
            origin_name=city(out_segments[0], "source") or geo.airport_city(origin),
            destination_name=city(out_segments[-1], "destination") or geo.airport_city(destination),
            destination_country=geo.airport_country(destination),
            departure_time=dep_time,
            arrival_time=_parse_dt(out_segments[-1]["destination"].get("localTime")),
            duration_hours=duration,
            return_duration_hours=_hours((in_sector or {}).get("duration")),
            stops=max(0, len(out_segments) - 1),
            route_text=_route_text(pairs(out_segments)),
            carriers=carriers,
            operator="Kiwi.com",
            booking_url=search_url,
            extra={
                "return_route": _route_text(pairs(in_segments)),
                "self_transfer": any(
                    s.get("guarantee") for s in out_sector.get("sectorSegments") or []
                ),
            },
        )


def _hours(seconds: Any) -> Optional[float]:
    try:
        return round(float(seconds) / 3600.0, 1) if seconds is not None else None
    except (TypeError, ValueError):
        return None


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
