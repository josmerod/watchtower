"""España — subsidies granted by the state administration, from BDNS (T-142).

The state transparency portal (transparencia.gob.es) routes its «Subvenciones» section to the Base de
Datos Nacional de Subvenciones, so BDNS is what the portal publishes. The state-wide calls are read by
``bdns_convocatorias_etl.py``; this ETL adds the other kind, the **grants** the state administration
concedes (``tipoAdministracion=C``), newest first: beneficiary (CIF or NIF as published), amount,
concession date, granting body, call and the BDNS page of the call.

Reading pattern: up to ``ESPANA_MAX_PAGES`` pages of 50 per run, newest concession first, about one second apart::

    GET /concesiones/busqueda?tipoAdministracion=C&order=fechaConcesion&pageSize=50&page=N

Reuse of BDNS data is subject to its legal notice (https://www.infosubvenciones.es/bdnstrans/GE/es/avisolegal);
the attribution it asks for is written into the file's metadata and shown by the dashboard.

Output: ``data/spanish_public_aid/output/bdns_concesiones_latest.json``.
"""

from __future__ import annotations

import logging
from typing import Any

from src.etl.spanish_public_aid import _portal_base as portal_base
from src.etl.spanish_public_aid._portal_base import BDNS_PAGE_SIZE, PortalAidETL, bdns_grant_record, run_portal
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, AidTerritory

ESPANA_MAX_PAGES = 2  # → up to 100 newest state grants per run
ESPANA_SOURCE_NAME = "BDNS · Administración del Estado"


def fetch_espana_grants(etl: PortalAidETL) -> list[dict[str, Any]]:
    """Newest state grants from BDNS, stopping at the first short page."""
    items: list[dict[str, Any]] = []
    for page in range(ESPANA_MAX_PAGES):
        batch = portal_base.bdns_concessions_page(etl, tipo_administracion="C", page=page)
        items.extend(batch)
        if len(batch) < BDNS_PAGE_SIZE:
            break
    return [record for record in (bdns_grant_record(item, territory=AidTerritory.ESPANA, source_name=ESPANA_SOURCE_NAME) for item in items) if record]


class BdnsConcesionesETL(PortalAidETL):
    """Newest subsidies granted by the Spanish state administration."""

    portal = "espana-concesiones"
    file_stem = "bdns_concesiones"
    territory = AidTerritory.ESPANA
    source_name = ESPANA_SOURCE_NAME
    attribution = BDNS_ATTRIBUTION

    def extract(self) -> list[dict[str, Any]]:
        """Read the newest pages of state grants from BDNS."""
        return fetch_espana_grants(self)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(run_portal(BdnsConcesionesETL()))
