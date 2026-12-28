"""Blogi z okazjami: parsowanie RSS i dopasowanie wpisów do kierunków."""

from datetime import datetime

import pytest

from flight_scanner.config.watchlist import parse_watchlist
from flight_scanner.core.models import TripType
from flight_scanner.sources.base import ScanContext
from flight_scanner.sources.deal_feeds import (
    DEFAULT_FEEDS,
    DealFeedsSource,
    FeedDef,
    clean_link,
    detect_trip_type,
    extract_price,
    parse_rss,
    strip_origin_parts,
)

from conftest import FIXTURE_WATCHLIST, RECORDED_ON


def rss(*items: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Blog</title>'
        + "".join(items)
        + "</channel></rss>"
    )


def item(title: str, link: str = "https://blog.example/wpis/", date_text: str = "Mon, 28 Dec 2026 10:00:00 +0000",
         categories=()) -> str:
    cats = "".join(f"<category><![CDATA[{c}]]></category>" for c in categories)
    return f"<item><title>{title}</title><link>{link}</link><pubDate>{date_text}</pubDate>{cats}</item>"


class OneFeedFetcher:
    """Fetcher oddający jeden i ten sam feed."""

    def __init__(self, body):
        self.body = body
        self.request_count = 0

    def fetch_text(self, url, **kwargs):
        self.request_count += 1
        return self.body


def scan(body, feed_scope="pl", watchlist=None, **wl_overrides):
    wl = watchlist or parse_watchlist({**FIXTURE_WATCHLIST, **wl_overrides})
    feed = FeedDef(key="t", label="Testowy blog", url="https://blog.example/feed/", scope=feed_scope)
    from flight_scanner.config.settings import Settings

    ctx = ScanContext(watchlist=wl, fetcher=OneFeedFetcher(body), settings=Settings(), today=RECORDED_ON)
    return DealFeedsSource(feeds=[feed]).run(ctx)


# ----------------------------------------------------------------- helpery
@pytest.mark.parametrize(
    "text, expected",
    [
        ("Bangkok z Poznania za 1999 zł w 2 strony", (1999.0, "PLN")),
        ("Flights to Bali from €455 return", (455.0, "EUR")),
        ("Tokio od 2 199 PLN", (2199.0, "PLN")),
        ("Loty za $399 one-way", (399.0, "USD")),
        ("letenky od 8 990 Kč", (8990.0, "CZK")),
        ("Bez ceny", (None, "")),
    ],
)
def test_extract_price(text, expected):
    assert extract_price(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Bangkok za 1999 zł w 2 strony", TripType.ROUND_TRIP),
        ("Flights to Bali from €455 return", TripType.ROUND_TRIP),
        ("Bangkok ab 559€ Hin- und Rückflug", TripType.ROUND_TRIP),
        ("Flüge nach Bangkok inkl Gepäck & Rückflug", TripType.ROUND_TRIP),
        ("Loty za $399 one-way", TripType.ONE_WAY),
        ("w jedną stronę 899 zł", TripType.ONE_WAY),
        ("Tokio od 2199 PLN", None),
    ],
)
def test_detect_trip_type(text, expected):
    assert detect_trip_type(text) is expected


def test_clean_link_drops_tracking():
    assert clean_link("https://x.pl/a/?utm_source=rss&utm_medium=feed&id=5") == "https://x.pl/a/?id=5"
    assert clean_link("https://x.pl/a#frag") == "https://x.pl/a"


@pytest.mark.parametrize(
    "title, kept, dropped",
    [
        ("Loty z Barcelony do Tokio za 1999 zł", "tokio", "barcelon"),
        ("Cheap flights from Vienna to Bangkok from €478", "bangkok", "vienna"),
        ("Bangkok z Poznania, Warszawy i Krakowa za 1999 zł", "bangkok", "krakowa"),
        ("Flüge nach Bangkok | von Frankfurt ab 559€", "bangkok", "frankfurt"),
    ],
)
def test_strip_origin_parts(title, kept, dropped):
    cleaned = strip_origin_parts(title)
    assert kept in cleaned and dropped not in cleaned


def test_parse_rss_reads_items_and_categories():
    items = parse_rss(rss(item("Tytuł &amp; reszta", categories=["Azja", "Tajlandia"])))
    assert len(items) == 1
    assert items[0].title == "Tytuł & reszta"
    assert items[0].categories == ["Azja", "Tajlandia"]
    assert items[0].published == datetime(2026, 12, 28, 10, 0, 0)


def test_parse_rss_survives_garbage():
    assert parse_rss("to nie jest xml") == []
    assert parse_rss("") == []


def test_default_feeds_are_well_formed():
    keys = [feed.key for feed in DEFAULT_FEEDS]
    assert len(keys) == len(set(keys)) == 12
    assert all(feed.url.startswith("https://") for feed in DEFAULT_FEEDS)


# ------------------------------------------------------------- dopasowanie
def test_post_about_watched_destination_is_matched():
    result = scan(rss(item("Bangkok z Poznania za 1999 zł w 2 strony")))
    assert len(result.posts) == 1
    post = result.posts[0]
    assert post.watch_name == "Tajlandia"
    assert (post.price, post.currency) == (1999.0, "PLN")
    assert post.trip_type is TripType.ROUND_TRIP
    assert post.from_poland
    assert post.source == "Testowy blog"


def test_unrelated_post_is_ignored():
    assert scan(rss(item("Majorka z Katowic za 299 zł"))).posts == []


def test_departure_city_is_not_mistaken_for_destination():
    # Barcelona jest na watchliście, ale tu jest miejscem wylotu
    result = scan(rss(item("Loty z Barcelony do Limy za 1500 zł")))
    assert result.posts == []


def test_category_alone_does_not_match_nearby_destination():
    # blogi wpisują miasta wylotu jako kategorie - dla Europy to za mało
    result = scan(rss(item("Wielka wyprzedaż lotów do Azji", categories=["Barcelona"])))
    assert result.posts == []


def test_category_is_enough_for_long_haul_destination():
    result = scan(rss(item("Zimowa wyprzedaż z Warszawy", categories=["Tajlandia"])))
    assert [post.watch_name for post in result.posts] == ["Tajlandia"]


def test_colombia_post_does_not_match_sri_lanka():
    wl = parse_watchlist({"destinations": [{"name": "Sri Lanka", "airports": ["CMB"], "one_way_max": 1300}]})
    result = scan(rss(item("Flights from Warsaw to South America", categories=["Colombia"])), watchlist=wl)
    assert result.posts == []


def test_package_holidays_are_filtered_out():
    assert scan(rss(item("Wczasy w Tajlandii: Bangkok z hotelem za 3999 zł"))).posts == []


def test_old_posts_are_skipped():
    old = item("Bangkok z Warszawy za 1999 zł", date_text="Mon, 14 Dec 2026 10:00:00 +0000")
    assert scan(rss(old)).posts == []


def test_same_link_is_reported_once():
    body = rss(item("Bangkok z Warszawy za 1999 zł"), item("Bangkok z Warszawy za 1999 zł (aktualizacja)"))
    assert len(scan(body).posts) == 1


def test_foreign_blog_needs_departure_near_poland():
    far = rss(item("Flights from Lisbon to Bangkok from €400"))
    near = rss(item("Flights from Vienna to Bangkok from €400"))
    assert scan(far, feed_scope="detect").posts == []
    posts = scan(near, feed_scope="detect").posts
    assert len(posts) == 1 and not posts[0].from_poland


def test_posts_only_from_poland_switch():
    near = rss(item("Flights from Vienna to Bangkok from €400"))
    assert scan(near, feed_scope="detect", alerts={"posts_only_from_poland": True}).posts == []


def test_unreadable_feed_is_an_error_not_a_crash():
    result = scan("<html>Access denied</html>")
    assert result.posts == [] and result.errors


def test_recorded_feeds_parse(make_ctx):
    ctx = make_ctx("deal_feeds")
    result = DealFeedsSource().run(ctx)
    assert ctx.fetcher.misses == []
    assert result.errors == [], "któryś z 12 blogów przestał się parsować"
    assert result.requests_made == 12
    assert {post.watch_name for post in result.posts} <= {"Tajlandia", "Zanzibar", "Barcelona"}
    assert all(post.url.startswith("https://") and post.title for post in result.posts)
