"""Comunitat Valenciana — the newest calls of the Generalitat, from BDNS (T-245, on ``PortalAidETL``).

The Generalitat publishes its calls in the Base de Datos Nacional de Subvenciones under ``tipoAdministracion=A``,
every region together (155,945 calls on 2026-12-01, 14% of them Valencian). BDNS has no region parameter: a call
is marked by the organ that publishes it, and the search filters organs by their internal ids (``organos``),
exactly — a region's own node covers none of the organs under it. So this ETL reads the organ tree of the
autonomous administrations once per run, takes the node of the Comunitat Valenciana and every organ under it
(126 ids on 2026-12-01 → 11,135 calls), and asks for the newest pages of those; the items keep a ``nivel2``
guard, so that a call of another region never enters the file. The detail endpoint gives the deadline, the
budget and the open flag of the newest ones, as in ``bdns_convocatorias_etl.py`` (the State's calls).

Reading pattern: the organ tree, up to ``GVA_MAX_PAGES`` pages of 50, then up to ``GVA_MAX_DETAILS`` details,
newest call first, about a second apart::

    GET /organos?vpd=GE&idAdmon=A
    GET /convocatorias/busqueda?organos=9,2086,…&order=fechaRecepcion&pageSize=50&page=N
    GET /convocatorias?numConv=<BDNS number>&vpd=GE

Reuse of BDNS data is subject to its legal notice (https://www.infosubvenciones.es/bdnstrans/GE/es/avisolegal);
the attribution it asks for is written into the file's metadata and shown by the dashboard.

Output: ``data/spanish_public_aid/output/spanish_public_aid_gva_convocatorias_latest.json``.
"""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Iterator
from typing import Any

from src.etl.spanish_public_aid import _portal_base as portal_base
from src.etl.spanish_public_aid._portal_base import BDNS_PAGE_SIZE, PortalAidETL, PortalUnavailableError
from src.exceptions.etl import ETLError
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, AidTerritory

BDNS_ORGANS_URL = f"{portal_base.BDNS_API_BASE}/organos"
GVA_ORGANS_QUERY = {"vpd": "GE", "idAdmon": "A"}  # the organ tree of the autonomous administrations
GVA_REGION_NAMES = ("COMUNITAT VALENCIANA", "COMUNIDAD VALENCIANA")  # how BDNS names the region, in either language
GVA_MAX_PAGES = 2  # → up to 100 newest calls of the region per run
GVA_MAX_DETAILS = 25  # per-call details (deadline, budget), newest first
GVA_SOURCE_NAME = "BDNS · Generalitat Valenciana"


def _normalized(value: Any) -> str:
    """Upper case, without accents, single spaces: how region names are compared."""
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")
    return " ".join(text.upper().split())


def _node_ids(node: dict[str, Any]) -> Iterator[int]:
    """The id of a node of the organ tree and of every node under it."""
    value = node.get("id")
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        try:
            yield int(value)
        except ValueError:  # an id that is not a number is no id
            pass
    for child in node.get("children") or []:
        if isinstance(child, dict):
            yield from _node_ids(child)


def gva_organ_ids(etl: PortalAidETL) -> list[int]:
    """Internal ids of the Comunitat Valenciana's node and of every organ under it, from the BDNS organ tree.

    Read again on every run so that a new organ is never missed. A tree without the region — renamed,
    renumbered, restructured — is not an empty answer but a source that cannot be read: unavailable, and the
    run fails.
    """
    data = etl.get_json(BDNS_ORGANS_URL, params=GVA_ORGANS_QUERY)
    nodes = [node for node in (data if isinstance(data, list) else []) if isinstance(node, dict)]
    region_names = {_normalized(name) for name in GVA_REGION_NAMES}
    region = next((node for node in nodes if _normalized(node.get("descripcion")) in region_names), None)
    if region is None:
        raise PortalUnavailableError(f"the BDNS organ tree of the autonomous administrations has no node named {' or '.join(GVA_REGION_NAMES)}")
    organ_ids = list(dict.fromkeys(_node_ids(region)))
    if not organ_ids:
        raise PortalUnavailableError("the node of the Comunitat Valenciana in the BDNS organ tree carries no id")
    return organ_ids


def _names_the_region(item: dict[str, Any]) -> bool:
    """Whether a list item belongs to the region: BDNS marks it in ``nivel2``.

    An item that names another region is dropped; one that names none stays, because the organs asked for
    already say the region.
    """
    level = _normalized(item.get("nivel2"))
    return not level or level in {_normalized(name) for name in GVA_REGION_NAMES}


def fetch_gva_calls(etl: PortalAidETL) -> list[dict[str, Any]]:
    """Newest calls of the Generalitat's organs from BDNS, then the deadline and budget of the newest ones."""
    organ_ids = gva_organ_ids(etl)
    items: list[dict[str, Any]] = []
    for page in range(GVA_MAX_PAGES):
        batch = portal_base.bdns_calls_page(etl, organos=organ_ids, page=page)
        items.extend(batch)
        if len(batch) < BDNS_PAGE_SIZE:
            break
    kept = [item for item in items if _names_the_region(item)]
    if len(kept) < len(items):
        etl.logger.warning("Skipped %s %s items that name another region", len(items) - len(kept), etl.portal)
    records = [record for record in (portal_base.bdns_call_record(item, territory=AidTerritory.COMUNITAT_VALENCIANA, source_name=GVA_SOURCE_NAME) for item in kept) if record]
    return portal_base.bdns_enrich_calls(etl, records, max_details=GVA_MAX_DETAILS, source_name=GVA_SOURCE_NAME)


class GvaConvocatoriasETL(PortalAidETL):
    """The newest calls of the Generalitat Valenciana, as BDNS publishes them."""

    portal = "gva-convocatorias"
    file_stem = "spanish_public_aid_gva_convocatorias"
    territory = AidTerritory.COMUNITAT_VALENCIANA
    source_name = GVA_SOURCE_NAME
    attribution = BDNS_ATTRIBUTION

    def extract(self) -> list[dict[str, Any]]:
        """Read the region's organs, their newest calls and the detail of the newest ones."""
        return fetch_gva_calls(self)


def run_gva_calls(etl: PortalAidETL) -> int:
    """Run the ETL as a script: 0 when the region's calls were read, 1 otherwise; the previous file always stays.

    A run that ends without a record is a failure, never a silent success: BDNS refused or could not be read,
    answered nothing, or the circuit breaker is open (``BaseETL.run()`` returns from that one without raising).
    """
    try:
        metrics = etl.run()
    except ETLError as exc:
        etl.logger.error("%s failed: %s", etl.portal, exc)
        return 1
    if any(error.get("type") == "CircuitBreakerOpen" for error in metrics.errors_detail):
        etl.logger.error("%s read no records: its circuit breaker is open after earlier failures; previous file kept", etl.portal)
        return 1
    if metrics.records_loaded == 0:
        etl.logger.error("%s read no records from BDNS; previous file kept", etl.portal)
        return 1
    return 0


def main() -> int:
    """Entry point of the script."""
    logging.basicConfig(level=logging.INFO)
    return run_gva_calls(GvaConvocatoriasETL())


if __name__ == "__main__":
    raise SystemExit(main())
