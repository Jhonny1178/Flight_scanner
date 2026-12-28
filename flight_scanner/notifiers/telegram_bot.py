"""Powiadomienia Telegram.

Skaner wysyła trzy rodzaje wiadomości, każdy może trafiać do osobnego czatu
lub wątku (tematu) grupy:

* okazje **w jedną stronę**,
* okazje **w dwie strony**,
* **wpisy z blogów** z okazjami.

Jedna wiadomość = jeden kierunek i jeden typ podróży, z kilkoma najlepszymi
ofertami. Dzięki temu telefon nie brzęczy 30 razy, gdy tanieje cały miesiąc.
"""

from __future__ import annotations

import html
import logging
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

import requests

from ..core import geo
from ..core.models import DealPost, Offer, OfferKind, TripCombo, TripType

logger = logging.getLogger(__name__)

WEEKDAYS = ["pon", "wt", "śr", "czw", "pt", "sob", "niedz"]
KIND_LABELS = {
    OfferKind.CHARTER: "czarter",
    OfferKind.LOWCOST: "tania linia",
    OfferKind.SCHEDULED: "wyszukiwarka",
}
CHANNEL_ONE_WAY = "one_way"
CHANNEL_ROUND_TRIP = "round_trip"
CHANNEL_POSTS = "posts"

#: od ilu procent poniżej limitu oferta dostaje diament zamiast zwykłej ceny
GEM_PERCENT = 30
#: poniżej tylu procent nie ma co chwalić się zniżką
MIN_SHOWN_PERCENT = 5


def below_cap_percent(price: float, cap: Optional[float]) -> int:
    """O ile procent cena jest niższa od limitu użytkownika (0, gdy nie jest)."""
    if not cap or cap <= 0 or price >= cap:
        return 0
    return int(round((1 - price / cap) * 100))


def money(amount: float, currency: str = "zł") -> str:
    """1234.5 -> '1 235 zł' (twarda spacja jako separator tysięcy)."""
    return f"{amount:,.0f}".replace(",", "\u00a0") + f"\u00a0{currency}"


def _date_label(day) -> str:
    return f"{WEEKDAYS[day.weekday()]} {day:%d.%m.%Y}"


def _stops_label(stops: Optional[int]) -> str:
    if stops is None:
        return ""
    if stops == 0:
        return "bez przesiadek"
    if stops == 1:
        return "1 przesiadka"
    return f"{stops} przesiadki" if stops in (2, 3, 4) else f"{stops} przesiadek"


@dataclass(frozen=True)
class Destination:
    """Dokąd wysłać wiadomość: czat + opcjonalny wątek grupy."""

    chat_id: str
    thread_id: str = ""


class TelegramNotifier:
    """Formatuje i wysyła wiadomości przez Telegram Bot API."""

    BASE_URL = "https://api.telegram.org/bot{token}/sendMessage"
    TELEGRAM_MAX_MESSAGE_LENGTH = 4096
    MIN_INTERVAL_SECONDS = 1.1   # limit Telegrama: ok. 1 wiadomość na sekundę na czat

    def __init__(
        self,
        token: str,
        chat_id: str,
        timeout: int = 15,
        session: Optional[requests.Session] = None,
        routes: Optional[Dict[str, Destination]] = None,
    ) -> None:
        """
        Args:
            token: token bota od @BotFather.
            chat_id: domyślny czat (używany, gdy kanał nie ma własnej trasy).
            timeout: limit czasu zapytania HTTP w sekundach.
            session: opcjonalna sesja requests (do testów).
            routes: opcjonalne osobne cele dla kanałów ``one_way`` / ``round_trip`` / ``posts``.
        """
        self.token: str = token.strip()
        self.chat_id: str = chat_id.strip()
        self.timeout: int = timeout
        self.session: requests.Session = session or requests.Session()
        self.routes: Dict[str, Destination] = routes or {}
        self._last_sent_at: float = 0.0

    def is_configured(self) -> bool:
        """Czy podano token bota i domyślny czat."""
        return bool(self.token and self.chat_id)

    # ------------------------------------------------------------ formatowanie
    def format_offer(self, offer: Offer) -> str:
        """Blok tekstu opisujący jedną ofertę (HTML Telegrama)."""
        origin = html.escape(geo.airport_label(offer.origin, offer.origin_name))
        destination = html.escape(geo.airport_label(offer.destination, offer.destination_name))
        country = offer.destination_country or geo.airport_country(offer.destination)

        base_cap = float(offer.extra.get("base_cap_pln") or offer.price_cap_pln or 0)
        saved = below_cap_percent(offer.effective_price, base_cap)
        icon = "💎" if saved >= GEM_PERCENT else "💰"
        price_line = f"{icon} <b>{money(offer.effective_price)}</b>"
        if offer.currency.upper() != "PLN":
            price_line += f" <i>({offer.price:,.0f} {html.escape(offer.currency)})</i>"
        price_line += f" · {origin} → <b>{destination}</b>"
        if country and country not in destination:
            price_line += f", {html.escape(country)}"
        lines = [price_line]

        when: List[str] = []
        if offer.departure_date:
            dep = _date_label(offer.departure_date)
            if offer.departure_time:
                dep += f" {offer.departure_time:%H:%M}"
            when.append(f"📅 {dep}")
        if offer.return_date:
            ret = f"↩️ {_date_label(offer.return_date)}"
            if offer.nights is not None:
                ret += f" ({offer.nights} nocy)"
            when.append(ret)
        if when:
            lines.append(" · ".join(when))

        travel: List[str] = []
        if offer.duration_hours:
            travel.append(f"⏱ {offer.duration_hours:.0f} h")
        stops = _stops_label(offer.stops)
        if stops:
            travel.append(stops)
        if offer.extra.get("self_transfer"):
            travel.append("self-transfer")
        if travel:
            lines.append(" · ".join(travel))

        if offer.route_text and (offer.stops or 0) > 0:
            lines.append(f"🛫 {html.escape(offer.route_text)}")
        return_route = str(offer.extra.get("return_route") or "")
        if return_route and return_route.count("→") > 1:
            lines.append(f"🛬 {html.escape(return_route)}")

        who = ", ".join(offer.carriers[:4])
        source = offer.operator or offer.source
        kind = KIND_LABELS.get(offer.kind, "")
        tail = f"{source} ({kind})" if kind else source
        lines.append(f"✈️ {html.escape(who + ' · ' if who else '')}{html.escape(tail)}")

        badges = list(offer.badges)
        if saved >= MIN_SHOWN_PERCENT:
            badges.insert(0, f"{saved}% poniżej Twojego limitu")
        if badges:
            lines.append("🏷 " + html.escape(" · ".join(badges)))
        if offer.note:
            lines.append(f"ℹ️ <i>{html.escape(offer.note)}</i>")
        if offer.booking_url:
            safe_url = html.escape(offer.booking_url, quote=True)
            lines.append(f'🔗 <a href="{safe_url}">Zobacz ofertę</a>')
        return "\n".join(lines)

    def format_group(
        self,
        trip_type: TripType,
        watch_name: str,
        offers: Sequence[Offer],
        hidden_count: int = 0,
    ) -> str:
        """Wiadomość dla jednego kierunku i typu podróży."""
        label = "➡️ W JEDNĄ STRONĘ" if trip_type is TripType.ONE_WAY else "🔁 W DWIE STRONY"
        caps = [
            float(o.extra.get("base_cap_pln") or o.price_cap_pln or 0)
            for o in offers
            if o.price_cap_pln
        ]
        cap = max(caps) if caps else None
        best = min((o.effective_price for o in offers), default=None)

        # pierwsza linia = to, co telefon pokaże w podglądzie powiadomienia
        header = f"<b>{label} · {html.escape(watch_name)}"
        if best is not None:
            header += f" od {money(best)}"
        header += "</b>"
        if best is not None and below_cap_percent(best, cap) >= GEM_PERCENT:
            header = "💎 " + header
        sub = f"Twój limit {money(cap)}" if cap else ""
        parts = [header + (f"\n<i>{sub}</i>" if sub else "")]
        parts.extend(self.format_offer(offer) for offer in offers)
        if hidden_count > 0:
            parts.append(f"➕ <i>i jeszcze {hidden_count} poniżej limitu (inne terminy i trasy)</i>")
        return "\n\n".join(parts)

    # ------------------------------------------------------ składane podróże
    def _leg_line(self, arrow: str, offer: Offer) -> str:
        origin = html.escape(geo.airport_label(offer.origin, offer.origin_name))
        destination = html.escape(geo.airport_label(offer.destination, offer.destination_name))
        when = _date_label(offer.departure_date) if offer.departure_date else ""
        if offer.departure_time:
            when += f" {offer.departure_time:%H:%M}"
        details = [f"<b>{money(offer.effective_price)}</b>"]
        stops = _stops_label(offer.stops)
        if stops:
            details.append(stops)
        if offer.duration_hours:
            details.append(f"{offer.duration_hours:.0f} h")
        line = f"{arrow} {when} · {origin} → {destination}\n     " + " · ".join(details)
        if offer.route_text and (offer.stops or 0) > 0:
            line += f"\n     {html.escape(offer.route_text)}"
        if offer.booking_url:
            line += f'\n     🔗 <a href="{html.escape(offer.booking_url, quote=True)}">Zobacz ten lot</a>'
        return line

    def format_combo(self, combo: TripCombo) -> str:
        """Blok opisujący podróż złożoną z dwóch osobnych lotów."""
        saved = below_cap_percent(combo.total_pln, combo.cap_pln)
        icon = "💎" if saved >= GEM_PERCENT else "💰"
        head = f"{icon} <b>{money(combo.total_pln)}</b> razem"
        if combo.nights is not None:
            head += f" · {combo.nights} nocy"
        lines = [head, self._leg_line("🛫", combo.outbound), self._leg_line("🛬", combo.inbound)]
        if combo.open_jaw:
            landing = geo.airport_city(combo.outbound.destination) or combo.outbound.destination
            leaving = geo.airport_city(combo.inbound.origin) or combo.inbound.origin
            lines.append(
                f"🧭 <i>przylot: {html.escape(landing)}, powrót: {html.escape(leaving)} - "
                "przejazd między nimi organizujesz sam</i>"
            )
        badges = list(combo.badges)
        if saved >= MIN_SHOWN_PERCENT:
            badges.insert(0, f"{saved}% poniżej Twojego limitu")
        if badges:
            lines.append("🏷 " + html.escape(" · ".join(badges)))
        return "\n".join(lines)

    def format_combos(
        self, watch_name: str, combos: Sequence[TripCombo], hidden_count: int = 0
    ) -> str:
        """Wiadomość z podróżami składanymi dla jednego kierunku."""
        best = min((c.total_pln for c in combos), default=None)
        cap = max((c.cap_pln for c in combos), default=None)
        header = f"<b>🔀 TAM I Z POWROTEM · {html.escape(watch_name)}"
        if best is not None:
            header += f" od {money(best)}"
        header += "</b>"
        if best is not None and below_cap_percent(best, cap) >= GEM_PERCENT:
            header = "💎 " + header
        sub = "dwa osobne bilety w jedną stronę"
        if cap:
            sub += f" · Twój limit {money(cap)}"
        parts = [header + f"\n<i>{sub}</i>"]
        parts.extend(self.format_combo(combo) for combo in combos)
        if hidden_count > 0:
            parts.append(f"➕ <i>i jeszcze {hidden_count} innych połączeń poniżej limitu</i>")
        return "\n\n".join(parts)

    def format_posts(self, posts: Sequence[DealPost]) -> str:
        """Zbiorcza wiadomość z wpisami z blogów z okazjami."""
        lines = ["📰 <b>OKAZJE Z BLOGÓW</b>"]
        for post in posts:
            title = html.escape(post.title[:220])
            url = html.escape(post.url, quote=True)
            tags = [post.watch_name]
            if post.trip_type is TripType.ONE_WAY:
                tags.append("w jedną stronę")
            elif post.trip_type is TripType.ROUND_TRIP:
                tags.append("w dwie strony")
            if post.from_poland:
                tags.append("z Polski")
            lines.append(
                f'\n• <a href="{url}">{title}</a>\n'
                f"  <i>{html.escape(' · '.join(t for t in tags if t))} — {html.escape(post.source)}</i>"
            )
        return "\n".join(lines)

    # ---------------------------------------------------------------- wysyłka
    def _destination(self, channel: str) -> Destination:
        route = self.routes.get(channel)
        if route and route.chat_id:
            return route
        return Destination(chat_id=self.chat_id, thread_id=route.thread_id if route else "")

    def send_message(
        self,
        text: str,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
        channel: str = "",
    ) -> bool:
        """Wysyła wiadomość. Zwraca True tylko przy potwierdzeniu od Telegrama."""
        if not self.is_configured():
            logger.warning(
                "Telegram notifier is not fully configured (token or chat_id missing). Skipping send."
            )
            return False

        target = self._destination(channel)
        payload = {
            "chat_id": target.chat_id,
            "text": text[: self.TELEGRAM_MAX_MESSAGE_LENGTH],
            "parse_mode": parse_mode,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if target.thread_id:
            payload["message_thread_id"] = target.thread_id

        url = self.BASE_URL.format(token=self.token)
        for attempt in range(3):
            wait = self.MIN_INTERVAL_SECONDS - (time.monotonic() - self._last_sent_at)
            if wait > 0 and self._last_sent_at:
                time.sleep(wait)
            try:
                response = self.session.post(url, json=payload, timeout=self.timeout)
                self._last_sent_at = time.monotonic()
            except requests.exceptions.RequestException as req_err:
                logger.error("Network exception while dispatching Telegram alert: %s", req_err)
                return False

            if response.status_code == 200:
                data = response.json()
                if data.get("ok"):
                    logger.info("Telegram message sent to chat %s", target.chat_id)
                    return True
                logger.error("Telegram API returned ok=False: %s", data)
                return False

            if response.status_code == 429 and attempt < 2:
                try:
                    retry_after = int(response.json()["parameters"]["retry_after"])
                except (KeyError, TypeError, ValueError):
                    retry_after = 5
                logger.warning("Telegram rate limit - waiting %d s", retry_after)
                time.sleep(min(retry_after, 60) + 1)
                continue

            # nigdy nie logujemy adresu z tokenem - tylko kod i treść odpowiedzi
            logger.error(
                "Telegram API error HTTP %d: %s", response.status_code, response.text[:300]
            )
            return False
        return False

    def send_group(
        self,
        trip_type: TripType,
        watch_name: str,
        offers: Sequence[Offer],
        hidden_count: int = 0,
    ) -> bool:
        """Wysyła okazje dla kierunku; zbyt długą wiadomość skraca o kolejne oferty."""
        shown = list(offers)
        hidden = hidden_count
        text = self.format_group(trip_type, watch_name, shown, hidden)
        while len(text) > self.TELEGRAM_MAX_MESSAGE_LENGTH and len(shown) > 1:
            shown.pop()
            hidden += 1
            text = self.format_group(trip_type, watch_name, shown, hidden)
        channel = CHANNEL_ONE_WAY if trip_type is TripType.ONE_WAY else CHANNEL_ROUND_TRIP
        return self.send_message(text, channel=channel)

    def send_combos(
        self, watch_name: str, combos: Sequence[TripCombo], hidden_count: int = 0
    ) -> bool:
        """Wysyła podróże składane; zbyt długą wiadomość skraca o kolejne propozycje."""
        shown = list(combos)
        hidden = hidden_count
        text = self.format_combos(watch_name, shown, hidden)
        while len(text) > self.TELEGRAM_MAX_MESSAGE_LENGTH and len(shown) > 1:
            shown.pop()
            hidden += 1
            text = self.format_combos(watch_name, shown, hidden)
        return self.send_message(text, channel=CHANNEL_ROUND_TRIP)

    def send_posts(self, posts: Sequence[DealPost], per_message: int = 8) -> int:
        """Wysyła wpisy paczkami; zwraca liczbę dostarczonych wpisów."""
        delivered = 0
        for start in range(0, len(posts), per_message):
            batch = posts[start : start + per_message]
            if self.send_message(self.format_posts(batch), channel=CHANNEL_POSTS):
                delivered += len(batch)
        return delivered
