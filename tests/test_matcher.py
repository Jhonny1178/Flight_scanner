"""Ocena ofert: limity kierunków, radar dalekich okazji, lotniska zagraniczne."""

from datetime import date, timedelta

import pytest

from flight_scanner.config.watchlist import parse_watchlist
from flight_scanner.core.matcher import DealMatcher
from flight_scanner.core.models import OfferKind, TripType

from conftest import FakeConverter, make_offer

TODAY = date(2027, 1, 1)


@pytest.fixture
def matcher():
    wl = parse_watchlist(
        {
            "origins": ["WAW", "KRK"],
            "nearby_origins": ["VIE"],
            "destinations": [
                {"name": "Tajlandia", "airports": ["BKK"], "one_way_max": 1300, "round_trip_max": 2400},
                {"name": "Bali", "airports": ["DPS"], "one_way_max": 1700},
            ],
            "search": {"max_stops": 2, "max_duration_hours": 40, "round_trip_nights": [7, 21],
                       "nearby_discount_pln": 150, "days_to": 90},
        }
    )
    return DealMatcher(wl, FakeConverter(), today=TODAY)


def test_offer_below_cap_is_a_deal(matcher):
    offer = make_offer(price=1299)
    verdict = matcher.evaluate(offer)
    assert verdict.is_deal and verdict.watch_name == "Tajlandia"
    assert offer.watch_name == "Tajlandia" and offer.price_cap_pln == 1300
    assert offer.price_pln == 1299


def test_offer_above_cap_is_tracked_but_not_a_deal(matcher):
    verdict = matcher.evaluate(make_offer(price=1301))
    assert not verdict.is_deal
    assert verdict.watch_name == "Tajlandia" and verdict.cap_pln == 1300
    assert "powyżej limitu" in verdict.reason


def test_foreign_currency_is_converted(matcher):
    offer = make_offer(price=300, currency="EUR")          # 1200 zł po kursie testowym
    assert matcher.evaluate(offer).is_deal
    assert offer.price_pln == 1200


def test_unknown_currency_is_rejected(matcher):
    verdict = matcher.evaluate(make_offer(price=10, currency="XXX"))
    assert not verdict.is_deal and not verdict.watch_name


def test_trip_type_without_cap_is_ignored(matcher):
    verdict = matcher.evaluate(make_offer(destination="DPS", trip_type=TripType.ROUND_TRIP,
                                          return_date=date(2027, 2, 1), price=500))
    assert not verdict.is_deal and verdict.cap_pln is None


def test_nearby_origin_needs_bigger_discount(matcher):
    cheap_enough = make_offer(origin="VIE", price=1150)
    too_close = make_offer(origin="VIE", price=1200)
    assert matcher.evaluate(cheap_enough).is_deal
    assert not matcher.evaluate(too_close).is_deal
    assert cheap_enough.price_cap_pln == 1150
    assert cheap_enough.extra["base_cap_pln"] == 1300
    assert any("zagranicy" in badge for badge in cheap_enough.badges)


def test_scheduled_flight_from_unlisted_airport_is_ignored(matcher):
    verdict = matcher.evaluate(make_offer(origin="FRA", price=500))
    assert not verdict.is_deal and verdict.watch_name == ""


def test_charter_from_any_airport_counts(matcher):
    offer = make_offer(origin="FRA", price=900, kind=OfferKind.CHARTER)
    assert matcher.evaluate(offer).is_deal


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({"stops": 3}, "przesiadek"),
        ({"duration_hours": 41.0}, "podróż"),
        ({"departure_date": TODAY + timedelta(days=91)}, "wylot za"),
        ({"trip_type": TripType.ROUND_TRIP, "return_date": date(2027, 1, 23), "price": 2000}, "pobyt"),
    ],
)
def test_structural_limits(matcher, overrides, reason):
    verdict = matcher.evaluate(make_offer(**overrides))
    assert not verdict.is_deal
    assert reason in verdict.reason


def test_charter_round_trip_ignores_nights_range(matcher):
    offer = make_offer(kind=OfferKind.CHARTER, trip_type=TripType.ROUND_TRIP,
                       return_date=date(2027, 1, 25), price=2000)     # 5 nocy
    assert matcher.evaluate(offer).is_deal


def test_past_departure_is_rejected(matcher):
    assert not matcher.evaluate(make_offer(departure_date=TODAY - timedelta(days=1))).is_deal


# ------------------------------------------------------------------ radar
def test_radar_catches_cheap_long_haul_charter(matcher):
    offer = make_offer(destination="ZNZ", kind=OfferKind.CHARTER, price=1400,
                       departure_date=TODAY + timedelta(days=10))
    verdict = matcher.evaluate(offer)
    assert verdict.is_deal
    assert verdict.watch_name.startswith("Radar") and "Afryka" in verdict.watch_name


def test_radar_ignores_far_dates(matcher):
    offer = make_offer(destination="ZNZ", price=900, departure_date=TODAY + timedelta(days=40))
    verdict = matcher.evaluate(offer)
    assert not verdict.is_deal and verdict.watch_name == ""


def test_radar_ignores_short_haul(matcher):
    verdict = matcher.evaluate(make_offer(destination="BCN", price=50,
                                          departure_date=TODAY + timedelta(days=5)))
    assert not verdict.is_deal and verdict.watch_name == ""


def test_radar_can_be_disabled():
    wl = parse_watchlist({"charter_radar": {"enabled": False}})
    matcher = DealMatcher(wl, FakeConverter(), today=TODAY)
    offer = make_offer(destination="ZNZ", price=100, departure_date=TODAY + timedelta(days=5))
    assert not matcher.evaluate(offer).is_deal


def test_select_deals_filters(matcher):
    offers = [make_offer(price=1000), make_offer(price=5000), make_offer(destination="BCN")]
    assert [o.price for o in matcher.select_deals(offers)] == [1000]


# ------------------------------------------- czartery na bliskie kierunki
def near_matcher(**radar):
    wl = parse_watchlist({
        "origins": ["WAW", "KTW"],
        "nearby_origins": ["BER"],
        "charter_radar": {"max_days_ahead": 45, "one_way_caps": {"NEAR": 200, "EUROPE": 150},
                          "round_trip_caps": {"NEAR": 500}, **radar},
    })
    return DealMatcher(wl, FakeConverter(), today=TODAY)


def near_charter(**overrides):
    values = dict(kind=OfferKind.CHARTER, origin="KTW", destination="HRG", price=149,
                  departure_date=TODAY + timedelta(days=3))
    values.update(overrides)
    return make_offer(**values)


def test_dirt_cheap_near_charter_is_a_gem():
    offer = near_charter()
    verdict = near_matcher().evaluate(offer)
    assert verdict.is_deal and verdict.cap_pln == 200
    assert offer.watch_name.startswith("Radar") and "Bliski zasięg" in offer.watch_name


def test_near_charter_above_its_cap_is_not():
    assert not near_matcher().evaluate(near_charter(price=260)).is_deal
    round_trip = near_charter(price=480, trip_type=TripType.ROUND_TRIP)
    assert near_matcher().evaluate(round_trip).is_deal                  # limit w dwie strony: 500


def test_regular_flight_to_near_destination_is_never_radar_material():
    # zwykłe loty do Egiptu czy Hiszpanii użytkownik znajdzie sam - radar ich nie rusza
    for kind in (OfferKind.LOWCOST, OfferKind.SCHEDULED):
        verdict = near_matcher().evaluate(near_charter(kind=kind, price=49))
        assert not verdict.is_deal and verdict.watch_name == ""


def test_near_charter_needs_a_cap_for_its_region():
    wl = parse_watchlist({"origins": ["KTW"]})                         # domyślnie brak limitu NEAR
    verdict = DealMatcher(wl, FakeConverter(), today=TODAY).evaluate(near_charter())
    assert not verdict.is_deal and verdict.watch_name == ""


def test_european_charter_uses_the_europe_cap():
    matcher = near_matcher()
    assert matcher.evaluate(near_charter(destination="HER", price=140)).is_deal
    assert not matcher.evaluate(near_charter(destination="HER", price=190)).is_deal


def test_near_charter_from_abroad_must_be_cheaper_by_the_travel_cost():
    # limit 200 zł minus 150 zł na dojazd do Berlina = 50 zł
    assert not near_matcher().evaluate(near_charter(origin="BER", price=120)).is_deal
    assert near_matcher().evaluate(near_charter(origin="BER", price=45)).is_deal


def test_return_leg_to_poland_is_never_a_deal():
    # Rainbow sprzedaje też powroty (Dżerba → Katowice); to nie jest okazja wyjazdowa
    verdict = near_matcher().evaluate(near_charter(origin="DJE", destination="KTW", price=99))
    assert not verdict.is_deal and verdict.watch_name == ""
