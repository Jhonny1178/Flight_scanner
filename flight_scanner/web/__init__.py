"""Statyczna strona z wynikami skanowania (do hostowania np. na GitHub Pages)."""

from .export import build_payload, render_html, write_site

__all__ = ["build_payload", "render_html", "write_site"]
