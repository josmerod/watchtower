"""Ajuntament de Burjassot — transparency portal «5. Subvencions i ajudes públiques concedides» (T-142).

Burjassot's portal (https://transparencia.burjassot.org) publishes no lists of its own: under
«Sistema Nacional de Publicitat de Subvencions i Ajudes Públiques (BDNS)» it links its calls and its
grants as BDNS queries filtered by the council's organ code ``L01460787`` («Consulta BDNS
CONVOCATÒRIES» / «Consulta BDNS CONCESSIONS»). The per-year pages it also links (2018-2026) answer 404
at the time of writing, and the host serves an incomplete TLS chain that plain clients reject.

So this ETL reads what those links point at — BDNS, by organ — and never requests the portal host:

1. ``GET /organos/codigo?codigo=L01460787`` → administration type and internal ids of the organ;
2. ``GET /convocatorias/busqueda?tipoAdministracion=L&organos=<id>`` → newest 50 calls (316 since 2015),
   the newest ``BURJASSOT_MAX_DETAILS`` completed from the BDNS detail endpoint (deadline, budget,
   open flag);
3. ``GET /concesiones/busqueda?tipoAdministracion=L&organos=<id>`` → newest 50 grants (2.001 published),
   with beneficiary, amount, concession date and the notice URL.

Output: ``data/spanish_public_aid/output/spanish_public_aid_burjassot_latest.json``.
"""

from __future__ import annotations

import logging
from typing import Any

from src.etl.spanish_public_aid import _portal_base as portal_base
from src.etl.spanish_public_aid._portal_base import PortalAidETL, bdns_call_record, bdns_grant_record, run_portal
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, AidTerritory

BURJASSOT_ORGAN_CODE = "L01460787"  # published by the portal next to its BDNS links
BURJASSOT_MAX_DETAILS = 15  # newest calls completed from BDNS (deadline, budget, open flag)
BURJASSOT_SOURCE_NAME = "BDNS · Ajuntament de Burjassot"


def _records(items: list[dict[str, Any]], build: Any) -> list[dict[str, Any]]:
    return [record for record in (build(item) for item in items) if record]


class BurjassotAyudasETL(PortalAidETL):
    """Calls and granted subsidies of the Ajuntament de Burjassot, as BDNS publishes them by organ."""

    portal = "burjassot"
    file_stem = "spanish_public_aid_burjassot"
    territory = AidTerritory.BURJASSOT
    source_name = BURJASSOT_SOURCE_NAME
    attribution = BDNS_ATTRIBUTION

    def extract(self) -> list[dict[str, Any]]:
        """Resolve the organ code published by the portal, then read its calls and grants from BDNS."""
        tipo_admon, organ_ids = portal_base.bdns_organ_ids(self, BURJASSOT_ORGAN_CODE)
        filters = {"tipo_administracion": tipo_admon, "organos": organ_ids}
        calls = _records(portal_base.bdns_calls_page(self, **filters), lambda item: bdns_call_record(item, territory=self.territory, source_name=self.source_name))
        calls = portal_base.bdns_enrich_calls(self, calls, max_details=BURJASSOT_MAX_DETAILS, source_name=self.source_name)
        grants = _records(portal_base.bdns_concessions_page(self, **filters), lambda item: bdns_grant_record(item, territory=self.territory, source_name=self.source_name))
        return calls + grants


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(run_portal(BurjassotAyudasETL()))
