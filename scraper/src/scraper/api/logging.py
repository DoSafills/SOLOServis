"""Logging de la API de control: sondas fuera del access log y líneas sin duplicar.

Dos problemas reales del despliegue (TAL-249):

* Las sondas ``/health`` y ``/ready`` de Kubernetes son el 99,7 % del access log:
  con un log por segundo, cualquier error real queda sepultado.
* Scrapling agrega su propio ``console_handler`` a su logger y además propaga al
  root, que ya tiene el handler de ``basicConfig``: cada línea sale dos veces.

Este módulo deja las dos cosas en un solo lugar y se puede probar sin levantar
uvicorn.
"""

from __future__ import annotations

import logging

#: Rutas que consultan los probes del clúster. No se registran en el access log.
PROBE_PATHS = frozenset({"/health", "/ready"})

#: Logger de Scrapling: su handler de consola duplica lo que ya imprime el root.
SCRAPLING_LOGGER = "scrapling"

#: Logger del access log de uvicorn.
ACCESS_LOGGER = "uvicorn.access"


class AccessLogFilter(logging.Filter):
    """Descarta del access log las peticiones a las rutas de sondeo.

    uvicorn registra cada petición con ``record.args = (client, method, path,
    http_version, status)``; ``path`` puede traer query string, así que se
    compara solo la ruta. Un registro sin argumentos (o con otra forma) se deja
    pasar: perder una línea real por un cambio de formato sería peor que
    registrar de más.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) < 3:
            return True
        path = args[2]
        if not isinstance(path, str):
            return True
        return path.split("?", 1)[0] not in PROBE_PATHS


def configure_logging() -> None:
    """Deja el logging de la API listo para producción. Es idempotente.

    Quita los handlers propios de Scrapling (para que sus líneas salgan una sola
    vez, por el root) e instala el filtro de sondas en el access log de uvicorn.
    Se llama desde :func:`create_app`, antes de que uvicorn configure el suyo.
    """
    logging.getLogger(SCRAPLING_LOGGER).handlers.clear()

    access = logging.getLogger(ACCESS_LOGGER)
    if not any(isinstance(f, AccessLogFilter) for f in access.filters):
        access.addFilter(AccessLogFilter())
