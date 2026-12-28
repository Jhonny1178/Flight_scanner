"""Watchlista - czyli to, czego skaner ma szukać.

Wszystko, co użytkownik chce zmieniać (kierunki, lotniska wylotu, limity cen,
włączone źródła), siedzi w jednym pliku ``watchlist.yaml``. Sekrety (token
Telegrama, klucze API) zostają w zmiennych środowiskowych / ``.env``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from ..core import geo
from ..core.models import TripType

logger = logging.getLogger(__name__)

DEFAULT_WATCHLIST_PATH = Path(__file__).resolve().parents[2] / "watchlist.yaml"

DEFAULT_ORIGINS = ["WAW", "WMI", "KRK", "KTW", "GDN", "WRO", "POZ"]
DEFAULT_NEARBY = ["BER", "PRG", "VIE", "BUD"]


class WatchlistError(ValueError):
    """Błąd w pliku watchlisty - komunikat jest przeznaczony dla użytkownika."""


@dataclass
class DestinationWatch:
    """Jeden obserwowany kierunek."""

    name: str
    airports: List[str]
    keywords: List[str] = field(default_factory=list)
    one_way_max: Optional[float] = None
    round_trip_max: Optional[float] = None

    def cap_for(self, trip_type: TripType) -> Optional[float]:
        return self.one_way_max if trip_type is TripType.ONE_WAY else self.round_trip_max

    def matches_airport(self, code: str) -> bool:
        return bool(code) and code.upper() in self.airports

    def matches_text(self, *texts: str) -> bool:
        haystack = " ".join(t for t in texts if t)
        return bool(haystack) and geo.text_mentions_inflected(haystack, self.keywords)


@dataclass
class TripPlan:
    """Trasa z przylotem w jedno miejsce i powrotem z innego (np. Delhi → Katmandu).

    Skaner składa ją z dwóch osobnych lotów w jedną stronę; odcinek między
    miastami podróżny organizuje sam.
    """

    name: str
    arrive: List[str]                  # lotniska, na które chcesz przylecieć
    depart: List[str]                  # lotniska, z których chcesz wracać
    max_total: float                   # maks. cena obu lotów razem
    nights_min: Optional[int] = None   # None = jak w search.round_trip_nights
    nights_max: Optional[int] = None


@dataclass
class SearchPrefs:
    """Jak szukać: okno dat, długość pobytu, tolerancja przesiadek."""

    one_way: bool = True
    round_trip: bool = True
    days_from: int = 3
    days_to: int = 120
    nights_min: int = 7
    nights_max: int = 28
    max_stops: int = 3
    max_duration_hours: int = 48
    window_days: int = 30                 # na ile dni dzielone są zapytania do wyszukiwarek
    nearby_discount_pln: float = 150.0    # o tyle taniej musi być z lotniska "nearby"
    combine_one_ways: bool = True         # składaj podróż z dwóch osobnych lotów w jedną stronę

    def trip_types(self) -> List[TripType]:
        types: List[TripType] = []
        if self.one_way:
            types.append(TripType.ONE_WAY)
        if self.round_trip:
            types.append(TripType.ROUND_TRIP)
        return types


@dataclass
class CharterRadar:
    """Radar czarterów: łapie tanie dalekie czartery niezależnie od listy kierunków."""

    enabled: bool = True
    max_days_ahead: int = 21
    #: zbieraj czartery także na bliskie kierunki (Egipt, Turcja, Kanary, Europa),
    #: nie tylko dalekie; alert idzie dopiero poniżej limitu regionu NEAR / EUROPE
    all_charters: bool = False
    one_way_caps: Dict[str, float] = field(default_factory=dict)
    round_trip_caps: Dict[str, float] = field(default_factory=dict)

    def cap_for(self, region: str, trip_type: TripType) -> Optional[float]:
        caps = self.one_way_caps if trip_type is TripType.ONE_WAY else self.round_trip_caps
        return caps.get(region)


DEFAULT_RADAR_ONE_WAY = {
    geo.ASIA: 1000.0,
    geo.MIDDLE_EAST: 600.0,
    geo.AFRICA: 1500.0,
    geo.CARIBBEAN: 1500.0,
    geo.LATIN_AMERICA: 1500.0,
    geo.NORTH_AMERICA: 1500.0,
    geo.OCEANIA: 2500.0,
}
DEFAULT_RADAR_ROUND_TRIP = {
    geo.ASIA: 2000.0,
    geo.MIDDLE_EAST: 1200.0,
    geo.AFRICA: 2500.0,
    geo.CARIBBEAN: 2500.0,
    geo.LATIN_AMERICA: 2500.0,
    geo.NORTH_AMERICA: 2500.0,
    geo.OCEANIA: 4500.0,
}


@dataclass
class AlertPrefs:
    """Jak powiadamiać."""

    max_offers_per_message: int = 5
    price_drop_percent: float = 7.0
    max_post_age_days: int = 3
    posts_only_from_poland: bool = False
    send_run_summary: bool = False


@dataclass
class Watchlist:
    """Komplet ustawień wyszukiwania."""

    origins: List[str] = field(default_factory=lambda: list(DEFAULT_ORIGINS))
    nearby_origins: List[str] = field(default_factory=lambda: list(DEFAULT_NEARBY))
    use_nearby_origins: bool = True
    destinations: List[DestinationWatch] = field(default_factory=list)
    trips: List[TripPlan] = field(default_factory=list)
    search: SearchPrefs = field(default_factory=SearchPrefs)
    charter_radar: CharterRadar = field(
        default_factory=lambda: CharterRadar(
            one_way_caps=dict(DEFAULT_RADAR_ONE_WAY),
            round_trip_caps=dict(DEFAULT_RADAR_ROUND_TRIP),
        )
    )
    alerts: AlertPrefs = field(default_factory=AlertPrefs)
    sources: Dict[str, bool] = field(default_factory=dict)
    extra_feeds: List[Dict[str, str]] = field(default_factory=list)

    def source_enabled(self, name: str, default: bool = True) -> bool:
        return bool(self.sources.get(name, default))

    @property
    def active_nearby(self) -> List[str]:
        return self.nearby_origins if self.use_nearby_origins else []

    @property
    def all_origins(self) -> List[str]:
        return self.origins + [code for code in self.active_nearby if code not in self.origins]

    def wants_charter_to(self, region: str) -> bool:
        """Czy źródła czarterów mają pobierać loty do tego regionu."""
        return region in geo.LONG_HAUL_REGIONS or self.charter_radar.all_charters

    def is_nearby(self, code: str) -> bool:
        code = (code or "").upper()
        return code in self.active_nearby and code not in self.origins

    def find_destination(self, code: str = "", *texts: str) -> Optional[DestinationWatch]:
        """Kierunek pasujący do oferty: po kodzie lotniska, a potem po tekście."""
        for dest in self.destinations:
            if dest.matches_airport(code):
                return dest
        if texts:
            for dest in self.destinations:
                if dest.matches_text(*texts):
                    return dest
        return None


# --------------------------------------------------------------------- parsing
def _as_list(value: Any, what: str) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (str, int)):
        return [value]
    if isinstance(value, list):
        return value
    raise WatchlistError(f"'{what}' powinno być listą, a jest: {type(value).__name__}")


def _as_number(value: Any, what: str, minimum: float = 0.0) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as err:
        raise WatchlistError(f"'{what}' powinno być liczbą, a jest: {value!r}") from err
    if number <= minimum:
        raise WatchlistError(f"'{what}' musi być większe od {minimum:g}, a jest: {number:g}")
    return number


def _as_int(value: Any, what: str, default: int, minimum: int = 0) -> int:
    if value is None:
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as err:
        raise WatchlistError(f"'{what}' powinno być liczbą całkowitą, a jest: {value!r}") from err
    if number < minimum:
        raise WatchlistError(f"'{what}' nie może być mniejsze od {minimum}, a jest: {number}")
    return number


def _codes(value: Any, what: str) -> List[str]:
    codes = geo.expand_codes(_as_list(value, what))
    for code in codes:
        if len(code) != 3 or not code.isalpha():
            raise WatchlistError(
                f"'{what}': '{code}' nie wygląda na kod lotniska IATA (3 litery, np. WAW)."
            )
    return codes


def _parse_destination(raw: Any, index: int) -> DestinationWatch:
    where = f"destinations[{index}]"
    if isinstance(raw, str):
        raw = {"airports": [raw]}
    if not isinstance(raw, dict):
        raise WatchlistError(f"{where}: oczekiwano słownika z polami name/airports/...")

    airports = _codes(raw.get("airports") or raw.get("airport"), f"{where}.airports")
    if not airports:
        raise WatchlistError(f"{where}: podaj przynajmniej jedno lotnisko w 'airports'.")

    name = str(raw.get("name") or geo.airport_city(airports[0]) or airports[0]).strip()

    keywords = [str(k).strip() for k in _as_list(raw.get("keywords"), f"{where}.keywords")]
    # domyślne słowa kluczowe: nazwa kierunku, miasta i kraje jego lotnisk (+ obce nazwy)
    for auto in geo.keywords_for(airports, name):
        if auto not in keywords:
            keywords.append(auto)

    return DestinationWatch(
        name=name,
        airports=airports,
        keywords=[k for k in keywords if k],
        one_way_max=_as_number(raw.get("one_way_max"), f"{where}.one_way_max"),
        round_trip_max=_as_number(raw.get("round_trip_max"), f"{where}.round_trip_max"),
    )


def _parse_trip(raw: Any, index: int, known_airports: set) -> TripPlan:
    where = f"trips[{index}]"
    if not isinstance(raw, dict):
        raise WatchlistError(f"{where}: oczekiwano słownika z polami name/arrive/depart/max_total.")
    arrive = _codes(raw.get("arrive"), f"{where}.arrive")
    depart = _codes(raw.get("depart"), f"{where}.depart")
    if not arrive or not depart:
        raise WatchlistError(f"{where}: podaj lotniska w 'arrive' (przylot) i 'depart' (powrót).")
    missing = [code for code in arrive + depart if code not in known_airports]
    if missing:
        raise WatchlistError(
            f"{where}: lotnisk {', '.join(missing)} nie ma w żadnym kierunku z 'destinations' - "
            "dopisz je tam, inaczej skaner nie będzie ich przeszukiwał."
        )
    max_total = _as_number(raw.get("max_total"), f"{where}.max_total")
    if max_total is None:
        raise WatchlistError(f"{where}: podaj 'max_total' - maks. cenę obu lotów razem.")
    nights = _as_list(raw.get("nights"), f"{where}.nights")
    nights_min = _as_int(nights[0], f"{where}.nights[0]", 0, 1) if nights else None
    nights_max = _as_int(nights[1], f"{where}.nights[1]", 0, 1) if len(nights) > 1 else None
    if nights_min is not None and nights_max is not None and nights_max < nights_min:
        raise WatchlistError(f"{where}.nights: druga liczba musi być >= pierwszej.")
    default_name = f"{geo.airport_city(arrive[0]) or arrive[0]} → {geo.airport_city(depart[0]) or depart[0]}"
    return TripPlan(
        name=str(raw.get("name") or default_name).strip(),
        arrive=arrive, depart=depart, max_total=max_total,
        nights_min=nights_min, nights_max=nights_max,
    )


def _parse_caps(raw: Any, defaults: Dict[str, float], what: str) -> Dict[str, float]:
    caps = dict(defaults)
    if raw is None:
        return caps
    if not isinstance(raw, dict):
        raise WatchlistError(f"'{what}' powinno być słownikiem region: cena.")
    for region, value in raw.items():
        key = str(region).strip().upper()
        if key not in geo.REGION_LABELS:
            raise WatchlistError(
                f"'{what}': nieznany region '{region}'. Dostępne: {', '.join(sorted(geo.REGION_LABELS))}"
            )
        if value in (None, False, 0, "off"):
            caps.pop(key, None)        # region wyłączony z radaru
            continue
        number = _as_number(value, f"{what}.{region}")
        if number is not None:
            caps[key] = number
    return caps


def parse_watchlist(data: Any) -> Watchlist:
    """Buduje Watchlist ze słownika (np. wczytanego z YAML-a) z walidacją."""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise WatchlistError("Plik watchlisty powinien być słownikiem YAML (klucz: wartość).")

    watchlist = Watchlist()

    if "origins" in data:
        watchlist.origins = _codes(data["origins"], "origins")
        if not watchlist.origins:
            raise WatchlistError("'origins' nie może być puste - podaj lotniska wylotu.")
    if "nearby_origins" in data:
        watchlist.nearby_origins = _codes(data["nearby_origins"], "nearby_origins")
    watchlist.use_nearby_origins = bool(data.get("use_nearby_origins", True))

    watchlist.destinations = [
        _parse_destination(raw, i)
        for i, raw in enumerate(_as_list(data.get("destinations"), "destinations"))
    ]
    seen_names = set()
    for dest in watchlist.destinations:
        if dest.name.lower() in seen_names:
            raise WatchlistError(f"Kierunek '{dest.name}' występuje dwa razy.")
        seen_names.add(dest.name.lower())

    known_airports = {code for dest in watchlist.destinations for code in dest.airports}
    watchlist.trips = [
        _parse_trip(raw, i, known_airports)
        for i, raw in enumerate(_as_list(data.get("trips"), "trips"))
    ]
    for trip in watchlist.trips:
        if trip.name.lower() in seen_names:
            raise WatchlistError(f"Nazwa '{trip.name}' występuje dwa razy (kierunek lub trasa).")
        seen_names.add(trip.name.lower())

    search_raw = data.get("search") or {}
    if not isinstance(search_raw, dict):
        raise WatchlistError("'search' powinno być słownikiem.")
    nights = _as_list(search_raw.get("round_trip_nights"), "search.round_trip_nights")
    search = SearchPrefs(
        one_way=bool(search_raw.get("one_way", True)),
        round_trip=bool(search_raw.get("round_trip", True)),
        days_from=_as_int(search_raw.get("days_from"), "search.days_from", 3),
        days_to=_as_int(search_raw.get("days_to"), "search.days_to", 120, minimum=1),
        nights_min=_as_int(nights[0] if nights else None, "search.round_trip_nights[0]", 7, 1),
        nights_max=_as_int(
            nights[1] if len(nights) > 1 else None, "search.round_trip_nights[1]", 28, 1
        ),
        max_stops=_as_int(search_raw.get("max_stops"), "search.max_stops", 3),
        max_duration_hours=_as_int(
            search_raw.get("max_duration_hours"), "search.max_duration_hours", 48, 1
        ),
        window_days=_as_int(search_raw.get("window_days"), "search.window_days", 30, 5),
        nearby_discount_pln=float(search_raw.get("nearby_discount_pln", 150.0) or 0.0),
        combine_one_ways=bool(search_raw.get("combine_one_ways", True)),
    )
    if search.days_to <= search.days_from:
        raise WatchlistError("'search.days_to' musi być większe od 'search.days_from'.")
    if search.nights_max < search.nights_min:
        raise WatchlistError("'search.round_trip_nights' - druga liczba musi być >= pierwszej.")
    if not (search.one_way or search.round_trip):
        raise WatchlistError("Włącz przynajmniej jedno z: search.one_way, search.round_trip.")
    watchlist.search = search

    radar_raw = data.get("charter_radar") or {}
    if not isinstance(radar_raw, dict):
        raise WatchlistError("'charter_radar' powinno być słownikiem.")
    watchlist.charter_radar = CharterRadar(
        enabled=bool(radar_raw.get("enabled", True)),
        all_charters=bool(radar_raw.get("all_charters", False)),
        max_days_ahead=_as_int(
            radar_raw.get("max_days_ahead"), "charter_radar.max_days_ahead", 21, 1
        ),
        one_way_caps=_parse_caps(
            radar_raw.get("one_way_caps"), DEFAULT_RADAR_ONE_WAY, "charter_radar.one_way_caps"
        ),
        round_trip_caps=_parse_caps(
            radar_raw.get("round_trip_caps"),
            DEFAULT_RADAR_ROUND_TRIP,
            "charter_radar.round_trip_caps",
        ),
    )

    alerts_raw = data.get("alerts") or {}
    if not isinstance(alerts_raw, dict):
        raise WatchlistError("'alerts' powinno być słownikiem.")
    watchlist.alerts = AlertPrefs(
        max_offers_per_message=_as_int(
            alerts_raw.get("max_offers_per_message"), "alerts.max_offers_per_message", 5, 1
        ),
        price_drop_percent=float(alerts_raw.get("price_drop_percent", 7.0) or 0.0),
        max_post_age_days=_as_int(
            alerts_raw.get("max_post_age_days"), "alerts.max_post_age_days", 3, 1
        ),
        posts_only_from_poland=bool(alerts_raw.get("posts_only_from_poland", False)),
        send_run_summary=bool(alerts_raw.get("send_run_summary", False)),
    )

    sources_raw = data.get("sources") or {}
    if not isinstance(sources_raw, dict):
        raise WatchlistError("'sources' powinno być słownikiem nazwa: true/false.")
    watchlist.sources = {str(k).strip().lower(): bool(v) for k, v in sources_raw.items()}

    feeds = []
    for i, raw in enumerate(_as_list(data.get("extra_feeds"), "extra_feeds")):
        if isinstance(raw, str):
            raw = {"url": raw}
        if not isinstance(raw, dict) or not raw.get("url"):
            raise WatchlistError(f"extra_feeds[{i}]: podaj przynajmniej 'url'.")
        feeds.append({"name": str(raw.get("name") or raw["url"]), "url": str(raw["url"])})
    watchlist.extra_feeds = feeds

    return watchlist


def load_watchlist(path: Optional[Path] = None) -> Watchlist:
    """Wczytuje watchlistę z pliku YAML. Brak pliku = ustawienia domyślne."""
    target = Path(path) if path else DEFAULT_WATCHLIST_PATH
    if not target.exists():
        if path:
            raise WatchlistError(f"Nie znaleziono pliku watchlisty: {target}")
        logger.warning(
            "Brak pliku %s - działam na ustawieniach domyślnych (sam radar czarterów).", target
        )
        return parse_watchlist({})
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as err:
        raise WatchlistError(f"Błąd składni YAML w {target}: {err}") from err
    return parse_watchlist(data)
