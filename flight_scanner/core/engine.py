"""Silnik skanera: źródła -> ocena -> deduplikacja -> powiadomienia.

Jeden przebieg (``ScanEngine.run``):

1. odpytuje wszystkie włączone źródła (błąd jednego nie zatrzymuje reszty),
2. ocenia każdą ofertę względem watchlisty i radaru (``DealMatcher``),
3. zostawia najtańszą ofertę dla każdej trasy i dat (źródła się pokrywają),
4. odsiewa okazje już wysłane - chyba że od tamtej pory wyraźnie staniały,
5. wysyła po jednej wiadomości na kierunek i typ podróży,
6. zapisuje stan (wysłane okazje, historia cen, kondycja źródeł).
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from statistics import median
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Dict, List, Optional, Sequence, Tuple

from ..config.settings import Settings
from ..config.watchlist import Watchlist
from ..notifiers.telegram_bot import TelegramNotifier, money
from ..sources.base import FlightSource, ScanContext
from .currency import CurrencyConverter
from .fetcher import HTTPFetcher
from .matcher import RADAR_WATCH_PREFIX, DealMatcher
from .models import DealPost, Offer, SourceResult, TripCombo, TripType
from .state import StateStore

logger = logging.getLogger(__name__)

TYPICAL_MIN_SAMPLE = 5      # z mniejszej liczby ofert nie liczymy typowej ceny lotniska
COMBO_POOL = 40             # ile najtańszych lotów w każdą stronę bierze udział w składaniu
MAX_FOREIGN_SHOWN = 2      # ile wylotów z zagranicy mieści się w jednej wiadomości
UNHEALTHY_AFTER_RUNS = 3   # po tylu nieudanych przebiegach z rzędu idzie ostrzeżenie

GroupKey = Tuple[TripType, str]


@dataclass
class PriceSnapshot:
    """Najtańsza znaleziona cena dla kierunku - do podsumowania w logach."""

    watch_name: str
    trip_type: TripType
    best_price: float
    cap: Optional[float]
    offers_seen: int = 1
    deals: int = 0
    best_offer: Optional[Offer] = None


@dataclass
class RunReport:
    """Podsumowanie przebiegu."""

    source_results: List[SourceResult] = field(default_factory=list)
    offers_total: int = 0
    deals_total: int = 0
    new_deals: int = 0
    messages_sent: int = 0
    posts_matched: int = 0
    posts_sent: int = 0
    combos_new: int = 0
    #: najtańsza podróż składana dla kierunku, także powyżej limitu (do podsumowania w logach)
    combo_snapshots: List[TripCombo] = field(default_factory=list)
    snapshots: List[PriceSnapshot] = field(default_factory=list)
    # --- komplet danych dla strony (niezależnie od tego, co już poszło na Telegram) ---
    evaluated: List[Offer] = field(default_factory=list)      # wszystkie sensowne oferty
    combos: List[TripCombo] = field(default_factory=list)     # podróże składane w limicie
    posts: List[DealPost] = field(default_factory=list)       # wpisy z blogów w limicie
    previews: List[str] = field(default_factory=list)   # treść wiadomości (tryb --dry-run)

    @property
    def sources_ok(self) -> int:
        return sum(1 for r in self.source_results if not r.errors and not r.skipped_reason)

    @property
    def success(self) -> bool:
        """Przebieg jest udany, jeśli zadziałało choć jedno źródło."""
        attempted = [r for r in self.source_results if not r.skipped_reason]
        return not attempted or any(r.offers or r.posts or not r.errors for r in attempted)


class ScanEngine:
    """Koordynuje jeden przebieg skanowania."""

    def __init__(
        self,
        sources: Sequence[FlightSource],
        watchlist: Watchlist,
        settings: Settings,
        fetcher: HTTPFetcher,
        notifier: TelegramNotifier,
        state: StateStore,
        converter: Optional[CurrencyConverter] = None,
        today: Optional[date] = None,
        max_workers: int = 1,
    ) -> None:
        self.sources = list(sources)
        self.max_workers = max(1, int(max_workers))
        self.watchlist = watchlist
        self.settings = settings
        self.fetcher = fetcher
        self.notifier = notifier
        self.state = state
        self.converter = converter or CurrencyConverter(fetcher)
        self.today = today or date.today()
        self.matcher = DealMatcher(watchlist, self.converter, self.today)
        #: loty "tam" (w jedną stronę) na obserwowane kierunki - także te powyżej limitu,
        #: bo drogi lot tam + tani powrót mogą razem zmieścić się w limicie w dwie strony
        self._outbound_pool: List[Offer] = []

    # ------------------------------------------------------------------- run
    def run(self, dry_run: bool = False) -> RunReport:
        """Wykonuje pełny przebieg.

        Args:
            dry_run: nic nie wysyła i nie zapisuje stanu; treść wiadomości trafia
                do ``RunReport.previews``.
        """
        report = RunReport()
        ctx = ScanContext(
            watchlist=self.watchlist,
            fetcher=self.fetcher,
            settings=self.settings,
            today=self.today,
        )

        offers: List[Offer] = []
        posts: List[DealPost] = []
        returns: List[Offer] = []
        for result in self._run_sources(ctx):
            report.source_results.append(result)
            offers.extend(result.offers)
            posts.extend(result.posts)
            returns.extend(result.returns)
        report.offers_total = len(offers)

        deals = self._select_deals(offers, report)
        report.deals_total = len(deals)
        groups = self._new_deal_groups(deals)
        report.new_deals = sum(len(items) for items in groups.values())

        can_send = self.notifier.is_configured() and not dry_run
        self._deliver_groups(groups, report, can_send)
        self._deliver_combos(self._build_combos(returns, report), report, can_send)
        self._deliver_posts(posts, report, can_send)

        if not dry_run:
            self._track_health(report, can_send)
            self.state.save()

        self._log_summary(report)
        return report

    def _run_sources(self, ctx: ScanContext) -> List[SourceResult]:
        """Uruchamia źródła - równolegle, jeśli ``max_workers`` > 1.

        Każde źródło odpytuje inny serwis, więc wątki nie zwiększają obciążenia
        żadnego z nich; każdy wątek dostaje własną sesję HTTP.
        """
        if self.max_workers <= 1 or len(self.sources) <= 1:
            return [source.run(ctx) for source in self.sources]

        def run_one(source: FlightSource) -> SourceResult:
            with self.fetcher.clone() as own_fetcher:
                return source.run(replace(ctx, fetcher=own_fetcher))

        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            return list(pool.map(run_one, self.sources))     # kolejność jak w self.sources

    # ---------------------------------------------------------------- okazje
    def _select_deals(self, offers: List[Offer], report: RunReport) -> List[Offer]:
        """Ocenia oferty, zapisuje historię cen i zwraca okazje bez duplikatów."""
        best_by_route: Dict[str, Offer] = {}
        snapshots: Dict[GroupKey, PriceSnapshot] = {}
        self._outbound_pool = []

        for offer in offers:
            verdict = self.matcher.evaluate(offer)
            offer.extra["deal"] = verdict.is_deal
            if (
                offer.price_pln is not None
                and offer.price_pln > 0
                and (offer.departure_date is None or offer.departure_date >= self.today)
                and not self.matcher.leg_problem(offer)
            ):
                report.evaluated.append(offer)
            if not verdict.watch_name or verdict.cap_pln is None or offer.price_pln is None:
                continue  # oferta nie dotyczy obserwowanego kierunku albo odpadła strukturalnie

            key: GroupKey = (offer.trip_type, verdict.watch_name)
            snap = snapshots.get(key)
            if snap is None:
                snapshots[key] = snap = PriceSnapshot(
                    watch_name=verdict.watch_name,
                    trip_type=offer.trip_type,
                    best_price=offer.price_pln,
                    cap=verdict.cap_pln,
                    offers_seen=0,
                    best_offer=offer,
                )
            snap.offers_seen += 1
            if offer.price_pln < snap.best_price:
                snap.best_price = offer.price_pln
                snap.best_offer = offer

            if offer.trip_type is TripType.ONE_WAY and not verdict.watch_name.startswith(
                RADAR_WATCH_PREFIX
            ):
                self._outbound_pool.append(offer)

            if not verdict.is_deal:
                continue
            snap.deals += 1
            current = best_by_route.get(offer.fingerprint)
            if current is None or offer.effective_price < current.effective_price:
                best_by_route[offer.fingerprint] = offer

        for (trip_type, watch_name), snap in snapshots.items():
            history_key = self.state.history_key(watch_name, trip_type.value)
            context = self.state.price_context(history_key, snap.best_price, self.today)
            if context and snap.best_offer is not None:
                snap.best_offer.badges.append(context)
            self.state.record_price(history_key, snap.best_price, self.today)

        self._attach_typical_prices(report.evaluated)
        report.snapshots = sorted(
            snapshots.values(), key=lambda s: (s.trip_type.value, s.watch_name)
        )
        return sorted(best_by_route.values(), key=lambda o: o.effective_price)

    def _attach_typical_prices(self, offers: List[Offer]) -> None:
        """Dopisuje ofertom typową cenę ich lotniska docelowego.

        Typowa cena to mediana cen wszystkich znalezionych lotów na dane lotnisko
        (każdy termin i lotnisko wylotu), uśredniona z kolejnych dni skanowania.
        """
        samples: Dict[str, List[float]] = {}
        for offer in offers:
            if offer.destination:
                key = self.state.typical_key(offer.trip_type.value, offer.destination)
                samples.setdefault(key, []).append(offer.effective_price)
        for key, prices in samples.items():
            if len(prices) >= TYPICAL_MIN_SAMPLE:
                self.state.record_typical(key, median(prices), self.today)
        for offer in offers:
            if offer.destination:
                key = self.state.typical_key(offer.trip_type.value, offer.destination)
                typical = self.state.typical_price(key)
                if typical:
                    offer.extra["typical_pln"] = typical

    def _new_deal_groups(self, deals: List[Offer]) -> Dict[GroupKey, List[Offer]]:
        """Zostawia okazje nowe lub wyraźnie tańsze niż ostatnio i grupuje je."""
        groups: Dict[GroupKey, List[Offer]] = {}
        for offer in deals:
            should_send, previous = self.state.check_offer(offer)
            if not should_send:
                continue
            if previous is not None:
                offer.badges.append(f"taniej niż ostatnio: było {money(previous)}")
            groups.setdefault((offer.trip_type, offer.watch_name), []).append(offer)
        return groups

    def _deliver_groups(
        self, groups: Dict[GroupKey, List[Offer]], report: RunReport, can_send: bool
    ) -> None:
        limit = self.watchlist.alerts.max_offers_per_message
        # najpierw loty w jedną stronę, w każdej grupie od najtańszych
        ordered = sorted(
            groups.items(),
            key=lambda kv: (kv[0][0] is not TripType.ONE_WAY, kv[1][0].effective_price),
        )
        for (trip_type, watch_name), items in ordered:
            shown = self._pick_varied(items, limit)
            hidden = len(items) - len(shown)
            if not can_send:
                report.previews.append(
                    self.notifier.format_group(trip_type, watch_name, shown, hidden)
                )
                continue
            if self.notifier.send_group(trip_type, watch_name, shown, hidden):
                report.messages_sent += 1
                for offer in items:      # także te niepokazane - żeby nie wracały co przebieg
                    self.state.mark_offer(offer)

    @staticmethod
    def _pick_varied(items: List[Offer], limit: int) -> List[Offer]:
        """Wybiera oferty do pokazania: tanie, ale różnorodne.

        Najpierw po jednej (najtańszej) na każdą trasę - inaczej wiadomość potrafi
        pokazać pięć razy ten sam lot w sąsiednich dniach. Wyloty z zagranicy
        zajmują najwyżej ``MAX_FOREIGN_SHOWN`` miejsc, o ile są oferty z Polski,
        żeby tanie czartery z Holandii nie wypchnęły lotów z domu.
        """
        items = sorted(items, key=lambda o: o.effective_price)
        domestic_total = sum(1 for o in items if not o.extra.get("foreign_origin"))
        foreign_quota = MAX_FOREIGN_SHOWN if domestic_total else limit

        picked: List[Offer] = []
        foreign_used = 0

        def take(offer: Offer) -> None:
            nonlocal foreign_used
            if offer.extra.get("foreign_origin"):
                if foreign_used >= foreign_quota:
                    return
                foreign_used += 1
            picked.append(offer)

        seen_routes = set()
        for offer in items:                     # runda 1: jedna oferta na trasę
            if len(picked) >= limit:
                break
            route = (offer.origin, offer.destination)
            if route not in seen_routes:
                seen_routes.add(route)
                take(offer)
        for offer in items:                     # runda 2: dopełnienie kolejnymi terminami
            if len(picked) >= limit:
                break
            if not any(offer is chosen for chosen in picked):
                take(offer)
        return sorted(picked, key=lambda o: o.effective_price)

    # --------------------------------------------------- podróże składane
    def _build_combos(
        self, returns: List[Offer], report: Optional[RunReport] = None
    ) -> Dict[str, List[TripCombo]]:
        """Składa podróże tam i z powrotem z dwóch osobnych lotów w jedną stronę.

        Dwa rodzaje planów:

        * każdy **kierunek** z limitem w dwie strony - powrót może być z innego
          lotniska tego samego kierunku (tam do Hanoi, powrót z Kuala Lumpur),
        * każda **trasa** z sekcji ``trips`` - przylot i powrót w różnych miejscach
          (tam do Delhi, powrót z Katmandu).

        Wynik: dla każdego planu najtańsze połączenia mieszczące się w jego limicie.
        """
        prefs = self.watchlist.search
        if not prefs.combine_one_ways or not returns:
            return {}

        inbound: List[Offer] = []
        for leg in returns:
            if self.watchlist.find_destination(leg.origin) is None:
                continue
            if leg.destination not in self.watchlist.all_origins or leg.departure_date is None:
                continue
            leg.price_pln = self.converter.to_pln(leg.price, leg.currency)
            if leg.price_pln is None or leg.price_pln <= 0 or self.matcher.leg_problem(leg):
                continue
            inbound.append(leg)

        # (nazwa, limit, lotniska przylotu, lotniska powrotu, min. nocy, maks. nocy)
        plans: List[Tuple[str, float, set, set, int, int]] = [
            (watch.name, watch.round_trip_max, set(watch.airports), set(watch.airports),
             prefs.nights_min, prefs.nights_max)
            for watch in self.watchlist.destinations
            if watch.round_trip_max is not None
        ]
        plans += [
            (trip.name, trip.max_total, set(trip.arrive), set(trip.depart),
             trip.nights_min or prefs.nights_min, trip.nights_max or prefs.nights_max)
            for trip in self.watchlist.trips
        ]

        result: Dict[str, List[TripCombo]] = {}
        for name, limit, arrive, depart, nights_min, nights_max in plans:
            outs = sorted(
                (o for o in self._outbound_pool if o.destination in arrive),
                key=lambda o: o.effective_price,
            )
            backs = sorted(
                (o for o in inbound if o.origin in depart), key=lambda o: o.effective_price
            )
            if not outs or not backs:
                continue

            best: Dict[Tuple[str, str], TripCombo] = {}
            cheapest: Optional[TripCombo] = None       # najtańsza w ogóle, nawet ponad limit
            for out in outs[:COMBO_POOL]:
                if out.departure_date is None:
                    continue
                for back in backs[:COMBO_POOL]:
                    nights = (back.departure_date - out.departure_date).days
                    if not nights_min <= nights <= nights_max:
                        continue
                    # start lub koniec poza Polską = dojazd, więc limit jest odpowiednio niższy
                    foreign_ends = sum(
                        1 for code in (out.origin, back.destination)
                        if self.watchlist.is_nearby(code)
                    )
                    cap = max(0.0, limit - foreign_ends * prefs.nearby_discount_pln)
                    total = round(out.effective_price + back.effective_price, 2)
                    combo = TripCombo(
                        watch_name=name, outbound=out, inbound=back,
                        total_pln=total, cap_pln=limit,
                    )
                    if cheapest is None or total < cheapest.total_pln:
                        cheapest = combo
                    if total > cap:
                        continue
                    key = (out.destination, back.origin)
                    if key not in best or total < best[key].total_pln:
                        best[key] = combo
            if cheapest is not None and report is not None:
                report.combo_snapshots.append(cheapest)
            if best:
                result[name] = sorted(best.values(), key=lambda c: c.total_pln)
                if report is not None:
                    report.combos.extend(result[name])
        return result

    def _deliver_combos(
        self, combos_by_watch: Dict[str, List[TripCombo]], report: RunReport, can_send: bool
    ) -> None:
        limit = self.watchlist.alerts.max_offers_per_message
        for watch_name, combos in sorted(combos_by_watch.items(), key=lambda kv: kv[1][0].total_pln):
            fresh: List[TripCombo] = []
            for combo in combos:
                should_send, previous = self.state.check_offer(combo)   # type: ignore[arg-type]
                if not should_send:
                    continue
                if previous is not None:
                    combo.badges.append(f"taniej niż ostatnio: było {money(previous)}")
                fresh.append(combo)
            if not fresh:
                continue
            report.combos_new += len(fresh)
            shown, hidden = fresh[:limit], max(0, len(fresh) - limit)
            if not can_send:
                report.previews.append(self.notifier.format_combos(watch_name, shown, hidden))
                continue
            if self.notifier.send_combos(watch_name, shown, hidden):
                report.messages_sent += 1
                for combo in fresh:
                    self.state.mark_offer(combo)                        # type: ignore[arg-type]

    # ----------------------------------------------------------------- wpisy
    def _deliver_posts(self, posts: List[DealPost], report: RunReport, can_send: bool) -> None:
        report.posts = [post for post in posts if self._post_within_cap(post)]
        fresh = [post for post in report.posts if self.state.is_new_post(post)]
        report.posts_matched = len(fresh)
        if not fresh:
            return
        fresh.sort(key=lambda p: (not p.from_poland, p.watch_name, p.title))

        if not can_send:
            report.previews.append(self.notifier.format_posts(fresh))
            return
        per_message = 8
        for start in range(0, len(fresh), per_message):
            batch = fresh[start : start + per_message]
            if self.notifier.send_posts(batch, per_message=per_message):
                report.posts_sent += len(batch)
                report.messages_sent += 1
                for post in batch:
                    self.state.mark_post(post)

    def _post_within_cap(self, post: DealPost) -> bool:
        """Wpis z ceną wyższą niż limit kierunku nie jest okazją."""
        if post.price is None:
            # bez ceny w tytule nie da się ocenić okazji - przepuszczamy tylko wyloty z Polski
            return post.from_poland
        watch = next((d for d in self.watchlist.destinations if d.name == post.watch_name), None)
        if watch is None:
            return True
        # blogi prawie zawsze podają ceny w dwie strony, jeśli nie napisano inaczej
        trip_type = post.trip_type or TripType.ROUND_TRIP
        cap = watch.cap_for(trip_type) or watch.round_trip_max or watch.one_way_max
        if cap is None:
            return True
        price_pln = self.converter.to_pln(post.price, post.currency or "PLN")
        return price_pln is None or price_pln <= cap

    # --------------------------------------------------------------- kondycja
    def _track_health(self, report: RunReport, can_send: bool) -> None:
        """Ostrzega, gdy źródło nie działa kilka przebiegów z rzędu."""
        for result in report.source_results:
            if result.skipped_reason:
                continue
            broken = bool(result.errors) and not result.offers and not result.posts
            failures = self.state.record_source_health(result.source, ok=not broken)
            if failures == UNHEALTHY_AFTER_RUNS and can_send:
                detail = "; ".join(result.errors[:2])
                self.notifier.send_message(
                    f"⚠️ Źródło <b>{result.source}</b> nie zwraca danych od "
                    f"{failures} przebiegów z rzędu.\n<i>{detail[:300]}</i>"
                )

    # ------------------------------------------------------------------ logi
    def _log_summary(self, report: RunReport) -> None:
        logger.info("─── Źródła ───")
        for result in report.source_results:
            if result.skipped_reason:
                status = f"pominięte ({result.skipped_reason})"
            elif result.errors and not (result.offers or result.posts):
                status = f"BŁĄD: {result.errors[0]}"
            elif result.errors:
                status = f"częściowo ({len(result.errors)} błędów, np. {result.errors[0]})"
            else:
                status = "ok"
            logger.info(
                "  %-11s ofert %4d · wpisów %3d · zapytań %3d · %s",
                result.source, len(result.offers), len(result.posts),
                result.requests_made, status,
            )
        if report.snapshots:
            logger.info("─── Najtańsze znalezione ceny ───")
            for snap in report.snapshots:
                offer = snap.best_offer
                where = f"{offer.origin or '?'}→{offer.destination or '?'}" if offer else ""
                when = f"{offer.departure_date:%d.%m}" if offer and offer.departure_date else ""
                src = offer.source if offer else ""
                logger.info(
                    "  %-34s %-14s %8.0f zł (limit %5.0f) %-9s %s %s%s",
                    snap.watch_name[:34], snap.trip_type.label, snap.best_price,
                    snap.cap or 0, where, when, src,
                    f"  ← {snap.deals} okazji" if snap.deals else "",
                )
        if report.combo_snapshots:
            logger.info("─── Najtańsze podróże składane (lot tam + osobny lot powrotny) ───")
            for combo in sorted(report.combo_snapshots, key=lambda c: c.watch_name):
                out, back = combo.outbound, combo.inbound
                logger.info(
                    "  %-34s %8.0f zł (limit %5.0f) %s→%s %s  +  %s→%s %s%s",
                    combo.watch_name[:34], combo.total_pln, combo.cap_pln,
                    out.origin, out.destination, f"{out.departure_date:%d.%m}",
                    back.origin, back.destination, f"{back.departure_date:%d.%m}",
                    "  ← okazja" if combo.total_pln <= combo.cap_pln else "",
                )
        logger.info(
            "Podsumowanie: %d ofert, %d okazji (%d nowych), %d podróży składanych, "
            "%d wpisów z blogów, wysłano %d wiadomości.",
            report.offers_total, report.deals_total, report.new_deals, report.combos_new,
            report.posts_matched, report.messages_sent,
        )
