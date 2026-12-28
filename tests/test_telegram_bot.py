"""Formatowanie i wysyłka wiadomości Telegram."""

from datetime import date, datetime
from unittest.mock import MagicMock

import pytest
import requests

from flight_scanner.core.models import DealPost, OfferKind, TripCombo, TripType
from flight_scanner.notifiers import telegram_bot
from flight_scanner.notifiers.telegram_bot import Destination, TelegramNotifier, money

from conftest import make_offer


def _response(status=200, body=None, text=""):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = body if body is not None else {"ok": True}
    response.text = text
    return response


@pytest.fixture
def session():
    mock = MagicMock()
    mock.post.return_value = _response()
    return mock


@pytest.fixture
def notifier(session, monkeypatch):
    monkeypatch.setattr(telegram_bot.time, "sleep", lambda seconds: None)
    return TelegramNotifier(token="123:ABC", chat_id="42", session=session)


def spaces(text: str) -> str:
    """Kwoty używają twardych spacji (żeby Telegram nie łamał "1 299 zł") - testy porównują zwykłe."""
    return text.replace("\xa0", " ")


def test_money_uses_polish_grouping_with_hard_spaces():
    assert money(1299) == "1\xa0299\xa0zł"
    assert spaces(money(999.6)) == "1 000 zł"


def test_format_offer_one_way_with_connections(notifier):
    offer = make_offer(
        price=1276, origin="WAW", destination="ZNZ", stops=2, duration_hours=18.4,
        departure_date=date(2027, 1, 24), departure_time=datetime(2027, 1, 24, 9, 45),
        route_text="WAW → MXP → HRG → ZNZ", carriers=["Wizz Air", "Air Cairo"],
        operator="Kiwi.com", booking_url="https://kiwi.com/u/abc?x=1&y=2",
        extra={"self_transfer": True},
    )
    offer.price_pln = 1276
    text = spaces(notifier.format_offer(offer))
    assert "<b>1 276 zł</b>" in text
    assert "Warszawa (WAW) → <b>Zanzibar (ZNZ)</b>, Tanzania" in text
    assert "24.01.2027 09:45" in text
    assert "18 h · 2 przesiadki · self-transfer" in text
    assert "🛫 WAW → MXP → HRG → ZNZ" in text
    assert "Wizz Air, Air Cairo · Kiwi.com" in text
    assert 'href="https://kiwi.com/u/abc?x=1&amp;y=2"' in text      # & musi być zakodowany


def test_format_offer_round_trip_and_foreign_currency(notifier):
    offer = make_offer(
        price=100, currency="EUR", trip_type=TripType.ROUND_TRIP, kind=OfferKind.CHARTER,
        departure_date=date(2027, 1, 4), return_date=date(2027, 1, 18), stops=0,
    )
    offer.price_pln = 443
    offer.badges = ["wylot z zagranicy (Holandia)"]
    text = spaces(notifier.format_offer(offer))
    assert "<b>443 zł</b> <i>(100 EUR)</i>" in text
    assert "↩️" in text and "(14 nocy)" in text
    assert "bez przesiadek" in text
    assert "🏷 wylot z zagranicy (Holandia)" in text
    assert "🛫" not in text                      # lot bezpośredni nie potrzebuje trasy


def test_format_offer_escapes_html(notifier):
    offer = make_offer(note="<script>alert(1)</script>", destination="QQQ", destination_name="A & B")
    text = spaces(notifier.format_offer(offer))
    assert "<script>" not in text
    assert "A &amp; B" in text


def test_group_headers_split_trip_types(notifier):
    one_way = make_offer()
    one_way.price_cap_pln = 1300
    round_trip = make_offer(trip_type=TripType.ROUND_TRIP, return_date=date(2027, 2, 1))
    assert "W JEDNĄ STRONĘ" in notifier.format_group(TripType.ONE_WAY, "Tajlandia", [one_way])
    assert "W DWIE STRONY" in notifier.format_group(TripType.ROUND_TRIP, "Tajlandia", [round_trip])
    text = spaces(notifier.format_group(TripType.ONE_WAY, "Tajlandia", [one_way], hidden_count=4))
    assert "limit 1 300 zł" in text
    assert "jeszcze 4" in text


def test_group_header_shows_base_cap_not_nearby_cap(notifier):
    nearby = make_offer(origin="VIE")
    nearby.price_cap_pln = 1150
    nearby.extra["base_cap_pln"] = 1300
    assert "limit 1 300 zł" in spaces(notifier.format_group(TripType.ONE_WAY, "Tajlandia", [nearby]))


def test_format_posts(notifier):
    posts = [
        DealPost(source="Fly4free", title="Bangkok z Warszawy <tanio>", url="https://x.pl/a?b=1&c=2",
                 watch_name="Tajlandia", trip_type=TripType.ROUND_TRIP, from_poland=True),
    ]
    text = notifier.format_posts(posts)
    assert "OKAZJE Z BLOGÓW" in text
    assert "&lt;tanio&gt;" in text and "b=1&amp;c=2" in text
    assert "Tajlandia · w dwie strony · z Polski — Fly4free" in text


def test_send_message_posts_to_default_chat(notifier, session):
    assert notifier.send_message("hej")
    url = session.post.call_args.args[0] if session.post.call_args.args else session.post.call_args.kwargs["url"]
    assert url == "https://api.telegram.org/bot123:ABC/sendMessage"
    payload = session.post.call_args.kwargs["json"]
    assert payload["chat_id"] == "42" and payload["text"] == "hej"
    assert payload["parse_mode"] == "HTML" and payload["disable_web_page_preview"] is True
    assert "message_thread_id" not in payload


def test_channels_route_to_their_own_chats(session, monkeypatch):
    monkeypatch.setattr(telegram_bot.time, "sleep", lambda seconds: None)
    notifier = TelegramNotifier(
        token="t", chat_id="42", session=session,
        routes={
            telegram_bot.CHANNEL_ONE_WAY: Destination(chat_id="-100", thread_id="7"),
            telegram_bot.CHANNEL_ROUND_TRIP: Destination(chat_id="", thread_id="9"),
        },
    )
    notifier.send_group(TripType.ONE_WAY, "Tajlandia", [make_offer()])
    payload = session.post.call_args.kwargs["json"]
    assert payload["chat_id"] == "-100" and payload["message_thread_id"] == "7"

    notifier.send_group(TripType.ROUND_TRIP, "Tajlandia", [make_offer(trip_type=TripType.ROUND_TRIP)])
    payload = session.post.call_args.kwargs["json"]
    assert payload["chat_id"] == "42" and payload["message_thread_id"] == "9"   # wątek w domyślnym czacie

    notifier.send_posts([DealPost(source="s", title="t", url="https://u")])
    assert session.post.call_args.kwargs["json"]["chat_id"] == "42"


def test_unconfigured_notifier_does_not_send(session):
    notifier = TelegramNotifier(token="", chat_id="", session=session)
    assert not notifier.is_configured()
    assert not notifier.send_message("hej")
    session.post.assert_not_called()


def test_rate_limit_is_retried(notifier, session):
    session.post.side_effect = [
        _response(429, {"ok": False, "parameters": {"retry_after": 2}}),
        _response(200, {"ok": True}),
    ]
    assert notifier.send_message("hej")
    assert session.post.call_count == 2


@pytest.mark.parametrize(
    "outcome",
    [
        _response(400, {"ok": False}, text="Bad Request: chat not found"),
        _response(200, {"ok": False}),
        requests.exceptions.ConnectionError("brak sieci"),
    ],
)
def test_failures_return_false(notifier, session, outcome):
    session.post.side_effect = [outcome]
    assert not notifier.send_message("hej")


def test_token_never_appears_in_logs(notifier, session, caplog):
    session.post.side_effect = [_response(401, {"ok": False}, text="Unauthorized")]
    with caplog.at_level("DEBUG"):
        notifier.send_message("hej")
    assert "123:ABC" not in caplog.text


def test_too_long_group_is_shortened_instead_of_cut_mid_tag(notifier, session):
    offers = [make_offer(price=1000 + i, note="x" * 900, departure_date=date(2027, 1, 1 + i)) for i in range(8)]
    assert notifier.send_group(TripType.ONE_WAY, "Tajlandia", offers)
    text = session.post.call_args.kwargs["json"]["text"]
    assert len(text) <= TelegramNotifier.TELEGRAM_MAX_MESSAGE_LENGTH
    assert text.count("💰") < 8 and "jeszcze" in text


# ------------------------------------------------- perełki i podgląd powiadomienia
def test_first_line_says_what_where_and_for_how_much(notifier):
    cheap, pricey = make_offer(price=890), make_offer(price=990, departure_date=date(2027, 1, 22))
    for offer in (cheap, pricey):
        offer.price_cap_pln = 1000
    text = spaces(notifier.format_group(TripType.ONE_WAY, "Nepal", [pricey, cheap]))
    assert text.splitlines()[0] == "<b>➡️ W JEDNĄ STRONĘ · Nepal od 890 zł</b>"
    assert text.splitlines()[1] == "<i>Twój limit 1 000 zł</i>"


def test_offer_far_below_limit_is_marked_as_gem(notifier):
    gem = make_offer(price=500)
    gem.price_cap_pln = 1000
    text = spaces(notifier.format_group(TripType.ONE_WAY, "Tajlandia", [gem]))
    assert text.startswith("💎 <b>➡️ W JEDNĄ STRONĘ · Tajlandia od 500 zł</b>")
    assert "💎 <b>500 zł</b>" in text
    assert "50% poniżej Twojego limitu" in text


def test_offer_just_under_limit_gets_no_fanfare(notifier):
    offer = make_offer(price=980)
    offer.price_cap_pln = 1000
    text = spaces(notifier.format_offer(offer))
    assert "💰 <b>980 zł</b>" in text and "💎" not in text
    assert "poniżej Twojego limitu" not in text          # 2% to nie powód do chwalenia się


def test_discount_is_counted_from_users_cap_not_the_nearby_one(notifier):
    offer = make_offer(origin="VIE", price=800)
    offer.price_cap_pln = 850
    offer.extra["base_cap_pln"] = 1000
    assert "20% poniżej Twojego limitu" in notifier.format_offer(offer)


def _combo(out_dest="DEL", back_origin="BKK", total=1850.0):
    outbound = make_offer(destination=out_dest, price=900, stops=1, duration_hours=14,
                          route_text=f"WAW → IST → {out_dest}", booking_url="https://kiwi.com/u/out",
                          departure_date=date(2027, 2, 5))
    inbound = make_offer(origin=back_origin, destination="KRK", price=950, stops=2,
                         booking_url="https://kiwi.com/u/back", departure_date=date(2027, 2, 26))
    return TripCombo(watch_name="Azja", outbound=outbound, inbound=inbound, total_pln=total, cap_pln=2000)


def test_combo_message_lists_both_legs_with_links(notifier):
    text = spaces(notifier.format_combos("Azja", [_combo()], hidden_count=2))
    assert text.splitlines()[0] == "<b>🔀 TAM I Z POWROTEM · Azja od 1 850 zł</b>"
    assert "dwa osobne bilety" in text and "Twój limit 2 000 zł" in text
    assert "<b>1 850 zł</b> razem · 21 nocy" in text
    assert "🛫 pt 05.02.2027 · Warszawa (WAW) → Delhi (DEL)" in text
    assert "🛬 pt 26.02.2027 · Bangkok (BKK) → Kraków (KRK)" in text
    assert "WAW → IST → DEL" in text
    assert text.count("<a href=") == 2
    assert "przylot: Delhi, powrót: Bangkok" in text      # inne miasta - trzeba się przemieścić
    assert "jeszcze 2" in text


def test_combo_to_and_from_same_city_has_no_transfer_note(notifier):
    assert "przejazd" not in notifier.format_combos("Azja", [_combo("DEL", "DEL")])


def test_send_combos_uses_round_trip_channel(session, monkeypatch):
    monkeypatch.setattr(telegram_bot.time, "sleep", lambda seconds: None)
    notifier = TelegramNotifier(token="t", chat_id="42", session=session,
                                routes={telegram_bot.CHANNEL_ROUND_TRIP: Destination(chat_id="-200")})
    assert notifier.send_combos("Azja", [_combo()])
    assert session.post.call_args.kwargs["json"]["chat_id"] == "-200"
