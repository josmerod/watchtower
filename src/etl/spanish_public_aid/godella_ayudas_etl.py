"""Ajuntament de Godella — transparency portal «Subvenciones» (T-142).

Godella publishes BOTH kinds on https://www.godella.es/es/transparencia/subvenciones, a page driven
by a keyless JSON API (digitalvalue «visor presupuestario») that answers with the whole history in
one request per kind:

* ``/convocatorias/GODELLA`` — calls since 2017: the portal's own call id (``id1``, not a BDNS number:
   BDNS answers 204 for it), date, title (Spanish and Valencian), department and organ. No deadline,
  no amount and no per-call page: those are not published here.
* ``/concesiones/GODELLA`` — granted subsidies: beneficiary (``CIF NAME``, NIF masked when personal),
  amount, date, call and the official notice URL.

Reading pattern: exactly 2 requests per run. The API serves its JSON as ``text/html``; it is parsed as
JSON regardless.

Output: ``data/spanish_public_aid/output/spanish_public_aid_godella_latest.json``.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from src.etl.spanish_public_aid._portal_base import PortalAidETL, new_record, parse_spanish_amount, run_portal, stable_id
from src.models.spanish_public_aid import AidKind, AidTerritory

GODELLA_API_BASE = "https://public.digitalvalue.es/github/zity-components-m/src/apps/visor-presupuestario/api"
GODELLA_ENTIDAD = "GODELLA"
GODELLA_MAX_GRANTS = 200  # newest grants kept; the API returns all 829 since 2018 in one page
GODELLA_SOURCE_NAME = "Ajuntament de Godella · Subvenciones"
GODELLA_PORTAL_URL = "https://www.godella.es/es/transparencia/subvenciones"


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def clean_portal_url(value: Any) -> str | None:
    """Absolute http(s) URL as published; None for the portal's empty/dirty values ('', 'None', 'http:/www…')."""
    text = _text(value)
    if not text.lower().startswith(("http:/", "https:/")):
        return None
    scheme, _, rest = text.lower().partition(":/")
    return f"{scheme}://{rest.lstrip('/')}"


def parse_godella_date(value: Any) -> date | None:
    """Dates as the API mixes them: ``YYYY-MM-DD``, ``DD/MM/YYYY`` or ISO with a time part."""
    text = _text(value)
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def godella_call_record(item: dict[str, Any]) -> dict[str, Any] | None:
    """Record of one call; None without a title (nothing to show)."""
    call_id = _text(item.get("id1"))
    title = _text(item.get("Convocatoria")) or _text(item.get("ConvocatoriaLang"))
    if not call_id or not title:
        return None
    return new_record(
        id=stable_id("godella-convocatoria", call_id),
        kind=AidKind.CALL.value,
        territory=AidTerritory.GODELLA.value,
        title=title,
        source_name=GODELLA_SOURCE_NAME,
        url=GODELLA_PORTAL_URL,  # the API gives no per-call page
        registered_date=parse_godella_date(item.get("date") or item.get("Fecha")),
        organizing_body=_text(item.get("Organo")) or _text(item.get("Departamento")) or None,
        region="Godella",
    )


def godella_grant_record(item: dict[str, Any]) -> dict[str, Any] | None:
    """Record of one granted subsidy; None without a beneficiary."""
    beneficiary = _text(item.get("Beneficiario"))
    if not beneficiary:
        return None
    beneficiary_id, _, name = beneficiary.partition(" ")
    concession_date = parse_godella_date(item.get("date") or item.get("Fecha"))
    return new_record(
        id=stable_id("godella-concesion", _text(item.get("id1")) or (concession_date, beneficiary, item.get("Importe"))),
        kind=AidKind.GRANT.value,
        territory=AidTerritory.GODELLA.value,
        title=_text(item.get("Convocatoria")) or "Concesión sin convocatoria publicada",
        source_name=GODELLA_SOURCE_NAME,
        url=clean_portal_url(item.get("URL")) or GODELLA_PORTAL_URL,
        status=_text(item.get("Instrumento")).capitalize() or None,
        concession_date=concession_date,
        amount=parse_spanish_amount(item.get("Importe")),
        beneficiary=name.strip() or beneficiary,
        beneficiary_id=beneficiary_id or None,
        organizing_body=_text(item.get("Departamento")) or _text(item.get("Organo")) or None,
        region="Godella",
    )


def _sorted_newest_first(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(records, key=lambda r: r.get("registered_date") or r.get("concession_date") or date.min, reverse=True)


def parse_godella_calls(payload: Any) -> list[dict[str, Any]]:
    """Calls from the API payload (a list), newest first."""
    items = payload if isinstance(payload, list) else payload.get("data", []) if isinstance(payload, dict) else []
    return _sorted_newest_first([record for record in (godella_call_record(item) for item in items if isinstance(item, dict)) if record])


def parse_godella_grants(payload: Any, limit: int = GODELLA_MAX_GRANTS) -> list[dict[str, Any]]:
    """Grants from the API payload (a list, oldest first), newest first, at most ``limit``."""
    items = payload if isinstance(payload, list) else payload.get("data", []) if isinstance(payload, dict) else []
    records = [record for record in (godella_grant_record(item) for item in items if isinstance(item, dict)) if record]
    return _sorted_newest_first(records)[:limit]


class GodellaAyudasETL(PortalAidETL):
    """Calls and granted subsidies of the Ajuntament de Godella."""

    portal = "godella"
    file_stem = "spanish_public_aid_godella"
    territory = AidTerritory.GODELLA
    source_name = GODELLA_SOURCE_NAME

    def extract(self) -> list[dict[str, Any]]:
        """Read both lists, one request each."""
        calls = parse_godella_calls(self.get_json(f"{GODELLA_API_BASE}/convocatorias/{GODELLA_ENTIDAD}"))
        grants = parse_godella_grants(self.get_json(f"{GODELLA_API_BASE}/concesiones/{GODELLA_ENTIDAD}"))
        return calls + grants


if __name__ == "__main__":
    import logging

    logging.basicConfig(level=logging.INFO)
    raise SystemExit(run_portal(GodellaAyudasETL()))
