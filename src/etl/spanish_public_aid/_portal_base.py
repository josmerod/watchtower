"""Shared plumbing of the per-portal aid ETLs (T-142).

Each portal ETL reads what one public portal publishes — open calls («convocatorias») and
granted subsidies («concesiones») — and writes one file under
``data/spanish_public_aid/output/<file_stem>_latest.json`` shaped as
``{"metadata": {...}, "items": [PortalAidModel...]}``.

The rules every portal keeps live here, once:

* one identifying User-Agent, about a second between requests, few requests per run;
* a 4xx answer is a refusal: raised once, never retried, so the run exits 1 and the previous
  file stays as it was. A 429 is the one refusal a portal takes back: when its ``Retry-After``
  names a wait of at most a minute, the request waits that once and asks again (T-416). The
  waits of a run add up to at most ``PORTAL_WAIT_BUDGET_SECONDS``: a 429 whose wait does not
  fit in what is left is the refusal it was. Each of the two waits that are not made is said
  once before the refusal, with its seconds (T-447);
* a network failure or a 5xx gets one more attempt, then the run fails the same way;
* an empty result writes nothing (exit 0): the freshness watcher is what flags the stale file;
* one exit code for the eight portals (T-308): 0 when the portal was read, with records or without —
  an empty run fails by the streak rule of ``BaseETL`` at the third in a row, and an open circuit breaker
  skips the run, as in every ETL — and 1 when it refused, could not be read or the run failed. Until
  2026-12-02 the GVA calls failed at once on an empty answer and on an open breaker, and the other seven did not;
* every portal has its own circuit breaker, so one dead portal never silences the others;
* every portal is its own ETL for ``BaseETL`` (T-242): name ``spanish_public_aid_<portal>``, so each has its
  own run summary under ``data/spanish_public_aid_<portal>/output/`` and its own key in the metrics, while
  the records of the seven stay together under ``data/spanish_public_aid/output/``, where every reader
  opens them. The first cycle after that change creates the seven new folders;
* a record the portal dates in no way (València's «en tramitación» list) gets ``first_seen_date``, the day this
  ETL first saw it, carried over run after run (T-307): the tab and the API can order it, and a new one stands out.

BDNS (Base de Datos Nacional de Subvenciones) is the structured source behind most of these
portals — Burjassot and València publish links into it, the state portal routes to it — so the
keyless BDNS helpers are kept here too. Reuse of BDNS data is subject to its legal notice
(https://www.infosubvenciones.es/bdnstrans/GE/es/avisolegal): cite the attribution below, show
the last-update date, do not suggest endorsement.
"""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import requests
from pydantic import ValidationError

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.base import BaseETL
from src.etl.circuit_breaker import CircuitBreaker
from src.etl.previous_file import read_previous
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.models.spanish_public_aid import AidKind, AidTerritory, PortalAidModel, PortalCallStatus
from src.utils.file_system import write_json_whole
from src.utils.retry import RETRY_AFTER_MAX_SECONDS, WAIT_BUDGET_SECONDS, retry_after_seconds

# Every portal ETL shares the subpackage's data directory (sibling convention): the records of the
# seven portals live together under data/spanish_public_aid/.
AID_ETL_NAME = "spanish_public_aid"


def portal_etl_name(portal: str) -> str:
    """The ``BaseETL`` name of a portal: the aid name and the portal, spelled as the loader's key.

    A name is also a folder (``data/<name>/`` and ``data/metrics/<name>/``), so the colon of the
    circuit-breaker key is not an option here.
    """
    return f"{AID_ETL_NAME}_{portal.replace('-', '_')}"


# --- Politeness / volume knobs ---
PORTAL_USER_AGENT = SCRAPER_BRANDED_USER_AGENT
PORTAL_REQUEST_DELAY_SECONDS = 1.0
PORTAL_REQUEST_TIMEOUT_SECONDS = 30
PORTAL_ATTEMPTS = 2  # network failure or 5xx: one retry after the delay. A 4xx is never retried; a 429 that says how long to wait gets that wait and one request more.
# The rule of a wait on a 429 (T-416), by number. The two are the rule's own, which ``src/utils/retry.py`` holds since T-431: names of this module, so
# that a test can set them here, as it does, and the portals read them at every call.
PORTAL_RETRY_AFTER_MAX_SECONDS = RETRY_AFTER_MAX_SECONDS  # the longest wait made on a 429: one that asks for more is a refusal at once, neither waited nor cut to this
PORTAL_WAIT_BUDGET_SECONDS = WAIT_BUDGET_SECONDS  # the seconds of waits a run adds up to at most, across its requests: five of the longest, so a portal that keeps answering 429 holds a run five minutes

# --- BDNS (SNPSAP) public API, keyless; spec: /bdnstrans/estaticos/doc/snpsap-api.json ---
BDNS_API_BASE = "https://www.pap.hacienda.gob.es/bdnstrans/api"
BDNS_CALLS_URL = f"{BDNS_API_BASE}/convocatorias/busqueda"
BDNS_CONCESSIONS_URL = f"{BDNS_API_BASE}/concesiones/busqueda"
BDNS_DETAIL_URL = f"{BDNS_API_BASE}/convocatorias"
BDNS_ORGAN_CODE_URL = f"{BDNS_API_BASE}/organos/codigo"
# Public portal page of one convocatoria (the item URL; concessions link to their call).
BDNS_PORTAL_URL_TEMPLATE = "https://www.pap.hacienda.gob.es/bdnstrans/GE/es/bdnstrans/convocatorias/{bdns_id}"
BDNS_PAGE_SIZE = 50


def parse_bdns_date(value: Any) -> date | None:
    """Parse a BDNS date tolerantly: ISO ``yyyy-MM-dd`` in payloads, Spanish ``dd/MM/yyyy`` in queries.

    Args:
        value: Raw date value of the API.

    Returns:
        The date, or None when missing or unusable.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


class PortalRefusedError(ETLError):
    """The portal refused the request (4xx, 429 included). Not retried; the previous file is kept. Asked again only after the one wait a 429 names (T-416)."""


class PortalUnavailableError(ETLError):
    """The portal could not be reached or answered 5xx after every attempt."""


# The statuses a portal answers when it refuses an automated read: a challenge page (403) or a rate limit (429).
_REFUSED_STATUSES = (403, 429)


def _status_text(status: int) -> str:
    """What an error of the portals says of a status: the number, and that the site refuses automated reads when it is a refusal.

    The address that was asked for is left out on purpose: the message of the error reaches the log line and the record of the
    run, and an address can carry a key (T-410).
    """
    return f"HTTP {status}, the site refuses automated reads" if status in _REFUSED_STATUSES else f"HTTP {status}"


def _sleep(seconds: float) -> None:
    """Wait ``seconds``: the wait a 429 asks for. A name of the module, looked up when the call is made, so that a test doubles it and never waits (T-416)."""
    time.sleep(seconds)


def bdns_public_url(bdns_id: str | int | None) -> str | None:
    """Public BDNS page of a convocatoria, or None without a BDNS number."""
    text = str(bdns_id or "").strip()
    return BDNS_PORTAL_URL_TEMPLATE.format(bdns_id=text) if text else None


def stable_id(prefix: str, *parts: Any) -> str:
    """Deterministic id from the parts that identify a record at the portal."""
    key = "|".join("" if part is None else str(part).strip() for part in parts)
    return f"{prefix}:{hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]}"


def new_record(**fields: Any) -> dict[str, Any]:
    """A record dict with every ``PortalAidModel`` field present (None where the portal publishes nothing)."""
    record: dict[str, Any] = dict.fromkeys(PortalAidModel.model_fields)
    record.update(currency="EUR")
    record.update(fields)
    return record


def parse_spanish_amount(value: Any) -> float | None:
    """Parse amounts as Spanish portals print them (``20.000,00``, ``1.234``, ``350``); None when blank."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("€", "").replace("\xa0", "").replace(" ", "")
    if not text:
        return None
    negative = text.startswith("-")
    text = text.lstrip("+-")
    if "," in text:
        whole, _, decimals = text.rpartition(",")
        text = whole.replace(".", "") + "." + decimals
    elif "." in text and len(text.rpartition(".")[2]) == 3 and text[:-3].replace(".", "").isdigit():
        text = text.replace(".", "")  # "1.234" is one thousand two hundred thirty-four
    try:
        amount = float(text)
    except ValueError:
        return None
    return -amount if negative else amount


def sort_aids(records: list[PortalAidModel]) -> list[PortalAidModel]:
    """Calls first (newest deadline/registration first), then grants (newest concession first)."""
    order = {"convocatoria": 0, "concesion": 1}
    return sorted(records, key=lambda r: (order[r.kind.value], -(r.reference_date or date.min).toordinal()))


# The dates a portal can give a record; one of them set means the record is dated and gets no ``first_seen_date``.
PORTAL_DATES = ("registered_date", "opening_date", "deadline_date", "concession_date")


def stamp_first_seen(models: list[PortalAidModel], previous: dict[str, date], today: date) -> int:
    """Date the records the portal dates in no way by the day this ETL first saw them (T-307).

    València's «ayudas en tramitación» list publishes titles and links alone: 81 of its 181 records carried
    no date at all, so they could not be ordered and a new one looked like the rest. Each gets
    ``first_seen_date``: the day the previous file already had for its id, else ``today``. Returns how
    many were seen for the first time.

    Args:
        models: The validated records of this run.
        previous: ``first_seen_date`` of the records in the file consumers read, keyed by id.
        today: The day of this run.
    """
    first_time = 0
    for model in models:
        if any(getattr(model, field) is not None for field in PORTAL_DATES):
            continue
        seen = previous.get(model.id)
        model.first_seen_date = seen or today
        first_time += seen is None
    return first_time


class PortalAidETL(BaseETL[dict[str, Any], PortalAidModel]):
    """Base of the per-portal ETLs: polite HTTP, no retry on refusal, one output file and one ETL name per portal."""

    portal: str = ""  # short portal id; also names its circuit-breaker folder
    file_stem: str = ""  # output file stem, e.g. "spanish_public_aid_godella"
    territory: AidTerritory
    source_name: str = ""
    attribution: str | None = None
    records_dir: Path  # the shared folder of the records; output_dir is this portal's own folder of run summaries

    def __init__(self) -> None:
        super().__init__(name=portal_etl_name(self.portal), enable_checkpointing=False, max_retries=0, retry_delay=0, enable_deduplication=False)
        # The logger stays the one the base built, ``ETL.spanish_public_aid_<portal>``, the name of its timer too: a run writes
        # under one name, as every ETL does (T-447). Until 2026-12-07 it was replaced here by ``ETL.spanish_public_aid.<portal>``.
        shared_dir = Path(cast("str", self.settings.project_root)) / "data" / AID_ETL_NAME
        self.records_dir = shared_dir / "output"
        self.records_dir.mkdir(parents=True, exist_ok=True)
        # With the logger of the instance, as the breaker the base built had (T-456): this one replaces it, and writes under the same name
        self.circuit_breaker = CircuitBreaker(etl_name=f"{AID_ETL_NAME}:{self.portal}", base_path=shared_dir / "circuit_breakers" / self.portal, etl_logger=self.logger)
        self.request_delay_seconds = PORTAL_REQUEST_DELAY_SECONDS
        self._last_request_at = 0.0
        self.wait_seconds_left = PORTAL_WAIT_BUDGET_SECONDS  # the waits the run may still make (T-416): made whole where each run starts, in on_run_start
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": PORTAL_USER_AGENT, "Accept-Language": "es-ES,es;q=0.9,en;q=0.6"})

    def on_run_start(self) -> None:
        """Make the budget of the waits whole: a run waits at most ``PORTAL_WAIT_BUDGET_SECONDS``, across its requests (T-416).

        ``BaseETL.run()`` calls this where each run starts (T-448), whoever starts the run: ``run_portal``, or ``run()`` itself on an
        instance that already waited outside a run.
        """
        self.wait_seconds_left = PORTAL_WAIT_BUDGET_SECONDS

    def _purge_old_artifacts(self) -> None:
        """Purge this portal's own folder, then the shared records folder, on BaseETL's rule.

        BaseETL purges ``output_dir``, which holds this portal's run summaries only; its timestamped
        record files sit in ``records_dir`` next to the six other portals', so the same purge runs
        there (seven portals purging one folder on the same rule is what one ETL did before T-242).
        """
        super()._purge_old_artifacts()
        summaries_dir, self.output_dir = self.output_dir, self.records_dir
        try:
            super()._purge_old_artifacts()
        finally:
            self.output_dir = summaries_dir

    # --- HTTP ---

    def _wait_politely(self) -> None:
        wait = self.request_delay_seconds - (time.monotonic() - self._last_request_at)
        if wait > 0:
            time.sleep(wait)
        self._last_request_at = time.monotonic()

    def _retry_after(self, response: requests.Response, attempt: int) -> int | None:
        """The seconds a 429 asks to wait, when this attempt makes that wait (T-416): taken off what the run has left here.

        None when the 429 is the refusal it was before: it names no wait, it asks for a longer one than this reader makes, or for one the run
        has no seconds left for. The last two are said once: the refusal says the status, and would not say why no wait came.
        """
        if response.status_code != 429:
            return None
        wait = retry_after_seconds(response.headers.get("Retry-After"), datetime.now(UTC))
        if wait is None:
            return None
        if wait > PORTAL_RETRY_AFTER_MAX_SECONDS:
            # The status and both seconds, and never the address: the portal is named by the logger and the attempt by its number (T-410). The refusal
            # that follows says the status alone, and would not say why no wait came (T-447)
            self.logger.warning(
                "Attempt %s/%s got HTTP 429: not waiting the %s s the portal asks, longer than the %s s this reader waits at most", attempt, PORTAL_ATTEMPTS, wait, PORTAL_RETRY_AFTER_MAX_SECONDS
            )
            return None
        if wait > self.wait_seconds_left:
            # The status and the seconds, and never the address: the portal is named by the logger and the attempt by its number (T-410)
            self.logger.warning(
                "Attempt %s/%s got HTTP 429: not waiting the %s s the portal asks, %s s left of the %s s of waits a run makes", attempt, PORTAL_ATTEMPTS, wait, self.wait_seconds_left, PORTAL_WAIT_BUDGET_SECONDS
            )
            return None
        self.wait_seconds_left -= wait
        return wait

    def get(self, url: str, *, params: dict[str, Any] | None = None, accept: str | None = None) -> requests.Response:
        """GET one page: one attempt more on network/5xx trouble, none on a 4xx refusal.

        A 429 is the one refusal the portal takes back (T-416): when its ``Retry-After`` names a wait of at most
        ``PORTAL_RETRY_AFTER_MAX_SECONDS``, and the run has that long left of ``PORTAL_WAIT_BUDGET_SECONDS``, the request waits what
        it says once and asks again. Whatever comes then is an answer: a second 429, like a 429 without the header, with a longer
        wait or with one the run has no seconds left for, is the refusal it was before.

        The errors raised say the status, or the class of the error of the request, and never the address. A log line and the
        record of the run say of them what ``error_text`` gives, which refuses a message that names an address: built with
        it, they could say their class alone, and the status went with the address (T-410). The portal is named by its logger.
        """
        headers = {"Accept": accept} if accept else {}
        failure: str = "no answer"  # what the last attempt said
        waited = False  # the one wait a 429 that says how long gets, in this call
        for attempt in range(1, PORTAL_ATTEMPTS + 1):
            self._wait_politely()
            try:
                response = self.session.get(url, params=params, headers=headers, timeout=PORTAL_REQUEST_TIMEOUT_SECONDS)
                wait = None if waited else self._retry_after(response, attempt)
                if wait is not None:
                    # The status and the seconds, and never the address: the portal is named by the logger and the attempt by its number (T-410)
                    self.logger.warning("Attempt %s/%s got HTTP 429: waiting %s s as the portal asks, then asking once more", attempt, PORTAL_ATTEMPTS, wait)
                    _sleep(wait)
                    waited = True
                    self._wait_politely()
                    response = self.session.get(url, params=params, headers=headers, timeout=PORTAL_REQUEST_TIMEOUT_SECONDS)
            except (requests.ConnectionError, requests.Timeout) as exc:
                # The portal is named by the logger and the attempt by its number: never the address nor the message, which names it too (T-410)
                failure = error_text(exc)
                self.logger.warning("Attempt %s/%s failed: %s", attempt, PORTAL_ATTEMPTS, failure)
                continue
            if 400 <= response.status_code < 500:
                raise PortalRefusedError(_status_text(response.status_code))
            if response.status_code >= 500:
                failure = _status_text(response.status_code)
                self.logger.warning("Attempt %s/%s got HTTP %s", attempt, PORTAL_ATTEMPTS, response.status_code)
                continue
            return response
        raise PortalUnavailableError(f"unreachable after {PORTAL_ATTEMPTS} attempts: {failure}")

    def get_json(self, url: str, *, params: dict[str, Any] | None = None) -> Any:
        """GET a JSON document. "No Content" (204) is None; anything else that is not JSON is unavailable."""
        response = self.get(url, params=params, accept="application/json, */*;q=0.8")
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            # Raised from None: the error of the JSON reader is one of requests, and an error raised over a request error gives its class alone
            # to error_text. The reader's message stays under no line nor frame (T-410)
            raise PortalUnavailableError("did not return JSON") from None

    # --- Pipeline ---

    def transform(self, data: list[dict[str, Any]]) -> list[PortalAidModel]:
        """Validate the extracted dicts, drop invalid ones and duplicates, date the undated ones, sort for display."""
        models: list[PortalAidModel] = []
        seen: set[str] = set()
        invalid = 0
        for raw in data:
            try:
                model = PortalAidModel.model_validate(raw)
            except ValidationError:
                invalid += 1
                continue
            if model.id in seen:
                continue
            seen.add(model.id)
            models.append(model)
        if invalid:
            self.logger.warning("Skipped %s invalid %s records", invalid, self.portal)
        first_time = stamp_first_seen(models, self._previous_first_seen(), datetime.now(UTC).date())
        if first_time:
            self.logger.info("%s %s records seen for the first time", first_time, self.portal)
        return sort_aids(models)

    def _previous_first_seen(self) -> dict[str, date]:
        """``first_seen_date`` of the records in the file consumers read, keyed by id; empty before the first run.

        A file that is there and cannot be read whole ends the reading with ``ETLError`` (T-496): the run writes that
        file again, and an aid taken as never seen before would be dated as first seen today, for good. Only the shape
        the ETL writes is read, its records under ``items``. One line at ERROR names the file and says how it could not
        be read. Until 2026-12-09 such a file gave an empty map, silently.

        Raises:
            ETLError: The file is there and cannot be read whole.
        """
        payload = read_previous(self.latest_file, what="file of records", shape=dict, each=dict, under="items", logger=self.logger, etl_name=self.name, phase="transform")
        if payload is None:
            return {}
        seen: dict[str, date] = {}
        for item in payload["items"]:
            day = parse_bdns_date(item.get("first_seen_date")) if item.get("id") else None
            if day:
                seen[str(item["id"])] = day
        return seen

    @property
    def latest_file(self) -> Path:
        """The file consumers read."""
        return self.records_dir / f"{self.file_stem}_latest.json"

    def build_metadata(self, records: list[PortalAidModel]) -> dict[str, Any]:
        """Metadata block written next to the items."""
        return {
            "component": self.file_stem,
            "portal": self.portal,
            "territory": self.territory.value,
            "source_name": self.source_name,
            "generated_at": datetime.now(UTC).isoformat(),
            "counts": {kind.value: sum(1 for r in records if r.kind is kind) for kind in AidKind},
            "attribution": self.attribution,
        }

    def load(self, data: list[PortalAidModel]) -> None:
        """Write the timestamped and latest files; an empty run leaves the previous files alone."""
        if not data:
            self.logger.info("No %s records to load; previous file kept", self.portal)
            return
        payload = {"metadata": self.build_metadata(data), "items": [model.model_dump(mode="json") for model in data]}
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        for target in (self.records_dir / f"{self.file_stem}_{timestamp}.json", self.latest_file):
            write_json_whole(target, payload)
        self.logger.info("Saved %s %s records to %s", len(data), self.portal, self.latest_file)


def run_portal(etl: PortalAidETL) -> int:
    """Run one portal ETL as a script, under the convention of the eight portals (T-308).

    0 when the portal was read, with records or without: an empty run keeps the previous file and fails by itself
    at the third in a row (the streak rule of ``BaseETL``), and an open circuit breaker skips the run. 1 when the
    portal refused, could not be read, or the run failed any other way.

    The budget of the waits is made whole by the class itself, in ``on_run_start``, which ``BaseETL.run()`` calls first
    (T-416, T-448). Until 2026-12-07 it was made whole here: ``run()`` had no step a class built on it could take at
    its start, and such a class defines no ``run`` of its own (T-359).
    """
    try:
        etl.run()
    except ETLError as exc:
        # What error_text says of the error: the class with its HTTP status. The message of a portal error names the address that was asked for (T-410)
        etl.logger.error("%s failed: %s", etl.portal, error_text(exc))
        return 1
    return 0


# --- BDNS helpers (keyless public API) ---


def bdns_page_params(
    *, page: int = 0, page_size: int = BDNS_PAGE_SIZE, vpd: str | None = None, tipo_administracion: str | None = None, organos: list[int] | None = None, order: str = "fechaRecepcion"
) -> dict[str, Any]:
    """Query parameters of a BDNS search page, newest first."""
    params: dict[str, Any] = {"page": page, "pageSize": page_size, "order": order, "direccion": "desc"}  # codespell:ignore direccion
    if vpd:
        params["vpd"] = vpd
    if tipo_administracion:
        params["tipoAdministracion"] = tipo_administracion
    if organos:
        params["organos"] = ",".join(str(o) for o in organos)
    return params


def bdns_organ_ids(etl: PortalAidETL, codigo: str) -> tuple[str, list[int]]:
    """Administration type ('L' local, 'A' autonomous…) and internal BDNS ids of an organ, from the code the portal publishes (e.g. ``L01460787``)."""
    data = etl.get_json(BDNS_ORGAN_CODE_URL, params={"codigo": codigo})
    ids = data.get("ids") if isinstance(data, dict) else None
    if not isinstance(ids, list) or not ids:
        raise PortalUnavailableError(f"BDNS knows no organ with code {codigo}")
    return str(data.get("tipoAdmon") or ""), [int(i) for i in ids]


def bdns_calls_page(etl: PortalAidETL, **filters: Any) -> list[dict[str, Any]]:
    """One page of BDNS convocatorias (list items)."""
    data = etl.get_json(BDNS_CALLS_URL, params=bdns_page_params(**filters))
    return [item for item in (data.get("content") or []) if isinstance(item, dict)] if isinstance(data, dict) else []


def bdns_concessions_page(etl: PortalAidETL, **filters: Any) -> list[dict[str, Any]]:
    """One page of BDNS concesiones (list items), newest concession first."""
    filters.setdefault("order", "fechaConcesion")
    data = etl.get_json(BDNS_CONCESSIONS_URL, params=bdns_page_params(**filters))
    return [item for item in (data.get("content") or []) if isinstance(item, dict)] if isinstance(data, dict) else []


def bdns_call_detail(etl: PortalAidETL, num_conv: str | int) -> dict[str, Any]:
    """Detail of one convocatoria (deadline, budget, open flag, regiones); {} when BDNS has none."""
    data = etl.get_json(BDNS_DETAIL_URL, params={"numConv": num_conv, "vpd": "GE"})
    return data if isinstance(data, dict) else {}  # BDNS answers 204 when it has no detail


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _as_float(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def bdns_call_status(deadline: date | None, opening: date | None, open_ended: bool | None, today: date) -> tuple[str | None, bool | None]:
    """(status, open_for_applications) of a BDNS call as far as BDNS publishes it.

    BDNS's ``abierto`` is not "open now": it is true for calls with no closing date (convenios,
    nominative subsidies — «solicitable indefinidamente»), and false for ordinary calls whose
    deadline is still ahead. Whether a call can be applied for is read from the dates: within the
    application period, or open-ended. A call whose period has not started yet is «Próxima», not
    «Cerrada» (T-305). Nothing published → (None, None), never a guess.
    """
    if deadline is not None:
        if deadline < today:
            return PortalCallStatus.CLOSED.value, False
        if opening is not None and opening > today:
            return PortalCallStatus.UPCOMING.value, False
        return PortalCallStatus.OPEN.value, True
    if open_ended:
        return PortalCallStatus.OPEN_ENDED.value, True
    return None, None


def bdns_call_record(item: dict[str, Any], *, territory: AidTerritory, source_name: str, detail: dict[str, Any] | None = None, url: str | None = None, today: date | None = None) -> dict[str, Any] | None:
    """Portal record of one BDNS convocatoria; None without a title or a BDNS number."""
    detail = detail or {}
    bdns_id = _text(detail.get("codigoBDNS") or item.get("numeroConvocatoria"))
    title = _text(detail.get("descripcion") or item.get("descripcion"))
    if not bdns_id or not title:
        return None
    raw_organo = detail.get("organo")
    organo: dict[str, Any] = raw_organo if isinstance(raw_organo, dict) else {}
    regiones = [_text(r.get("descripcion")) for r in (detail.get("regiones") or []) if isinstance(r, dict) and r.get("descripcion")]
    open_flag = detail.get("abierto")
    open_ended = open_flag if isinstance(open_flag, bool) else None
    deadline = parse_bdns_date(detail.get("fechaFinSolicitud"))
    opening = parse_bdns_date(detail.get("fechaInicioSolicitud"))
    status, is_open = bdns_call_status(deadline, opening, open_ended, today or date.today())
    return new_record(
        id=stable_id("bdns-convocatoria", bdns_id),
        kind=AidKind.CALL.value,
        territory=territory.value,
        title=title,
        source_name=source_name,
        url=url or bdns_public_url(bdns_id),
        bdns_id=bdns_id,
        status=status,
        open_for_applications=is_open,
        open_ended=open_ended,
        registered_date=parse_bdns_date(detail.get("fechaRecepcion") or item.get("fechaRecepcion")),
        opening_date=opening,
        deadline_date=deadline,
        amount=_as_float(detail.get("presupuestoTotal")),
        organizing_body=_text(organo.get("nivel3") or item.get("nivel3") or organo.get("nivel2") or item.get("nivel2")) or None,
        region="; ".join(regiones) or _text(item.get("nivel2")) or None,
        summary=_text(detail.get("descripcionFinalidad")) or None,
    )


def bdns_grant_record(item: dict[str, Any], *, territory: AidTerritory, source_name: str) -> dict[str, Any] | None:
    """Portal record of one BDNS concesión; None without a beneficiary or an amount."""
    beneficiary = _text(item.get("beneficiario"))
    if not beneficiary:
        return None
    beneficiary_id, _, name = beneficiary.partition(" ")
    amount = _as_float(item.get("importe"))
    if amount is None:
        amount = parse_spanish_amount(item.get("importe"))
    bdns_id = _text(item.get("numeroConvocatoria"))
    return new_record(
        id=stable_id("bdns-concesion", item.get("codConcesion") or f"{bdns_id}-{beneficiary}-{item.get('fechaConcesion')}"),
        kind=AidKind.GRANT.value,
        territory=territory.value,
        title=_text(item.get("convocatoria")) or "Concesión sin convocatoria publicada",
        source_name=source_name,
        url=bdns_public_url(bdns_id),
        bdns_id=bdns_id or None,
        status=_text(item.get("instrumento")).capitalize() or None,
        concession_date=parse_bdns_date(item.get("fechaConcesion")),
        amount=amount,
        beneficiary=name.strip() or beneficiary,
        beneficiary_id=beneficiary_id or None,
        organizing_body=_text(item.get("nivel3")) or _text(item.get("nivel2")) or None,
        region=_text(item.get("nivel2")) or None,
    )


def bdns_enrich_calls(etl: PortalAidETL, records: list[dict[str, Any]], *, max_details: int, source_name: str, today: date | None = None) -> list[dict[str, Any]]:
    """Fill deadline, budget and open flag of the newest calls from the BDNS detail endpoint.

    Only calls that carry a BDNS number and no deadline/open flag yet are looked up, newest first,
    up to ``max_details`` requests. ``today`` is the day the status of a filled call is read against;
    the current one by default.
    """
    filled = 0
    for record in records:
        bdns_id = record.get("bdns_id")
        needs_detail = record.get("deadline_date") is None and record.get("open_for_applications") is None
        if record.get("kind") != AidKind.CALL.value or not bdns_id or not needs_detail or filled >= max_details:
            continue
        detail = bdns_call_detail(etl, bdns_id)
        filled += 1
        if not detail:
            continue
        merged = bdns_call_record(
            {"numeroConvocatoria": bdns_id, "descripcion": record.get("title"), "fechaRecepcion": record.get("registered_date"), "nivel3": record.get("organizing_body")},
            territory=AidTerritory(record["territory"]),
            source_name=source_name,
            detail=detail,
            url=record.get("url"),
            today=today,
        )
        if merged:
            for key in ("title", "status", "open_for_applications", "open_ended", "registered_date", "opening_date", "deadline_date", "amount", "organizing_body", "region", "summary"):
                if merged.get(key) is not None:
                    record[key] = merged[key]
    return records
