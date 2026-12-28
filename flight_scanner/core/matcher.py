"""Decyduje, czy oferta jest okazją wartą powiadomienia.

Dwie niezależne ścieżki:

1. **Kierunek z watchlisty** - oferta leci na obserwowane lotnisko (albo jej opis
   wspomina kierunek) i mieści się w limicie ceny dla danego typu podróży.
2. **Radar okazji** - oferta nie pasuje do żadnego kierunku, ale leci daleko
   (Azja, Afryka, Karaiby...), wylot jest niedługo i cena mieści się w limicie
   regionu. Na bliskie kierunki (Egipt, Turcja, Europa) radar łapie tylko
   czartery - i tylko, gdy region ma ustawiony limit.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import List, Optional

from ..config.watchlist import Watchlist
from . import geo
from .currency import CurrencyConverter
from .models import Offer, OfferKind, TripType

logger = logging.getLogger(__name__)

RADAR_WATCH_PREFIX = "Radar"


@dataclass
class Verdict:
    """Wynik oceny jednej oferty."""

    watch_name: str = ""          # pusty = oferta nie dotyczy niczego, co obserwujemy
    cap_pln: Optional[float] = None
    is_deal: bool = False
    reason: str = ""              # powód odrzucenia (do logów / --explain)


class DealMatcher:
    """Ocenia oferty względem watchlisty i radaru."""

    def __init__(
        self,
        watchlist: Watchlist,
        converter: CurrencyConverter,
        today: Optional[date] = None,
    ) -> None:
        self.watchlist = watchlist
        self.converter = converter
        self.today = today or date.today()

    # ------------------------------------------------------------------ API
    def evaluate(self, offer: Offer) -> Verdict:
        """Uzupełnia ofertę (cena w PLN, region, kierunek) i ocenia ją."""
        offer.price_pln = self.converter.to_pln(offer.price, offer.currency)
        if offer.price_pln is None or offer.price_pln <= 0:
            return Verdict(reason=f"nieznana waluta lub cena ({offer.price} {offer.currency})")

        offer.region = geo.region_of(
            offer.destination, offer.destination_name, offer.destination_country
        )

        if offer.departure_date is not None and offer.departure_date < self.today:
            return Verdict(reason="wylot w przeszłości")

        dest = self.watchlist.find_destination(
            offer.destination,
            # opis tekstowy bierzemy pod uwagę tylko, gdy źródło nie podało kodu lotniska
            *([] if offer.destination else [offer.destination_name, offer.destination_country]),
        )
        if dest is not None:
            return self._evaluate_watch(offer, dest.name, dest.cap_for(offer.trip_type))
        return self._evaluate_radar(offer)

    def select_deals(self, offers: List[Offer]) -> List[Offer]:
        """Zwraca tylko oferty będące okazjami (z uzupełnionymi polami)."""
        return [offer for offer in offers if self.evaluate(offer).is_deal]

    # ------------------------------------------------------------- watchlista
    def _evaluate_watch(self, offer: Offer, watch_name: str, cap: Optional[float]) -> Verdict:
        prefs = self.watchlist.search
        verdict = Verdict(watch_name=watch_name)

        if cap is None:
            verdict.reason = f"brak limitu ceny dla lotów {offer.trip_type.label}"
            return verdict

        if not self._origin_allowed(offer):
            verdict.watch_name = ""     # lot z nieobserwowanego lotniska nie psuje historii cen
            verdict.reason = f"wylot z {offer.origin} spoza listy lotnisk"
            return verdict

        if offer.departure_date is not None:
            days_ahead = (offer.departure_date - self.today).days
            if days_ahead > prefs.days_to:
                verdict.reason = f"wylot za {days_ahead} dni (limit {prefs.days_to})"
                return verdict

        structural = self._structural_reject(offer)
        if structural:
            verdict.reason = structural
            return verdict

        base_cap = cap
        if self._is_foreign_origin(offer):
            cap = max(0.0, cap - prefs.nearby_discount_pln)
            self._flag_foreign(offer)
        verdict.cap_pln = cap
        offer.extra["base_cap_pln"] = base_cap

        offer.watch_name = watch_name
        offer.price_cap_pln = cap
        if offer.price_pln is not None and offer.price_pln <= cap:
            verdict.is_deal = True
        else:
            verdict.reason = f"cena {offer.price_pln:.0f} zł powyżej limitu {cap:.0f} zł"
        return verdict

    def leg_problem(self, offer: Offer) -> str:
        """Powód, dla którego pojedynczy odcinek nie nadaje się do składanej podróży."""
        return self._structural_reject(offer)

    def _structural_reject(self, offer: Offer) -> str:
        """Ograniczenia niezwiązane z ceną: przesiadki, czas podróży, długość pobytu."""
        prefs = self.watchlist.search
        if offer.stops is not None and offer.stops > prefs.max_stops:
            return f"{offer.stops} przesiadek (limit {prefs.max_stops})"
        for hours in (offer.duration_hours, offer.return_duration_hours):
            if hours is not None and hours > prefs.max_duration_hours:
                return f"podróż {hours:.0f} h (limit {prefs.max_duration_hours} h)"
        if offer.trip_type is TripType.ROUND_TRIP and offer.kind is not OfferKind.CHARTER:
            nights = offer.nights
            if nights is not None and not prefs.nights_min <= nights <= prefs.nights_max:
                return f"pobyt {nights} nocy (zakres {prefs.nights_min}-{prefs.nights_max})"
        return ""

    def _origin_allowed(self, offer: Offer) -> bool:
        # Czartery i wyprzedaże touroperatorów bierzemy z dowolnego lotniska -
        # to okazje, po które warto podjechać. Reszta tylko z listy użytkownika.
        if offer.kind is OfferKind.CHARTER or not offer.origin:
            return True
        return offer.origin in self.watchlist.all_origins

    def _is_foreign_origin(self, offer: Offer) -> bool:
        if not offer.origin or offer.origin in self.watchlist.origins:
            return False
        country = geo.airport_country(offer.origin)
        return country != "Polska"

    @staticmethod
    def _flag_foreign(offer: Offer) -> None:
        """Dopisuje do oferty informację, że wylot jest spoza Polski."""
        country = geo.airport_country(offer.origin)
        badge = f"wylot z zagranicy ({country})" if country else "wylot z zagranicy"
        offer.extra["foreign_origin"] = True
        if badge not in offer.badges:
            offer.badges.append(badge)

    # ------------------------------------------------------------------ radar
    def _evaluate_radar(self, offer: Offer) -> Verdict:
        radar = self.watchlist.charter_radar
        if not radar.enabled:
            return Verdict(reason="radar wyłączony")
        if geo.airport_country(offer.destination) == "Polska":
            return Verdict(reason="lot do Polski (odcinek powrotny)")
        if offer.region not in geo.LONG_HAUL_REGIONS:
            # Bliskie kierunki (Egipt, Turcja, Kanary, Europa) zwykłymi liniami każdy
            # znajdzie sam - radar łapie tam wyłącznie czartery, i to tylko gdy
            # użytkownik ustawił limit dla regionu NEAR / EUROPE.
            if offer.kind is not OfferKind.CHARTER or offer.region not in geo.REGION_LABELS:
                return Verdict(reason=f"bliski kierunek ({offer.region or 'nieznany region'})")

        cap = radar.cap_for(offer.region, offer.trip_type)
        if cap is None:
            return Verdict(reason=f"region {offer.region} wyłączony z radaru")

        watch_name = f"{RADAR_WATCH_PREFIX}: {geo.REGION_LABELS.get(offer.region, offer.region)}"
        verdict = Verdict(watch_name=watch_name)

        if offer.departure_date is not None and radar.max_days_ahead > 0:
            days_ahead = (offer.departure_date - self.today).days
            if days_ahead > radar.max_days_ahead:
                verdict.watch_name = ""
                verdict.reason = f"wylot za {days_ahead} dni (radar: {radar.max_days_ahead})"
                return verdict

        base_cap = cap
        if self._is_foreign_origin(offer):
            cap = max(0.0, cap - self.watchlist.search.nearby_discount_pln)
            self._flag_foreign(offer)
        verdict.cap_pln = cap
        offer.extra["base_cap_pln"] = base_cap

        offer.watch_name = watch_name
        offer.price_cap_pln = cap
        if offer.price_pln is not None and offer.price_pln <= cap:
            verdict.is_deal = True
        else:
            verdict.reason = f"cena {offer.price_pln:.0f} zł powyżej limitu regionu {cap:.0f} zł"
        return verdict
