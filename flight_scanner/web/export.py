"""Strona z wynikami skanowania.

Po każdym przebiegu skaner może zapisać statyczną stronę (``index.html`` + ``data.json``)
ze wszystkimi znalezionymi lotami - nie tylko tymi, które poszły na Telegram.
Strona nie potrzebuje serwera: dane są wklejone w plik HTML, a filtrowanie robi
przeglądarka. Dzięki temu da się ją hostować za darmo na GitHub Pages.

Strona jest publiczna, więc trafiają do niej wyłącznie loty i ceny - żadnych
sekretów ani danych użytkownika.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config.watchlist import Watchlist
from ..core import geo
from ..core.engine import RunReport
from ..core.matcher import RADAR_WATCH_PREFIX
from ..core.models import DealPost, Offer, TripCombo, TripType

logger = logging.getLogger(__name__)

TEMPLATE_PATH = Path(__file__).with_name("template.html")
DATA_PLACEHOLDER = "__SCAN_DATA__"
MAX_OFFERS = 6000          # bezpiecznik rozmiaru strony; oferty są sortowane od najtańszych


def _is_foreign(code: str, watchlist: Watchlist) -> bool:
    if not code or code in watchlist.origins:
        return False
    return geo.airport_country(code) != "Polska"


def _is_return_leg(offer: Offer) -> bool:
    """Czarter z kurortu do Europy (np. Antalya → Lipsk) albo do Polski: to powrót, nie wyjazd."""
    if geo.airport_country(offer.destination) == "Polska":
        return True
    origin_region = geo.region_of(offer.origin)
    return bool(origin_region) and origin_region != geo.EUROPE and offer.region == geo.EUROPE


def offer_to_dict(offer: Offer, watchlist: Watchlist) -> Dict[str, Any]:
    """Oferta w zwartej postaci dla strony (krótkie klucze = mniejszy plik)."""
    base_cap = offer.extra.get("base_cap_pln")
    item: Dict[str, Any] = {
        "t": "ow" if offer.trip_type is TripType.ONE_WAY else "rt",
        "o": offer.origin,
        "on": geo.airport_city(offer.origin) or offer.origin_name,
        "d": offer.destination,
        "dn": geo.airport_city(offer.destination) or offer.destination_name,
        "dc": geo.airport_country(offer.destination) or offer.destination_country,
        "r": offer.region,
        "p": round(offer.effective_price),
        "w": offer.watch_name,
        "deal": bool(offer.extra.get("deal")),
        "src": offer.source,
        "kind": offer.kind.value,
    }
    optional = {
        "cap": round(float(base_cap)) if base_cap else None,
        "ecap": round(offer.price_cap_pln) if offer.price_cap_pln else None,
        "typ": round(float(offer.extra["typical_pln"])) if offer.extra.get("typical_pln") else None,
        "dep": offer.departure_date.isoformat() if offer.departure_date else None,
        "ret": offer.return_date.isoformat() if offer.return_date else None,
        "tm": f"{offer.departure_time:%H:%M}" if offer.departure_time else None,
        "st": offer.stops,
        "h": round(offer.duration_hours) if offer.duration_hours else None,
        "route": offer.route_text if (offer.stops or 0) > 0 else None,
        "car": ", ".join(offer.carriers) or offer.operator or None,
        "url": offer.booking_url if offer.booking_url.startswith(("https://", "http://")) else None,
        "f": True if _is_foreign(offer.origin, watchlist) else None,
        "back": True if _is_return_leg(offer) else None,
        "cur": f"{offer.price:g} {offer.currency}" if offer.currency.upper() != "PLN" else None,
    }
    item.update({key: value for key, value in optional.items() if value is not None})
    return item


def combo_to_dict(combo: TripCombo, watchlist: Watchlist) -> Dict[str, Any]:
    return {
        "w": combo.watch_name,
        "p": round(combo.total_pln),
        "cap": round(combo.cap_pln),
        "nights": combo.nights,
        "open": combo.open_jaw,
        "out": offer_to_dict(combo.outbound, watchlist),
        # lot powrotny z natury startuje za granicą - plakietka "wylot z zagranicy" nie ma tu sensu
        "back": {k: v for k, v in offer_to_dict(combo.inbound, watchlist).items() if k != "f"},
    }


def post_to_dict(post: DealPost) -> Dict[str, Any]:
    return {
        "title": post.title,
        "url": post.url if post.url.startswith(("https://", "http://")) else "",
        "src": post.source,
        "w": post.watch_name,
        "pl": bool(post.from_poland),
    }


def build_payload(
    report: RunReport,
    watchlist: Watchlist,
    today: date,
    generated_at: Optional[datetime] = None,
    source_labels: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Zbiera wszystko, co strona ma pokazać, w jeden słownik gotowy do zapisu jako JSON."""
    generated_at = generated_at or datetime.now().astimezone()
    labels = source_labels or {}

    # ta sama trasa i daty z kilku źródeł = jedna pozycja, najtańsza
    cheapest: Dict[str, Offer] = {}
    for offer in report.evaluated:
        current = cheapest.get(offer.fingerprint)
        if current is None or offer.effective_price < current.effective_price:
            cheapest[offer.fingerprint] = offer
    offers = sorted(cheapest.values(), key=lambda o: o.effective_price)[:MAX_OFFERS]

    # podróże składane: te w limicie + najtańsza dla każdego planu (nawet ponad limit)
    combos: Dict[str, TripCombo] = {c.fingerprint: c for c in report.combo_snapshots}
    combos.update({c.fingerprint: c for c in report.combos})

    watches: List[Dict[str, Any]] = [
        {
            "name": dest.name,
            "kind": "watch",
            "airports": dest.airports,
            "ow": dest.one_way_max,
            "rt": dest.round_trip_max,
        }
        for dest in watchlist.destinations
    ]
    watches += [
        {
            "name": trip.name,
            "kind": "trip",
            "arrive": trip.arrive,
            "depart": trip.depart,
            "rt": trip.max_total,
        }
        for trip in watchlist.trips
    ]
    radar = watchlist.charter_radar
    if radar.enabled:
        for region in sorted(set(radar.one_way_caps) | set(radar.round_trip_caps)):
            watches.append(
                {
                    "name": f"{RADAR_WATCH_PREFIX}: {geo.REGION_LABELS.get(region, region)}",
                    "kind": "radar",
                    "ow": radar.one_way_caps.get(region),
                    "rt": radar.round_trip_caps.get(region),
                    # na bliskie kierunki radar łapie wyłącznie czartery
                    "charter_only": region not in geo.LONG_HAUL_REGIONS,
                }
            )

    sources = []
    for result in report.source_results:
        if result.skipped_reason:
            status = "pominięte"
        elif result.errors and not (result.offers or result.posts):
            status = "błąd"
        elif result.errors:
            status = "częściowo"
        else:
            status = "ok"
        sources.append(
            {
                "name": result.source,
                "label": labels.get(result.source, result.source),
                "offers": len(result.offers),
                "posts": len(result.posts),
                "status": status,
            }
        )

    return {
        "generated_at": generated_at.isoformat(timespec="seconds"),
        "today": today.isoformat(),
        "home": watchlist.origins,
        "nearby": watchlist.active_nearby,
        "nearby_discount": watchlist.search.nearby_discount_pln,
        "days_to": watchlist.search.days_to,
        "regions": geo.REGION_LABELS,
        "radar_prefix": RADAR_WATCH_PREFIX,
        "watches": watches,
        "offers": [offer_to_dict(offer, watchlist) for offer in offers],
        "combos": [
            combo_to_dict(combo, watchlist)
            for combo in sorted(combos.values(), key=lambda c: c.total_pln)
        ],
        "posts": [post_to_dict(post) for post in report.posts],
        "sources": sources,
    }


def render_html(payload: Dict[str, Any], template: Optional[str] = None) -> str:
    """Wkleja dane w szablon strony.

    Znak ``<`` jest zamieniany na ``\\u003c``, żeby żaden tekst z zewnątrz (tytuł wpisu,
    nazwa przewoźnika) nie mógł zamknąć znacznika ``<script>`` i wstrzyknąć kodu.
    """
    template = template if template is not None else TEMPLATE_PATH.read_text(encoding="utf-8")
    if DATA_PLACEHOLDER not in template:
        raise ValueError(f"Szablon strony nie zawiera znacznika {DATA_PLACEHOLDER}.")
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    data = data.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return template.replace(DATA_PLACEHOLDER, data, 1)


def write_site(site_dir: Path, payload: Dict[str, Any]) -> Path:
    """Zapisuje ``index.html`` (samowystarczalny) i ``data.json`` do katalogu strony."""
    site_dir = Path(site_dir)
    site_dir.mkdir(parents=True, exist_ok=True)
    index = site_dir / "index.html"
    index.write_text(render_html(payload), encoding="utf-8")
    (site_dir / "data.json").write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    # GitHub Pages bez tego pliku przepuszcza stronę przez Jekylla
    (site_dir / ".nojekyll").write_text("", encoding="utf-8")
    logger.info(
        "Strona zapisana: %s (%d lotów, %d podróży składanych, %d wpisów).",
        index, len(payload["offers"]), len(payload["combos"]), len(payload["posts"]),
    )
    return index
