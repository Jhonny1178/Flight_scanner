"""Silnik: od ofert ze źródeł do wiadomości - deduplikacja, podział, pamięć."""

from datetime import date, timedelta

import pytest

from flight_scanner.config.settings import Settings
from flight_scanner.config.watchlist import parse_watchlist
from flight_scanner.core.engine import ScanEngine
from flight_scanner.core.models import DealPost, OfferKind, SourceResult, TripType
from flight_scanner.core.state import StateStore
from flight_scanner.sources.base import FlightSource

from conftest import FakeConverter, make_offer

TODAY = date(2027, 1, 1)


class StubSource(FlightSource):
    """Źródło oddające z góry ustalone oferty."""

    label = "Stub"

    def __init__(self, name="stub", offers=(), posts=(), errors=(), returns=()):
        self.name = name
        self._offers, self._posts, self._errors = list(offers), list(posts), list(errors)
        self._returns = list(returns)

    def scan(self, ctx):
        return SourceResult(source=self.name, offers=list(self._offers), posts=list(self._posts),
                            errors=list(self._errors), returns=list(self._returns))


class FakeFetcher:
    request_count = 0

    def clone(self):
        return FakeFetcher()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


class RecordingNotifier:
    """Notifier zapisujący, co miałby wysłać."""

    def __init__(self, configured=True, deliver=True):
        self.configured, self.deliver = configured, deliver
        self.groups, self.posts, self.messages, self.combos = [], [], [], []

    def is_configured(self):
        return self.configured

    def format_group(self, trip_type, watch_name, offers, hidden_count=0):
        return f"{trip_type.value}|{watch_name}|{[o.price for o in offers]}|+{hidden_count}"

    def format_posts(self, posts):
        return "posts|" + ",".join(p.title for p in posts)

    def send_group(self, trip_type, watch_name, offers, hidden_count=0):
        self.groups.append((trip_type, watch_name, list(offers), hidden_count))
        return self.deliver

    def format_combos(self, watch_name, combos, hidden_count=0):
        return f"combo|{watch_name}|{[c.total_pln for c in combos]}|+{hidden_count}"

    def send_combos(self, watch_name, combos, hidden_count=0):
        self.combos.append((watch_name, list(combos), hidden_count))
        return self.deliver

    def send_posts(self, posts, per_message=8):
        self.posts.append(list(posts))
        return len(posts) if self.deliver else 0

    def send_message(self, text, **kwargs):
        self.messages.append(text)
        return self.deliver


WATCHLIST = {
    "origins": ["WAW", "KRK"],
    "nearby_origins": ["VIE"],
    "destinations": [
        {"name": "Tajlandia", "airports": ["BKK"], "one_way_max": 1300, "round_trip_max": 2400},
        {"name": "Bali", "airports": ["DPS"], "one_way_max": 1700, "round_trip_max": 3000},
    ],
    "alerts": {"max_offers_per_message": 3},
}


def build(sources, tmp_path=None, notifier=None, watchlist=None, state=None, **kwargs):
    notifier = notifier or RecordingNotifier()
    state = state or StateStore(tmp_path / "state.json" if tmp_path else None)
    engine = ScanEngine(
        sources=sources,
        watchlist=parse_watchlist(watchlist or WATCHLIST),
        settings=Settings(),
        fetcher=FakeFetcher(),
        notifier=notifier,
        state=state,
        converter=FakeConverter(),
        today=TODAY,
        **kwargs,
    )
    return engine, notifier, state


def test_one_way_and_round_trip_go_out_as_separate_messages():
    offers = [
        make_offer(price=1200),
        make_offer(price=2300, trip_type=TripType.ROUND_TRIP, return_date=date(2027, 2, 3)),
    ]
    engine, notifier, _ = build([StubSource(offers=offers)])
    report = engine.run()
    assert report.messages_sent == 2 and report.new_deals == 2
    assert [(g[0], g[1]) for g in notifier.groups] == [
        (TripType.ONE_WAY, "Tajlandia"),          # w jedną stronę zawsze pierwsze
        (TripType.ROUND_TRIP, "Tajlandia"),
    ]


def test_each_destination_gets_its_own_message():
    offers = [make_offer(price=1200), make_offer(price=1600, destination="DPS")]
    engine, notifier, _ = build([StubSource(offers=offers)])
    engine.run()
    assert sorted(g[1] for g in notifier.groups) == ["Bali", "Tajlandia"]


def test_offers_above_cap_are_not_sent():
    engine, notifier, _ = build([StubSource(offers=[make_offer(price=1301)])])
    report = engine.run()
    assert report.deals_total == 0 and notifier.groups == []
    assert report.snapshots[0].best_price == 1301        # ale cena trafia do podsumowania


def test_same_flight_from_two_sources_is_reported_once_at_lower_price():
    engine, notifier, _ = build([
        StubSource("kiwi", offers=[make_offer(source="kiwi", price=1250)]),
        StubSource("skiplagged", offers=[make_offer(source="skiplagged", price=1190)]),
    ])
    report = engine.run()
    assert report.offers_total == 2 and report.new_deals == 1
    (sent,) = notifier.groups[0][2]
    assert sent.source == "skiplagged" and sent.price == 1190


def test_message_is_capped_and_shows_distinct_routes_first():
    offers = [make_offer(price=1000 + i, departure_date=date(2027, 1, 10 + i)) for i in range(6)]
    offers.append(make_offer(origin="KRK", price=1250))
    engine, notifier, _ = build([StubSource(offers=offers)])
    engine.run()
    _, _, shown, hidden = notifier.groups[0]
    assert len(shown) == 3 and hidden == 4
    assert {o.origin for o in shown} == {"WAW", "KRK"}       # druga trasa nie ginie pod terminami
    assert shown[0].price == 1000


def test_foreign_departures_do_not_crowd_out_domestic_ones():
    watchlist = {"charter_radar": {"enabled": True}, "alerts": {"max_offers_per_message": 3}}
    soon = TODAY + timedelta(days=5)
    foreign = [make_offer(origin=code, destination="ZNZ", kind=OfferKind.CHARTER, price=400 + i,
                          departure_date=soon)
               for i, code in enumerate(["AMS", "EIN", "MUC", "DUS"])]
    domestic = [make_offer(origin="WAW", destination="ZNZ", kind=OfferKind.CHARTER, price=1400,
                           departure_date=soon)]
    engine, notifier, _ = build([StubSource(offers=foreign + domestic)], watchlist=watchlist)
    engine.run()
    shown = notifier.groups[0][2]
    assert [o.origin for o in shown] == ["AMS", "EIN", "WAW"]


def test_already_sent_offer_is_not_repeated(tmp_path):
    source = StubSource(offers=[make_offer(price=1200, departure_date=date.today() + timedelta(days=20))])
    kwargs = dict(tmp_path=tmp_path, watchlist=WATCHLIST)
    engine, notifier, _ = build([source], **kwargs)
    engine.today = engine.matcher.today = date.today()
    assert engine.run().messages_sent == 1

    engine, notifier, _ = build([source], **kwargs)          # kolejny przebieg, stan z pliku
    engine.today = engine.matcher.today = date.today()
    report = engine.run()
    assert report.deals_total == 1 and report.new_deals == 0 and notifier.groups == []


def test_price_drop_triggers_a_new_alert_with_badge():
    state = StateStore(None, price_drop_percent=7)
    engine, _, _ = build([StubSource(offers=[make_offer(price=1200)])], state=state)
    engine.run()
    engine, notifier, _ = build([StubSource(offers=[make_offer(price=1000)])], state=state)
    engine.run()
    (offer,) = notifier.groups[0][2]
    assert any("było" in badge for badge in offer.badges)


def test_failed_delivery_is_retried_next_run():
    state = StateStore(None)
    source = StubSource(offers=[make_offer(price=1200)])
    engine, _, _ = build([source], notifier=RecordingNotifier(deliver=False), state=state)
    assert engine.run().messages_sent == 0
    engine, notifier, _ = build([source], state=state)
    assert engine.run().messages_sent == 1


def test_dry_run_sends_nothing_and_keeps_state_untouched(tmp_path):
    engine, notifier, state = build([StubSource(offers=[make_offer(price=1200)])], tmp_path=tmp_path)
    report = engine.run(dry_run=True)
    assert notifier.groups == [] and report.messages_sent == 0
    assert len(report.previews) == 1 and "Tajlandia" in report.previews[0]
    assert state.alerts == {}
    assert not (tmp_path / "state.json").exists()


def test_unconfigured_telegram_behaves_like_preview():
    engine, notifier, _ = build([StubSource(offers=[make_offer(price=1200)])],
                                notifier=RecordingNotifier(configured=False))
    report = engine.run()
    assert notifier.groups == [] and report.previews


def test_posts_are_sent_once_and_respect_caps():
    posts = [
        DealPost(source="blog", title="Bangkok za 1999 zł", url="https://b/1", watch_name="Tajlandia",
                 price=1999, currency="PLN", trip_type=TripType.ROUND_TRIP),
        DealPost(source="blog", title="Bangkok za 3500 zł", url="https://b/2", watch_name="Tajlandia",
                 price=3500, currency="PLN", trip_type=TripType.ROUND_TRIP),
        DealPost(source="blog", title="Bangkok z Warszawy, cena w środku", url="https://b/3",
                 watch_name="Tajlandia", from_poland=True),
        DealPost(source="blog", title="Bangkok from Lisbon, no price", url="https://b/5",
                 watch_name="Tajlandia"),                          # bez ceny i nie z Polski = szum
        DealPost(source="blog", title="Bangkok za 500 EUR", url="https://b/4", watch_name="Tajlandia",
                 price=500, currency="EUR"),                       # 2000 zł, bez typu = w dwie strony
    ]
    state = StateStore(None)
    engine, notifier, _ = build([StubSource(posts=posts)], state=state)
    report = engine.run()
    assert report.posts_matched == 3 and report.posts_sent == 3
    assert {p.url for p in notifier.posts[0]} == {"https://b/1", "https://b/3", "https://b/4"}

    engine, notifier, _ = build([StubSource(posts=posts)], state=state)
    assert engine.run().posts_matched == 0 and notifier.posts == []


def test_broken_source_does_not_stop_the_others():
    engine, notifier, _ = build([
        StubSource("zepsute", errors=["HTTP 500"]),
        StubSource("dobre", offers=[make_offer(price=1200)]),
    ])
    report = engine.run()
    assert report.success and report.messages_sent == 1
    assert [r.source for r in report.source_results] == ["zepsute", "dobre"]


def test_run_fails_only_when_every_source_fails():
    engine, _, _ = build([StubSource("a", errors=["x"]), StubSource("b", errors=["y"])])
    assert not engine.run().success


def test_health_alert_after_three_failed_runs():
    state = StateStore(None)
    notifier = RecordingNotifier()
    for _ in range(3):
        engine, _, _ = build([StubSource("kiwi", errors=["HTTP 403"]),
                              StubSource("ok", offers=[])], notifier=notifier, state=state)
        engine.run()
    assert len(notifier.messages) == 1 and "kiwi" in notifier.messages[0]

    engine, _, _ = build([StubSource("kiwi", errors=["HTTP 403"])], notifier=notifier, state=state)
    engine.run()
    assert len(notifier.messages) == 1                       # bez spamu przy kolejnych porażkach


def test_parallel_run_keeps_source_order_and_results():
    sources = [StubSource(f"s{i}", offers=[make_offer(price=1000 + i, departure_date=date(2027, 1, 10 + i))])
               for i in range(6)]
    engine, notifier, _ = build(sources, max_workers=4)
    report = engine.run()
    assert [r.source for r in report.source_results] == [f"s{i}" for i in range(6)]
    assert report.offers_total == 6 and report.new_deals == 6


def test_price_history_is_recorded_per_destination_and_trip_type():
    engine, _, state = build([StubSource(offers=[make_offer(price=1500), make_offer(price=1250)])])
    engine.run()
    assert state.history["Tajlandia|one_way"] == {TODAY.isoformat(): 1250}


# ------------------------------------------------------- podróże składane
COMBO_WATCHLIST = {
    "origins": ["WAW", "KRK"],
    "nearby_origins": ["VIE"],
    "destinations": [
        {"name": "Azja", "airports": ["DEL", "BKK", "KTM"], "one_way_max": 1000, "round_trip_max": 2000},
    ],
    "search": {"round_trip_nights": [7, 28], "nearby_discount_pln": 150},
}


def leg_out(destination="DEL", price=900, day=10, origin="WAW"):
    return make_offer(origin=origin, destination=destination, price=price, departure_date=date(2027, 1, day))


def leg_back(origin="BKK", price=950, day=30, destination="KRK"):
    return make_offer(origin=origin, destination=destination, price=price, departure_date=date(2027, 1, day))


def test_two_one_ways_are_combined_into_an_open_jaw_trip():
    source = StubSource(offers=[leg_out("DEL", 900)], returns=[leg_back("BKK", 950)])
    engine, notifier, _ = build([source], watchlist=COMBO_WATCHLIST)
    report = engine.run()
    assert report.combos_new == 1
    watch_name, (combo,), hidden = notifier.combos[0]
    assert watch_name == "Azja" and hidden == 0
    assert combo.total_pln == 1850 and combo.nights == 20
    assert combo.open_jaw and combo.outbound.destination == "DEL" and combo.inbound.origin == "BKK"


def test_expensive_outbound_still_combines_when_total_fits():
    # 1100 zł to za dużo na alert w jedną stronę, ale z powrotem za 800 mieści się w 2000
    source = StubSource(offers=[leg_out("DEL", 1100)], returns=[leg_back("DEL", 800)])
    engine, notifier, _ = build([source], watchlist=COMBO_WATCHLIST)
    engine.run()
    assert notifier.groups == []
    (combo,) = notifier.combos[0][1]
    assert combo.total_pln == 1900 and not combo.open_jaw


@pytest.mark.parametrize(
    "outbound, inbound, why",
    [
        (leg_out(price=1200), leg_back(price=950), "razem powyżej limitu"),
        (leg_out(day=10), leg_back(day=13), "za krótki pobyt"),
        (leg_out(day=1), leg_back(day=31), "za długi pobyt"),
        (leg_out(day=20), leg_back(day=10), "powrót przed wylotem"),
        (leg_out(), leg_back(origin="NBO"), "powrót z miejsca spoza kierunku"),
        (leg_out(), leg_back(destination="LIS"), "powrót nie do domu"),
        (leg_out(), make_offer(origin="BKK", destination="KRK", price=500, stops=5,
                               departure_date=date(2027, 1, 30)), "za dużo przesiadek"),
    ],
)
def test_combos_that_do_not_make_sense_are_dropped(outbound, inbound, why):
    engine, notifier, _ = build([StubSource(offers=[outbound], returns=[inbound])],
                                watchlist=COMBO_WATCHLIST)
    assert engine.run().combos_new == 0, why
    assert notifier.combos == []


def test_return_to_nearby_airport_lowers_the_cap():
    watchlist = COMBO_WATCHLIST
    fits = StubSource(offers=[leg_out(price=900)], returns=[leg_back(price=940, destination="VIE")])
    too_much = StubSource(offers=[leg_out(price=900)], returns=[leg_back(price=960, destination="VIE")])
    assert build([fits], watchlist=watchlist)[0].run().combos_new == 1          # 1840 <= 1850
    assert build([too_much], watchlist=watchlist)[0].run().combos_new == 0      # 1860 > 1850


def test_only_cheapest_combo_per_city_pair_is_kept():
    source = StubSource(
        offers=[leg_out("DEL", 900, day=10), leg_out("DEL", 850, day=11), leg_out("KTM", 950, day=10)],
        returns=[leg_back("BKK", 950, day=30), leg_back("BKK", 900, day=29)],
    )
    engine, notifier, _ = build([source], watchlist=COMBO_WATCHLIST)
    engine.run()
    combos = notifier.combos[0][1]
    assert [(c.outbound.destination, c.inbound.origin, c.total_pln) for c in combos] == [
        ("DEL", "BKK", 1750), ("KTM", "BKK", 1850)]


def test_combo_is_not_repeated_and_can_be_switched_off():
    state = StateStore(None)
    source = StubSource(offers=[leg_out()], returns=[leg_back()])
    assert build([source], watchlist=COMBO_WATCHLIST, state=state)[0].run().combos_new == 1
    assert build([source], watchlist=COMBO_WATCHLIST, state=state)[0].run().combos_new == 0

    off = {**COMBO_WATCHLIST, "search": {"combine_one_ways": False}}
    assert build([source], watchlist=off)[0].run().combos_new == 0


def test_combos_show_up_in_dry_run_preview():
    source = StubSource(offers=[leg_out()], returns=[leg_back()])
    engine, _, state = build([source], watchlist=COMBO_WATCHLIST)
    report = engine.run(dry_run=True)
    assert any(text.startswith("combo|Azja") for text in report.previews)
    assert state.alerts == {}


# ------------------------------------------- trasy: przylot tu, powrót stamtąd
TRIP_WATCHLIST = {
    "origins": ["WAW", "KRK"],
    "nearby_origins": ["VIE"],
    "destinations": [
        {"name": "Indie – Delhi", "airports": ["DEL"], "one_way_max": 1000, "round_trip_max": 2000},
        {"name": "Nepal", "airports": ["KTM"], "one_way_max": 1000, "round_trip_max": 2000},
    ],
    "trips": [{"name": "Delhi → Katmandu", "arrive": ["DEL"], "depart": ["KTM"], "max_total": 2000}],
}


def test_trip_plan_joins_two_different_destinations():
    source = StubSource(offers=[leg_out("DEL", 950)], returns=[leg_back("KTM", 1000)])
    engine, notifier, _ = build([source], watchlist=TRIP_WATCHLIST)
    report = engine.run()
    assert [name for name, _, _ in notifier.combos] == ["Delhi → Katmandu"]
    (combo,) = notifier.combos[0][1]
    assert (combo.outbound.destination, combo.inbound.origin, combo.total_pln) == ("DEL", "KTM", 1950)
    assert combo.open_jaw and combo.cap_pln == 2000
    assert report.combos == [combo]


def test_trip_plan_ignores_the_reverse_direction():
    # przylot do Katmandu i powrót z Delhi to nie jest zamówiona trasa
    source = StubSource(offers=[leg_out("KTM", 900)], returns=[leg_back("DEL", 900)])
    engine, notifier, _ = build([source], watchlist=TRIP_WATCHLIST)
    assert engine.run().combos_new == 0


def test_trip_plan_can_have_its_own_length_of_stay():
    watchlist = {**TRIP_WATCHLIST, "trips": [{**TRIP_WATCHLIST["trips"][0], "nights": [25, 40]}]}
    short = StubSource(offers=[leg_out("DEL", 900, day=10)], returns=[leg_back("KTM", 900, day=30)])
    assert build([short], watchlist=watchlist)[0].run().combos_new == 0       # 20 nocy to za mało
    assert build([short], watchlist=TRIP_WATCHLIST)[0].run().combos_new == 1  # domyślnie 7-28


def test_report_keeps_cheapest_combo_even_above_limit():
    source = StubSource(offers=[leg_out("DEL", 1500)], returns=[leg_back("KTM", 1400)])
    engine, notifier, _ = build([source], watchlist=TRIP_WATCHLIST)
    report = engine.run()
    assert report.combos == [] and notifier.combos == []
    assert [(c.watch_name, c.total_pln) for c in report.combo_snapshots] == [("Delhi → Katmandu", 2900)]


# --------------------------------------------------------- dane dla strony
def test_report_collects_all_sensible_offers_for_the_site():
    offers = [
        make_offer(destination="BKK", price=900),                    # okazja
        make_offer(destination="BKK", price=1900),                   # powyżej limitu - też na stronę
        make_offer(destination="LIS", price=300),                    # poza listą kierunków
        make_offer(destination="BKK", price=800, stops=6),           # za dużo przesiadek
        make_offer(destination="BKK", price=700, departure_date=TODAY - timedelta(days=1)),
        make_offer(destination="BKK", price=50, currency="XXX"),     # nieznana waluta
    ]
    engine, _, _ = build([StubSource(offers=offers)])
    report = engine.run()
    assert sorted(o.price for o in report.evaluated) == [300, 900, 1900]
    assert [o.extra["deal"] for o in sorted(report.evaluated, key=lambda o: o.price)] == [False, True, False]


def test_report_keeps_posts_even_when_already_sent():
    post = DealPost(source="blog", title="Bangkok za 1999 zł", url="https://b/1", watch_name="Tajlandia",
                    price=1999, currency="PLN", trip_type=TripType.ROUND_TRIP)
    state = StateStore(None)
    first = build([StubSource(posts=[post])], state=state)[0].run()
    second = build([StubSource(posts=[post])], state=state)[0].run()
    assert first.posts_matched == 1 and second.posts_matched == 0     # Telegram: tylko raz
    assert second.posts == [post]                                     # strona: nadal widoczny


def test_typical_price_is_median_of_everything_found_for_an_airport():
    prices = [1000, 1200, 1400, 1600, 3000]
    offers = [make_offer(destination="BKK", price=p, departure_date=date(2027, 1, 10 + i))
              for i, p in enumerate(prices)]
    engine, _, state = build([StubSource(offers=offers)])
    report = engine.run()
    assert {o.extra["typical_pln"] for o in report.evaluated} == {1400}
    assert state.typical == {"one_way|BKK": {TODAY.isoformat(): 1400}}


def test_typical_price_needs_a_decent_sample():
    offers = [make_offer(destination="BKK", price=p, departure_date=date(2027, 1, 10 + i))
              for i, p in enumerate([1000, 1200])]
    engine, _, state = build([StubSource(offers=offers)])
    report = engine.run()
    assert all("typical_pln" not in o.extra for o in report.evaluated)
    assert state.typical == {}
