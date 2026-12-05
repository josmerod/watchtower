"""ETL for the LiveBench LLM leaderboard (livebench.ai).

LiveBench is a contamination-free LLM benchmark with per-category scores
(reasoning, coding, agentic coding, mathematics, data analysis, language,
instruction following) refreshed roughly every six months.

Transport note: the leaderboard data files (``table_<release>.csv`` etc.) are
served keyless, but the origin 404s plain ``requests`` clients (TLS/HTTP2
fingerprint filtering) while real browsers always succeed. The ETL therefore
renders the site in a browser and reads the leaderboard straight from the
rendered DOM. The browser is the Chromium of the image, as Playwright configures
it; the shared browserless Chrome instance (``BROWSERLESS_ENDPOINT`` env var,
as in ``src.etl.news.news_get_uneed``) comes only when that one cannot launch
(T-363). The raw CSV observed on the wire is persisted alongside the output for
provenance when available.

Output (under ``data/benchmarks/``):
- ``livebench_latest.json`` — parsed leaderboard (per-model category scores).
- ``livebench_<release>.json`` — one copy per release (``livebench_2026-11-06.json``), the
  release being refreshed roughly every six months. Until 2026-12-02 a copy was written on
  every run (``livebench_<timestamp>.json``, twelve a day, kept to the newest 30 by the
  snapshot retention); the page dates the release under the word ``RELEASE``, and the data
  folder of its ``table.csv`` says it too (T-306).
- ``livebench_scores.csv`` — raw scores CSV captured from the page load.

Failure policy: when scraping fails after retries nothing is written, the
existing files are left untouched (last-good data wins) and ``run()`` raises,
so the cycle fails instead of saying ``SUCCESS`` (until T-363 it logged a
warning and exited 0).

Runnable standalone: ``uv run python -m src.etl.benchmarks.livebench_etl``
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.utils.file_system import get_project_root
from src.utils.logging import get_logger

if TYPE_CHECKING:  # Playwright is imported when the ETL scrapes, as it always was; the names are for the type checker
    from playwright.sync_api import Browser, BrowserContext, Playwright

logger = get_logger("src.etl.benchmarks.livebench_etl")

LIVEBENCH_URL = "https://livebench.ai/"
OUTPUT_LATEST = "livebench_latest.json"
RAW_CSV_NAME = "livebench_scores.csv"
REQUEST_TIMEOUT = 90
RETRY_DELAYS: tuple[int, ...] = (5, 15)
COST_KEY = "cost_per_successful_task"
NO_DATA_MESSAGE = "No LiveBench data fetched: nothing was saved and the previous files are kept"

# JS executed in the page: grab the release shown in the header plus the rows
# of the largest table (the leaderboard). Kept as a module constant so tests
# can assert it stays in sync with the extraction contract. The page prints the
# release under the word RELEASE ("RELEASE\n2026-11-06"); until 2026-11 it said
# "Showing LiveBench-2026-06-25", which the older regex here matched (T-306).
EXTRACT_JS = """() => {
    const tables = [...document.querySelectorAll('table')];
    const t = tables.sort((a, b) => b.querySelectorAll('tr').length - a.querySelectorAll('tr').length)[0];
    if (!t) return null;
    const rows = [...t.querySelectorAll('tr')].map(tr => [...tr.querySelectorAll('td,th')].map(td => td.innerText.trim()));
    const release = document.body.innerText.match(/RELEASE\\s+(\\d{4}-\\d{2}-\\d{2})/i);
    return {release: release ? release[1] : null, rows};
}"""

# Where the page keeps the data of a release: ``https://livebench.ai/data/20261106/table.csv``.
_DATA_URL = re.compile(r"/data/(\d{4})(\d{2})(\d{2})/")


def release_from_url(url: str | None) -> str | None:
    """The release a data URL of livebench.ai names (``…/data/20261106/table.csv`` → ``2026-11-06``), or None."""
    if not url:
        return None
    match = _DATA_URL.search(url)
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}" if match else None


def get_data_dir() -> Path:
    """Return the ``data/benchmarks`` directory, creating it if needed."""
    data_dir = Path(get_project_root()) / "data" / "benchmarks"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def _norm_category(label: str) -> str:
    """Normalize a leaderboard column header into a snake_case key.

    Strips sort arrows (``▼``), newlines and spaces, e.g.
    ``"COST PER\\nSUCCESSFUL TASK"`` -> ``"cost_per_successful_task"``.
    """
    cleaned = label.replace("▼", "").replace("\n", " ").strip().lower()
    return "_".join(part for part in cleaned.split() if part)


def parse_score(value: str | None) -> float | None:
    """Best-effort parse of a score cell to float."""
    if value is None:
        return None
    try:
        return float(str(value).strip().replace(",", ""))
    except (ValueError, TypeError):
        return None


def parse_cost(value: str | None) -> float | None:
    """Parse a dollar cost cell (``"$1.439"``) to float."""
    if value is None:
        return None
    try:
        return float(str(value).strip().removeprefix("$").replace(",", ""))
    except (ValueError, TypeError):
        return None


def parse_leaderboard(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Convert the raw DOM payload into the persisted leaderboard schema.

    Args:
        payload: ``{"release": str | None, "rows": list[list[str]]}`` — the
            raw table rows scraped from the rendered page (header included).

    Returns:
        The leaderboard dict (see module docstring) or ``None`` when the
        payload has no usable rows.
    """
    rows = payload.get("rows") or []
    if len(rows) < 2:
        return None

    header = rows[0]
    # Column layout: [expander, MODEL, ...category scores..., cost]. Skip
    # leading empty/expander cells and locate the model column by header.
    model_idx = next((i for i, cell in enumerate(header) if _norm_category(cell) == "model"), 1)
    score_keys: list[tuple[int, str]] = []
    for i, cell in enumerate(header):
        if i == model_idx:
            continue
        key = _norm_category(cell)
        if key:
            score_keys.append((i, key))

    categories = [key for _, key in score_keys if key != COST_KEY]

    models: list[dict[str, Any]] = []
    for row in rows[1:]:
        if len(row) <= model_idx:
            continue
        name = row[model_idx].strip()
        if not name or name.lower() == "model":
            continue
        entry: dict[str, Any] = {"rank": len(models) + 1, "model": name}
        for idx, key in score_keys:
            value = row[idx] if idx < len(row) else None
            entry[key] = parse_cost(value) if key == COST_KEY else parse_score(value)
        if entry.get("overall") is None:
            logger.debug(f"Row without overall score skipped: {name!r}")
            continue
        models.append(entry)

    if not models:
        return None

    return {
        "source": "livebench.ai",
        "source_url": LIVEBENCH_URL,
        "release": payload.get("release"),
        "fetched_at": datetime.now(UTC).isoformat(),
        "categories": categories,
        "cost_key": COST_KEY,
        "models_count": len(models),
        "models": models,
    }


def _wait_for_table(page, timeout_s: int = 30) -> None:
    """Poll until the leaderboard table has data rows (or timeout)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            if page.evaluate("document.querySelectorAll('table tr').length") > 1:
                return
        except Exception:  # broad by design: Playwright evaluate during page load (transient failures expected)
            pass
        time.sleep(1)


def _open_browser(p: Playwright) -> tuple[Browser, BrowserContext]:
    """Launch the Chromium of the image; the remote browser only when that launch fails.

    The image's browser gets the context Playwright gives it by default: no user agent, no viewport. That is the
    configuration that loaded the page in under a second, where the remote browser (an old Chromium, 121) timed out in
    two loads of five and left one run in twenty empty with exit code 0 (T-363). The remote one comes only when
    ``BROWSERLESS_ENDPOINT`` names one, with the context it always had.

    Raises:
        Whatever Playwright raised when neither browser could be opened. The caller logs the type alone: a Playwright
            message quotes the address of the remote browser.
    """
    try:
        browser = p.chromium.launch(headless=True)
    except Exception as e:  # broad by design: Playwright launch fallback (no local Chromium on this machine)
        # The first line of Playwright's message says what is missing. It can only name an executable of this machine:
        # the launch never reaches the remote browser, whose address is what must not reach the log.
        reason = str(e).partition("\n")[0]
        named = f"{type(e).__name__}: {reason}" if reason else type(e).__name__
        endpoint = os.getenv("BROWSERLESS_ENDPOINT")
        if not endpoint:
            logger.warning(f"Could not launch the local browser ({named}). BROWSERLESS_ENDPOINT is not set: no remote browser to fall back to.")
            raise
        logger.warning(f"Could not launch the local browser ({named}). Falling back to the remote one.")
        browser = p.chromium.connect_over_cdp(endpoint)  # raises with the endpoint in its message: the caller logs the type alone
        return browser, browser.new_context(viewport={"width": 1920, "height": 1080}, user_agent=SCRAPER_DEFAULT_USER_AGENT)
    return browser, browser.new_context()


def scrape_leaderboard() -> dict[str, Any] | None:
    """Render livebench.ai in the Chromium of the image (else in the remote browser) and extract the leaderboard.

    Returns:
        ``{"release": ..., "rows": ..., "raw_csv": ...}`` on success, ``None``
        on any failure (logged with the type of the error alone, never raised).
    """
    from playwright.sync_api import sync_playwright

    raw_csv: str | None = None
    data_url: str | None = None

    def _capture_csv(response) -> None:
        """Capture the raw leaderboard CSV seen on the wire, for provenance, and the data folder it came from."""
        nonlocal raw_csv, data_url
        is_table = ("table_" in response.url and ".csv" in response.url) or ("/data/" in response.url and response.url.endswith(".csv"))
        if is_table:
            if data_url is None:
                data_url = response.url
            if raw_csv is None:
                try:
                    body = response.text()
                    if body.lstrip().startswith("model,"):
                        raw_csv = body
                except Exception:  # broad by design: Playwright response body access (best-effort provenance capture)
                    pass

    try:
        with sync_playwright() as p:
            browser, context = _open_browser(p)
            page = context.new_page()
            page.on("response", _capture_csv)
            try:
                logger.info(f"Navigating to {LIVEBENCH_URL}")
                page.goto(LIVEBENCH_URL, timeout=REQUEST_TIMEOUT * 1000, wait_until="load")
                _wait_for_table(page)
                payload = page.evaluate(EXTRACT_JS)
            finally:
                context.close()
                browser.close()
    except Exception as e:  # broad by design: Playwright scraping of external site (unpredictable page/DOM failures)
        logger.error(f"LiveBench scrape failed: {type(e).__name__}")  # the type alone: a Playwright message may quote the remote browser's address
        return None

    if not payload or not payload.get("rows"):
        logger.warning("LiveBench page rendered no leaderboard rows.")
        return None
    payload["raw_csv"] = raw_csv
    # The header did not say it: the data folder does
    if not payload.get("release"):
        payload["release"] = release_from_url(data_url)
    return payload


def fetch_livebench_data(max_retries: int = 3) -> dict[str, Any] | None:
    """Scrape the leaderboard with retries and return the parsed payload."""
    delays = (0, *RETRY_DELAYS)[:max_retries]
    for attempt, delay in enumerate(delays, start=1):
        if delay:
            logger.info(f"Retrying in {delay}s (attempt {attempt}/{max_retries})...")
            time.sleep(delay)
        payload = scrape_leaderboard()
        if payload:
            logger.info(f"Scrape succeeded on attempt {attempt}/{max_retries} (release={payload.get('release')}, rows={len(payload.get('rows', []))}).")
            return payload
        logger.warning(f"Scrape attempt {attempt}/{max_retries} returned no data.")
    return None


def _write_json(path: Path, data: dict[str, Any]) -> None:
    """Write ``data`` as pretty JSON to ``path``."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str, ensure_ascii=False)


def save_json(data: dict[str, Any], filename: str) -> Path:
    """Write ``data`` to ``data/benchmarks/<filename>`` and return the path."""
    out_path = get_data_dir() / filename
    _write_json(out_path, data)
    logger.info(f"Saved {data.get('models_count', '?')} models to {out_path}")
    return out_path


def run() -> None:
    """Scrape LiveBench and persist latest + timestamped outputs.

    Raises:
        RuntimeError: When the three attempts fetched nothing usable. Nothing is written and the previous outputs stay
            as they were (last-good wins). Until T-363 the run logged a warning and exited 0 here, and the cycle said
            ``SUCCESS``.
    """
    logger.info("Starting LiveBench leaderboard fetch...")
    payload = fetch_livebench_data()
    data = parse_leaderboard(payload) if payload else None
    if data is None:
        # Until T-363 the run returned here with exit code 0; the previous files are kept.
        logger.error(NO_DATA_MESSAGE)
        raise RuntimeError(NO_DATA_MESSAGE)

    save_json(data, OUTPUT_LATEST)
    # One copy per release; a run whose release the page did not say keeps a timestamped copy, which the snapshot retention prunes.
    release = data.get("release")
    copy_name = f"livebench_{release}.json" if release else f"livebench_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    copy_path = get_data_dir() / copy_name
    if not copy_path.exists():
        save_json(data, copy_name)

    raw_csv = payload.get("raw_csv") if payload else None
    if raw_csv:
        csv_path = get_data_dir() / RAW_CSV_NAME
        csv_path.write_text(raw_csv, encoding="utf-8")
        logger.info(f"Saved raw CSV snapshot to {csv_path}")

    logger.info(f"Done: release={data['release']}, {data['models_count']} models.")


if __name__ == "__main__":
    run()
