"""TAL-249: sondas fuera del access log y líneas de Scrapling sin duplicar."""

from __future__ import annotations

import logging

from scraper.api.logging import ACCESS_LOGGER, AccessLogFilter, configure_logging


def _access_record(path: str) -> logging.LogRecord:
    """Arma el registro que emite uvicorn en el access log para una petición.

    uvicorn usa ``record.args = (cliente, método, ruta, versión_http, estado)``;
    la ruta es el tercer argumento y puede traer query string.
    """
    return logging.LogRecord(
        name=ACCESS_LOGGER,
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("10.0.0.5:41000", "GET", path, "1.1", 200),
        exc_info=None,
    )


def test_el_filtro_descarta_las_sondas() -> None:
    """Los probes no ensucian el access log; el resto de rutas sí se registra."""
    filtro = AccessLogFilter()
    assert filtro.filter(_access_record("/health")) is False
    assert filtro.filter(_access_record("/ready")) is False
    # Kubernetes a veces consulta con parámetros; la ruta se compara sin query.
    assert filtro.filter(_access_record("/health?x=1")) is False
    assert filtro.filter(_access_record("/runs")) is True
    assert filtro.filter(_access_record("/runs/12")) is True
    # Una ruta que solo empieza igual no es una sonda.
    assert filtro.filter(_access_record("/healthz-extra")) is True


def test_un_registro_sin_el_formato_de_uvicorn_pasa() -> None:
    """Si uvicorn cambia el formato, se registra de más antes que perder líneas."""
    filtro = AccessLogFilter()
    record = logging.LogRecord(
        name=ACCESS_LOGGER, level=logging.INFO, pathname=__file__, lineno=1,
        msg="texto sin argumentos", args=None, exc_info=None,
    )
    assert filtro.filter(record) is True


def test_configure_logging_quita_el_handler_de_scrapling() -> None:
    """Scrapling imprime por su cuenta y además propaga al root: una sola vez."""
    scrapling = logging.getLogger("scrapling")
    scrapling.addHandler(logging.StreamHandler())
    configure_logging()
    assert scrapling.handlers == []


def test_configure_logging_no_repite_el_filtro() -> None:
    """Llamarlo dos veces (create_app y los tests) no acumula filtros."""
    configure_logging()
    configure_logging()
    access = logging.getLogger(ACCESS_LOGGER)
    assert sum(isinstance(f, AccessLogFilter) for f in access.filters) == 1
