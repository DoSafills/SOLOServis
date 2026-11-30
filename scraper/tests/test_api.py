"""Control API: auth, queueing, duplicate prevention and controlled stop."""

from __future__ import annotations

import asyncio
import dataclasses
import logging

import httpx
import pytest

from scraper.api import manager as manager_module
from scraper.api.app import create_app
from scraper.api.manager import RunManager
from scraper.db import repository as repo
from scraper.ingestion import IngestionClient
from scraper.models import RUN_STATUS_FAILED, Counters
from scraper.pipeline import PipelineResult


def _fake_execute():
    async def fake(settings, *, run_id, stop_event, **_kwargs):
        await stop_event.wait()
        await asyncio.to_thread(
            repo.finish_run,
            settings.db_path,
            run_id,
            RUN_STATUS_FAILED,
            error_message="stopped by request",
        )
        return PipelineResult(
            run_id=run_id,
            status=RUN_STATUS_FAILED,
            counters=Counters(),
            error="stopped by request",
        )

    return fake


def test_control_api_end_to_end(settings, monkeypatch):
    async def scenario() -> None:
        manager = RunManager(settings)
        await manager.start()
        monkeypatch.setattr(manager_module, "execute", _fake_execute())
        app = create_app(settings, manager)
        transport = httpx.ASGITransport(app=app)
        headers = {"Authorization": f"Bearer {settings.api_token}"}

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/health")).json() == {"status": "ok"}
            ready = await client.get("/ready")
            assert ready.status_code == 200
            assert ready.json()["stores"] == 6
            assert ready.json()["ingestion"].startswith("disabled:")

            assert (await client.get("/stores")).status_code == 401
            assert (
                await client.get("/stores", headers={"Authorization": "Bearer wrong"})
            ).status_code == 401
            stores = (await client.get("/stores", headers=headers)).json()["stores"]
            assert {store["slug"] for store in stores} == {
                "falabella-cl",
                "ripley-cl",
                "mercadolibre-cl",
                "entel-cl",
                "movistar-cl",
                "gtd-cl",
            }
            entel = next(store for store in stores if store["slug"] == "entel-cl")
            assert entel["targetType"] == "service"
            assert entel["provider"] == "entel"
            ripley = next(store for store in stores if store["slug"] == "ripley-cl")
            assert ripley["targetType"] == "product"
            assert ripley["provider"] is None

            keyed = {**headers, "Idempotency-Key": "schedule-2026-11-03"}
            first = await client.post("/runs", json={"store": "ripley-cl"}, headers=keyed)
            assert first.status_code == 202
            run_id = first.json()["runId"]
            again = await client.post("/runs", json={"store": "ripley-cl"}, headers=keyed)
            assert again.json()["runId"] == run_id

            conflict = await client.post("/runs", json={"store": "ripley-cl"}, headers=headers)
            assert conflict.status_code == 409

            listed = await client.get("/runs", headers=headers)
            assert listed.status_code == 200
            assert any(run["runId"] == run_id for run in listed.json()["runs"])

            stop = await client.post(f"/runs/{run_id}/stop", headers=headers)
            assert stop.status_code == 200
            assert stop.json()["status"] == RUN_STATUS_FAILED
            assert stop.json()["errors"] == ["stopped by request"]

            restarted = await client.post("/runs", json={"store": "ripley-cl"}, headers=headers)
            assert restarted.status_code == 202
            await client.post(f"/runs/{restarted.json()['runId']}/stop", headers=headers)

            assert (await client.get("/runs/99999", headers=headers)).status_code == 404
            assert (
                await client.post("/runs", json={"store": "nope"}, headers=headers)
            ).status_code == 400
            assert (
                await client.post("/runs", json={"stroe": "typo"}, headers=headers)
            ).status_code == 422

        await manager.shutdown()

    asyncio.run(scenario())


def _capturing_execute(seen: list):
    async def fake(settings, *, run_id, **kwargs):
        seen.append(kwargs.get("ingestion"))
        await asyncio.to_thread(
            repo.finish_run, settings.db_path, run_id, RUN_STATUS_FAILED, error_message="test"
        )
        return PipelineResult(
            run_id=run_id, status=RUN_STATUS_FAILED, counters=Counters(), error="test"
        )

    return fake


@pytest.mark.parametrize("enabled", [True, False])
def test_runs_receive_the_ingestion_client(settings, monkeypatch, enabled):
    """Sin esto las corridas exitosas nunca llegaban a la Ingestion API."""
    if enabled:
        settings = dataclasses.replace(
            settings, ingestion_url="http://ingestion:8080", ingestion_token="t" * 32
        )
    seen: list = []

    async def scenario() -> None:
        manager = RunManager(settings)
        await manager.start()
        monkeypatch.setattr(manager_module, "execute", _capturing_execute(seen))
        app = create_app(settings, manager)
        headers = {"Authorization": f"Bearer {settings.api_token}"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post("/runs", json={"store": "falabella-cl"}, headers=headers)
            assert response.status_code == 202
            for _ in range(200):
                if seen:
                    break
                await asyncio.sleep(0.01)
        await manager.shutdown()

    asyncio.run(scenario())

    assert len(seen) == 1
    if enabled:
        assert isinstance(seen[0], IngestionClient)
        assert seen[0].base_url == "http://ingestion:8080"
    else:
        assert seen[0] is None


def test_una_corrida_fallida_deja_un_warning(settings, monkeypatch, caplog):
    """TAL-249: el fallo de una tienda se ve en el log, con tienda, id y motivo.

    Antes solo quedaba en el SQLite del scraper: Mercado Libre pudo fallar trece
    noches seguidas sin un WARNING en el log de la API.
    """

    async def fake(settings, *, run_id, stop_event, **_kwargs):
        # Como el pipeline real: el estado se persiste antes de devolver.
        await asyncio.to_thread(
            repo.finish_run,
            settings.db_path,
            run_id,
            RUN_STATUS_FAILED,
            error_message="the first listing page produced no cards",
        )
        return PipelineResult(
            run_id=run_id,
            status=RUN_STATUS_FAILED,
            counters=Counters(),
            error="the first listing page produced no cards",
        )

    async def scenario() -> str:
        manager = RunManager(settings)
        await manager.start()
        monkeypatch.setattr(manager_module, "execute", fake)
        app = create_app(settings, manager)
        transport = httpx.ASGITransport(app=app)
        headers = {"Authorization": f"Bearer {settings.api_token}"}
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            created = await client.post(
                "/runs", json={"store": "mercadolibre-cl"}, headers=headers
            )
            assert created.status_code == 202
            run_id = created.json()["runId"]
            status = ""
            for _ in range(100):
                detail = await client.get(f"/runs/{run_id}", headers=headers)
                status = detail.json()["status"]
                if status == RUN_STATUS_FAILED:
                    break
                await asyncio.sleep(0.05)
            assert status == RUN_STATUS_FAILED
            return run_id

    caplog.set_level(logging.WARNING, logger="scraper.manager")
    run_id = asyncio.run(scenario())

    mensajes = [r.getMessage() for r in caplog.records if r.name == "scraper.manager"]
    assert any(
        f"run {run_id} failed for mercadolibre-cl" in m and "no cards" in m for m in mensajes
    ), mensajes
