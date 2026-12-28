"""Przeliczanie cen na PLN wg średnich kursów NBP (tabela A, bez klucza API).

Kursy pobierane są raz na przebieg. Gdy NBP nie odpowiada, używane są kursy
awaryjne - limity cenowe i tak działają, tylko z mniejszą dokładnością.
"""

from __future__ import annotations

import logging
from typing import Dict, Optional

from .fetcher import HTTPFetcher

logger = logging.getLogger(__name__)

NBP_TABLE_URL = "https://api.nbp.pl/api/exchangerates/tables/A?format=json"

# Przybliżone kursy na wypadek niedostępności NBP
FALLBACK_RATES: Dict[str, float] = {
    "PLN": 1.0,
    "EUR": 4.25,
    "USD": 3.90,
    "GBP": 5.00,
    "CHF": 4.55,
    "CZK": 0.172,
    "HUF": 0.0108,
    "SEK": 0.385,
    "NOK": 0.365,
    "DKK": 0.570,
    "RON": 0.855,
    "BGN": 2.17,
    "AED": 1.06,
    "TRY": 0.10,
}


class CurrencyConverter:
    """Leniwy konwerter walut -> PLN."""

    def __init__(self, fetcher: Optional[HTTPFetcher] = None) -> None:
        self._fetcher = fetcher
        self._rates: Optional[Dict[str, float]] = None
        self.live: bool = False

    def _load(self) -> Dict[str, float]:
        if self._rates is not None:
            return self._rates

        rates = dict(FALLBACK_RATES)
        if self._fetcher is not None:
            body = self._fetcher.fetch_json(NBP_TABLE_URL)
            tables = body.get("results") if isinstance(body, dict) else None
            try:
                for row in tables[0]["rates"]:  # type: ignore[index]
                    rates[str(row["code"]).upper()] = float(row["mid"])
                self.live = True
            except (TypeError, KeyError, IndexError, ValueError) as err:
                logger.warning("Nie udało się odczytać kursów NBP (%s) - używam awaryjnych.", err)
        self._rates = rates
        return rates

    def to_pln(self, amount: float, currency: str) -> Optional[float]:
        """Zwraca kwotę w PLN albo None dla nieznanej waluty."""
        code = (currency or "PLN").strip().upper()
        if code in ("PLN", "ZŁ", "ZL"):
            return round(float(amount), 2)
        rate = self._load().get(code)
        if rate is None:
            logger.debug("Brak kursu dla waluty %s", code)
            return None
        return round(float(amount) * rate, 2)
