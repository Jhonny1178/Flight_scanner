"""Geografia: regiony, kody miast i dopasowanie nazw z odmianą."""

import pytest

from flight_scanner.core import geo


def test_city_codes_expand_to_airports():
    assert geo.expand_codes(["tyo", "KIX", "TYO"]) == ["NRT", "HND", "KIX"]


def test_unknown_code_passes_through():
    assert geo.expand_codes(["XYZ"]) == ["XYZ"]


@pytest.mark.parametrize(
    "code, region",
    [
        ("BKK", geo.ASIA),
        ("ZNZ", geo.AFRICA),
        ("PUJ", geo.CARIBBEAN),
        ("CUN", geo.LATIN_AMERICA),
        ("BCN", geo.EUROPE),
        ("AYT", geo.NEAR),
    ],
)
def test_region_of_known_airports(code, region):
    assert geo.region_of(code) == region


def test_region_falls_back_to_text_for_unknown_airport():
    assert geo.region_of("QQQ", "Phu Quoc", "Wietnam") == geo.ASIA
    assert geo.region_of("QQQ", "Nigdzie", "") == ""


def test_airport_label():
    assert geo.airport_label("BKK") == "Bangkok (BKK)"
    assert geo.airport_label("QQQ", "Gdzieś") == "Gdzieś (QQQ)"
    assert geo.airport_label("", "") == "?"


@pytest.mark.parametrize(
    "text",
    [
        "Loty do Tajlandii z Warszawy",
        "Bangkoku nie znasz? Tanie bilety",
        "Cheap flights to THAILAND from Vienna",
        "Flüge nach Bangkok ab Berlin",
    ],
)
def test_inflected_keywords_match(text):
    keywords = geo.keywords_for(["BKK"], "Tajlandia")
    assert geo.text_mentions_inflected(text, keywords)


def test_short_names_need_whole_word():
    keywords = geo.keywords_for(["DPS"], "Bali")
    assert geo.text_mentions_inflected("Tanie loty na Bali w lutym", keywords)
    assert not geo.text_mentions_inflected("Wylot z lotniska Balice", ["Bali"])


def test_colombo_is_not_colombia():
    keywords = geo.keywords_for(["CMB"], "Sri Lanka")
    assert geo.text_mentions_inflected("Tanie loty do Colombo", keywords)
    assert not geo.text_mentions_inflected("Flights to Colombia & the Caribbean", keywords)


def test_ambiguous_city_names_are_not_keywords():
    # "Male" po normalizacji to polskie "małe" - łapałoby co drugi wpis
    assert "Male" not in geo.keywords_for(["MLE"], "Malediwy")
