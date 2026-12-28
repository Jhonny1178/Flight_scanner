"""Wiersz poleceń."""

import pytest

from flight_scanner import main as cli
from flight_scanner.config.watchlist import WatchlistError, parse_watchlist
from flight_scanner.core.models import SourceResult
from flight_scanner.sources.base import FlightSource

from conftest import make_offer


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    """Pusty .env i mała watchlista - żadnych prawdziwych sekretów ani sieci."""
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "CHAT_ID", "STATE_FILE"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text("")
    (tmp_path / "wl.yaml").write_text(
        "origins: [KRK]\ndestinations:\n  - {name: Tajlandia, airports: [HKT], one_way_max: 1300}\n"
    )
    return tmp_path


def args(workdir, *extra):
    return ["--env-file", str(workdir / ".env"), "--watchlist", str(workdir / "wl.yaml"),
            "--state-file", str(workdir / "state.json"), "--workers", "1", *extra]


class OneDeal(FlightSource):
    name = "rainbow"
    label = "Podstawione"

    def scan(self, ctx):
        from datetime import timedelta

        offer = make_offer(origin="KRK", destination="HKT", price=999,
                           departure_date=ctx.today + timedelta(days=10))
        return SourceResult(source=self.name, offers=[offer])


@pytest.fixture
def one_source(monkeypatch):
    monkeypatch.setattr(cli, "SOURCES_BY_NAME", {"rainbow": OneDeal})
    monkeypatch.setattr(cli, "build_sources", lambda: [OneDeal()])
    # przelicznik walut nie może sięgać do sieci
    monkeypatch.setattr("flight_scanner.core.engine.CurrencyConverter",
                        lambda fetcher: __import__("conftest").FakeConverter())


def test_list_sources(capsys):
    assert cli.main(["--list-sources"]) == 0
    out = capsys.readouterr().out
    for name in ("rainbow", "kiwi", "skiplagged", "deal_feeds", "tuifly"):
        assert name in out


def test_dry_run_prints_preview_and_writes_nothing(workdir, one_source, capsys):
    assert cli.main(args(workdir, "--dry-run")) == 0
    out = capsys.readouterr().out
    assert "W JEDNĄ STRONĘ" in out and "Tajlandia" in out and "999" in out
    assert "<b>" not in out                      # podgląd jest czytelny, bez znaczników HTML
    assert not (workdir / "state.json").exists()


def test_without_telegram_run_falls_back_to_preview(workdir, one_source, capsys):
    assert cli.main(args(workdir)) == 0
    assert "W JEDNĄ STRONĘ" in capsys.readouterr().out


def test_unknown_source_is_a_config_error(workdir):
    assert cli.main(args(workdir, "--sources", "nie-ma-takiego")) == 2


def test_broken_watchlist_is_a_config_error(workdir):
    (workdir / "wl.yaml").write_text("origins: []\n")
    assert cli.main(args(workdir, "--dry-run")) == 2


def test_test_telegram_without_credentials(workdir):
    assert cli.main(args(workdir, "--test-telegram")) == 2


def test_select_sources_respects_watchlist_switches():
    wl = parse_watchlist({"sources": {"kiwi": False, "skiplagged": False}})
    names = [source.name for source in cli.select_sources(wl)]
    assert "kiwi" not in names and "skiplagged" not in names and "rainbow" in names
    assert [s.name for s in cli.select_sources(wl, ["kiwi"])] == ["kiwi"]   # --sources wygrywa
    with pytest.raises(WatchlistError):
        cli.select_sources(wl, ["x"])


def test_site_dir_writes_the_results_page(workdir, one_source, capsys):
    site = workdir / "site"
    assert cli.main(args(workdir, "--dry-run", "--site-dir", str(site))) == 0
    page = (site / "index.html").read_text(encoding="utf-8")
    assert "Skaner lotów" in page and '"d":"HKT"' in page and '"deal":true' in page


def test_site_dir_can_come_from_the_environment(workdir, one_source, monkeypatch):
    monkeypatch.setenv("SITE_DIR", str(workdir / "from-env"))
    assert cli.main(args(workdir, "--dry-run")) == 0
    assert (workdir / "from-env" / "index.html").exists()


def test_site_problem_does_not_fail_the_run(workdir, one_source, capsys):
    blocker = workdir / "plik"
    blocker.write_text("x")                       # katalogu o tej nazwie nie da się utworzyć
    assert cli.main(args(workdir, "--dry-run", "--site-dir", str(blocker / "site"))) == 0
