"""Replicate Explore Playwright ETL

Scrapes Replicate Explore page for featured/popular/official models using Playwright.
No API key needed. Writes a latest JSON file under data/ai_platforms/.

Reference: https://replicate.com/explore
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from src.utils.file_system import ensure_directories, get_project_root
from src.utils.logging import get_logger

logger = get_logger("ReplicateExploreETL")


EXPLORE_URL = "https://replicate.com/explore"
NAVIGATION_TIMEOUT_MS = 60000
LINK_TIMEOUT_MS = 20000  # served, the page comes with its model links: about a second and a half in the image's browser
SCROLL_STEPS = 6  # each one scrolls 1000 px and waits 800 ms
# A model link points to /<owner>/<model>: root-relative, with a second "/" after the first. The links of the header
# (/explore, /blog, /docs) have one segment, and CSS cannot count segments, so the wait is an XPath.
MODEL_LINK_SELECTOR = 'xpath=.//a[starts-with(@href, "/") and contains(substring-after(@href, "/"), "/")]'
NO_MODELS_MESSAGE = "No Replicate models found: nothing was saved and the previous file is kept"


def _normalize_model_link(href: str) -> str | None:
    # Expect paths like /owner/model
    if not href or not href.startswith("/"):
        return None
    parts = href.strip("/").split("/")
    if len(parts) < 2:
        return None
    owner, model = parts[0], parts[1]
    if not owner or not model:
        return None
    return f"{owner}/{model}"


def _open_browser(p: Playwright) -> tuple[Browser, BrowserContext]:
    """Launch the Chromium of the image; the remote browser only when that launch fails.

    The remote one came first until T-363 (2026-12-05): it is an old Chromium (121) with which the page reached
    "networkidle" one load in two and the other timed out, and the run came back empty with exit code 0. The
    image's own browser reads in a context with the default options. The message of a failed connection quotes the
    browser's address, so from here only the type of an error travels, into the log and into the exception.

    Args:
        p: What ``sync_playwright()`` gives.

    Returns:
        The browser and a context of it.

    Raises:
        RuntimeError: When the local browser could not launch and there is no remote one to fall back to, or
            that one could not be reached either. The message names the types of the errors.
    """
    logger.info("Launching local browser")
    try:
        browser = p.chromium.launch(headless=True)
    except Exception as e:  # broad by design: Playwright launch fallback (no local Chromium on this machine)
        # The first line of Playwright's message says what is missing. It can only name an executable of this machine: the launch
        # never reaches the remote browser, whose address is what must not reach the log.
        reason = str(e).partition("\n")[0]
        named = f"{type(e).__name__}: {reason}" if reason else type(e).__name__
        logger.warning(f"Could not launch the local browser ({named})")
        endpoint = os.getenv("BROWSERLESS_ENDPOINT")
        if not endpoint:
            raise RuntimeError(f"The local browser could not be launched ({type(e).__name__}) and BROWSERLESS_ENDPOINT is not set: no remote browser to fall back to") from None
        logger.info("Falling back to the remote browser")
        try:
            browser = p.chromium.connect_over_cdp(endpoint)
        except Exception as remote_error:  # its message quotes the endpoint: the type is all that may travel
            raise RuntimeError(f"The local browser could not be launched ({type(e).__name__}) and the remote browser could not be reached ({type(remote_error).__name__})") from None
    return browser, browser.new_context()


def _load_explore_page(page: Page) -> None:
    """Open the Explore page, wait for its model links, then scroll to load more.

    The page comes from the server with its models, so the run waits for its DOM, not for the network to go idle.
    A timeout of the wait is a warning, not a failure: the links are read all the same next, and a page without
    any ends the run there.

    Args:
        page: The page to read.

    Raises:
        Exception: Whatever the navigation or the browser raised. Until T-363 it was caught by the caller, logged
            and turned into an empty list, and the run ended with exit code 0.
    """
    page.goto(EXPLORE_URL, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
    try:
        page.wait_for_selector(MODEL_LINK_SELECTOR, state="attached", timeout=LINK_TIMEOUT_MS)
    except PlaywrightTimeoutError:
        logger.warning(f"No model link in the page after {LINK_TIMEOUT_MS // 1000} s")
    # Scroll to load more content
    for _ in range(SCROLL_STEPS):
        page.mouse.wheel(0, 1000)
        page.wait_for_timeout(800)


def _extract_models(page: Page, max_items: int) -> list[dict[str, Any]]:
    """Read the links of the page into model items, in the order it lists them and until ``max_items``.

    Args:
        page: The page, already scrolled.
        max_items: How many items to return at most.

    Returns:
        One item per model: ``qualified_name``, ``display``, ``url``, ``platform``, ``content_type`` and
        ``fetched_at``.
    """
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    # Collect model links from anchors
    anchors = page.query_selector_all("a[href*='/']")
    for a in anchors:
        try:
            href = a.get_attribute("href") or ""
            if not href.startswith("/"):
                continue
            norm = _normalize_model_link(href)
            if not norm or norm in seen:
                continue
            # Visible name text
            name_text = (a.inner_text() or "").strip()
            # Basic filter: avoid menu and unrelated links
            if "/explore" in href or name_text.lower() in {
                "explore",
                "blog",
                "docs",
                "pricing",
            }:
                continue
            seen.add(norm)
            items.append(
                {
                    "qualified_name": norm,
                    "display": name_text,
                    "url": f"https://replicate.com/{norm}",
                    "platform": "replicate",
                    "content_type": "model",
                    "fetched_at": datetime.now(UTC).isoformat(),
                }
            )
            if len(items) >= max_items:
                break
        except Exception:  # broad by design: a link the page changed under the scraper costs only that link
            continue
    return items


def fetch_replicate_explore(max_items: int = 100) -> list[dict[str, Any]]:
    """Read the models the Explore page lists, until ``max_items``.

    Args:
        max_items: How many models to return at most.

    Returns:
        The models, in the order the page lists them.

    Raises:
        Exception: Whatever the browser, the navigation or the page raised; the browser is closed first.
    """
    logger.info(f"Fetching Replicate Explore page: {EXPLORE_URL}")
    with sync_playwright() as p:
        browser, context = _open_browser(p)
        page = context.new_page()
        try:
            _load_explore_page(page)
            items = _extract_models(page, max_items)
        finally:
            browser.close()

    logger.info(f"Collected {len(items)} Replicate models from Explore")
    return items


def save_replicate_explore(items: list[dict[str, Any]]) -> None:
    if not items:
        logger.info("No Replicate explore items to save")
        return
    out_dir = os.path.join(get_project_root(), "data", "ai_platforms")
    ensure_directories([out_dir])
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_file = os.path.join(out_dir, f"replicate_explore_{ts}.json")
    latest_file = os.path.join(out_dir, "replicate_explore_latest.json")
    with open(json_file, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2, ensure_ascii=False)
    with open(latest_file, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2, ensure_ascii=False)
    logger.info("Saved Replicate explore latest and timestamped outputs")


def main() -> None:
    """Read the Explore page and save its models; end with an error when there is none to save."""
    logger.info("Starting Replicate Explore ETL")
    try:
        items = fetch_replicate_explore()
        if not items:
            # Until T-363 the run went on from here with the empty list: nothing was saved, the previous file
            # stayed, and the script exited 0, so the cycle said SUCCESS.
            logger.warning(NO_MODELS_MESSAGE)
            raise RuntimeError(NO_MODELS_MESSAGE)
        save_replicate_explore(items)
        logger.info("Replicate Explore ETL complete")
    except Exception as e:  # broad by design: whole-pipeline wrapper (browser + extraction + save); a Playwright error may quote the remote browser's address, so only its type is logged
        logger.error(f"Replicate Explore ETL failed ({type(e).__name__})")
        raise


if __name__ == "__main__":
    main()
