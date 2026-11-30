"""The crawl pipeline: listing, discovery, detail pages and persistence.

One call to :func:`execute` owns exactly one ``SCRAPE_RUN`` row. The listing is
still the entry point, but a spec may now declare:

* ``match.detect`` — a page must still look like the store;
* ``crawl`` — which links may be followed, and how deep;
* ``detail`` — which fields to enrich from a product page.

Discovery is never generic: the crawler only follows ``crawl.linkSelector``
matches and the ``externalUrl`` of items the spec already extracted. Every URL
is re-checked against ``spec.match`` before it enters the frontier. A stop
request drains the page in flight and finalizes the run as ``failed`` with
``stopped by request``, exactly like the listing-only path.
"""

from __future__ import annotations

import asyncio
import errno
import shutil
import sqlite3
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from scrapling import Selector

from scraper.config import Settings
from scraper.db import repository as repo
from scraper.errors import (
    EmptyListingError,
    ExtractionError,
    IngestionError,
    StorageFullError,
)
from scraper.extract.engine import (
    RejectedItem,
    apply_detail,
    extract_detail,
    extract_page,
)
from scraper.extract.transforms import normalize_url
from scraper.fetch.client import Fetcher
from scraper.ingestion import IngestionClient
from scraper.models import (
    RUN_STATUS_FAILED,
    RUN_STATUS_SUCCESS,
    TARGET_SERVICE,
    Counters,
    CrawlRules,
    DataSource,
    Item,
    Listing,
    ScraperConfig,
    Source,
    StoreSpec,
)
from scraper.output.catalog import CatalogResult, write_catalog
from scraper.output.raw import save_page_html, save_rejects, save_run_snapshot


@dataclass(slots=True)
class PipelineResult:
    run_id: int
    status: str
    counters: Counters
    catalog: CatalogResult | None = None
    error: str | None = None
    ingestion_run_id: int | None = None
    ingestion_error: str | None = None
    rejects: int = 0
    warnings: list[str] = field(default_factory=list)


async def execute(
    settings: Settings,
    *,
    spec: StoreSpec,
    source: DataSource,
    config: ScraperConfig,
    run_id: int,
    stop_event: asyncio.Event | None = None,
    fetcher: Fetcher | None = None,
    ingestion: IngestionClient | None = None,
    task_id: str | None = None,
) -> PipelineResult:
    """Run one crawl to completion (or to a controlled stop)."""
    stop = stop_event or asyncio.Event()
    fetcher = fetcher or Fetcher(settings)
    # Una corrida de servicio no pertenece a una tienda: la fuente es el
    # proveedor y el backend no exige ni guarda store_id (issue #191).
    store_source = Source(
        name=spec.name,
        base_url=spec.base_url,
        store_id=None if spec.target_type == TARGET_SERVICE else spec.store_id,
    )
    counters = Counters()
    items: dict[str, Item] = {}
    items_by_id: dict[str, Item] = {}
    items_by_url: dict[str, Item] = {}
    rejects: list[RejectedItem] = []
    warnings: list[str] = []
    error: str | None = None

    previous = await _previous_items(settings, config.id)
    # Retención: las corridas viejas no pueden llenar el volumen. Se conservan
    # las últimas ``page_retention_runs`` de cada configuración.
    await asyncio.to_thread(
        repo.prune_run_data,
        settings.db_path,
        keep_runs=settings.page_retention_runs,
        runs_dir=settings.runs_dir,
    )
    fetched_urls: set[str] = set()
    started_at = _now_iso()
    saved_pages = 0

    # -- recorrido: un listado por categoría --------------------------------
    listings = spec.all_listings
    listing_errors: list[tuple[str, str]] = []
    listing_stats: list[dict[str, Any]] = []
    all_complete = True
    # Presupuesto global de fichas de detalle repartido entre categorías: el
    # tope por listado no puede saltarse ``SCRAPER_MAX_CRAWL_PAGES``.
    detail_budget = settings.max_crawl_pages
    for listing in listings:
        label = listing.label or listing.category_slug or listing.url
        before = len(items)
        try:
            listing_error, listing_complete, saved_pages, details_used = await _crawl_listing(
                settings,
                spec=spec,
                listing=listing,
                source=store_source,
                config=config,
                run_id=run_id,
                stop=stop,
                fetcher=fetcher,
                counters=counters,
                items=items,
                items_by_id=items_by_id,
                items_by_url=items_by_url,
                rejects=rejects,
                warnings=warnings,
                fetched_urls=fetched_urls,
                saved_pages=saved_pages,
                detail_budget=detail_budget,
            )
        except StorageFullError as exc:
            # Sin espacio no se sigue: una corrida con el volumen al 100 %
            # deja a SQLite esperando y el operador no ve la causa.
            error = str(exc)
            warnings.append(error)
            listing_errors.append((label, error))
            listing_stats.append(
                {
                    "label": label,
                    "url": listing.url,
                    "categorySlug": listing.category_slug,
                    "items": len(items) - before,
                    "error": error,
                    "complete": False,
                }
            )
            all_complete = False
            break
        detail_budget = max(0, detail_budget - details_used)
        listing_stats.append(
            {
                "label": label,
                "url": listing.url,
                "categorySlug": listing.category_slug,
                "items": len(items) - before,
                "error": listing_error,
                "complete": listing_complete,
            }
        )
        if listing_error:
            # TAL-249: una categoría caída no tumba las demás. Queda como
            # aviso y la corrida falla solo si fallaron todas.
            listing_errors.append((label, listing_error))
            warnings.append(f"listado {label} falló: {listing_error}")
            all_complete = False
            if stop.is_set():
                break
        if not listing_complete:
            all_complete = False

    if error is None:
        if any(detail == "stopped by request" for _, detail in listing_errors):
            # Una parada pedida por el usuario siempre deja la corrida en failed,
            # sin importar cuántas categorías alcancen a arrancar.
            error = "stopped by request"
        elif listing_errors and len(listing_errors) >= len(listings):
            # Con un solo listado el error se reporta tal cual (los tests y las
            # alertas dependen de ese texto); con varios se prefija la categoría.
            if len(listing_errors) == 1:
                error = listing_errors[0][1]
            else:
                error = "; ".join(
                    f"{label}: {detail}" for label, detail in listing_errors
                )

    status = RUN_STATUS_FAILED if error else RUN_STATUS_SUCCESS
    # A truncated crawl means "we did not look at everything", so the catalog
    # must not delete products that are merely absent from this run.
    complete = status == RUN_STATUS_SUCCESS and all_complete
    counters.items_found = len(items)

    catalog = await asyncio.to_thread(
        write_catalog,
        settings.catalog_dir,
        store=spec.slug,
        run_id=run_id,
        items=[item.to_dict() for item in items.values()],
        previous=previous,
        complete=complete,
        generated_at=_now_iso(),
    )

    ingestion_run_id: int | None = None
    ingestion_error: str | None = None
    counters.items_rejected = len(rejects)
    if ingestion is not None:
        if status == RUN_STATUS_SUCCESS and items:
            ingestion_run_id, ingestion_error, sent, failed = await _ingest(
                ingestion, source, config, list(items.values()), counters
            )
            counters.items_sent = sent
            counters.items_failed = failed
            if ingestion_error is None and sent == 0:
                # The API accepted the run but processed nothing: treat it as an
                # error instead of reporting a healthy run with ``itemsSent: 0``.
                ingestion_error = (
                    f"ingestion accepted 0 of {len(items)} items; "
                    "check the store mapping and the item contract"
                )
                warnings.append(ingestion_error)
        else:
            # TAL-172: antes una corrida fallida o vacía no abría corrida en
            # ingestion, así que la caída de una tienda sólo quedaba en el
            # SQLite del scraper y en el log del Job. Ahora deja fila y
            # contadores, que es de donde salen las alertas.
            ingestion_run_id, ingestion_error = await _report_run(
                ingestion, source, config, counters, status=status, error=error
            )

    rejects_path = await asyncio.to_thread(
        save_rejects, settings.rejects_dir, run_id, [reject.to_dict() for reject in rejects]
    )
    snapshot = {
        "runId": run_id,
        "store": spec.slug,
        "sourceUrl": spec.listing.url,
        "startedAt": started_at,
        "finishedAt": _now_iso(),
        "status": status,
        "spec": spec.snapshot(),
        "configId": config.id,
        "sourceId": source.id,
        "storeId": spec.store_id,
        "taskId": task_id,
        "counters": counters.to_dict(),
        "catalog": catalog.to_dict(),
        "rejects": len(rejects),
        "rejectsFile": str(rejects_path) if rejects_path else None,
        "listings": listing_stats,
        "warnings": warnings,
        "error": error,
        "ingestionRunId": ingestion_run_id,
        "ingestionError": ingestion_error,
    }
    await asyncio.to_thread(save_run_snapshot, settings.runs_dir / str(run_id), snapshot)
    await asyncio.to_thread(
        repo.finish_run,
        settings.db_path,
        run_id,
        status,
        error_message=error,
        counters=counters,
        ingestion_run_id=ingestion_run_id,
        ingestion_error=ingestion_error,
    )

    return PipelineResult(
        run_id=run_id,
        status=status,
        counters=counters,
        catalog=catalog,
        error=error,
        ingestion_run_id=ingestion_run_id,
        ingestion_error=ingestion_error,
        rejects=len(rejects),
        warnings=warnings,
    )


async def _crawl_listing(
    settings: Settings,
    *,
    spec: StoreSpec,
    listing: Listing,
    source: Source,
    config: ScraperConfig,
    run_id: int,
    stop: asyncio.Event,
    fetcher: Fetcher,
    counters: Counters,
    items: dict[str, Item],
    items_by_id: dict[str, Item],
    items_by_url: dict[str, Item],
    rejects: list[RejectedItem],
    warnings: list[str],
    fetched_urls: set[str],
    saved_pages: int,
    detail_budget: int,
) -> tuple[str | None, bool, int, int]:
    """Recorre un listado: sus páginas y, después, sus fichas de detalle.

    Recibe la corrida, el estado compartido entre categorías (ítems ya vistos,
    rechazos, avisos y URLs visitadas) y las fichas de detalle que quedan del
    presupuesto global. Devuelve ``(error, complete, savedPages, detailsUsed)``;
    un error describe por qué se cortó ese listado y quien llama decide si eso
    tumba la corrida o solo deja un aviso.
    """
    max_pages = min(listing.pagination.max_pages, settings.max_pages)
    url: str | None = listing.url
    page_urls: set[str] = set()
    frontier: deque[tuple[str, int]] = deque()
    queued: set[str] = set()
    page_index = 0
    error: str | None = None

    # -- fase 1: el listado y su paginación declarada ------------------------
    while url and page_index < max_pages:
        if stop.is_set():
            return "stopped by request", False, saved_pages, 0
        page_index += 1
        page_urls.add(url)
        fetched_urls.add(url)
        counters.pages_found += 1

        fetched = await fetcher.fetch(url)
        if not fetched.ok:
            counters.pages_failed += 1
            if fetched.body:
                saved_pages = await _persist_page(
                    settings,
                    run_id,
                    url=url,
                    html=fetched.body,
                    saved_pages=saved_pages,
                    kind="listing",
                    failed=True,
                )
            return (
                f"page {url} failed: {fetched.error or f'HTTP {fetched.status}'}",
                False,
                saved_pages,
                0,
            )

        try:
            detect_ok = _detect_ok(spec, fetched.body)
        except ExtractionError as exc:
            counters.pages_failed += 1
            return f"page {url}: {exc}", False, saved_pages, 0
        if not detect_ok:
            counters.pages_failed += 1
            return (
                f"page {url} did not match match.detect "
                f"({spec.match.detect.selector!r}); the spec is out of date or the "
                "page is not the store",
                False,
                saved_pages,
                0,
            )

        saved_pages = await _persist_page(
            settings,
            run_id,
            url=url,
            html=fetched.body,
            saved_pages=saved_pages,
            kind="listing",
            first_listing_page=page_index == 1,
        )

        try:
            result = extract_page(
                spec,
                fetched.body,
                page_url=url,
                source=source,
                run_id=run_id,
                config_id=config.id,
                scraped_at=_now_iso(),
                listing=listing,
            )
        except ExtractionError as exc:
            counters.pages_failed += 1
            return f"page {url}: {exc}", False, saved_pages, 0

        counters.pages_processed += 1
        rejects.extend(result.rejected)
        warnings.extend(result.warnings)

        if result.cards == 0:
            if page_index == 1 and not listing.allow_empty:
                counters.pages_failed += 1
                return (
                    str(
                        EmptyListingError(
                            f"{spec.slug}: the first listing page produced no cards; "
                            "this is usually a block or a redirect to a verification "
                            "page, not only a stale 'listing.root' "
                            f"({listing.root!r}); check the saved HTML"
                        )
                    ),
                    False,
                    saved_pages,
                    0,
                )
            break

        new_items, duplicated = _dedupe(result.items, items, spec.dedupe_by)
        counters.items_duplicated += duplicated
        _index_items(new_items, items_by_id, items_by_url)
        if new_items:
            await asyncio.to_thread(repo.save_items, settings.db_path, run_id, new_items)
        counters.items_found = len(items)
        await asyncio.to_thread(
            repo.update_counters, settings.db_path, run_id, counters=counters
        )

        if page_index == 1 and not items and result.rejected:
            counters.pages_failed += 1
            return (
                f"every card on the first page was rejected ({len(result.rejected)}); "
                "the spec is out of date",
                False,
                saved_pages,
                0,
            )

        _enqueue_detail_urls(
            spec, listing, new_items, frontier, queued, fetched_urls, warnings
        )
        if spec.crawl is not None:
            _discover_links(
                spec,
                spec.crawl,
                fetched.body,
                url,
                depth=0,
                frontier=frontier,
                queued=queued,
                fetched_urls=fetched_urls,
                warnings=warnings,
            )

        url = _next_url(spec, listing, fetched.body, url, page_index, page_urls)
        if url is None:
            break

    # -- fase 2: descubrimiento declarado y fichas de detalle ----------------
    complete = True
    details_used = 0
    if spec.crawl is not None or spec.detail is not None:
        budget = min(listing.max_detail_pages or detail_budget, detail_budget)
        if budget <= 0:
            # Sin presupuesto global la categoría no visita fichas, pero los
            # ítems ya salieron de su listado: se avisa sin marcar la corrida
            # incompleta, porque el catálogo puede limpiar lo que ya no existe.
            warnings.append(
                f"listado {listing.label or listing.url}: sin presupuesto global "
                "de fichas de detalle; no se visitó ninguna"
            )
            return None, complete, saved_pages, 0
        error, complete, saved_pages, details_used = await _crawl(
            settings,
            spec=spec,
            listing=listing,
            source=source,
            config=config,
            run_id=run_id,
            stop=stop,
            fetcher=fetcher,
            counters=counters,
            items=items,
            items_by_id=items_by_id,
            items_by_url=items_by_url,
            rejects=rejects,
            warnings=warnings,
            frontier=frontier,
            queued=queued,
            fetched_urls=fetched_urls,
            saved_pages=saved_pages,
            max_pages=budget,
        )
    return error, complete, saved_pages, details_used


async def _crawl(
    settings: Settings,
    *,
    spec: StoreSpec,
    listing: Listing,
    source: Source,
    config: ScraperConfig,
    run_id: int,
    stop: asyncio.Event,
    fetcher: Fetcher,
    counters: Counters,
    items: dict[str, Item],
    items_by_id: dict[str, Item],
    items_by_url: dict[str, Item],
    rejects: list[RejectedItem],
    warnings: list[str],
    frontier: deque[tuple[str, int]],
    queued: set[str],
    fetched_urls: set[str],
    saved_pages: int,
    max_pages: int,
) -> tuple[str | None, bool, int, int]:
    """Walk the declared frontier.

    Returns ``(error, complete, savedPages, crawled)``. ``error`` is set only
    for a stop. ``complete`` describes the **item set**: es falso cuando una
    página falló o la frontera quedó truncada mientras se descubren productos
    (``crawl.linkSelector``), porque puede faltar alguno y el catálogo no debe
    borrar nada. Si la fase sólo enriquece fichas de detalle, truncarla deja un
    aviso pero no marca la corrida incompleta: los ítems ya salieron del
    listado. ``max_pages`` ya viene con el tope del listado y el presupuesto
    global ya descontado.
    """
    crawl = spec.crawl
    max_pages = min(
        crawl.max_pages if crawl is not None else max_pages,
        max_pages,
        settings.max_crawl_pages,
    )
    batch_size = max(1, settings.max_concurrency)
    crawled = 0
    complete = True
    # Only a discovery crawl can yield items we have not seen; a detail-only
    # frontier enriches items that the listing already produced.
    discovery = crawl is not None and crawl.link_selector is not None

    while frontier and crawled < max_pages:
        if stop.is_set():
            return "stopped by request", False, saved_pages, crawled

        batch: list[tuple[str, int]] = []
        while frontier and len(batch) < batch_size and crawled + len(batch) < max_pages:
            candidate, depth = frontier.popleft()
            queued.discard(candidate)
            if candidate in fetched_urls:
                continue
            fetched_urls.add(candidate)
            batch.append((candidate, depth))
        if not batch:
            break

        fetched_batch = await asyncio.gather(
            *(fetcher.fetch(candidate) for candidate, _ in batch)
        )
        detail_pages: list[tuple[str, str]] = []
        for (candidate, depth), fetched in zip(batch, fetched_batch, strict=True):
            if stop.is_set():
                return "stopped by request", False, saved_pages, crawled
            crawled += 1
            counters.pages_found += 1
            if not fetched.ok:
                if discovery:
                    complete = False
                counters.pages_failed += 1
                if fetched.body:
                    saved_pages = await _persist_page(
                        settings,
                        run_id,
                        url=candidate,
                        html=fetched.body,
                        saved_pages=saved_pages,
                        kind="detail",
                        failed=True,
                    )
                warnings.append(
                    f"crawl page {candidate} failed: "
                    f"{fetched.error or f'HTTP {fetched.status}'}"
                )
                continue

            try:
                detect_ok = _detect_ok(spec, fetched.body)
            except ExtractionError as exc:
                if discovery:
                    complete = False
                counters.pages_failed += 1
                saved_pages = await _persist_page(
                    settings,
                    run_id,
                    url=candidate,
                    html=fetched.body,
                    saved_pages=saved_pages,
                    kind="detail",
                    failed=True,
                )
                warnings.append(f"crawl page {candidate}: {exc}")
                continue
            if not detect_ok:
                if discovery:
                    complete = False
                counters.pages_failed += 1
                saved_pages = await _persist_page(
                    settings,
                    run_id,
                    url=candidate,
                    html=fetched.body,
                    saved_pages=saved_pages,
                    kind="detail",
                    failed=True,
                )
                warnings.append(
                    f"crawl page {candidate} did not match match.detect "
                    f"({spec.match.detect.selector!r})"
                )
                continue

            # Detail pages are processed after every listing page in the
            # batch, so a item discovered later in the same batch can still be
            # enriched. A detail page is not a source of new items.
            is_detail = _is_detail_candidate(
                spec, candidate, fetched.body, items_by_url
            )
            saved_pages = await _persist_page(
                settings,
                run_id,
                url=candidate,
                html=fetched.body,
                saved_pages=saved_pages,
                kind="detail" if is_detail else "listing",
            )
            if is_detail:
                counters.pages_processed += 1
                detail_pages.append((candidate, fetched.body))
                continue

            try:
                result = extract_page(
                    spec,
                    fetched.body,
                    page_url=candidate,
                    source=source,
                    run_id=run_id,
                    config_id=config.id,
                    scraped_at=_now_iso(),
                    listing=listing,
                )
            except ExtractionError as exc:
                if discovery:
                    complete = False
                counters.pages_failed += 1
                saved_pages = await _persist_page(
                    settings,
                    run_id,
                    url=candidate,
                    html=fetched.body,
                    saved_pages=saved_pages,
                    kind="detail",
                    failed=True,
                )
                warnings.append(f"crawl page {candidate}: {exc}")
                continue

            counters.pages_processed += 1
            rejects.extend(result.rejected)
            warnings.extend(result.warnings)
            new_items, duplicated = _dedupe(result.items, items, spec.dedupe_by)
            counters.items_duplicated += duplicated
            _index_items(new_items, items_by_id, items_by_url)
            if new_items:
                await asyncio.to_thread(
                    repo.save_items, settings.db_path, run_id, new_items
                )
            counters.items_found = len(items)

            _enqueue_detail_urls(
                spec, listing, new_items, frontier, queued, fetched_urls, warnings
            )
            if crawl is not None:
                _discover_links(
                    spec,
                    crawl,
                    fetched.body,
                    candidate,
                    depth=depth,
                    frontier=frontier,
                    queued=queued,
                    fetched_urls=fetched_urls,
                    warnings=warnings,
                )

            await asyncio.to_thread(
                repo.update_counters, settings.db_path, run_id, counters=counters
            )

        for candidate, html in detail_pages:
            if stop.is_set():
                return "stopped by request", False
            await _enrich_from_detail(
                settings,
                run_id,
                spec,
                candidate,
                html,
                items_by_id=items_by_id,
                items_by_url=items_by_url,
                items=items,
                counters=counters,
                warnings=warnings,
            )
            await asyncio.to_thread(
                repo.update_counters, settings.db_path, run_id, counters=counters
            )

    if frontier and crawled >= max_pages:
        if discovery:
            complete = False
        warnings.append(
            f"crawl stopped at maxPages={max_pages}; {len(frontier)} link(s) were not visited"
        )
    return None, complete, saved_pages, crawled


async def _enrich_from_detail(
    settings: Settings,
    run_id: int,
    spec: StoreSpec,
    page_url: str,
    html: str,
    *,
    items_by_id: dict[str, Item],
    items_by_url: dict[str, Item],
    items: dict[str, Item],
    counters: Counters,
    warnings: list[str],
) -> None:
    detail = spec.detail
    if detail is None:
        return
    if not _is_detail_candidate(spec, page_url, html, items_by_url):
        return
    result = extract_detail(spec, html, page_url=page_url)
    warnings.extend(result.warnings)
    if result.empty:
        return

    target: Item | None = None
    if result.external_id and result.external_id in items_by_id:
        target = items_by_id[result.external_id]
    if target is None:
        target = items_by_url.get(_url_key(page_url))
    if target is None:
        warnings.append(
            f"detail page {page_url} did not match any listing item; values were ignored"
        )
        return

    merge_warnings = apply_detail(target, result.values)
    warnings.extend(merge_warnings)
    if not merge_warnings:
        await asyncio.to_thread(repo.update_item, settings.db_path, run_id, target)
    counters.items_found = len(items)


def _detect_ok(spec: StoreSpec, html: str) -> bool:
    rule = spec.match.detect
    if rule is None:
        return True
    document = Selector(html)
    try:
        matches = document.css(rule.selector)
    except Exception as exc:
        raise ExtractionError(
            f"invalid match.detect selector {rule.selector!r}: {exc}"
        ) from exc
    return len(matches) >= rule.min_matches


def _is_detail_candidate(
    spec: StoreSpec,
    page_url: str,
    html: str,
    items_by_url: dict[str, Item],
) -> bool:
    detail = spec.detail
    if detail is None:
        return False
    if detail.detect:
        try:
            return bool(Selector(html).css(detail.detect))
        except Exception:
            return False
    return _url_key(page_url) in items_by_url


def _enqueue_detail_urls(
    spec: StoreSpec,
    listing: Listing,
    new_items: list[Item],
    frontier: deque[tuple[str, int]],
    queued: set[str],
    fetched_urls: set[str],
    warnings: list[str],
) -> None:
    if spec.detail is None:
        return
    if spec.crawl is not None and not spec.crawl.follow_items:
        return
    max_depth = spec.crawl.max_depth if spec.crawl is not None else 1
    if max_depth < 1:
        return
    listing_host = (urlparse(listing.url).hostname or "").lower()
    for item in new_items:
        candidate = normalize_url(item.external_url)
        if candidate is None:
            continue
        # The item block declared this URL, but the spec still has to own its
        # host. ``allow``/``deny`` are discovery filters and do not apply here.
        if not spec.match.matches(candidate):
            warnings.append(
                f"item {candidate} is not claimed by spec.match; detail page skipped"
            )
            continue
        if spec.crawl is not None and spec.crawl.same_host:
            host = (urlparse(candidate).hostname or "").lower()
            if host != listing_host:
                warnings.append(
                    f"item {candidate} is on another host; "
                    "set crawl.sameHost=false to visit it"
                )
                continue
        _enqueue(candidate, 1, frontier, queued, fetched_urls)


def _discover_links(
    spec: StoreSpec,
    crawl: CrawlRules,
    html: str,
    page_url: str,
    *,
    depth: int,
    frontier: deque[tuple[str, int]],
    queued: set[str],
    fetched_urls: set[str],
    warnings: list[str],
) -> None:
    if not crawl.link_selector or depth >= crawl.max_depth:
        return
    document = Selector(html)
    try:
        elements = document.css(crawl.link_selector)
    except Exception as exc:
        warnings.append(f"invalid crawl.linkSelector {crawl.link_selector!r}: {exc}")
        return
    for element in elements:
        href = element.attrib.get(crawl.link_attribute)
        if not href:
            continue
        candidate = normalize_url(href, page_url)
        if candidate is None:
            continue
        if not _allowed_by_crawl(spec, crawl, candidate):
            continue
        _enqueue(candidate, depth + 1, frontier, queued, fetched_urls)


def _allowed_by_crawl(spec: StoreSpec, crawl: CrawlRules, url: str) -> bool:
    # The spec's match block is the final authority: a discovered link that is
    # not owned by this store is never fetched.
    if not spec.match.matches(url):
        return False
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if crawl.same_host:
        listing_host = (urlparse(spec.listing.url).hostname or "").lower()
        if host != listing_host:
            return False
    path = parsed.path or "/"
    if crawl.allow and not any(path.startswith(prefix) for prefix in crawl.allow):
        return False
    if crawl.deny and any(path.startswith(prefix) for prefix in crawl.deny):
        return False
    return True


def _enqueue(
    url: str,
    depth: int,
    frontier: deque[tuple[str, int]],
    queued: set[str],
    fetched_urls: set[str],
) -> None:
    if url in fetched_urls or url in queued:
        return
    queued.add(url)
    frontier.append((url, depth))


def _url_key(url: str) -> str:
    return normalize_url(url) or url


def _index_items(
    new_items: list[Item],
    items_by_id: dict[str, Item],
    items_by_url: dict[str, Item],
) -> None:
    for item in new_items:
        if item.external_id:
            items_by_id[item.external_id] = item
        if item.external_url:
            items_by_url[_url_key(item.external_url)] = item


def _dedupe(
    candidates: list[Item], known: dict[str, Item], dedupe_by: str
) -> tuple[list[Item], int]:
    """Descarta los ítems cuya clave ya se vio y cuenta cuántos fueron.

    Devuelve ``(nuevos, descartados)``. La cuenta importa (TAL-172): antes el
    descarte era invisible y un listado que repite tarjetas parecía una tienda
    con menos productos. Un ítem sin clave tampoco se puede deduplicar, así que
    se descarta y se cuenta igual.
    """
    fresh: list[Item] = []
    dropped = 0
    for item in candidates:
        key = item.external_url if dedupe_by == "externalUrl" else item.key
        if not key or key in known:
            dropped += 1
            continue
        known[key] = item
        fresh.append(item)
    return fresh, dropped


def _next_url(
    spec: StoreSpec,
    listing: Listing,
    html: str,
    current_url: str,
    page_index: int,
    seen_urls: set[str],
) -> str | None:
    """Devuelve la URL de la página siguiente del listado, o ``None``.

    Recibe el spec, el listado en curso, el HTML de la página actual y las URLs
    ya visitadas. La paginación sale del listado, no del spec: cada categoría
    recorre su propia búsqueda.
    """
    pagination = listing.pagination
    if pagination.mode == "none":
        return None
    if pagination.mode == "url-template":
        assert pagination.template is not None
        candidate = pagination.template.replace("{page}", str(page_index + 1))
        return None if candidate in seen_urls else candidate
    if pagination.mode == "next-link":
        assert pagination.selector is not None
        document = Selector(html)
        try:
            elements = document.css(pagination.selector)
        except Exception as exc:
            raise ExtractionError(
                f"invalid pagination selector {pagination.selector!r}: {exc}"
            ) from exc
        if not elements:
            return None
        href = elements[0].attrib.get("href")
        if not href:
            return None
        candidate = normalize_url(href, current_url)
        if candidate is None or candidate in seen_urls or candidate == current_url:
            return None
        return candidate
    return None


async def _previous_items(
    settings: Settings, config_id: int
) -> dict[str, dict[str, Any]]:
    previous_run = await asyncio.to_thread(
        repo.latest_run_for_config, settings.db_path, config_id
    )
    if previous_run is None:
        return {}
    rows = await asyncio.to_thread(repo.run_items, settings.db_path, previous_run)
    return repo.items_by_external_id(rows)


async def _ingest(
    client: IngestionClient,
    source: DataSource,
    config: ScraperConfig,
    items: list[Item],
    counters: Counters,
) -> tuple[int | None, str | None, int, int]:
    """Envía los ítems y cierra la corrida en Ingestion con sus contadores.

    Devuelve ``(run_id, error, procesados, fallidos)``. Al cerrar adjunta
    ``itemsFound``, ``itemsSent``, ``itemsRejected`` y ``pagesFailed`` para que
    ingestion pueda avisar cuando una tienda deja de entregar datos (TAL-211);
    un backend anterior ignora esos campos.
    """
    try:
        run = await client.open_run(
            source.name,
            source.base_url,
            source.store_id or 0,
            config.scraper_type or "http",
            config.target_type or "product",
        )
    except IngestionError as exc:
        return None, f"could not open ingestion run: {exc}", 0, len(items)
    try:
        batch = await client.send_items(run.id, items)
    except IngestionError as exc:
        await _finish_ingestion(
            client, run.id, "failed", str(exc), _ingestion_counters(counters, sent=0)
        )
        return run.id, f"could not send items: {exc}", 0, len(items)
    try:
        await client.finish_run(
            run.id, "success", counters=_ingestion_counters(counters, sent=batch.received)
        )
    except IngestionError as exc:
        return run.id, f"could not finish ingestion run: {exc}", batch.processed, batch.failed
    return run.id, None, batch.processed, batch.failed


def _ingestion_counters(counters: Counters, *, sent: int) -> dict[str, int]:
    """Traduce los contadores locales a los nombres del contrato de ingestion.

    ``sent`` se recibe aparte porque es lo que el scraper acaba de enviar y el
    contador local todavía no lo refleja en el momento de cerrar la corrida.
    ``itemsDuplicated`` viaja desde TAL-172 para que la alerta distinga una
    tienda caída de un listado que repite tarjetas.
    """
    return {
        "itemsFound": counters.items_found,
        "itemsSent": sent,
        "itemsRejected": counters.items_rejected,
        "itemsDuplicated": counters.items_duplicated,
        "pagesFailed": counters.pages_failed,
    }


async def _report_run(
    client: IngestionClient,
    source: DataSource,
    config: ScraperConfig,
    counters: Counters,
    *,
    status: str,
    error: str | None,
) -> tuple[int | None, str | None]:
    """Deja constancia en Ingestion de una corrida que no envió ítems.

    Abre la corrida y la cierra con los contadores, sin propagar el fallo: si
    Ingestion no responde, el resultado de la corrida no cambia. Devuelve
    ``(run_id, error)`` donde ``error`` describe el problema de transporte, no
    el de la extracción.
    """
    try:
        run = await client.open_run(
            source.name,
            source.base_url,
            source.store_id or 0,
            config.scraper_type or "http",
            config.target_type or "product",
        )
    except IngestionError as exc:
        return None, f"could not open ingestion run: {exc}"

    ingestion_status = "success" if status == RUN_STATUS_SUCCESS else "failed"
    try:
        await client.finish_run(
            run.id,
            ingestion_status,
            error,
            counters=_ingestion_counters(counters, sent=0),
        )
    except IngestionError as exc:
        return run.id, f"could not finish ingestion run: {exc}"
    return run.id, None


async def _finish_ingestion(
    client: IngestionClient,
    run_id: int,
    status: str,
    reason: str,
    counters: dict[str, int] | None = None,
) -> None:
    """Cierra una corrida que no llegó a enviar ítems, sin propagar el fallo."""
    try:
        await client.finish_run(run_id, status, reason, counters=counters)
    except IngestionError:
        return


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


#: Espacio libre mínimo antes de guardar otra página. Por debajo se detiene la
#: corrida con un error claro; llenar el volumen deja a SQLite esperando.
MIN_FREE_BYTES = 50 * 1024 * 1024


def _require_free_space(path: Path) -> None:
    """Comprueba que queden al menos :data:`MIN_FREE_BYTES` en ``path``.

    Recibe el directorio de datos del scraper. Lanza ``StorageFullError`` con
    los MB restantes cuando el volumen está por llenarse, para que la corrida
    termine con una causa visible en vez de congelarse.
    """
    free = shutil.disk_usage(path).free
    if free < MIN_FREE_BYTES:
        raise StorageFullError(
            f"sin espacio en {path}: quedan {free // (1024 * 1024)} MB; "
            "se detiene la corrida antes de llenar el volumen"
        )


async def _persist_page(
    settings: Settings,
    run_id: int,
    *,
    url: str,
    html: str,
    saved_pages: int,
    kind: str,
    failed: bool = False,
    first_listing_page: bool = False,
) -> int:
    """Guarda una página según la política de almacenamiento de la corrida.

    Recibe las settings, la corrida, la URL y el HTML ya descargados, el índice
    de archivos guardados y el tipo de página (``listing`` o ``detail``).
    Devuelve el índice actualizado.

    El HTML de una ficha de detalle **no se persiste** por defecto: ya se usó
    para enriquecer el ítem y guardarlo duplicaba cientos de MB por corrida.
    Se guardan siempre los listados y las páginas fallidas (sin archivo en
    ``none``); ``save_page_html="all"`` conserva todo para depurar.
    """
    policy = settings.save_page_html
    if kind == "detail" and not failed and policy != "all":
        return saved_pages

    _require_free_space(settings.data_dir)
    try:
        await asyncio.to_thread(
            repo.save_page, settings.db_path, run_id, url=url, html=html
        )
    except sqlite3.OperationalError as exc:
        if "disk" in str(exc).lower() or "full" in str(exc).lower():
            raise StorageFullError(
                f"no se pudo guardar la página {url}: {exc}"
            ) from exc
        raise

    wants_file = (
        policy == "all"
        or (failed and policy != "none")
        or (policy == "listing" and kind == "listing" and first_listing_page)
    )
    if not wants_file:
        return saved_pages

    saved_pages += 1
    try:
        await asyncio.to_thread(
            save_page_html,
            settings.runs_dir / str(run_id),
            saved_pages,
            url,
            html,
        )
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise StorageFullError(
                f"no se pudo escribir la página {url}: {exc}"
            ) from exc
        raise
    return saved_pages
