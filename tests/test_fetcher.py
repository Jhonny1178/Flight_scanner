"""Klient HTTP: obsługa błędów, JSON/tekst, dławienie zapytań."""

from unittest.mock import MagicMock

import pytest
import requests

from flight_scanner.core import fetcher as fetcher_module
from flight_scanner.core.fetcher import HTTPFetcher


def _response(status=200, json_body=None, text="", encoding="utf-8", content=None):
    response = MagicMock()
    response.status_code = status
    response.text = text
    response.encoding = encoding
    response.content = content if content is not None else text.encode("utf-8")
    if isinstance(json_body, Exception):
        response.json.side_effect = json_body
    else:
        response.json.return_value = json_body
    return response


@pytest.fixture
def fetcher():
    instance = HTTPFetcher(timeout=5, max_retries=0)
    instance.session = MagicMock()
    return instance


def test_fetch_json_returns_dict(fetcher):
    fetcher.session.get.return_value = _response(json_body={"a": 1})
    assert fetcher.fetch_json("https://example.com/api", params={"q": "x"}) == {"a": 1}
    kwargs = fetcher.session.get.call_args.kwargs
    assert kwargs["params"] == {"q": "x"} and kwargs["timeout"] == 5
    assert fetcher.request_count == 1


def test_fetch_json_wraps_list_root(fetcher):
    fetcher.session.get.return_value = _response(json_body=[1, 2])
    assert fetcher.fetch_json("https://example.com/api") == {"results": [1, 2]}


def test_fetch_json_post_sends_body(fetcher):
    fetcher.session.post.return_value = _response(json_body={"ok": True})
    assert fetcher.fetch_json("https://example.com/api", method="post", json_data={"x": 1}) == {"ok": True}
    assert fetcher.session.post.call_args.kwargs["json"] == {"x": 1}


@pytest.mark.parametrize("status", [400, 403, 404, 429, 500, 503])
def test_http_errors_return_none(fetcher, status):
    fetcher.session.get.return_value = _response(status=status, text="nope")
    assert fetcher.fetch_json("https://example.com/api") is None
    assert fetcher.fetch_text("https://example.com/page") is None


@pytest.mark.parametrize(
    "error",
    [
        requests.exceptions.Timeout("za długo"),
        requests.exceptions.ConnectionError("brak sieci"),
        requests.exceptions.TooManyRedirects("pętla"),
    ],
)
def test_network_errors_return_none(fetcher, error):
    fetcher.session.get.side_effect = error
    assert fetcher.fetch_json("https://example.com/api") is None
    assert fetcher.fetch_text("https://example.com/page") is None


def test_invalid_json_returns_none(fetcher):
    fetcher.session.get.return_value = _response(json_body=ValueError("to nie json"), text="<html>")
    assert fetcher.fetch_json("https://example.com/api") is None


def test_fetch_text_returns_body(fetcher):
    fetcher.session.get.return_value = _response(text="<rss>żółw</rss>")
    assert fetcher.fetch_text("https://example.com/feed") == "<rss>żółw</rss>"


def test_fetch_text_can_force_encoding(fetcher):
    response = _response(text="zażółć")
    fetcher.session.get.return_value = response
    fetcher.fetch_text("https://example.com/feed", encoding="utf-8")
    assert response.encoding == "utf-8"


def test_per_call_timeout_overrides_default(fetcher):
    fetcher.session.get.return_value = _response(json_body={})
    fetcher.fetch_json("https://example.com/api", timeout=60)
    assert fetcher.session.get.call_args.kwargs["timeout"] == 60


def test_requests_to_same_host_are_spaced(monkeypatch):
    clock = {"now": 100.0}
    sleeps = []
    monkeypatch.setattr(fetcher_module.time, "monotonic", lambda: clock["now"])

    def fake_sleep(seconds):
        sleeps.append(round(seconds, 2))
        clock["now"] += seconds

    monkeypatch.setattr(fetcher_module.time, "sleep", fake_sleep)
    instance = HTTPFetcher(min_interval_per_host=2.0)
    instance.session = MagicMock()
    instance.session.get.return_value = _response(json_body={})

    instance.fetch_json("https://a.example.com/1")
    instance.fetch_json("https://b.example.com/1")      # inny host - bez czekania
    assert sleeps == []
    instance.fetch_json("https://a.example.com/2")      # ten sam host - pauza
    assert sleeps == [2.0]


def test_clone_keeps_settings_but_not_session():
    original = HTTPFetcher(timeout=7, max_retries=1, min_interval_per_host=0.5)
    copy = original.clone()
    assert (copy.timeout, copy.max_retries, copy.min_interval_per_host) == (7, 1, 0.5)
    assert copy.session is not original.session
    assert copy.request_count == 0


def test_context_manager_closes_session():
    instance = HTTPFetcher()
    instance.session = MagicMock()
    with instance as same:
        assert same is instance
    instance.session.close.assert_called_once()
