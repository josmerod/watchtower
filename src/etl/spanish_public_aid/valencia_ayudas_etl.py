"""Ajuntament de València — «Portal de Subvenciones y Ayudas» (T-142).

València publishes in two places, both read here:

1. Its own page https://www.valencia.es/cas/tramites/tramites-subvenciones lists the «Subvenciones y
   ayudas en tramitación»: the aids whose file is being processed, each with an official page (title
   and link only — deadlines and amounts are in free text inside each page, so they are not read).
   «En tramitación» is not the same as open for applications: a sample page showed a deadline of
   May 2026 while still listed. Status is therefore recorded as published, never as «Abierta».
2. The city's BDNS portal («Portal de Subvenciones y Ayudas», VPD ``L462508``): since 2020 the city
   publishes there every call and every granted subsidy (2.282 calls, 33.339 grants when this was
   written), with dates, amounts, beneficiaries. Newest 50 of each; the newest
   ``VALENCIA_MAX_DETAILS`` calls are completed from the BDNS detail endpoint.

Reading pattern: 3 requests per run (+ up to ``VALENCIA_MAX_DETAILS`` BDNS details).

Output: ``data/spanish_public_aid/output/spanish_public_aid_valencia_latest.json``.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from src.etl.spanish_public_aid import _portal_base as portal_base
from src.etl.spanish_public_aid._portal_base import PortalAidETL, bdns_call_record, bdns_grant_record, new_record, run_portal, stable_id
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, AidKind, AidTerritory

VALENCIA_PORTAL_URL = "https://www.valencia.es/cas/tramites/tramites-subvenciones"
VALENCIA_BDNS_VPD = "L462508"  # linked from the portal as «Portal de Subvenciones y Ayudas del Ajuntament de València»
VALENCIA_MAX_DETAILS = 15  # newest BDNS calls completed with deadline, budget, open flag
VALENCIA_PORTAL_SOURCE_NAME = "Portal de Subvenciones · Ajuntament de València"
VALENCIA_BDNS_SOURCE_NAME = "BDNS · Ajuntament de València"
_IN_TRAMITACION = re.compile(r"en tramitaci", re.IGNORECASE)


def parse_valencia_portal_calls(html: str) -> list[dict[str, Any]]:
    """Calls of the «Subvenciones y ayudas en tramitación» list: title, official page, no dates."""
    soup = BeautifulSoup(html, "html.parser")
    heading = next((h for h in soup.find_all(["h3", "h4", "h2"]) if _IN_TRAMITACION.search(h.get_text(" ", strip=True))), None)
    listing = heading.find_next("ul") if heading is not None else None
    if listing is None:
        return []
    records: list[dict[str, Any]] = []
    for link in listing.find_all("a", href=True):
        title = link.get_text(" ", strip=True)
        if not title:
            continue
        url = urljoin(VALENCIA_PORTAL_URL, str(link["href"]))
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        records.append(
            new_record(
                id=stable_id("valencia-portal", slug),
                kind=AidKind.CALL.value,
                territory=AidTerritory.VALENCIA.value,
                title=title,
                source_name=VALENCIA_PORTAL_SOURCE_NAME,
                url=url,
                status="En tramitación",
                organizing_body="Ajuntament de València",
                region="València",
            )
        )
    return records


class ValenciaAyudasETL(PortalAidETL):
    """Calls in tramitación on the city's portal, plus the city's calls and grants as published in BDNS."""

    portal = "valencia"
    file_stem = "spanish_public_aid_valencia"
    territory = AidTerritory.VALENCIA
    source_name = VALENCIA_BDNS_SOURCE_NAME
    attribution = BDNS_ATTRIBUTION

    def extract(self) -> list[dict[str, Any]]:
        """Read the portal's «en tramitación» list, then the city's BDNS calls (enriched) and grants."""
        html = self.get(VALENCIA_PORTAL_URL, accept="text/html").content.decode("utf-8", errors="replace")
        portal_calls = parse_valencia_portal_calls(html)
        bdns_calls = [
            record for record in (bdns_call_record(item, territory=self.territory, source_name=VALENCIA_BDNS_SOURCE_NAME) for item in portal_base.bdns_calls_page(self, vpd=VALENCIA_BDNS_VPD)) if record
        ]
        bdns_calls = portal_base.bdns_enrich_calls(self, bdns_calls, max_details=VALENCIA_MAX_DETAILS, source_name=VALENCIA_BDNS_SOURCE_NAME)
        grants = [
            record for record in (bdns_grant_record(item, territory=self.territory, source_name=VALENCIA_BDNS_SOURCE_NAME) for item in portal_base.bdns_concessions_page(self, vpd=VALENCIA_BDNS_VPD)) if record
        ]
        return portal_calls + bdns_calls + grants


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(run_portal(ValenciaAyudasETL()))
