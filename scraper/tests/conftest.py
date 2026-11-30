"""Shared fixtures: temporary data dirs, real specs and offline transports."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scraper.config import Settings, load_settings
from scraper.models import FetchResult, StoreSpec
from scraper.spec.loader import load_specs

ROOT = Path(__file__).resolve().parent.parent
STORES = ROOT / "stores"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(
        {
            "SCRAPER_DATA_DIR": str(tmp_path / "out"),
            "SCRAPER_STORES_DIR": str(STORES),
            "SCRAPER_RATE_LIMIT": "1000/s",
            "SCRAPER_MAX_RETRIES": "2",
            "SCRAPER_BACKOFF_BASE": "0",
            "SCRAPER_API_TOKEN": "test-token-that-is-long-enough-for-32",
        }
    )


@pytest.fixture
def specs() -> list[StoreSpec]:
    return load_specs(STORES)


@pytest.fixture
def spec_by_slug(specs: list[StoreSpec]) -> dict[str, StoreSpec]:
    return {spec.slug: spec for spec in specs}


def fixture_html(store: str, name: str = "listing.html") -> str:
    return (FIXTURES / store / name).read_text(encoding="utf-8")


def spec_raw(slug: str) -> dict[str, Any]:
    return json.loads((STORES / slug / "spec.json").read_text(encoding="utf-8"))


def first_listing_only(spec: StoreSpec) -> StoreSpec:
    """Devuelve el spec con un solo listado (el primero).

    Los tests de pipeline cubren la mecánica de una categoría con paginación y
    fichas; el recorrido de varias categorías tiene sus propias pruebas. Recibe
    el spec cargado y devuelve una copia con ``listings`` vacío y el primer
    listado como ``listing``.
    """
    return replace(spec, listings=(), listing=spec.all_listings[0])


def listing_pages(spec: StoreSpec, page: str) -> dict[str, str]:
    """Sirve la misma página para cada listado del spec.

    Un spec 1.3 tiene una URL por categoría; los tests necesitan que todas
    respondan 200 y no solo la primera. Recibe el spec y el HTML y devuelve el
    mapa URL -> HTML que consume :func:`transport_for`.
    """
    return {listing.url: page for listing in spec.all_listings}


def transport_for(
    pages: dict[str, str],
) -> Callable[[str, float], Any]:
    """A transport that serves canned HTML and 404s everything else."""

    async def transport(url: str, _timeout: float) -> FetchResult:
        if url in pages:
            return FetchResult(url=url, status=200, body=pages[url])
        return FetchResult(url=url, status=404, body="", error=None)

    return transport
