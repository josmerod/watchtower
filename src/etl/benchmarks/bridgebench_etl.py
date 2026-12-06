"""BridgeBench (bridgebench.ai): the leaderboard of V3, in the shape the Benchmarks tab reads (T-047).

What the site offers today (2026-12-01): ``https://www.bridgebench.ai/leaderboard`` rates 30 models on nine
axes (Reasoning, Front End, Back End, One Shot, Security, Trust, Efficiency, Speed, Cost) with an overall
rating of 0-1000, the API price and the context window. The rows are server-rendered in the first answer, one
``<li data-elo>`` per model: there is no ``<table>`` and no data XHR. The arena Elo table
(``/arena/leaderboard``) and the per-category pages of V2 (``/overall``, ``/security``...) redirect to the
home page, which is why the previous revision of this ETL read nothing for weeks.

So the ETL reads the page with one plain GET (measured: 0.8-1.3 s, 934 KB, about 136 KB gzip). Only when that
answer holds no row (a client-rendered revision, a challenge page) it renders the page once through
browserless (``BROWSERLESS_ENDPOINT``, read as LiveBench and Uneed read it) and parses that (measured through
a CDP Chromium: 1.3 s to the rows; the page keeps loading assets for about a minute after, which the ETL does
not wait for). Either way one parser reads the markup, and the files are dated with a ``generated_at``:

- ``data/benchmarks/bridgebench_overall.json``: every model with its overall rating, its nine ratings, vendor,
  price and context, in the order of the page (the tab's Overall);
- ``data/benchmarks/bridgebench_security.json`` and ``data/benchmarks/bridgebench_reasoning.json``:
  ``{rank, model, score}`` ranked by that axis, the two category files of the tab the site still has data for.

A run that ends without a model is a failure, never a silent success: it exits 1 with a line that says why,
and the last good files stay. A 4xx is a refusal and is not retried; a site that cannot be reached is not
rendered either, a browser would not help. ``--render-only`` skips the plain GET: it proves the render path
where browserless runs.

Runnable standalone: ``uv run python -m src.etl.benchmarks.bridgebench_etl``.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup, NavigableString, Tag
from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.exceptions.base import error_text
from src.utils.file_system import get_project_root, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.benchmarks.bridgebench_etl")

BASE_URL = "https://www.bridgebench.ai"
LEADERBOARD_URL = f"{BASE_URL}/leaderboard"
SOURCE = "bridgebench.ai/leaderboard"
HEADERS = {
    "User-Agent": SCRAPER_BRANDED_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en",
}
REQUEST_TIMEOUT = 90  # seconds: the one GET, and the one navigation of a render
ROWS_TIMEOUT_SECONDS = 30  # a render: how long the rows may take to appear in the DOM
ROW_SELECTOR = "li[data-elo]"
COUNT_ROWS_JS = f"document.querySelectorAll('{ROW_SELECTOR}').length"
AXES: tuple[str, ...] = ("reasoning", "frontend", "backend", "one_shot", "security", "trustworthiness", "efficiency", "speed", "cost")
AXIS_LABELS: dict[str, str] = {
    "Reasoning": "reasoning",
    "Front End": "frontend",
    "Back End": "backend",
    "One Shot": "one_shot",
    "Security": "security",
    "Trust": "trustworthiness",
    "Efficiency": "efficiency",
    "Speed": "speed",
    "Cost": "cost",
}
CATEGORY_FILES: tuple[str, ...] = ("security", "reasoning")  # the category files written, each ranked by its axis
FILE_NAMES: dict[str, str] = {"overall": "bridgebench_overall.json", **{axis: f"bridgebench_{axis}.json" for axis in CATEGORY_FILES}}
_RATING = re.compile(r"^(.+?)\s+(\d+)$")


class BridgeBenchError(Exception):
    """The page could not be read; the message says why (logged by ``run()``, which then exits 1)."""


def get_data_dir() -> Path:
    """The ``data/benchmarks`` directory of the project, created if needed."""
    data_dir = Path(get_project_root()) / "data" / "benchmarks"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def fetch_leaderboard_html() -> str:
    """The leaderboard page as the server sends it: one GET, a User-Agent that names the tool.

    Raises:
        BridgeBenchError: a 4xx (a refusal: not retried), a 5xx, or no answer at all.
    """
    logger.info("GET %s", LEADERBOARD_URL)
    started = time.monotonic()
    try:
        response = requests.get(LEADERBOARD_URL, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        raise BridgeBenchError(f"page could not be read ({error_text(exc)})") from exc
    if 400 <= response.status_code < 500:
        raise BridgeBenchError(f"page answered HTTP {response.status_code}, a refusal that is not retried")
    if response.status_code != 200:
        raise BridgeBenchError(f"page could not be read: HTTP {response.status_code}")
    logger.info("HTTP %s, %s bytes, %.1f s", response.status_code, f"{len(response.content):,}", time.monotonic() - started)
    return response.text


def wait_for_rows(page: Page, timeout_s: float = ROWS_TIMEOUT_SECONDS) -> bool:
    """Poll the DOM once a second until it holds a leaderboard row; whether it does within ``timeout_s``."""
    deadline = time.time() + timeout_s
    while True:
        try:
            if page.evaluate(COUNT_ROWS_JS) > 0:
                return True
        except Exception:  # broad by design: the DOM is asked while the page may still be navigating
            pass
        if time.time() >= deadline:
            return False
        time.sleep(1)


def render_leaderboard_html(endpoint: str) -> str:
    """The leaderboard page as browserless renders it: one navigation, then the DOM once its rows are there.

    Raises:
        PlaywrightTimeoutError: the navigation did not finish within ``REQUEST_TIMEOUT``.
        Exception: the browser could not be reached, or the page could not be read.
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(endpoint)
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, user_agent=SCRAPER_BRANDED_USER_AGENT)
        try:
            page = context.new_page()
            page.goto(LEADERBOARD_URL, timeout=REQUEST_TIMEOUT * 1000, wait_until="domcontentloaded")
            if not wait_for_rows(page):
                logger.warning("The rendered page showed no %s row within %s s; parsing it all the same", ROW_SELECTOR, ROWS_TIMEOUT_SECONDS)
            return page.content()
        finally:
            context.close()
            browser.close()


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _rating(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _axis_key(label: str) -> str:
    """The key of a rating: ``AXIS_LABELS`` names the nine the site shows; any other is kept under a snake case of its own."""
    return AXIS_LABELS.get(label, "_".join(label.lower().split()))


def _own_text(tag: Tag) -> str:
    """What an element says itself: its direct text, without that of the elements inside it."""
    return " ".join(str(child).strip() for child in tag.children if isinstance(child, NavigableString) and child.strip())


def _classes(tag: Tag) -> list[str]:
    """The class names of an element, as plain strings."""
    classes = tag.get("class")
    return [str(name) for name in classes] if isinstance(classes, list) else []


def _ratings(item: Tag) -> dict[str, int]:
    """The ratings of a row: from its ``Ratings:`` label, else from the spans that carry ``data-score``."""
    ratings: dict[str, int] = {}
    profile = item.select_one('span[role="img"][aria-label^="Ratings:"]')
    if profile is not None:
        for part in str(profile["aria-label"]).split(":", 1)[-1].split(","):
            match = _RATING.match(part.strip())
            if match:
                ratings[_axis_key(match[1])] = int(match[2])
    if not ratings:
        for span in item.select("span[data-score]"):
            score = _rating(span["data-score"])
            if score is not None and span.get_text(strip=True):
                ratings[_axis_key(span.get_text(strip=True))] = score
    return ratings


def _parse_row(item: Tag, position: int) -> dict[str, Any] | None:
    """One ``<li data-elo>`` row as a record; ``None`` when the row names no model."""
    link = item.find("a", href=True)
    if link is None:
        return None
    # The name is the model's own line (``text-body-lg``); from the fourth row on the site prints it lighter
    # (``font-medium``), so it is not looked up by weight. The vendor line under it is the ``text-caption`` one.
    name = link.select_one("span.truncate.text-body-lg") or next((span for span in link.select("span.truncate") if "text-caption" not in _classes(span)), None)
    title = name.get_text(strip=True) if name is not None else ""
    if not title:
        return None
    rank_cell = link.select_one("span.font-mono")
    overall = _rating(item.get("data-elo"))
    if overall is None:
        cell = link.select_one("span.text-heading-sm")
        overall = _rating(cell.get_text()) if cell is not None else None
    vendor = ""
    vendor_line = name.find_next_sibling("span") if name is not None else None
    if vendor_line is not None:
        vendor = _own_text(vendor_line)
    tail = [span.get_text(strip=True) for span in link.find_all("span", recursive=False)]
    price_at = next((index for index, text in enumerate(tail) if text.startswith("$")), None)
    href = str(link["href"])
    record: dict[str, Any] = {
        "rank": _rating(rank_cell.get_text()) if rank_cell is not None else position,
        "model": title,
        "vendor": vendor or None,
        "slug": href.rstrip("/").rsplit("/", 1)[-1],
        "url": urljoin(LEADERBOARD_URL, href),
        "overall": overall,
    }
    record.update(_ratings(item))
    record["price"] = tail[price_at] if price_at is not None else None
    record["context"] = tail[price_at + 1] if price_at is not None and price_at + 1 < len(tail) and not tail[price_at + 1].startswith("$") else None
    return record


def parse_leaderboard(html: str) -> list[dict[str, Any]]:
    """The models of the leaderboard page, in the order of the page.

    Each record: ``rank``, ``model``, ``vendor``, ``slug``, ``url``, ``overall``, one key per rating the row
    carries (``AXES``, 0-1000 as the site prints them), ``price`` and ``context``. A rating the row does not
    carry is an absent key, never ``None``: the tab prints a value as it is.
    """
    models: list[dict[str, Any]] = []
    for position, item in enumerate(_soup(html).select(ROW_SELECTOR), start=1):
        record = _parse_row(item, position)
        if record is not None:
            models.append(record)
    return models


def models_shown(html: str) -> int | None:
    """How many models the page says it shows (its status line), when it says."""
    status = _soup(html).find("p", attrs={"role": "status"})
    match = re.search(r"(\d+)\s+models?\s+shown", status.get_text(" ", strip=True)) if isinstance(status, Tag) else None
    return int(match[1]) if match else None


def prices_checked_on(html: str) -> str | None:
    """The day the page says its prices were checked, as it prints it (``Oct 14, 2026``)."""
    for paragraph in _soup(html).find_all("p"):
        match = re.search(r"prices checked\s+(.+?)\s*$", paragraph.get_text(" ", strip=True))
        if match:
            return match[1]
    return None


def build_files(models: list[dict[str, Any]], *, generated_at: str, prices_checked: str | None, read_via: str) -> dict[str, dict[str, Any]]:
    """The files as they are written, from the records of one read (keys: ``FILE_NAMES``).

    ``generated_at`` dates the read and every model; ``fetched_at`` is the same instant under the name the tab
    shows. ``models`` is the first list of each file: where ``newest_item_epoch`` of the freshness watcher looks.
    """
    stamped = [{**model, "generated_at": generated_at} for model in models]
    base = {"source": SOURCE, "source_url": LEADERBOARD_URL, "fetched_at": generated_at, "generated_at": generated_at, "prices_checked": prices_checked, "read_via": read_via}
    files: dict[str, dict[str, Any]] = {"overall": {**base, "count": len(stamped), "models": stamped}}
    for axis in CATEGORY_FILES:
        ranked = [model for model in stamped if model.get(axis) is not None]
        ranked.sort(key=lambda model: -model[axis])
        files[axis] = {**base, "axis": axis, "count": len(ranked), "models": [{"rank": position, "model": model["model"], "score": model[axis]} for position, model in enumerate(ranked, 1)]}
    return files


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write ``payload`` as JSON to ``path``, whole or not at all."""
    write_json_whole(path, payload)


def write_files(files: dict[str, dict[str, Any]], folder: Path) -> list[Path]:
    """Write every file as a whole: all to temporary names first, then each replaces the last one.

    A failure while writing leaves the last good set untouched, and no temporary file behind.
    """
    folder.mkdir(parents=True, exist_ok=True)
    targets = [(folder / f"{name}.tmp", folder / name, payload) for name, payload in ((FILE_NAMES[category], payload) for category, payload in files.items())]
    try:
        for temporary, _, payload in targets:
            _write_json(temporary, payload)
        for temporary, target, _ in targets:
            temporary.replace(target)
    except OSError:
        for temporary, _, _ in targets:
            temporary.unlink(missing_ok=True)
        raise
    return [target for _, target, _ in targets]


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read the BridgeBench leaderboard into data/benchmarks.")
    parser.add_argument("--render-only", action="store_true", help="skip the plain GET and render the page once through browserless (BROWSERLESS_ENDPOINT)")
    return parser.parse_args(argv)


def run(argv: list[str] | None = None) -> int:
    """Read the leaderboard once and write the files.

    Returns:
        0 when the files were written; 1 otherwise, with a line that says why (the last good files stay).
    """
    args = _parse_args(argv)
    read_via = "http"
    try:
        html = None if args.render_only else fetch_leaderboard_html()
    except BridgeBenchError as exc:
        logger.error("BridgeBench %s; the last good files are kept", exc)
        return 1
    models = parse_leaderboard(html) if html is not None else []
    if not models:
        if html is not None:
            logger.warning("The plain answer of %s holds no leaderboard row", SOURCE)
        endpoint = os.getenv("BROWSERLESS_ENDPOINT")
        if not endpoint:
            logger.error("BridgeBench page needs a render, but BROWSERLESS_ENDPOINT is not set; the last good files are kept")
            return 1
        logger.info("Rendering %s once through browserless", LEADERBOARD_URL)
        started = time.monotonic()
        try:
            html = render_leaderboard_html(endpoint)
        except PlaywrightTimeoutError as exc:
            logger.error("The BridgeBench render timed out after %s s (%s); the last good files are kept", REQUEST_TIMEOUT, error_text(exc))
            return 1
        except Exception as exc:  # broad by design: a browser may refuse, disconnect or crash in many ways
            # The message of a connection that failed quotes the browser's address: the type is all the log gets (T-363).
            logger.error("The BridgeBench render could not start or navigate (%s); the last good files are kept", type(exc).__name__)
            return 1
        models = parse_leaderboard(html)
        read_via = "browserless"
        logger.info("Rendered in %.1f s", time.monotonic() - started)
    if not models:
        logger.error("BridgeBench: no leaderboard row in the page however read; the layout may have changed; the last good files are kept")
        return 1
    shown = models_shown(html) if html is not None else None
    if shown is not None and shown != len(models):
        logger.warning("The page says it shows %s models; %s rows were read", shown, len(models))
    files = build_files(models, generated_at=datetime.now(UTC).isoformat(), prices_checked=prices_checked_on(html) if html is not None else None, read_via=read_via)
    try:
        written = write_files(files, get_data_dir())
    except OSError as exc:
        logger.error("BridgeBench: the files could not be written (%s); the last good files are kept", exc)
        return 1
    logger.info("BridgeBench: wrote %s models (%s) to %s: %s", len(models), read_via, written[0].parent, ", ".join(path.name for path in written))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point of the script."""
    return run(sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    raise SystemExit(main())
