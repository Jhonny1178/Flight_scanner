"""Feedy z okazjami lotniczymi (blogi i serwisy z promocjami).

Źródło odpytuje kanały RSS redagowane przez ludzi - to tam najszybciej
pojawiają się błędy taryfowe i krótkie promocje, których nie widać w
wyszukiwarkach. Wpis trafia dalej tylko wtedy, gdy jego tytuł, kategorie lub
adres wspominają któryś z obserwowanych kierunków.

Opis wpisu celowo NIE bierze udziału w dopasowaniu: autorzy często linkują
w nim inne okazje ("wcześniej pisałem o Japonii..."), co dawało fałszywe trafienia.
"""

from __future__ import annotations

import html
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..core import geo
from ..core.models import DealPost, SourceResult, TripType
from .base import FlightSource, ScanContext

logger = logging.getLogger(__name__)

SCOPE_PL = "pl"          # serwis dla polskiego czytelnika - bierzemy wszystko
SCOPE_NEAR = "near"      # wyloty z sąsiednich krajów (CZ, DE, AT) - bierzemy wszystko
SCOPE_DETECT = "detect"  # serwis ogólnoeuropejski - tylko wpisy z wylotem z PL / okolic


@dataclass(frozen=True)
class FeedDef:
    key: str
    label: str
    url: str
    scope: str = SCOPE_DETECT
    fmt: str = "rss"                         # "rss" albo "secretflying" (HTML)
    require_link_part: Tuple[str, ...] = ()  # wpis musi mieć w adresie jedną z fraz
    skip_categories: Tuple[str, ...] = ()    # wpisy z tymi kategoriami są pomijane


DEFAULT_FEEDS: Tuple[FeedDef, ...] = (
    FeedDef(
        "fly4free_pl", "Fly4free.pl", "https://www.fly4free.pl/tanie-loty/promocje/feed/",
        scope=SCOPE_PL, skip_categories=("News", "Hotel4free"),
    ),
    FeedDef(
        "pepper", "Pepper.pl", "https://www.pepper.pl/rss/grupa/bilety-lotnicze",
        scope=SCOPE_PL,
    ),
    FeedDef(
        "mleczne", "Mleczne Podróże", "https://www.mlecznepodroze.pl/feed/", scope=SCOPE_PL,
    ),
    FeedDef(
        "piraci", "Wakacyjni Piraci", "https://www.wakacyjnipiraci.pl/feed",
        scope=SCOPE_PL, require_link_part=("/loty/",),
    ),
    FeedDef("travelfree", "TravelFree", "https://travelfree.info/feed/"),
    FeedDef("fly4free_com", "Fly4free.com", "https://www.fly4free.com/feed/"),
    FeedDef("traveldealz_com", "Travel-Dealz", "https://travel-dealz.com/feed/"),
    FeedDef("traveldealz_de", "Travel-Dealz.de", "https://travel-dealz.de/feed/"),
    FeedDef(
        "secretflying", "Secret Flying",
        "https://www.secretflying.com/europe-flight-deals/", fmt="secretflying",
    ),
    FeedDef(
        "mydealz", "mydealz (DE)", "https://www.mydealz.de/rss/gruppe/fluege", scope=SCOPE_NEAR,
    ),
    FeedDef(
        "honzovy", "Honzovy letenky (CZ)", "https://honzovyletenky.cz/feed/", scope=SCOPE_NEAR,
    ),
    FeedDef(
        "cestujlevne", "Cestujlevne (CZ)", "https://www.cestujlevne.com/feed", scope=SCOPE_NEAR,
    ),
)

# ------------------------------------------------------------------ wyrażenia
_NUM = r"\d{1,3}(?:[ \u00a0.,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
_CUR_PRE = r"€|£|\$|PLN|EUR|USD|GBP"
_CUR_POST = r"PLN|zł|zl|złotych|EUR|euro|€|Kč|CZK|£|GBP|Ft|HUF|USD|\$"
PRICE_RE = re.compile(
    rf"(?:(?P<c1>{_CUR_PRE})\s?(?P<a1>{_NUM}))"
    rf"|(?:(?P<a2>{_NUM})\s?(?P<c2>{_CUR_POST})(?![A-Za-zÀ-ž]))",
    re.IGNORECASE,
)
CURRENCY_MAP = {
    "€": "EUR", "euro": "EUR", "eur": "EUR", "zł": "PLN", "zl": "PLN", "złotych": "PLN",
    "pln": "PLN", "kč": "CZK", "czk": "CZK", "£": "GBP", "gbp": "GBP", "$": "USD",
    "usd": "USD", "ft": "HUF", "huf": "HUF",
}

ONE_WAY_RE = re.compile(
    r"one[\s-]?way|oneway|w jedn[ąa] stron[ęe]|w 1 stron[ęe]|\bOW\b|jednosm[ěe]rn|"
    r"nur Hinflug|pro Richtung|per direction|each way",
    re.IGNORECASE,
)
ROUND_TRIP_RE = re.compile(
    r"round[\s-]?trip|\breturn\b|w obie strony|w dwie strony|w 2 strony|\bRT\b|"
    r"hin (?:und|&) (?:zur[üu]ck|retour)|hin-? und r[üu]ck|(?:inkl\.?|&|und|mit) R[üu]ckflug|"
    r"zp[áa]te[čc]n|spiato[čc]n|tam i z powrotem",
    re.IGNORECASE,
)
PACKAGE_RE = re.compile(
    r"all[\s-]?inclusive|\bhotel|\bhostel|\d\s?\*|\bnoc(?:y|e|leg)|n[äa]chte|\bÜN\b|"
    r"z[áa]jezd|wczasy|wycieczk|\brejs|cruise|kreuzfahrt|\bB&B\b|car hire|resort",
    re.IGNORECASE,
)

# wylot z Polski (tekst po normalizacji: małe litery, bez ogonków)
_PL_ORIGIN = re.compile(
    r"(?<!\w)(?:z|ze) (?:warszawy|modlina|krakowa|katowic|gdanska|poznania|wroclawia|lodzi|"
    r"rzeszowa|lublina|szczecina|bydgoszczy|polski|radomia)(?!\w)"
    r"|(?<!\w)(?:waw|wmi|krk|ktw|gdn|poz|wro|rze|luz|szz|lcj|bzg)(?!\w)"
    r"|(?<!\w)(?:warsaw|warschau|varsav\w*|krakow|cracow|krakau|gdansk|danzig|katowice|"
    r"kattowitz|wroclaw|breslau|poznan|posen|poland|polen|polska|polsko|polsku)(?!\w)"
)
# wylot z okolic Polski albo "z Europy"
_NEAR_ORIGIN = re.compile(
    r"(?<!\w)(?:berlin\w*|prag\w*|prah\w*|wiedn\w*|wien|vienna|vidn\w*|viedn\w*|budapes\w*|"
    r"bratislav\w*|bratyslaw\w*|lipsk\w*|leipzig|drezn\w*|dresden|wiln\w*|vilnius|ryg[ai]|riga|"
    r"niemiec|germany|german cities|deutschland|czech\w*|austri\w*)(?!\w)"
)
# "z Europy" / "from many European cities" - liczy się tylko w tytule, bo kategoria
# "Europe" bywa przypięta do każdego wpisu
_EUROPE_WIDE = re.compile(r"(?<!\w)(?:z europy|european cities|from europe|aus europa)(?!\w)")


#: "z Warszawy i Krakowa", "from Vienna", "von Frankfurt", "ab Berlin" - do najbliższego
#: słowa kierunku ("do", "to", "nach"...), liczby albo znaku przestankowego
_ORIGIN_PART = re.compile(
    r"(?<!\w)(?:from|z|ze|von|ab|aus)\s+"
    r"(?:(?!(?:to|do|na|nach|za|od|for|fur|w|in|with|via|przez)\b)[^\W\d]+[\s,&/]*){1,8}"
)


def strip_origin_parts(text: str) -> str:
    """Usuwa z tytułu fragmenty mówiące, skąd jest wylot (zwraca tekst znormalizowany)."""
    return _ORIGIN_PART.sub(" ", geo.normalize(text))


def strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def _to_number(raw: str) -> Optional[float]:
    text = raw.replace("\u00a0", " ").replace(" ", "")
    grouped = re.fullmatch(r"(\d{1,3}(?:[.,]\d{3})+)(?:[.,](\d{1,2}))?", text)
    try:
        if grouped:
            whole = re.sub(r"[.,]", "", grouped.group(1))
            return float(whole + ("." + grouped.group(2) if grouped.group(2) else ""))
        return float(text.replace(",", "."))
    except ValueError:
        return None


def extract_prices(text: str) -> List[Tuple[float, str]]:
    """Wszystkie ceny z tekstu jako (kwota, waluta ISO)."""
    found: List[Tuple[float, str]] = []
    for match in PRICE_RE.finditer(text or ""):
        amount = _to_number(match.group("a1") or match.group("a2"))
        currency = CURRENCY_MAP.get((match.group("c1") or match.group("c2")).strip().lower())
        if amount is not None and currency and amount >= 10:
            found.append((amount, currency))
    return found


def extract_price(text: str) -> Tuple[Optional[float], str]:
    """Najniższa cena w głównej (pierwszej napotkanej) walucie tekstu."""
    prices = extract_prices(text)
    if not prices:
        return None, ""
    main_currency = prices[0][1]
    return min(amount for amount, cur in prices if cur == main_currency), main_currency


def detect_trip_type(text: str) -> Optional[TripType]:
    if ONE_WAY_RE.search(text or ""):
        return TripType.ONE_WAY
    if ROUND_TRIP_RE.search(text or ""):
        return TripType.ROUND_TRIP
    return None


def clean_link(url: str) -> str:
    """Usuwa parametry śledzące (utm_*) i kotwice - stabilny klucz deduplikacji."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith("utm_")]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _parse_date(raw: str) -> Optional[datetime]:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        parsed = None
    if parsed is None:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%b %d, %Y"):
            try:
                parsed = datetime.strptime(raw[:19] if "%H" in fmt else raw, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


@dataclass
class RawItem:
    title: str
    link: str
    published: Optional[datetime]
    summary: str
    categories: List[str]
    price_hint: str = ""        # cena podana strukturalnie przez feed
    origin_hint: str = ""       # kod IATA wylotu podany przez feed
    destination_hint: str = ""


def parse_rss(xml_text: str) -> List[RawItem]:
    """Parsuje RSS 2.0 / Atom, tolerując typowe błędy (gołe '&')."""
    if "<!ENTITY" in xml_text or "<!DOCTYPE" in xml_text:
        # feedy nie potrzebują DTD; odrzucamy, żeby nie rozwijać cudzych encji
        xml_text = re.sub(r"<!DOCTYPE[^>\[]*(\[[^\]]*\])?[^>]*>", "", xml_text)
        if "<!ENTITY" in xml_text:
            return []
    xml_text = re.sub(r"&(?!#?\w{1,10};)", "&amp;", xml_text)
    # tekst jest już zdekodowany - deklaracja kodowania w nagłówku tylko by przeszkadzała
    xml_text = re.sub(r"^\s*<\?xml[^>]*\?>", "", xml_text)
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as err:
        logger.warning("Nie udało się sparsować feedu: %s", err)
        return []

    items: List[RawItem] = []
    for node in root.iter():
        if _local(node.tag) not in ("item", "entry"):
            continue
        fields: Dict[str, str] = {}
        categories: List[str] = []
        price_hint = ""
        for child in node:
            name = _local(child.tag)
            text = (child.text or "").strip()
            if name == "category":
                label = text or child.attrib.get("term", "")
                if label:
                    categories.append(strip_html(label))
            elif name == "link":
                fields.setdefault("link", text or child.attrib.get("href", ""))
            elif name == "merchant":
                price_hint = child.attrib.get("price", "")
            elif name in ("title", "pubdate", "published", "updated", "description",
                          "summary", "price", "from", "to"):
                fields.setdefault(name, text)
        title = strip_html(fields.get("title", ""))
        link = fields.get("link", "")
        if not title or not link:
            continue
        items.append(
            RawItem(
                title=title,
                link=clean_link(link),
                published=_parse_date(
                    fields.get("pubdate") or fields.get("published") or fields.get("updated", "")
                ),
                summary=strip_html(fields.get("description") or fields.get("summary", ""))[:300],
                categories=categories,
                price_hint=price_hint or fields.get("price", ""),
                origin_hint=fields.get("from", "").upper(),
                destination_hint=fields.get("to", "").upper(),
            )
        )
    return items


_SF_ARTICLE = re.compile(
    r'<article class="(?P<classes>[^"]*)">(?P<body>.*?)</article>', re.DOTALL
)
_SF_LINK = re.compile(
    r'<a href="(?P<href>https://www\.secretflying\.com/posts/[^"]+)"[^>]*title="(?P<title>[^"]+)"'
)
_SF_TIME = re.compile(r'<time[^>]*class="entry-date[^"]*"[^>]*>(?P<date>[^<]+)</time>')


def parse_secretflying(page: str) -> List[RawItem]:
    """Wyciąga karty okazji ze strony Secret Flying (serwis nie ma RSS)."""
    items: List[RawItem] = []
    for article in _SF_ARTICLE.finditer(page):
        link = _SF_LINK.search(article.group("body"))
        if not link:
            continue
        title = strip_html(link.group("title"))
        if "EXPIRED" in title.upper():
            continue
        when = _SF_TIME.search(article.group("body"))
        categories = [
            cls[len("category-"):].replace("-", " ").strip()
            for cls in article.group("classes").split()
            if cls.startswith("category-")
        ]
        items.append(
            RawItem(
                title=title,
                link=clean_link(link.group("href")),
                published=_parse_date(when.group("date")) if when else None,
                summary="",
                categories=categories,
            )
        )
    return items


class DealFeedsSource(FlightSource):
    name = "deal_feeds"
    label = "Blogi z okazjami"
    needs_destinations = True

    def __init__(self, feeds: Optional[Iterable[FeedDef]] = None) -> None:
        self.feeds: List[FeedDef] = list(feeds) if feeds is not None else list(DEFAULT_FEEDS)

    def scan(self, ctx: ScanContext) -> SourceResult:
        result = SourceResult(source=self.name)
        feeds = list(self.feeds) + [
            FeedDef(key=f"extra_{i}", label=extra["name"], url=extra["url"])
            for i, extra in enumerate(ctx.watchlist.extra_feeds)
        ]
        cutoff = datetime.combine(ctx.today, datetime.min.time()) - timedelta(
            days=ctx.watchlist.alerts.max_post_age_days
        )
        seen_links = set()

        for feed in feeds:
            text = ctx.fetcher.fetch_text(
                feed.url,
                headers={"Accept": "application/rss+xml, application/xml, text/html;q=0.8, */*;q=0.5"},
            )
            if text is None:
                result.errors.append(f"{feed.label}: brak odpowiedzi")
                continue
            raw_items = parse_secretflying(text) if feed.fmt == "secretflying" else parse_rss(text)
            if not raw_items:
                result.errors.append(f"{feed.label}: pusty lub nieczytelny feed")
                continue

            for item in raw_items:
                if item.link in seen_links:
                    continue
                if item.published is not None and item.published < cutoff:
                    continue
                post = self._to_post(ctx, feed, item)
                if post is not None:
                    seen_links.add(item.link)
                    result.posts.append(post)
        return result

    @staticmethod
    def _match_destination(ctx: ScanContext, item: RawItem, slug: str):
        """Dopasowuje wpis do kierunku z watchlisty, nie myląc celu z miejscem wylotu.

        Tytuł "Loty z Barcelony do Tokio" dotyczy Tokio, nie Barcelony, więc fragmenty
        opisujące wylot ("z ...", "from ...", "von ...") są wycinane przed szukaniem.
        Kategorie bloga nie mówią, czy miasto jest celem, czy startem - dlatego liczą
        się tylko dla dalekich kierunków, które na europejskich blogach startem nie bywają.
        """
        headline = strip_origin_parts(item.title) + " | " + strip_origin_parts(slug)
        for dest in ctx.watchlist.destinations:
            if dest.matches_text(headline):
                return dest
        categories = " | ".join(item.categories)
        if not categories:
            return None
        for dest in ctx.watchlist.destinations:
            far_away = any(geo.region_of(code) in geo.LONG_HAUL_REGIONS for code in dest.airports)
            if far_away and dest.matches_text(categories):
                return dest
        return None

    def _to_post(self, ctx: ScanContext, feed: FeedDef, item: RawItem) -> Optional[DealPost]:
        if feed.require_link_part and not any(p in item.link for p in feed.require_link_part):
            return None
        if feed.skip_categories and set(feed.skip_categories) & set(item.categories):
            return None

        slug = urlsplit(item.link).path.replace("-", " ").replace("/", " ")
        matching_text = " | ".join([item.title, " | ".join(item.categories), slug])

        watch = None
        if item.destination_hint:
            watch = ctx.watchlist.find_destination(item.destination_hint)
        if watch is None:
            watch = self._match_destination(ctx, item, slug)
        if watch is None:
            return None

        if PACKAGE_RE.search(item.title):
            return None  # pakiety z hotelem to nie same bilety

        norm = geo.normalize(matching_text)
        from_poland = bool(_PL_ORIGIN.search(norm)) or item.origin_hint in ctx.watchlist.origins
        from_near = (
            bool(_NEAR_ORIGIN.search(norm))
            or bool(_EUROPE_WIDE.search(geo.normalize(item.title)))
            or item.origin_hint in ctx.watchlist.nearby_origins
        )
        if feed.scope == SCOPE_DETECT and not (from_poland or from_near):
            return None
        if feed.scope == SCOPE_PL and not from_near:
            from_poland = True
        if ctx.watchlist.alerts.posts_only_from_poland and not from_poland:
            return None

        price, currency = extract_price(item.price_hint) if item.price_hint else (None, "")
        if price is None:
            price, currency = extract_price(item.title)

        return DealPost(
            source=feed.label,
            title=item.title,
            url=item.link,
            published=item.published,
            summary=item.summary,
            price=price,
            currency=currency,
            watch_name=watch.name,
            trip_type=detect_trip_type(item.title + " " + " ".join(item.categories)),
            from_poland=from_poland,
        )
