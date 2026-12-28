"""Przeliczanie walut na złotówki (kursy NBP z awaryjnym zapasem)."""

from flight_scanner.core.currency import FALLBACK_RATES, CurrencyConverter


class NbpFetcher:
    def __init__(self, body):
        self.body = body
        self.calls = 0

    def fetch_json(self, url, **kwargs):
        self.calls += 1
        return self.body


def test_pln_needs_no_rates():
    fetcher = NbpFetcher(None)
    converter = CurrencyConverter(fetcher)
    assert converter.to_pln(1234.567, "PLN") == 1234.57
    assert converter.to_pln(10, "zł") == 10
    assert fetcher.calls == 0


def test_live_rates_are_fetched_once():
    fetcher = NbpFetcher({"results": [{"rates": [{"code": "EUR", "mid": 4.5}, {"code": "USD", "mid": 4.0}]}]})
    converter = CurrencyConverter(fetcher)
    assert converter.to_pln(100, "eur") == 450
    assert converter.to_pln(10, "USD") == 40
    assert fetcher.calls == 1 and converter.live


def test_fallback_rates_when_nbp_is_down():
    converter = CurrencyConverter(NbpFetcher(None))
    assert converter.to_pln(100, "EUR") == round(100 * FALLBACK_RATES["EUR"], 2)
    assert not converter.live


def test_unknown_currency_gives_none():
    assert CurrencyConverter(None).to_pln(5, "XXX") is None
