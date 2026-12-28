"""Źródła danych odtwarzane na nagranych odpowiedziach (bez sieci).

Fixtury w ``tests/fixtures`` to prawdziwe odpowiedzi serwisów z dnia ``RECORDED_ON``,
przycięte do kilku pozycji. Jeśli serwis zmieni format, test trzeba odświeżyć razem
z parserem - po to tu jest.
"""

import re
from datetime import date, timedelta

import pytest

from flight_scanner.config.watchlist import parse_watchlist
from flight_scanner.core.models import OfferKind, SourceResult, TripType
from flight_scanner.sources import SOURCE_CLASSES, SOURCES_BY_NAME, build_sources
from flight_scanner.sources.base import FlightSource, ScanContext, chunked

from conftest import FIXTURE_WATCHLIST, RECORDED_ON

IATA = re.compile(r"^[A-Z]{3}$")
OFFER_SOURCES = [name for name in SOURCES_BY_NAME if name != "deal_feeds"]


def run_source(make_ctx, name, wl=None) -> SourceResult:
    ctx = make_ctx(name, wl)
    result = SOURCES_BY_NAME[name]().run(ctx)
    assert ctx.fetcher.misses == [], f"źródło pytało o coś, czego nie ma w fixturze: {ctx.fetcher.misses}"
    return result


# ------------------------------------------------------------------ rejestr
def test_registry_is_consistent():
    names = [cls.name for cls in SOURCE_CLASSES]
    assert len(names) == len(set(names)) == 11
    assert all(cls.label for cls in SOURCE_CLASSES)
    assert [type(source) for source in build_sources()] == SOURCE_CLASSES


# -------------------------------------------------------- wspólne dla źródeł
@pytest.mark.parametrize("name", OFFER_SOURCES)
def test_source_parses_recorded_responses(make_ctx, name):
    result = run_source(make_ctx, name)
    assert result.errors == []
    assert result.offers, "źródło nie zwróciło żadnej oferty z nagranej odpowiedzi"
    assert result.requests_made > 0

    for offer in result.offers:
        assert offer.source == name
        assert IATA.match(offer.origin), offer
        assert IATA.match(offer.destination), offer
        assert offer.origin != offer.destination
        assert offer.price > 0
        assert re.fullmatch(r"[A-Z]{3}", offer.currency)
        assert isinstance(offer.departure_date, date) and offer.departure_date >= RECORDED_ON
        if offer.return_date is not None:
            assert offer.trip_type is TripType.ROUND_TRIP
            assert offer.return_date > offer.departure_date
        if offer.trip_type is TripType.ONE_WAY:
            assert offer.return_date is None
        assert offer.booking_url.startswith("https://")
        assert offer.stops is None or 0 <= offer.stops <= 4
        assert offer.duration_hours is None or 0 < offer.duration_hours < 80


@pytest.mark.parametrize(
    "name, kind, trip_types, currency",
    [
        ("rainbow", OfferKind.CHARTER, {TripType.ONE_WAY, TripType.ROUND_TRIP}, "PLN"),
        ("itaka", OfferKind.CHARTER, {TripType.ONE_WAY, TripType.ROUND_TRIP}, "PLN"),
        ("tui", OfferKind.CHARTER, {TripType.ROUND_TRIP}, "PLN"),
        ("tuifly", OfferKind.CHARTER, {TripType.ONE_WAY}, "EUR"),
        ("corendon", OfferKind.CHARTER, {TripType.ONE_WAY}, "EUR"),
        ("airarabia", OfferKind.LOWCOST, {TripType.ONE_WAY}, "PLN"),
        ("wizzair", OfferKind.LOWCOST, {TripType.ONE_WAY}, "PLN"),
        ("ryanair", OfferKind.LOWCOST, {TripType.ONE_WAY, TripType.ROUND_TRIP}, "PLN"),
        ("kiwi", OfferKind.SCHEDULED, {TripType.ONE_WAY, TripType.ROUND_TRIP}, "PLN"),
        ("skiplagged", OfferKind.SCHEDULED, {TripType.ONE_WAY}, "PLN"),
    ],
)
def test_source_kinds_and_trip_types(make_ctx, name, kind, trip_types, currency):
    offers = run_source(make_ctx, name).offers
    assert {offer.kind for offer in offers} == {kind}
    assert {offer.trip_type for offer in offers} == trip_types
    assert {offer.currency for offer in offers} == {currency}


# ------------------------------------------------------------ poszczególne
def test_kiwi_describes_connections(make_ctx):
    offers = run_source(make_ctx, "kiwi").offers
    assert {offer.destination for offer in offers} <= {"BKK", "DMK", "ZNZ", "BCN"}
    connecting = [offer for offer in offers if offer.stops]
    assert connecting, "Kiwi powinno zwracać loty z przesiadkami"
    for offer in connecting:
        assert offer.route_text.count("→") >= 2          # trasa wymienia lotniska przesiadek
        assert offer.route_text.startswith(offer.origin)
        assert offer.route_text.endswith(offer.destination)
        assert offer.carriers
    assert all(offer.booking_url.startswith("https://kiwi.com/") for offer in offers)
    round_trips = [offer for offer in offers if offer.trip_type is TripType.ROUND_TRIP]
    assert all(offer.return_date and offer.extra.get("return_route") for offer in round_trips)


def test_kiwi_fetches_return_legs_for_trip_building(make_ctx, monkeypatch):
    from flight_scanner.sources.kiwi import KiwiSource

    source = KiwiSource()
    calls = []

    def fake_search(ctx, origins, destinations, start, end, trip_type):
        calls.append((tuple(origins), tuple(destinations), start, end, trip_type))
        return []

    monkeypatch.setattr(source, "_search", fake_search)
    ctx = make_ctx("kiwi")
    source.run(ctx)
    home = tuple(ctx.watchlist.all_origins)
    reverse = [c for c in calls if c[1] == home]
    assert reverse, "Kiwi powinno szukać też lotów z kierunku do domu"
    assert {c[0] for c in reverse} == {("BKK", "DMK"), ("ZNZ",), ("BCN",)}
    assert all(c[4] is TripType.ONE_WAY for c in reverse)
    # powroty zaczynają się po najkrótszym pobycie i sięgają za okno wylotów
    assert min(c[2] for c in reverse) == ctx.date_from + timedelta(days=7)
    assert max(c[3] for c in reverse) == ctx.date_to + timedelta(days=28)


def test_kiwi_return_legs_can_be_switched_off(make_ctx):
    wl = parse_watchlist({**FIXTURE_WATCHLIST, "search": {"days_to": 60, "combine_one_ways": False}})
    assert run_source(make_ctx, "kiwi", wl).returns == []
    assert run_source(make_ctx, "kiwi").returns


def test_kiwi_skips_trip_types_without_cap(make_ctx):
    wl = parse_watchlist({**FIXTURE_WATCHLIST, "destinations": [
        {"name": "Tajlandia", "airports": ["BKK"], "one_way_max": 1500}]})
    offers = run_source(make_ctx, "kiwi", wl).offers
    assert offers and {offer.trip_type for offer in offers} == {TripType.ONE_WAY}


def test_kiwi_reports_missing_answers_as_errors(make_ctx, monkeypatch):
    ctx = make_ctx("kiwi")
    monkeypatch.setattr(ctx.fetcher, "fetch_text", lambda *a, **k: None)
    monkeypatch.setattr(ctx.fetcher, "fetch_json", lambda *a, **k: None)
    result = SOURCES_BY_NAME["kiwi"]().run(ctx)
    assert result.offers == [] and result.errors


def test_skiplagged_reads_route_from_deeplink(make_ctx):
    offers = run_source(make_ctx, "skiplagged").offers
    connecting = [offer for offer in offers if offer.stops]
    assert connecting
    for offer in connecting:
        hops = offer.route_text.split(" → ")
        assert hops[0] == offer.origin and hops[-1] == offer.destination
        assert len(hops) >= 3
    assert all(offer.booking_url.startswith("https://skiplagged.com/flights/") for offer in offers)


def test_skiplagged_needs_one_way_enabled(make_ctx):
    wl = parse_watchlist({**FIXTURE_WATCHLIST, "search": {"one_way": False}})
    result = SOURCES_BY_NAME["skiplagged"]().run(make_ctx("skiplagged", wl))
    assert result.skipped_reason and not result.offers


def test_ryanair_only_looks_at_watched_short_haul(make_ctx):
    result = run_source(make_ctx, "ryanair")
    assert {offer.destination for offer in result.offers} == {"BCN"}
    round_trips = [o for o in result.offers if o.trip_type is TripType.ROUND_TRIP]
    assert round_trips and all(7 <= o.nights <= 28 for o in round_trips)
    assert all("ryanair.com" in o.booking_url and "BCN" in o.booking_url for o in result.offers)


def test_ryanair_skipped_for_long_haul_only_watchlist(make_ctx):
    wl = parse_watchlist({"destinations": [{"name": "Bali", "airports": ["DPS"], "one_way_max": 1}]})
    result = SOURCES_BY_NAME["ryanair"]().run(make_ctx("ryanair", wl))
    assert "Ryanair" in result.skipped_reason
    assert result.requests_made == 0


def test_rainbow_one_way_flights_have_times_and_deep_links(make_ctx):
    offers = run_source(make_ctx, "rainbow").offers
    assert any(offer.departure_time for offer in offers if offer.trip_type is TripType.ONE_WAY)
    assert all(offer.booking_url.startswith("https://r.pl/") for offer in offers)
    assert all(offer.stops == 0 for offer in offers)


def test_rainbow_ignores_placeholder_prices():
    from flight_scanner.sources.rainbow import RainbowSource

    item = {"Cena": 9998, "TerminWyjazdu": "2027-01-30T00:00:00", "Klucz": "BKK"}
    assert RainbowSource()._listing_offer(item, TripType.ONE_WAY, "https://r.pl/x") is None


def test_rainbow_does_not_send_a_real_birthdate():
    from flight_scanner.sources.rainbow import _adult_birthdate

    assert _adult_birthdate(date(2026, 12, 28)) == "1996-01-01"


def test_itaka_links_are_shortened(make_ctx):
    from flight_scanner.sources.itaka import _short_booking_url

    long_url = ("https://www.itaka.pl/booking?q=abc%3D&adultsNumber=1&carrierCodes=%5B%5D"
                "&tenant=t&locale=pl&flightType=oneWayTicket&sortBy=priceAsc")
    assert _short_booking_url(long_url) == (
        "https://www.itaka.pl/booking?q=abc%3D&adultsNumber=1&tenant=t&locale=pl&flightType=oneWayTicket"
    )
    assert _short_booking_url("https://www.itaka.pl/inna-strona?x=1") == "https://www.itaka.pl/inna-strona?x=1"
    assert _short_booking_url("") == ""
    offers = run_source(make_ctx, "itaka").offers
    assert all("destinationIataCodes" not in offer.booking_url for offer in offers)
    assert all(len(offer.booking_url) < 700 for offer in offers)


def test_itaka_reports_layout_change(make_ctx, monkeypatch):
    ctx = make_ctx("itaka")
    monkeypatch.setattr(ctx.fetcher, "fetch_text", lambda *a, **k: "<html>nowy układ strony</html>")
    result = SOURCES_BY_NAME["itaka"]().run(ctx)
    assert result.offers == [] and result.errors


def test_tui_round_trips_have_both_dates(make_ctx):
    offers = run_source(make_ctx, "tui").offers
    assert all(offer.return_date for offer in offers)
    assert all("tui.pl" in offer.booking_url for offer in offers)


def test_tuifly_departs_from_abroad(make_ctx):
    offers = run_source(make_ctx, "tuifly").offers
    assert not {offer.origin for offer in offers} & {"WAW", "KRK", "KTW", "GDN"}


def test_airarabia_marks_connection_via_hub(make_ctx):
    offers = run_source(make_ctx, "airarabia").offers
    via_hub = [offer for offer in offers if offer.stops == 1]
    assert via_hub and all(" → SHJ → " in offer.route_text or " → AUH → " in offer.route_text
                           for offer in via_hub)


def test_wizzair_fails_cleanly_without_api_version(make_ctx, monkeypatch):
    ctx = make_ctx("wizzair")
    monkeypatch.setattr(ctx.fetcher, "fetch_text", lambda *a, **k: "<html>brak adresu API</html>")
    result = SOURCES_BY_NAME["wizzair"]().run(ctx)
    assert result.offers == [] and "wersji API" in result.errors[0]


# ------------------------------------------------------------- klasa bazowa
class _Exploding(FlightSource):
    name = "boom"
    label = "Boom"

    def scan(self, ctx):
        raise RuntimeError("serwis padł")


class _NeedsDestinations(FlightSource):
    name = "needy"
    label = "Needy"
    needs_destinations = True

    def scan(self, ctx):
        return SourceResult(source=self.name)


def test_source_crash_becomes_an_error_not_an_exception(make_ctx):
    result = _Exploding().run(make_ctx("tuifly"))
    assert result.offers == [] and "RuntimeError" in result.errors[0]


def test_source_needing_destinations_is_skipped_without_them(make_ctx):
    result = _NeedsDestinations().run(make_ctx("tuifly", parse_watchlist({})))
    assert result.skipped_reason


def test_date_windows_cover_whole_range_without_overlap(settings):
    wl = parse_watchlist({"search": {"days_from": 3, "days_to": 100, "window_days": 30}})
    ctx = ScanContext(watchlist=wl, fetcher=None, settings=settings, today=date(2027, 1, 1))
    windows = list(ctx.date_windows())
    assert windows[0][0] == date(2027, 1, 4) and windows[-1][1] == date(2027, 4, 11)
    for (_, end), (start, _) in zip(windows, windows[1:]):
        assert (start - end).days == 1
    assert all((end - start).days <= 29 for start, end in windows)


def test_chunked():
    assert list(chunked(["a", "b", "c"], 2)) == [["a", "b"], ["c"]]
