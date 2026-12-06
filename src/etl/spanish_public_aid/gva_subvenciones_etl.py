"""GVA Oberta — «Buscador de subvenciones concedidas» of the Generalitat (T-216).

GVA Oberta (https://gvaoberta.gva.es) publishes ONE kind: subsidies **granted** by the Generalitat
(concessions since 2015 for legal persons, since 2016 for individuals), fed by the Intervención
General. Each grant carries its concession date, beneficiary (CIF, or NIF masked as ``***4567**``),
granted and paid amount, granting body and call. It publishes no open calls: the Generalitat's calls
are in BDNS under ``tipoAdministracion=A`` (every region together), which no ETL of this package reads.

Reading pattern — one request per run. The search page's CSV export returns the whole window with 25
columns (more than the 18 its help documents), so no pagination is needed::

    GET https://gvaoberta.gva.es/es/buscador-de-subvencions
        ?p_p_id=subvenciones_WAR_subvencionesportlet&p_p_lifecycle=2&p_p_state=normal&p_p_mode=view
        &_subvenciones_WAR_subvencionesportlet_accion=csv
        &_subvenciones_WAR_subvencionesportlet_params={"fechaInicio":"YYYY-MM-DD","fechaFinal":"YYYY-MM-DD"}

``fechaInicio``/``fechaFinal`` bound the *concession* date, both inclusive (the form defaults to the
last month). The HTML results page shows 20 cards per page and refuses windows it deems too large;
it is read only as a fallback, for its first page. Data lags: the update date sits next to the
«Buscar» button (28/11/2026 when this was written), so the last days are usually still empty.

Output: ``data/spanish_public_aid/output/spanish_public_aid_comunidad_valenciana_latest.json``.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from bs4 import BeautifulSoup

from src.etl.spanish_public_aid import _portal_base as portal_base
from src.etl.spanish_public_aid._portal_base import PortalAidETL, PortalUnavailableError, new_record, parse_spanish_amount, run_portal, stable_id
from src.exceptions.base import error_text
from src.models.spanish_public_aid import AidKind, AidTerritory

GVA_SEARCH_URL = "https://gvaoberta.gva.es/es/buscador-de-subvencions"
GVA_PORTLET = "subvenciones_WAR_subvencionesportlet"
GVA_PORTLET_NS = f"_{GVA_PORTLET}"  # Liferay namespace of the portlet's own parameters
GVA_LOOKBACK_DAYS = 45  # concessions are published about a month late: a shorter window is often empty
GVA_MAX_GRANTS = 1000  # newest rows kept (the export of the window can carry ~2.000)
GVA_SOURCE_NAME = "GVA Oberta · Subvenciones concedidas"

_RESULTADOS_ID = f"{GVA_PORTLET_NS}_resultados"
_PLACEHOLDERS = {"", "n/a", "na", "-"}


def _clean(value: Any) -> str | None:
    """Portal text without the 'N/A' placeholders it uses for empty cells."""
    text = str(value or "").strip()
    return text if text.lower() not in _PLACEHOLDERS else None


def parse_gva_date(value: Any) -> date | None:
    """Dates as GVA Oberta prints them: ``2026-10-09`` (CSV) or ``09/10/2026`` (HTML)."""
    text = _clean(value)
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def gva_search_url(**filters: str) -> str:
    """URL of the search page; the portlet reads its filters as plain query parameters."""
    query = {key: value for key, value in filters.items() if value}
    return f"{GVA_SEARCH_URL}?{urlencode(query)}" if query else GVA_SEARCH_URL


def gva_export_url(start: date, end: date) -> str:
    """URL of the CSV export for a concession-date window."""
    params = {
        "p_p_id": GVA_PORTLET,
        "p_p_lifecycle": "2",
        "p_p_state": "normal",
        "p_p_mode": "view",
        "p_p_cacheability": "cacheLevelPage",
        f"{GVA_PORTLET_NS}_accion": "csv",
        f"{GVA_PORTLET_NS}_params": json.dumps({"fechaInicio": start.isoformat(), "fechaFinal": end.isoformat()}, separators=(",", ":")),
    }
    return f"{GVA_SEARCH_URL}?{urlencode(params)}"


def gva_grant_record(cells: dict[str, str]) -> dict[str, Any] | None:
    """Record of one granted subsidy from a CSV row keyed by its header (lower case)."""
    concession_date = parse_gva_date(cells.get("fecha de concesion"))
    beneficiary = _clean(cells.get("beneficiario"))
    if concession_date is None and not beneficiary:
        return None
    nif = _clean(cells.get("nif"))
    bdns = _clean(cells.get("bdns"))
    concedente = " — ".join(part for part in (_clean(cells.get("nombre-de-concedente")), _clean(cells.get("codigo del concedente"))) if part)
    return new_record(
        id=stable_id("gva-oberta", concession_date, nif, bdns, cells.get("importe concedido"), cells.get("convocatoria")),
        kind=AidKind.GRANT.value,
        territory=AidTerritory.COMUNITAT_VALENCIANA.value,
        title=_clean(cells.get("convocatoria")) or _clean(cells.get("base-reguladora")) or "Concesión sin título publicado",
        source_name=GVA_SOURCE_NAME,
        url=gva_search_url(bdns=bdns or "", nif=nif or "") if (bdns or nif) else GVA_SEARCH_URL,
        bdns_id=bdns,
        status=_clean(cells.get("forma de concesion")),
        concession_date=concession_date,
        amount=parse_spanish_amount(cells.get("importe concedido")),
        amount_paid=parse_spanish_amount(cells.get("importe-pagado")),
        beneficiary=beneficiary,
        beneficiary_id=nif,
        organizing_body=concedente or None,
        region=", ".join(part for part in (_clean(cells.get("municipio")), _clean(cells.get("provincia"))) if part) or None,
        summary=_clean(cells.get("finalidad")),
    )


def parse_gva_export(text: str) -> list[dict[str, Any]]:
    """Records from the CSV export: ``;``-separated, every cell quoted, UTF-8 with BOM."""
    rows = [row for row in csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=";") if row]
    if not rows:
        return []
    header = [cell.strip().lower() for cell in rows[0]]
    records = []
    for row in rows[1:]:
        cells = dict(zip(header, row[: len(header)] + [""] * (len(header) - len(row)), strict=True))
        record = gva_grant_record(cells)
        if record:
            records.append(record)
    return records


def parse_gva_search_html(html: str) -> list[dict[str, Any]]:
    """Records from the results page (`.cards-container` cards), as far as the cards publish them."""
    soup = BeautifulSoup(html, "html.parser")
    container = soup.find(id=_RESULTADOS_ID)
    if container is None:
        return []
    records: list[dict[str, Any]] = []
    for card in container.select(".cards-container"):
        link = card.select_one("a.title[href]")
        fields: dict[str, str] = {}
        for info in card.select(".extra-info"):
            label = info.find(class_="medium")
            if label is None:
                continue
            fields[label.get_text(" ", strip=True).lower()] = info.get_text(" ", strip=True)[len(label.get_text(" ", strip=True)) :].lstrip(" :").strip()
        if link is None:
            continue
        detail_id = parse_qs(urlparse(str(link["href"])).query).get("verDetalle", [None])[0]
        beneficiary = fields.get("nombre del beneficiario") or None
        concession_date = parse_gva_date(fields.get("fecha de la concesión"))
        amount_text = fields.get("importe", "")
        first_line = card.select_one(".extra-info")
        records.append(
            new_record(
                id=stable_id("gva-oberta", detail_id or link.get_text(" ", strip=True)),
                kind=AidKind.GRANT.value,
                territory=AidTerritory.COMUNITAT_VALENCIANA.value,
                title=link.get_text(" ", strip=True) or "Concesión sin título publicado",
                source_name=GVA_SOURCE_NAME,
                url=gva_search_url(verDetalle=detail_id) if detail_id else GVA_SEARCH_URL,
                bdns_id=None,
                status=None,
                concession_date=concession_date,
                amount=parse_spanish_amount(amount_text),
                beneficiary=beneficiary,
                organizing_body=first_line.get_text(" ", strip=True) if first_line is not None and not first_line.find(class_="medium") else None,
            )
        )
    return records


class GvaSubvencionesETL(PortalAidETL):
    """Grants of the Generalitat for the last ``GVA_LOOKBACK_DAYS`` days, from GVA Oberta."""

    portal = "gva-oberta"
    file_stem = "spanish_public_aid_comunidad_valenciana"
    territory = AidTerritory.COMUNITAT_VALENCIANA
    source_name = GVA_SOURCE_NAME

    def extract(self) -> list[dict[str, Any]]:
        """Read the CSV export of the window; fall back to the first results page when it is unavailable."""
        end = date.today()
        start = end - timedelta(days=GVA_LOOKBACK_DAYS)
        try:
            response = self.get(gva_export_url(start, end), accept="text/csv, text/plain, */*;q=0.8")
            records = parse_gva_export(response.content.decode("utf-8-sig", errors="replace"))[:GVA_MAX_GRANTS]
            if records:
                return records
            self.logger.warning("GVA Oberta export returned no rows for %s..%s; reading the results page", start, end)
        except PortalUnavailableError as exc:
            # The class of the error and its status: the portal is named by the line itself (T-410)
            self.logger.warning("GVA Oberta export unavailable (%s); reading the results page", error_text(exc))
        html = self.get(gva_search_url(fechaInicio=start.isoformat(), fechaFinal=end.isoformat()), accept="text/html").content.decode("utf-8", errors="replace")
        return parse_gva_search_html(html)


if __name__ == "__main__":
    import logging

    logging.basicConfig(level=logging.INFO)
    raise SystemExit(run_portal(GvaSubvencionesETL()))
