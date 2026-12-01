"""LABORA — «Ayudas fomento del empleo» of the Servei Valencià d'Ocupació i Formació (T-142).

LABORA (https://labora.gva.es) publishes ONE kind: its calls for employment aids (hiring incentives,
aid for self-employed workers, …), one page per year —
``/es/empreses/busque-ajudes-subvencions/ajudes-foment-de-l-ocupacio-<year>`` — where every aid is an
entry with its title, a status line as published («Plazo de solicitud ABIERTO desde…», «Plazo
CERRADO») and the link to its official page. It publishes no granted subsidies; the Generalitat's are
read from GVA Oberta (``gva_subvenciones_etl.py``).

Reading pattern: 3 requests per run — last year's page, the current one's and the next one's (LABORA opens the
next year's page before the year starts; it may still be empty, and last year's page is where the former
multi-source ETL read from, so nothing it listed disappears here).

Until T-142 this module ran six sources (BDNS, GVA, DOGV, València, Burjassot, LABORA) and fetched up
to 100 LABORA detail pages per run. The five other sources are now read by the per-portal ETLs of this
package, from each portal's structured data; this module keeps only LABORA, the source no other portal
covers. It keeps this path because ``run_all_etl_orchestrator.py`` lists it there in ``ETL_SCRIPTS``.

Output: ``data/spanish_public_aid/output/spanish_public_aid_labora_latest.json``.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from src.etl.spanish_public_aid import _portal_base as portal_base
from src.etl.spanish_public_aid._portal_base import PortalAidETL, new_record, run_portal, stable_id
from src.models.spanish_public_aid import AidKind, AidTerritory

LABORA_YEAR_URL = "https://labora.gva.es/es/empreses/busque-ajudes-subvencions/ajudes-foment-de-l-ocupacio-{year}"
LABORA_SOURCE_NAME = "LABORA · Ayudas fomento del empleo"
LABORA_ORGANIZING_BODY = "LABORA · Generalitat Valenciana"


def labora_year_urls(today: date) -> list[str]:
    """URLs of last year's page, the current one's and the next one's."""
    return [LABORA_YEAR_URL.format(year=year) for year in (today.year - 1, today.year, today.year + 1)]


def clean_liferay_url(href: str) -> str:
    """Asset URL without Liferay's portlet parameters (the content path answers on its own)."""
    parts = urlsplit(urljoin(LABORA_YEAR_URL.format(year=2026), href))
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def parse_labora_page(html: str) -> list[dict[str, Any]]:
    """Calls of one year page: one record per ``div.asset-abstract`` entry."""
    soup = BeautifulSoup(html, "html.parser")
    records: list[dict[str, Any]] = []
    for entry in soup.select("div.asset-abstract"):
        link = entry.select_one("h3.asset-title a[href]")
        title = link.get_text(" ", strip=True) if link else ""
        if not link or not title:
            continue
        summary = entry.select_one("div.asset-summary")
        status_text = re.sub(r"\s+", " ", summary.get_text(" ", strip=True) if summary else "").strip() or None
        status_upper = (status_text or "").upper()
        url = clean_liferay_url(str(link["href"]))
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        records.append(
            new_record(
                id=stable_id("labora-convocatoria", slug),
                kind=AidKind.CALL.value,
                territory=AidTerritory.COMUNITAT_VALENCIANA.value,
                title=title,
                source_name=LABORA_SOURCE_NAME,
                url=url,
                status=status_text,
                open_for_applications=True if "ABIERT" in status_upper else False if "CERRAD" in status_upper else None,
                organizing_body=LABORA_ORGANIZING_BODY,
                region="Comunitat Valenciana",
            )
        )
    return records


class LaboraAidsETL(PortalAidETL):
    """Calls published by LABORA for last year, the current year and the next one."""

    portal = "labora"
    file_stem = "spanish_public_aid_labora"
    territory = AidTerritory.COMUNITAT_VALENCIANA
    source_name = LABORA_SOURCE_NAME

    def __init__(self) -> None:
        super().__init__()
        # Kept from the former multi-source ETL: the shared settings block still exists.
        self.config = self.settings.spanish_public_aid
        self.request_delay_seconds = float(getattr(self.config, "request_delay_seconds", self.request_delay_seconds))

    def extract(self) -> list[dict[str, Any]]:
        """Read last year's page, the current one's and the next one's."""
        records: list[dict[str, Any]] = []
        for url in labora_year_urls(date.today()):
            records.extend(parse_labora_page(self.get(url, accept="text/html").content.decode("utf-8", errors="replace")))
        return records


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(run_portal(LaboraAidsETL()))
