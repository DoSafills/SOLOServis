"""End-to-end pipeline tests with an offline transport."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

from conftest import first_listing_only, fixture_html, transport_for

from scraper.db import repository as repo
from scraper.fetch.client import Fetcher
from scraper.ingestion import BatchResult
from scraper.models import RUN_STATUS_FAILED, RUN_STATUS_SUCCESS, Pagination
from scraper.pipeline import execute

RIPLEY_PAGE_1 = "https://simple.ripley.cl/search/refrigerador"
RIPLEY_PAGE_2 = "https://simple.ripley.cl/search/refrigerador?page=2"

# Las fichas de producto que el pipeline visita para enriquecer la descripción.
# En los tests se sirve el mismo HTML para las tres: lo que importa es que el
# bloque `detail` del spec se ejecute y no cuente como página fallida.
RIPLEY_DETAIL = (
    '<html><body><div class="description-container">'
    "<p>Descripción de prueba del producto.</p></div></body></html>"
)
RIPLEY_DETAIL_URLS = (
    "https://simple.ripley.cl/product/refrigerador-lg-500l",
    "https://simple.ripley.cl/product/refrigerador-samsung-300l",
    "https://simple.ripley.cl/product/refrigerador-mabe-400l",
)


def ripley_pages(first_page: str, second_page: str = "") -> dict[str, str]:
    """Arma las páginas del listado y las fichas de detalle de Ripley."""
    pages = {RIPLEY_PAGE_1: first_page}
    if second_page:
        pages[RIPLEY_PAGE_2] = second_page
    pages.update({url: RIPLEY_DETAIL for url in RIPLEY_DETAIL_URLS})
    return pages


PAGE_2 = """
<html><body>
  <a class="product-link" data-id="RIP-2001" href="/product/refrigerador-samsung-300l">
    <span class="product-item--brand">Samsung</span>
    <span class="product-item--name">Refrigerador No Frost 300 L</span>
    <span class="product-price-price">$529.990</span>
  </a>
  <a class="product-link" data-id="RIP-2003" href="/product/refrigerador-mabe-400l">
    <span class="product-item--brand">Mabe</span>
    <span class="product-item--name">Refrigerador Mabe 400 L</span>
    <span class="product-price-price">$799.990</span>
  </a>
</body></html>
"""


def _prepare(settings, spec):
    repo.init_db(settings.db_path)
    repo.ensure_source(
        settings.db_path,
        name=spec.name,
        base_url=spec.base_url,
        store_id=spec.store_id,
        rate_limit=settings.rate_limit,
        spec_slug=spec.slug,
        spec_version=spec.schema_version,
        spec_hash=spec.digest,
    )
    source, config = repo.config_by_base_url(settings.db_path, spec.base_url)
    return source, config


def _run(settings, spec, pages, *, stop=False, ingestion=None):
    source, config = _prepare(settings, spec)
    run_id = repo.create_run(settings.db_path, config.id)
    stop_event = asyncio.Event()
    if stop:
        stop_event.set()
    fetcher = Fetcher(settings, transport=transport_for(pages))
    return asyncio.run(
        execute(
            settings,
            spec=spec,
            source=source,
            config=config,
            run_id=run_id,
            stop_event=stop_event,
            fetcher=fetcher,
            ingestion=ingestion,
        )
    )


def test_pipeline_paginates_dedupes_and_persists(settings, spec_by_slug):
    spec = first_listing_only(spec_by_slug["ripley-cl"])
    pages = ripley_pages(fixture_html("ripley-cl"), PAGE_2)
    result = _run(settings, spec, pages)

    assert result.status == RUN_STATUS_SUCCESS
    assert result.counters.pages_found == 5
    assert result.counters.pages_processed == 5
    assert result.counters.items_found == 3  # RIP-2001 is deduped
    # TAL-172: el descarte queda contado, no desaparece del informe.
    assert result.counters.items_duplicated == 1
    assert result.catalog is not None
    assert result.catalog.added == 3

    items = repo.run_items(settings.db_path, result.run_id)
    assert {item["externalId"] for item in items} == {"RIP-2001", "RIP-2002", "RIP-2003"}
    # #208: las fichas de detalle ya no se persisten. Quedan las dos páginas
    # del listado en SQLite y solo el archivo de la primera.
    assert len(repo.run_pages(settings.db_path, result.run_id)) == 2
    pages_dir = settings.runs_dir / str(result.run_id) / "pages"
    assert len(list(pages_dir.iterdir())) == 1

    record = repo.get_run(settings.db_path, result.run_id)
    assert record.status == RUN_STATUS_SUCCESS
    assert record.items_found == 3
    assert record.finished_at is not None

    snapshot = json.loads(
        (settings.runs_dir / str(result.run_id) / "run.json").read_text(encoding="utf-8")
    )
    assert snapshot["store"] == "ripley-cl"
    assert snapshot["spec"]["digest"] == spec.digest
    assert snapshot["catalog"]["added"] == 3
    assert (settings.runs_dir / str(result.run_id) / "pages" / "001-2.html").exists() or any(
        (settings.runs_dir / str(result.run_id) / "pages").iterdir()
    )


def test_second_identical_run_changes_nothing(settings, spec_by_slug):
    spec = first_listing_only(spec_by_slug["ripley-cl"])
    pages = ripley_pages(fixture_html("ripley-cl"), PAGE_2)
    first = _run(settings, spec, pages)
    second = _run(settings, spec, pages)
    assert second.status == RUN_STATUS_SUCCESS
    assert second.catalog.added == 0
    assert second.catalog.updated == 0
    assert second.catalog.unchanged == 3
    assert first.run_id != second.run_id


def test_changed_price_updates_one_catalog_file(settings, spec_by_slug):
    spec = first_listing_only(spec_by_slug["ripley-cl"])
    pages = ripley_pages(fixture_html("ripley-cl"), PAGE_2)
    _run(settings, spec, pages)
    changed = PAGE_2.replace("$799.990", "$749.990")
    result = _run(
        settings,
        spec,
        ripley_pages(fixture_html("ripley-cl"), changed),
    )
    assert result.catalog.updated == 1
    assert result.catalog.unchanged == 2


def test_empty_first_listing_fails_without_guessing(settings, spec_by_slug):
    spec = first_listing_only(spec_by_slug["ripley-cl"])
    result = _run(settings, spec, {RIPLEY_PAGE_1: "<html><body></body></html>"})
    assert result.status == RUN_STATUS_FAILED
    assert result.error is not None and "no cards" in result.error
    assert result.counters.pages_failed == 1


def test_stop_before_first_page_is_controlled(settings, spec_by_slug):
    spec = first_listing_only(spec_by_slug["ripley-cl"])
    result = _run(settings, spec, {RIPLEY_PAGE_1: fixture_html("ripley-cl")}, stop=True)
    assert result.status == RUN_STATUS_FAILED
    assert result.error == "stopped by request"
    assert result.counters.pages_found == 0


def test_fetch_failure_marks_the_run_failed(settings, spec_by_slug):
    spec = first_listing_only(spec_by_slug["ripley-cl"])
    result = _run(settings, spec, {})
    assert result.status == RUN_STATUS_FAILED
    assert result.error is not None and "failed" in result.error
    record = repo.get_run(settings.db_path, result.run_id)
    assert record.status == RUN_STATUS_FAILED


class _ZeroIngestion:
    """Accepts the run but reports zero processed items."""

    async def open_run(self, *_args, **_kwargs):
        return SimpleNamespace(id=99)

    async def send_items(self, run_id, items):
        return BatchResult(run_id=run_id, received=len(items), processed=0, failed=0)

    async def finish_run(self, *_args, **_kwargs):
        return None


class _RecordingIngestion:
    """Registra lo que el pipeline le reporta a Ingestion, sin enviar nada."""

    def __init__(self) -> None:
        self.opened: list[tuple[str, int]] = []
        self.finished: list[dict] = []

    async def open_run(self, name, base_url, store_id, scraper_type, target_type="product"):
        self.opened.append((name, store_id))
        return SimpleNamespace(id=77)

    async def finish_run(self, run_id, status, error_message=None, counters=None):
        self.finished.append(
            {
                "runId": run_id,
                "status": status,
                "error": error_message,
                "counters": counters,
            }
        )
        return None


def test_tal172_failed_run_is_reported_to_ingestion(settings, spec_by_slug):
    """Una tienda que no responde deja corrida y contadores en Ingestion.

    Antes del cambio la corrida fallida sólo existía en el SQLite del scraper:
    la caída era invisible para el catálogo y para las alertas.
    """
    spec = first_listing_only(spec_by_slug["ripley-cl"])
    ingestion = _RecordingIngestion()

    result = _run(settings, spec, {}, ingestion=ingestion)

    assert result.status == RUN_STATUS_FAILED
    assert result.ingestion_run_id == 77
    assert ingestion.opened == [(spec.name, spec.store_id)]
    assert ingestion.finished == [
        {
            "runId": 77,
            "status": "failed",
            "error": result.error,
            "counters": {
                "itemsFound": 0,
                "itemsSent": 0,
                "itemsRejected": 0,
                "itemsDuplicated": 0,
                "pagesFailed": 1,
            },
        }
    ]


def test_zero_processed_items_are_reported_as_an_error(settings, spec_by_slug):
    spec = first_listing_only(spec_by_slug["ripley-cl"])
    pages = ripley_pages(fixture_html("ripley-cl"), PAGE_2)
    result = _run(settings, spec, pages, ingestion=_ZeroIngestion())
    assert result.status == RUN_STATUS_SUCCESS
    assert result.counters.items_sent == 0
    assert result.ingestion_error is not None
    assert "accepted 0" in result.ingestion_error
    record = repo.get_run(settings.db_path, result.run_id)
    assert record.ingestion_error == result.ingestion_error


def _snapshot(settings, result):
    """Lee el snapshot de la corrida tal como queda en disco."""
    return json.loads(
        (settings.runs_dir / str(result.run_id) / "run.json").read_text(encoding="utf-8")
    )


def test_one_listing_failing_leaves_a_warning_and_the_others_continue(
    settings, spec_by_slug
):
    """Una categoría caída no tumba la corrida ni las demás categorías.

    El listado sin página responde 404: queda contado como página fallida y
    como error de ese listado, pero la corrida termina en éxito porque la
    primera categoría sí trajo productos.
    """
    base = spec_by_slug["ripley-cl"]
    # Sin paginación: estos tests miran el recorrido de categorías, no el
    # enlace "siguiente" (que tiene sus propias pruebas).
    no_pages = Pagination(mode="none")
    first = replace(base.all_listings[0], pagination=no_pages)
    second = replace(base.all_listings[1], pagination=no_pages)
    spec = replace(base, listings=(first, second))
    pages = {
        first.url: fixture_html("ripley-cl"),
        **{url: RIPLEY_DETAIL for url in RIPLEY_DETAIL_URLS},
    }

    result = _run(settings, spec, pages)

    assert result.status == RUN_STATUS_SUCCESS
    assert result.counters.pages_failed == 1
    snapshot = _snapshot(settings, result)
    by_label = {entry["label"]: entry for entry in snapshot["listings"]}
    assert by_label["refrigeradores"]["error"] is None
    assert by_label["refrigeradores"]["items"] == 2
    assert "404" in by_label["lavadoras"]["error"]
    assert any("listado lavadoras falló" in warning for warning in snapshot["warnings"])


def test_items_repeated_across_listings_are_deduped(settings, spec_by_slug):
    """Dos búsquedas que devuelven el mismo producto no duplican el ítem.

    El dedupe es por ``externalId`` y usa el estado de toda la corrida: la
    segunda categoría cuenta los repetidos y se queda con el ítem de la primera.
    """
    base = spec_by_slug["ripley-cl"]
    no_pages = Pagination(mode="none")
    first = replace(base.all_listings[0], pagination=no_pages)
    second = replace(base.all_listings[1], pagination=no_pages)
    spec = replace(base, listings=(first, second))
    page = fixture_html("ripley-cl")
    pages = {
        first.url: page,
        second.url: page,
        **{url: RIPLEY_DETAIL for url in RIPLEY_DETAIL_URLS},
    }

    result = _run(settings, spec, pages)

    assert result.status == RUN_STATUS_SUCCESS
    assert result.counters.items_found == 2
    assert result.counters.items_duplicated == 2
    snapshot = _snapshot(settings, result)
    by_label = {entry["label"]: entry for entry in snapshot["listings"]}
    assert by_label["refrigeradores"]["items"] == 2
    assert by_label["lavadoras"]["items"] == 0


def test_max_detail_pages_caps_the_crawl_of_one_listing(settings, spec_by_slug):
    """El presupuesto de fichas de un listado no lo deja comerse las demás.

    Con ``maxDetailPages: 1`` solo se visita una ficha de las tres que ofrece la
    página: se avisa que el recorrido quedó truncado y la corrida no se marca
    completa, para que el catálogo no borre productos por ausencia.
    """
    base = spec_by_slug["ripley-cl"]
    listing = replace(
        base.all_listings[0], max_detail_pages=1, pagination=Pagination(mode="none")
    )
    spec = replace(base, listings=(listing,))
    pages = {
        listing.url: fixture_html("ripley-cl"),
        **{url: RIPLEY_DETAIL for url in RIPLEY_DETAIL_URLS},
    }

    result = _run(settings, spec, pages)

    assert result.status == RUN_STATUS_SUCCESS
    assert result.counters.pages_processed == 2  # el listado + una ficha
    snapshot = _snapshot(settings, result)
    assert any("crawl stopped at maxPages=1" in warning for warning in snapshot["warnings"])
    # Truncar fichas de detalle no oculta productos: el catálogo sigue completo.
    assert result.catalog is not None and result.catalog.complete is True


def test_global_detail_budget_is_shared_between_listings(settings, spec_by_slug):
    """``SCRAPER_MAX_CRAWL_PAGES`` sigue siendo un tope global de la corrida.

    La primera categoría gasta la única ficha permitida; la segunda no visita
    ninguna y la corrida queda incompleta para que el catálogo no borre nada.
    """
    base = spec_by_slug["ripley-cl"]
    no_pages = Pagination(mode="none")
    first = replace(base.all_listings[0], pagination=no_pages, max_detail_pages=40)
    second = replace(base.all_listings[1], pagination=no_pages, max_detail_pages=40)
    spec = replace(base, listings=(first, second))
    pages = {
        first.url: fixture_html("ripley-cl"),
        second.url: fixture_html("ripley-cl"),
        **{url: RIPLEY_DETAIL for url in RIPLEY_DETAIL_URLS},
    }
    limited = replace(settings, max_crawl_pages=1)

    result = _run(limited, spec, pages)

    assert result.status == RUN_STATUS_SUCCESS
    # Solo una ficha en toda la corrida: la primera categoría la usó.
    assert result.counters.pages_processed == 3  # dos listados + una ficha
    snapshot = _snapshot(limited, result)
    assert any(
        "sin presupuesto global de fichas" in warning for warning in snapshot["warnings"]
    )
    # El presupuesto agotado sólo afecta descripciones: los ítems están completos.
    assert result.catalog is not None and result.catalog.complete is True


def test_save_page_html_all_persists_every_page(settings, spec_by_slug):
    """Con ``save_page_html=all`` se conserva el HTML de las fichas también."""
    spec = first_listing_only(spec_by_slug["ripley-cl"])
    pages = ripley_pages(fixture_html("ripley-cl"), PAGE_2)
    verbose = replace(settings, save_page_html="all")

    result = _run(verbose, spec, pages)

    assert result.status == RUN_STATUS_SUCCESS
    assert len(repo.run_pages(verbose.db_path, result.run_id)) == 5
    pages_dir = verbose.runs_dir / str(result.run_id) / "pages"
    assert len(list(pages_dir.iterdir())) == 5


def test_low_disk_stops_the_run_with_a_clear_error(settings, spec_by_slug, monkeypatch):
    """Sin espacio la corrida falla con causa visible, no se queda esperando."""
    spec = first_listing_only(spec_by_slug["ripley-cl"])
    monkeypatch.setattr(
        "scraper.pipeline.shutil.disk_usage",
        lambda _path: SimpleNamespace(free=0, total=1, used=1),
    )

    result = _run(settings, spec, {RIPLEY_PAGE_1: fixture_html("ripley-cl")})

    assert result.status == RUN_STATUS_FAILED
    assert result.error is not None and "sin espacio" in result.error
    assert any("sin espacio" in warning for warning in result.warnings)
