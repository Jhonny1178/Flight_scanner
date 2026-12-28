"""Źródła danych o lotach.

Kolejność na liście to kolejność odpytywania. Każde źródło ma ``name`` -
tym kluczem włącza się je i wyłącza w ``watchlist.yaml`` (sekcja ``sources``).
"""

from typing import Dict, List, Type

from .airarabia import AirArabiaSource
from .base import FlightSource, ScanContext
from .corendon import CorendonSource
from .deal_feeds import DealFeedsSource
from .itaka import ItakaSource
from .kiwi import KiwiSource
from .rainbow import RainbowSource
from .ryanair import RyanairSource
from .skiplagged import SkiplaggedSource
from .tui import TuiSource
from .tuifly import TuiFlySource
from .wizzair import WizzAirSource

SOURCE_CLASSES: List[Type[FlightSource]] = [
    # czartery (polskie i zagraniczne)
    RainbowSource,
    ItakaSource,
    TuiSource,
    TuiFlySource,
    CorendonSource,
    # tanie linie
    AirArabiaSource,
    WizzAirSource,
    RyanairSource,
    # wyszukiwarki tras łączonych
    KiwiSource,
    SkiplaggedSource,
    # blogi z okazjami
    DealFeedsSource,
]

SOURCES_BY_NAME: Dict[str, Type[FlightSource]] = {cls.name: cls for cls in SOURCE_CLASSES}


def build_sources() -> List[FlightSource]:
    """Tworzy po jednej instancji każdego znanego źródła."""
    return [cls() for cls in SOURCE_CLASSES]


__all__ = [
    "FlightSource",
    "ScanContext",
    "SOURCE_CLASSES",
    "SOURCES_BY_NAME",
    "build_sources",
]
