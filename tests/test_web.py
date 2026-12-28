"""Strona z wynikami: jakie dane na nią trafiają i czy są bezpiecznie wklejone."""

import json
from datetime import date, datetime, timezone

import pytest

from flight_scanner.config.watchlist import parse_watchlist
from flight_scanner.core.engine import RunReport
from flight_scanner.core.models import DealPost, OfferKind, SourceResult, TripCombo, TripType
from flight_scanner.web import build_payload, render_html, write_site
from flight_scanner.web.export import DATA_PLACEHOLDER, TEMPLATE_PATH

from conftest import make_offer

TODAY = date(2027, 1, 1)
WHEN = datetime(2027, 1, 1, 12, 30, tzinfo=timezone.utc)
WATCHLIST = parse_watchlist({
    "origins": ["WAW", "KRK"],
    "nearby_origins": ["VIE"],
    "destinations": [
        {"name": "Indie – Delhi", "airports": ["DEL"], "one_way_max": 1000, "round_trip_max": 2000},
        {"name": "Nepal", "airports": ["KTM"], "one_way_max": 1000, "round_trip_max": 2000},
    ],
    "trips": [{"name": "Delhi → Katmandu", "arrive": ["DEL"], "depart": ["KTM"], "max_total": 2000}],
    "charter_radar": {"one_way_caps": {"AFRICA": "off"}},
})


def evaluated(price=900, **overrides):
    """Oferta w takim stanie, w jakim zostawia ją silnik po ocenie."""
    offer = make_offer(destination="DEL", price=price, **overrides)
    offer.price_pln = float(price)
    offer.region = "ASIA"
    offer.watch_name = "Indie – Delhi"
    offer.price_cap_pln = 1000.0
    offer.extra.update(base_cap_pln=1000.0, deal=price <= 1000)
    return offer


def payload_for(**report_fields):
    return build_payload(RunReport(**report_fields), WATCHLIST, TODAY, generated_at=WHEN)


def test_offer_carries_everything_a_row_needs():
    offer = evaluated(640, stops=2, duration_hours=18.4, route_text="WAW → IST → DEL",
                      carriers=["Wizz Air", "IndiGo"], booking_url="https://kiwi.com/x")
    offer.extra["typical_pln"] = 1400.0
    (item,) = payload_for(evaluated=[offer])["offers"]
    assert item == {
        "t": "ow", "o": "WAW", "on": "Warszawa", "d": "DEL", "dn": "Delhi", "dc": "Indie", "r": "ASIA",
        "p": 640, "w": "Indie – Delhi", "deal": True, "src": "test", "kind": "scheduled",
        "cap": 1000, "ecap": 1000, "typ": 1400, "dep": "2027-01-20", "st": 2, "h": 18,
        "route": "WAW → IST → DEL", "car": "Wizz Air, IndiGo", "url": "https://kiwi.com/x",
    }


def test_foreign_departure_and_foreign_currency_are_marked():
    offer = evaluated(800, origin="VIE", currency="EUR")
    offer.price, offer.price_pln = 180.0, 800.0
    (item,) = payload_for(evaluated=[offer])["offers"]
    assert item["f"] is True and item["cur"] == "180 EUR" and item["p"] == 800


def test_only_web_links_are_published():
    bad = evaluated(900, booking_url="javascript:alert(1)")
    (item,) = payload_for(evaluated=[bad])["offers"]
    assert "url" not in item
    post = DealPost(source="blog", title="Delhi tanio", url="javascript:alert(1)", watch_name="Indie – Delhi")
    assert payload_for(posts=[post])["posts"][0]["url"] == ""


def test_same_flight_from_two_sources_is_listed_once_cheapest_first():
    offers = [evaluated(950, source="kiwi"), evaluated(900, source="skiplagged"),
              evaluated(700, departure_date=date(2027, 2, 1))]
    items = payload_for(evaluated=offers)["offers"]
    assert [(i["p"], i["src"]) for i in items] == [(700, "test"), (900, "skiplagged")]


def test_watches_list_destinations_trips_and_enabled_radar_regions():
    watches = payload_for()["watches"]
    assert [(w["name"], w["kind"]) for w in watches[:3]] == [
        ("Indie – Delhi", "watch"), ("Nepal", "watch"), ("Delhi → Katmandu", "trip")]
    assert watches[2]["arrive"] == ["DEL"] and watches[2]["depart"] == ["KTM"] and watches[2]["rt"] == 2000
    radar = [w for w in watches if w["kind"] == "radar"]
    assert radar and all(w["name"].startswith("Radar") for w in radar)
    asia = next(w for w in radar if "Azja" in w["name"])
    assert asia["ow"] == 1000 and asia["rt"] == 2000
    assert not any("Afryka" in w["name"] and w["ow"] for w in radar)       # wyłączona w jedną stronę
    assert asia["charter_only"] is False


def test_near_radar_regions_are_marked_charter_only():
    wl = parse_watchlist({"charter_radar": {"one_way_caps": {"NEAR": 200}}})
    watches = build_payload(RunReport(), wl, TODAY, generated_at=WHEN)["watches"]
    near = next(w for w in watches if "Bliski zasięg" in w["name"])
    assert near["charter_only"] is True and near["ow"] == 200 and near["rt"] is None


def test_combos_include_deals_and_cheapest_above_limit_once():
    out, back = evaluated(900), make_offer(origin="KTM", destination="KRK", price=950,
                                           departure_date=date(2027, 2, 10))
    back.price_pln = 950.0
    deal = TripCombo("Delhi → Katmandu", out, back, total_pln=1850, cap_pln=2000)
    pricey_out = evaluated(1500, departure_date=date(2027, 1, 22))
    pricey = TripCombo("Nepal", pricey_out, back, total_pln=2450, cap_pln=2000)
    combos = payload_for(combos=[deal], combo_snapshots=[deal, pricey])["combos"]
    assert [(c["w"], c["p"], c["cap"], c["open"]) for c in combos] == [
        ("Delhi → Katmandu", 1850, 2000, True), ("Nepal", 2450, 2000, True)]
    assert combos[0]["nights"] == 21 and combos[0]["back"]["o"] == "KTM"
    assert "f" not in combos[0]["back"]                  # powrót zawsze startuje za granicą


def test_sources_report_their_condition():
    results = [
        SourceResult(source="kiwi", offers=[make_offer()]),
        SourceResult(source="skiplagged", offers=[make_offer()], errors=["timeout"]),
        SourceResult(source="tui", errors=["HTTP 500"]),
        SourceResult(source="ryanair", skipped_reason="same dalekie trasy"),
    ]
    payload = build_payload(RunReport(source_results=results), WATCHLIST, TODAY, generated_at=WHEN,
                            source_labels={"kiwi": "Kiwi.com"})
    assert [(s["label"], s["status"]) for s in payload["sources"]] == [
        ("Kiwi.com", "ok"), ("skiplagged", "częściowo"), ("tui", "błąd"), ("ryanair", "pominięte")]
    assert payload["generated_at"] == "2027-01-01T12:30:00+00:00" and payload["today"] == "2027-01-01"


def test_payload_holds_no_secrets():
    text = json.dumps(payload_for(evaluated=[evaluated()]))
    assert "token" not in text.lower() and "chat_id" not in text.lower()


# ------------------------------------------------------------------ HTML
def test_text_from_outside_cannot_break_out_of_the_data_block():
    nasty = evaluated(900, carriers=["</script><script>alert(1)</script>"])
    html = render_html(payload_for(evaluated=[nasty]))
    start = html.index('<script id="scan-data" type="application/json">')
    end = html.index("</script>", start)
    block = html[start:end].split(">", 1)[1]
    assert "<" not in block                                   # nic nie zamknie znacznika
    assert json.loads(block)["offers"][0]["car"] == "</script><script>alert(1)</script>"


def test_template_is_filled_exactly_once():
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert template.count(DATA_PLACEHOLDER) == 1
    assert DATA_PLACEHOLDER not in render_html(payload_for())
    with pytest.raises(ValueError):
        render_html(payload_for(), template="<html></html>")


def test_page_never_builds_markup_from_data():
    # dane wstawiamy przez textContent/setAttribute; innerHTML otworzyłby drogę do XSS
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert "innerHTML" not in template and "document.write" not in template
    assert template.count('rel: "noopener noreferrer"') == template.count('target: "_blank"') > 0


def test_write_site_creates_a_self_contained_page(tmp_path):
    site = tmp_path / "deep" / "site"
    index = write_site(site, payload_for(evaluated=[evaluated(640)]))
    assert index == site / "index.html" and (site / ".nojekyll").exists()
    assert '"p":640' in index.read_text(encoding="utf-8")
    assert json.loads((site / "data.json").read_text(encoding="utf-8"))["offers"][0]["p"] == 640


def test_return_legs_are_flagged_so_the_charter_list_can_skip_them():
    def flagged(origin, destination, region):
        offer = make_offer(kind=OfferKind.CHARTER, origin=origin, destination=destination, price=300)
        offer.price_pln, offer.region = 300.0, region
        return payload_for(evaluated=[offer])["offers"][0].get("back", False)

    assert flagged("AYT", "LEJ", "EUROPE")          # z kurortu do Niemiec
    assert flagged("DJE", "KTW", "EUROPE")          # z kurortu do Polski
    assert not flagged("KTW", "AYT", "NEAR")        # normalny wylot
    assert not flagged("BRU", "ALC", "EUROPE")      # czarter w obrębie Europy
