"""Wczytywanie i walidacja watchlisty."""

import pytest

from flight_scanner.config.watchlist import (
    DEFAULT_ORIGINS,
    WatchlistError,
    load_watchlist,
    parse_watchlist,
)
from flight_scanner.core import geo
from flight_scanner.core.models import TripType


def test_empty_watchlist_uses_defaults():
    wl = parse_watchlist({})
    assert wl.origins == DEFAULT_ORIGINS
    assert wl.destinations == []
    assert wl.charter_radar.enabled
    assert wl.charter_radar.cap_for(geo.ASIA, TripType.ONE_WAY) == 1000
    assert wl.search.one_way and wl.search.round_trip


def test_destination_parsing_expands_codes_and_adds_keywords():
    wl = parse_watchlist(
        {"destinations": [{"name": "Japonia", "airports": ["TYO", "KIX"], "one_way_max": 1600}]}
    )
    dest = wl.destinations[0]
    assert dest.airports == ["NRT", "HND", "KIX"]
    assert dest.cap_for(TripType.ONE_WAY) == 1600
    assert dest.cap_for(TripType.ROUND_TRIP) is None
    assert "Japan" in dest.keywords and "Tokio" in dest.keywords


def test_destination_as_plain_code_gets_city_name():
    wl = parse_watchlist({"destinations": ["hkt"]})
    assert wl.destinations[0].name == "Phuket"
    assert wl.destinations[0].airports == ["HKT"]


def test_city_code_covers_all_city_airports():
    # WAW to dla wyszukiwarek cała Warszawa (Okęcie + Modlin), BKK - oba lotniska Bangkoku
    wl = parse_watchlist({"origins": ["WAW"], "destinations": ["BKK"]})
    assert wl.origins == ["WAW", "WMI"]
    assert wl.destinations[0].airports == ["BKK", "DMK"]


def test_find_destination_by_code_then_text():
    wl = parse_watchlist({"destinations": [{"name": "Tajlandia", "airports": ["BKK"]}]})
    assert wl.find_destination("BKK").name == "Tajlandia"
    assert wl.find_destination("HKT") is None
    assert wl.find_destination("", "Loty do Tajlandii").name == "Tajlandia"


def test_nearby_origins_can_be_switched_off():
    wl = parse_watchlist({"origins": ["KRK"], "nearby_origins": ["BER"], "use_nearby_origins": False})
    assert wl.all_origins == ["KRK"]
    assert not wl.is_nearby("BER")
    wl = parse_watchlist({"origins": ["KRK"], "nearby_origins": ["BER", "KRK"]})
    assert wl.all_origins == ["KRK", "BER"]
    assert wl.is_nearby("BER") and not wl.is_nearby("KRK")


def test_radar_region_can_be_disabled_and_overridden():
    wl = parse_watchlist({"charter_radar": {"one_way_caps": {"ASIA": 800, "africa": "off"}}})
    assert wl.charter_radar.cap_for(geo.ASIA, TripType.ONE_WAY) == 800
    assert wl.charter_radar.cap_for(geo.AFRICA, TripType.ONE_WAY) is None
    assert wl.charter_radar.cap_for(geo.CARIBBEAN, TripType.ONE_WAY) == 1500   # domyślny


def test_sources_switches():
    wl = parse_watchlist({"sources": {"Kiwi": False}})
    assert not wl.source_enabled("kiwi")
    assert wl.source_enabled("rainbow")
    assert not wl.source_enabled("nieznane", default=False)


@pytest.mark.parametrize(
    "data, fragment",
    [
        ({"origins": []}, "origins"),
        ({"origins": ["WARSZAWA"]}, "IATA"),
        ({"destinations": [{"name": "X"}]}, "lotnisko"),
        ({"destinations": [{"airports": ["BKK"], "one_way_max": "tanio"}]}, "liczbą"),
        ({"destinations": [{"airports": ["BKK"], "one_way_max": -5}]}, "większe"),
        ({"destinations": ["BKK", {"name": "Bangkok", "airports": ["DMK"]}]}, "dwa razy"),
        ({"search": {"days_from": 30, "days_to": 10}}, "days_to"),
        ({"search": {"round_trip_nights": [20, 5]}}, "round_trip_nights"),
        ({"search": {"one_way": False, "round_trip": False}}, "przynajmniej jedno"),
        ({"charter_radar": {"one_way_caps": {"MARS": 100}}}, "nieznany region"),
        ({"extra_feeds": [{"name": "bez adresu"}]}, "url"),
        (["lista", "zamiast", "słownika"], "słownikiem"),
    ],
)
def test_invalid_watchlist_gives_readable_error(data, fragment):
    with pytest.raises(WatchlistError, match=fragment):
        parse_watchlist(data)


def test_load_watchlist_from_file(tmp_path):
    path = tmp_path / "wl.yaml"
    path.write_text("origins: [GDN]\ndestinations:\n  - {name: Bali, airports: [DPS], one_way_max: 1700}\n")
    wl = load_watchlist(path)
    assert wl.origins == ["GDN"]
    assert wl.destinations[0].name == "Bali"


def test_load_watchlist_missing_explicit_file(tmp_path):
    with pytest.raises(WatchlistError, match="Nie znaleziono"):
        load_watchlist(tmp_path / "nie-ma.yaml")


def test_load_watchlist_broken_yaml(tmp_path):
    path = tmp_path / "wl.yaml"
    path.write_text("origins: [WAW\n")
    with pytest.raises(WatchlistError, match="YAML"):
        load_watchlist(path)


def test_shipped_watchlist_is_valid():
    """Plik watchlist.yaml z repozytorium musi się wczytywać."""
    wl = load_watchlist()
    assert wl.destinations, "domyślna watchlista powinna mieć przykładowe kierunki"
    assert all(d.one_way_max or d.round_trip_max for d in wl.destinations)


# ---------------------------------------------------------------- trasy
TRIP_BASE = {
    "destinations": [
        {"name": "Delhi", "airports": ["DEL"], "round_trip_max": 2000},
        {"name": "Nepal", "airports": ["KTM"], "round_trip_max": 2000},
    ]
}


def test_trip_plan_is_parsed():
    wl = parse_watchlist({**TRIP_BASE, "trips": [
        {"name": "Delhi → Katmandu", "arrive": "DEL", "depart": ["KTM"], "max_total": 2000, "nights": [10, 30]}]})
    (trip,) = wl.trips
    assert (trip.name, trip.arrive, trip.depart, trip.max_total) == ("Delhi → Katmandu", ["DEL"], ["KTM"], 2000)
    assert (trip.nights_min, trip.nights_max) == (10, 30)


def test_trip_plan_gets_a_name_and_default_nights():
    wl = parse_watchlist({**TRIP_BASE, "trips": [{"arrive": ["DEL"], "depart": ["KTM"], "max_total": 1800}]})
    assert wl.trips[0].name == "Delhi → Katmandu"
    assert wl.trips[0].nights_min is None and wl.trips[0].nights_max is None


@pytest.mark.parametrize(
    "trip, fragment",
    [
        ({"arrive": ["DEL"], "depart": ["BKK"], "max_total": 2000}, "BKK"),      # lotnisko spoza kierunków
        ({"arrive": ["DEL"], "depart": ["KTM"]}, "max_total"),
        ({"arrive": ["DEL"], "max_total": 2000}, "depart"),
        ({"arrive": ["DEL"], "depart": ["KTM"], "max_total": 2000, "nights": [30, 10]}, "nights"),
        ({"name": "Nepal", "arrive": ["DEL"], "depart": ["KTM"], "max_total": 2000}, "dwa razy"),
        ("DEL-KTM", "słownika"),
    ],
)
def test_broken_trip_plan_is_explained(trip, fragment):
    with pytest.raises(WatchlistError, match=fragment):
        parse_watchlist({**TRIP_BASE, "trips": [trip]})


def test_shipped_watchlist_has_the_users_destinations():
    wl = load_watchlist()
    names = {d.name for d in wl.destinations}
    assert {"Nepal", "Indie – Delhi", "Laos", "Tajlandia", "Chiny", "Meksyk", "Kolumbia"} <= names
    asia = next(d for d in wl.destinations if d.name == "Tajlandia")
    assert (asia.one_way_max, asia.round_trip_max) == (1000, 2000)
    assert [(t.arrive, t.depart) for t in wl.trips] == [(["DEL"], ["KTM"])]
    assert wl.search.days_to == 45


def test_charter_sources_collect_near_destinations_only_on_request():
    assert not parse_watchlist({}).wants_charter_to(geo.NEAR)
    assert parse_watchlist({}).wants_charter_to(geo.ASIA)
    everywhere = parse_watchlist({"charter_radar": {"all_charters": True}})
    assert everywhere.wants_charter_to(geo.NEAR) and everywhere.wants_charter_to(geo.EUROPE)
    assert everywhere.wants_charter_to("")                             # lotnisko spoza tabeli


def test_shipped_watchlist_puts_charters_first():
    radar = load_watchlist().charter_radar
    assert radar.all_charters and radar.max_days_ahead == 45
    assert radar.cap_for(geo.NEAR, TripType.ONE_WAY) == 200
    assert radar.cap_for(geo.ASIA, TripType.ONE_WAY) == 1000
