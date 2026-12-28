"""Rdzeń skanera: model danych, HTTP, dopasowywanie okazji, stan."""

from .fetcher import HTTPFetcher
from .models import DealPost, Offer, OfferKind, SourceResult, TripCombo, TripType

__all__ = ["HTTPFetcher", "DealPost", "Offer", "OfferKind", "SourceResult", "TripCombo", "TripType"]
