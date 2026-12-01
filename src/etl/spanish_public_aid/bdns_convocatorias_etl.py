"""España — the newest calls of the state administration, from BDNS (T-076, on ``PortalAidETL`` since T-142).

The state transparency portal (transparencia.gob.es) routes its «Subvenciones» section to the Base de Datos
Nacional de Subvenciones, so BDNS is what the portal publishes. Its public, keyless SNPSAP API
(https://www.pap.hacienda.gob.es/bdnstrans, spec ``/bdnstrans/estaticos/doc/snpsap-api.json``) has no "open
now" view: the search orders and filters by registration date. So this ETL reads the newest calls of the
state administration (``tipoAdministracion=C``) and asks the detail endpoint for the deadline, budget and
regiones of the newest ones; those say whether a call is open (``open_for_applications``), the rest keep it
unset. The grants are read by ``bdns_concesiones_etl.py``.

Reading pattern: up to ``ESPANA_MAX_PAGES`` pages of 50, then up to ``ESPANA_MAX_DETAILS`` details, newest call
first, about a second apart::

    GET /convocatorias/busqueda?tipoAdministracion=C&order=fechaRecepcion&pageSize=50&page=N
    GET /convocatorias?numConv=<BDNS number>&vpd=GE

Reuse of BDNS data is subject to its legal notice (https://www.infosubvenciones.es/bdnstrans/GE/es/avisolegal);
the attribution it asks for is written into the file's metadata and shown by the dashboard.

Output: ``data/spanish_public_aid/output/bdns_convocatorias_latest.json``.
"""

from __future__ import annotations

import logging
from typing import Any

from src.etl.spanish_public_aid import _portal_base as portal_base
from src.etl.spanish_public_aid._portal_base import BDNS_PAGE_SIZE, PortalAidETL, bdns_call_record, run_portal
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, AidTerritory

ESPANA_MAX_PAGES = 2  # → up to 100 newest state calls per run
ESPANA_MAX_DETAILS = 25  # per-call details (deadline, budget), newest first
ESPANA_SOURCE_NAME = "BDNS · Administración del Estado"


def fetch_espana_calls(etl: PortalAidETL) -> list[dict[str, Any]]:
    """Newest state calls from BDNS, then the deadline and budget of the newest ones."""
    items: list[dict[str, Any]] = []
    for page in range(ESPANA_MAX_PAGES):
        batch = portal_base.bdns_calls_page(etl, tipo_administracion="C", page=page)
        items.extend(batch)
        if len(batch) < BDNS_PAGE_SIZE:
            break
    records = [record for record in (bdns_call_record(item, territory=AidTerritory.ESPANA, source_name=ESPANA_SOURCE_NAME) for item in items) if record]
    return portal_base.bdns_enrich_calls(etl, records, max_details=ESPANA_MAX_DETAILS, source_name=ESPANA_SOURCE_NAME)


class BdnsConvocatoriasETL(PortalAidETL):
    """The newest calls of the Spanish state administration, as BDNS publishes them."""

    portal = "espana-convocatorias"
    file_stem = "bdns_convocatorias"
    territory = AidTerritory.ESPANA
    source_name = ESPANA_SOURCE_NAME
    attribution = BDNS_ATTRIBUTION

    def extract(self) -> list[dict[str, Any]]:
        """Read the newest pages of state calls and the detail of the newest ones."""
        return fetch_espana_calls(self)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(run_portal(BdnsConvocatoriasETL()))
