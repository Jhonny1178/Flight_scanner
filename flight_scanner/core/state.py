"""Pamięć skanera między przebiegami.

Bez niej każdy przebieg (co kilka godzin) wysyłałby te same okazje od nowa.
Plik JSON trzyma:
* ``alerts``  - ostatnio wysłaną cenę dla danej trasy i dat,
* ``posts``   - adresy wpisów z blogów, które już poszły na Telegram,
* ``history`` - dzienne minimum ceny per kierunek (do plakietek "najtaniej od X dni"),
* ``health``  - licznik kolejnych nieudanych przebiegów każdego źródła,
* ``typical`` - dzienna mediana cen per lotnisko docelowe (do "X% poniżej typowej ceny").
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

from .models import DealPost, Offer

logger = logging.getLogger(__name__)

STATE_VERSION = 1
ALERT_TTL_DAYS = 60       # po tylu dniach wpis znika, nawet jeśli lot jeszcze przed nami
POST_TTL_DAYS = 90
HISTORY_DAYS = 90
TYPICAL_DAYS = 60        # z tylu dni liczona jest typowa cena lotniska docelowego


class StateStore:
    """Trwały magazyn wysłanych alertów i historii cen."""

    def __init__(self, path: Optional[Path], price_drop_percent: float = 7.0) -> None:
        self.path: Optional[Path] = path
        self.price_drop_percent: float = max(0.0, price_drop_percent)
        self.alerts: Dict[str, Dict[str, Any]] = {}
        self.posts: Dict[str, str] = {}
        self.history: Dict[str, Dict[str, float]] = {}
        self.health: Dict[str, int] = {}
        self.typical: Dict[str, Dict[str, float]] = {}
        self._dirty = False
        self._load()

    # ------------------------------------------------------------------ I/O
    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            logger.warning("Nie mogę odczytać pliku stanu %s (%s) - zaczynam od zera.", self.path, err)
            return
        if not isinstance(data, dict):
            return
        self.alerts = data.get("alerts") if isinstance(data.get("alerts"), dict) else {}
        self.posts = data.get("posts") if isinstance(data.get("posts"), dict) else {}
        self.history = data.get("history") if isinstance(data.get("history"), dict) else {}
        self.health = data.get("health") if isinstance(data.get("health"), dict) else {}
        self.typical = data.get("typical") if isinstance(data.get("typical"), dict) else {}

    def save(self) -> None:
        """Zapisuje stan atomowo (plik tymczasowy + podmiana)."""
        if not self.path:
            return
        self.prune()
        payload = {
            "version": STATE_VERSION,
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "alerts": self.alerts,
            "posts": self.posts,
            "history": self.history,
            "health": self.health,
            "typical": self.typical,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=1, sort_keys=True)
            os.replace(tmp_name, self.path)
            self._dirty = False
        except OSError as err:
            logger.error("Nie udało się zapisać pliku stanu %s: %s", self.path, err)

    def prune(self, today: Optional[date] = None) -> None:
        """Usuwa wpisy o lotach, które już się odbyły, i bardzo stare rekordy."""
        today = today or date.today()
        alert_cutoff = (today - timedelta(days=ALERT_TTL_DAYS)).isoformat()
        post_cutoff = (today - timedelta(days=POST_TTL_DAYS)).isoformat()
        history_cutoff = (today - timedelta(days=HISTORY_DAYS)).isoformat()
        today_iso = today.isoformat()

        self.alerts = {
            key: rec
            for key, rec in self.alerts.items()
            if isinstance(rec, dict)
            and str(rec.get("ts", ""))[:10] >= alert_cutoff
            and (not rec.get("dep") or str(rec["dep"]) >= today_iso)
        }
        self.posts = {
            url: ts for url, ts in self.posts.items() if str(ts)[:10] >= post_cutoff
        }
        self.history = {
            key: {day: price for day, price in days.items() if day >= history_cutoff}
            for key, days in self.history.items()
            if isinstance(days, dict)
        }
        self.history = {key: days for key, days in self.history.items() if days}
        typical_cutoff = (today - timedelta(days=TYPICAL_DAYS)).isoformat()
        self.typical = {
            key: kept
            for key, days in self.typical.items()
            if isinstance(days, dict)
            and (kept := {day: price for day, price in days.items() if day >= typical_cutoff})
        }

    # --------------------------------------------------------------- oferty
    def check_offer(self, offer: Offer) -> Tuple[bool, Optional[float]]:
        """Czy ofertę warto wysłać?

        Returns:
            (wyslac, poprzednia_cena) - poprzednia cena jest podana tylko wtedy,
            gdy oferta była już wysłana i od tego czasu wyraźnie staniała.
        """
        record = self.alerts.get(offer.fingerprint)
        if not record:
            return True, None
        try:
            previous = float(record.get("price"))
        except (TypeError, ValueError):
            return True, None
        threshold = previous * (1.0 - self.price_drop_percent / 100.0)
        if offer.effective_price <= threshold and offer.effective_price < previous:
            return True, previous
        return False, None

    def mark_offer(self, offer: Offer, now: Optional[datetime] = None) -> None:
        now = now or datetime.now()
        self.alerts[offer.fingerprint] = {
            "price": round(offer.effective_price, 2),
            "ts": now.isoformat(timespec="seconds"),
            "dep": offer.departure_date.isoformat() if offer.departure_date else "",
            "src": offer.source,
        }
        self._dirty = True

    # ---------------------------------------------------------------- wpisy
    def is_new_post(self, post: DealPost) -> bool:
        return post.url not in self.posts

    def mark_post(self, post: DealPost, now: Optional[datetime] = None) -> None:
        now = now or datetime.now()
        self.posts[post.url] = now.isoformat(timespec="seconds")
        self._dirty = True

    # --------------------------------------------------------------- zdrowie
    def record_source_health(self, source: str, ok: bool) -> int:
        """Liczy kolejne nieudane przebiegi źródła; zwraca aktualną liczbę porażek."""
        failures = 0 if ok else int(self.health.get(source, 0)) + 1
        if failures:
            self.health[source] = failures
        else:
            self.health.pop(source, None)
        self._dirty = True
        return failures

    # -------------------------------------------------------------- historia
    @staticmethod
    def history_key(watch_name: str, trip_type: str) -> str:
        return f"{watch_name}|{trip_type}"

    def record_price(self, key: str, price: float, today: Optional[date] = None) -> None:
        """Zapamiętuje dzienne minimum ceny dla kierunku."""
        day = (today or date.today()).isoformat()
        days = self.history.setdefault(key, {})
        current = days.get(day)
        if current is None or price < current:
            days[day] = round(price, 2)
            self._dirty = True

    def price_context(
        self, key: str, price: float, today: Optional[date] = None
    ) -> Optional[str]:
        """Krótka plakietka porównująca cenę z historią ('najtaniej od 14 dni')."""
        today_iso = (today or date.today()).isoformat()
        past: List[Tuple[str, float]] = sorted(
            (day, value) for day, value in self.history.get(key, {}).items() if day < today_iso
        )
        if len(past) < 3:
            return None
        values = [value for _, value in past]
        span_days = (date.fromisoformat(today_iso) - date.fromisoformat(past[0][0])).days
        if price < min(values):
            return f"najtaniej od {span_days} dni"
        mid = median(values)
        if mid > 0 and price <= mid * 0.85:
            return f"{round((1 - price / mid) * 100)}% poniżej typowej ceny"
        return None

    # ---------------------------------------------------------- typowa cena
    @staticmethod
    def typical_key(trip_type: str, destination: str) -> str:
        return f"{trip_type}|{destination}"

    def record_typical(self, key: str, day_median: float, today: Optional[date] = None) -> None:
        """Zapamiętuje dzisiejszą medianę cen dla lotniska docelowego."""
        day = (today or date.today()).isoformat()
        self.typical.setdefault(key, {})[day] = round(day_median, 2)
        self._dirty = True

    def typical_price(self, key: str) -> Optional[float]:
        """Typowa cena = mediana dziennych median z ostatnich tygodni (w tym dzisiejszej)."""
        values = [value for value in self.typical.get(key, {}).values() if value > 0]
        return round(median(values), 2) if values else None
