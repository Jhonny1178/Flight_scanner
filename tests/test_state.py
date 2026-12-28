"""Pamięć skanera: wysłane alerty, wpisy, historia cen, kondycja źródeł."""

from datetime import date, datetime, timedelta

from flight_scanner.core.models import DealPost
from flight_scanner.core.state import StateStore

from conftest import make_offer

TODAY = date(2027, 1, 1)


def test_new_offer_is_sent_once(tmp_path):
    state = StateStore(tmp_path / "s.json")
    offer = make_offer(price=1000)
    assert state.check_offer(offer) == (True, None)
    state.mark_offer(offer)
    assert state.check_offer(offer) == (False, None)


def test_offer_is_resent_after_real_price_drop(tmp_path):
    state = StateStore(tmp_path / "s.json", price_drop_percent=10)
    state.mark_offer(make_offer(price=1000))
    assert state.check_offer(make_offer(price=950)) == (False, None)      # -5% to za mało
    assert state.check_offer(make_offer(price=900)) == (True, 1000.0)     # -10% wystarcza


def test_same_route_other_date_is_a_different_offer(tmp_path):
    state = StateStore(tmp_path / "s.json")
    state.mark_offer(make_offer(departure_date=date(2027, 1, 20)))
    assert state.check_offer(make_offer(departure_date=date(2027, 1, 21)))[0]


def test_state_survives_restart(tmp_path):
    path = tmp_path / "nested" / "s.json"
    state = StateStore(path)
    offer = make_offer(departure_date=date.today() + timedelta(days=30))
    post = DealPost(source="blog", title="t", url="https://example.com/a")
    state.mark_offer(offer)
    state.mark_post(post)
    state.record_price("Tajlandia|one_way", 1234.0)
    state.record_source_health("kiwi", ok=False)
    state.save()

    reloaded = StateStore(path)
    assert reloaded.check_offer(offer) == (False, None)
    assert not reloaded.is_new_post(post)
    assert reloaded.history["Tajlandia|one_way"]
    assert reloaded.health == {"kiwi": 1}


def test_corrupted_state_file_starts_fresh(tmp_path):
    path = tmp_path / "s.json"
    path.write_text("{to nie jest json")
    state = StateStore(path)
    assert state.alerts == {} and state.posts == {}


def test_state_without_path_does_not_write():
    state = StateStore(None)
    state.mark_offer(make_offer())
    state.save()        # nie może rzucić wyjątku


def test_prune_drops_departed_flights_and_old_posts(tmp_path):
    state = StateStore(tmp_path / "s.json")
    state.mark_offer(make_offer(departure_date=TODAY - timedelta(days=1)), now=datetime(2026, 12, 20))
    state.mark_offer(make_offer(departure_date=TODAY + timedelta(days=10)), now=datetime(2026, 12, 20))
    state.posts = {"https://old": "2026-01-01T00:00:00", "https://new": "2026-12-30T00:00:00"}
    state.history = {"k": {"2026-01-01": 100.0, "2026-12-30": 90.0}}
    state.prune(today=TODAY)
    assert len(state.alerts) == 1
    assert list(state.posts) == ["https://new"]
    assert state.history == {"k": {"2026-12-30": 90.0}}


def test_record_price_keeps_daily_minimum():
    state = StateStore(None)
    state.record_price("k", 1000, TODAY)
    state.record_price("k", 1200, TODAY)
    state.record_price("k", 900, TODAY)
    assert state.history["k"] == {TODAY.isoformat(): 900}


def test_price_context_needs_history_then_reports_lows():
    state = StateStore(None)
    assert state.price_context("k", 500, TODAY) is None
    for days_ago, price in ((10, 1500), (6, 1450), (3, 1550)):
        state.record_price("k", price, TODAY - timedelta(days=days_ago))
    assert state.price_context("k", 1400, TODAY) == "najtaniej od 10 dni"
    assert state.price_context("k", 1500, TODAY) is None

    state.record_price("k", 1000, TODAY - timedelta(days=1))      # jednorazowy dołek
    assert state.price_context("k", 1200, TODAY) == "19% poniżej typowej ceny"


def test_source_health_counts_consecutive_failures():
    state = StateStore(None)
    assert state.record_source_health("kiwi", ok=False) == 1
    assert state.record_source_health("kiwi", ok=False) == 2
    assert state.record_source_health("kiwi", ok=True) == 0
    assert "kiwi" not in state.health


def test_typical_price_is_median_of_daily_medians(tmp_path):
    path = tmp_path / "state.json"
    state = StateStore(path)
    key = state.typical_key("one_way", "BKK")
    assert state.typical_price(key) is None
    for day, value in ((1, 1500), (2, 1700), (3, 2500)):
        state.record_typical(key, value, date(2027, 1, day))
    state.record_typical(key, 1600, date(2027, 1, 3))            # ten sam dzień - nadpisuje
    assert state.typical_price(key) == 1600
    state.save()
    assert StateStore(path).typical_price(key) == 1600


def test_prune_forgets_old_typical_prices():
    state = StateStore(None)
    state.record_typical("one_way|BKK", 1500, date(2026, 9, 1))
    state.record_typical("one_way|BKK", 1700, date(2027, 1, 1))
    state.record_typical("one_way|DEL", 1300, date(2026, 9, 1))
    state.prune(date(2027, 1, 2))
    assert state.typical == {"one_way|BKK": {"2027-01-01": 1700}}
