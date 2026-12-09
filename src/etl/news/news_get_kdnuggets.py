"""KDnuggets ETL Module

This module fetches and processes news articles from KDnuggets using RSS feed.
It follows the same output structure as other news ETL scripts in the project.

The feed is asked for with ``requests`` and handed to ``feedparser`` as bytes
(T-374). Until then ``feedparser.parse`` made the request itself, and it raises
for neither an HTTP error nor a connection never made: a dead feed came back as
a feed without entries, the loop stopped at that first empty answer, and no
timeout held the socket. A failed request is logged with its cause (the HTTP
status, or the class of the exception: never the address) and ends the run; the
previous files are kept. A connection error, a timeout, a 429 and a 5xx are
tried again; any other 4xx, and an answer that carries a challenge, are not.

When the server answers the address with its check of the browser (T-500), a page
that asks for a proof of work in JavaScript, the feed is read through the Chromium
of the image: it answers the check, and the same address then answers it the feed.
When the budget of that wait runs out with the check still on the page, the page
itself is kept as evidence under ``data/kdnuggets/kdnuggets_check_timeout.html`` —
the way Pluralsight keeps a page it could not read (T-477) — and one line of warning
names the file and the milliseconds the wait took.

Usage:
    python src/etl/news/news_get_kdnuggets.py

Output:
    - JSON file: data/kdnuggets/kdnuggets.json
    - CSV file: data/kdnuggets/kdnuggets.csv
"""

import os
import time
from datetime import UTC, datetime
from typing import Any

import feedparser
import requests
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

# Add the project root to the path to ensure imports work correctly
from src.etl.news._feed import HEADERS, REQUEST_TIMEOUT, TRANSIENT_ERRORS, host, parse, refusal
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger

# Initialize logger for this module
logger = get_logger("src.etl.news.news_get_kdnuggets")


def get_kdnuggets_data(max_retries: int = 3, retry_delay: int = 5) -> list[dict[str, Any]]:
    """Fetches news articles from KDnuggets by parsing the RSS feed.

    Args:
        max_retries: Attempts at most when the request fails in a way worth trying again.
        retry_delay: Seconds between two attempts.

    Returns:
        List of news article dictionaries

    Raises:
        KDnuggetsFeedUnavailable: When no attempt gave the feed. The run ends there, and the previous files are kept.
    """
    rss_url = "https://www.kdnuggets.com/feed"
    articles: list[dict[str, Any]] = []

    logger.info(f"Fetching RSS feed from {rss_url}")
    feed = _fetch_feed(rss_url, host(rss_url), max_retries, retry_delay)
    logger.debug(f"Found {len(feed.entries)} entries in RSS feed")

    for entry in feed.entries:
        try:
            title = entry.title if hasattr(entry, "title") else ""
            url = entry.link if hasattr(entry, "link") else ""
            published_at = entry.published if hasattr(entry, "published") else ""
            source = "kdnuggets.com"
            article = {
                "title": title,
                "url": url,
                "published_at": published_at,
                "source": source,
            }

            # Add summary if available
            if hasattr(entry, "summary"):
                article["summary"] = entry.summary

            # Add tags if available
            if hasattr(entry, "tags"):
                article["tags"] = [tag.term for tag in entry.tags if hasattr(tag, "term")]

            # Add unique id if available
            if hasattr(entry, "id"):
                article["kdnuggets_id"] = entry.id

            articles.append(article)
            logger.debug(f"Extracted article: {title}")
        except (AttributeError, KeyError, TypeError) as e:
            # The type of the error alone: its message may quote an address (T-397).
            logger.error(f"Error parsing RSS entry: {type(e).__name__}")

    # Deduplicate articles by id or title
    unique_articles: dict[str, dict[str, Any]] = {}
    unique_titles: set = set()
    for article in articles:
        uid = article.get("kdnuggets_id") or article.get("title", "").strip()
        if uid and uid not in unique_articles and article.get("title", "").strip() not in unique_titles:
            unique_articles[uid] = article
            unique_titles.add(article.get("title", "").strip())

    unique_list = list(unique_articles.values())
    logger.info(f"Retrieved {len(unique_list)} unique articles from KDnuggets RSS feed")
    return unique_list


class KDnuggetsFeedUnavailable(RuntimeError):
    """The feed could not be read. The message names the host and the cause: never the address."""


def _fetch_feed(url: str, label: str, max_retries: int, retry_delay: int) -> feedparser.FeedParserDict:
    """The feed at ``url``: one request per attempt, ``retry_delay`` seconds between two, ``max_retries`` attempts at most.

    An answer that is the page of the check of the browser (T-500) is not a cause to try again: a plain client never gets
    past it. The feed is then read through the Chromium of the image, once.

    Args:
        url: The address of the feed. It is asked for and never logged.
        label: What names the feed in the log: its host.
        max_retries: Attempts at most.
        retry_delay: Seconds between two attempts.

    Returns:
        The feed, parsed.

    Raises:
        KDnuggetsFeedUnavailable: When no attempt gave the feed. The message names ``label`` and the cause: an HTTP
            status, or the class of the exception.
    """
    cause = ""
    for attempt in range(1, max(1, max_retries) + 1):
        try:
            response = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except TRANSIENT_ERRORS as exc:
            cause, again = type(exc).__name__, True
        except requests.RequestException as exc:
            cause, again = type(exc).__name__, False
        else:
            if browser_check(response):
                logger.warning(f"{label} answers with its check of the browser: reading the feed through the browser")
                through = _feed_through_the_browser(url, label)
                if not isinstance(through, str):
                    return through
                cause, again = through, False
            else:
                verdict = refusal(response)
                if verdict is None:
                    return parse(response)
                cause, again = verdict
        if not again or attempt == max_retries:
            break
        logger.warning(f"Attempt {attempt}/{max_retries} failed for {label}: {cause}; trying again in {retry_delay} seconds")
        time.sleep(retry_delay)
    logger.error(f"Error fetching {label} after {attempt} attempt{'s' if attempt > 1 else ''}: {cause}")
    # Raised outside the ``except``: the exception of the library quotes the address, and it is not chained to this one
    raise KDnuggetsFeedUnavailable(f"{label}: {cause}")


# ---- The check of the browser (T-500) ----
#
# From the cycle of 15:25 CET of 2026-12-08 to the one of 22:09, the server answered the address of production with an HTTP 403 whose page
# asks for a proof of work in JavaScript, while the same request from another network was answered the feed. A plain client never
# answers it: the Chromium of the image does, and the same address then answers it the feed.
CHECK_MARK = b"HASHCASH_CONFIG"  # the script of the configuration of the check opens the page
CHECKED_BYTES = 4000  # of the answer, where the page of the check holds its script
# What ``wait_for_function`` waits for: true once the page of the check is gone, because the browser answered it and the page moved on,
# or because it never was there.
CHECK_ANSWERED = "() => !document.documentElement.outerHTML.includes('HASHCASH_CONFIG')"
NAVIGATION_TIMEOUT_MS = 60000
# The budget for the proof of work: it takes about two seconds, and the wait also covers a slow first paint. Past it the page is kept as
# evidence (``KEPT_CHECK_PAGE``) to learn what the site held, and the address is asked for again as it is. The one number to tune when a
# measurement of an active window says the check needs longer.
CHECK_TIMEOUT_MS = 60000
# The page of a check the budget did not answer, kept as evidence (the way Pluralsight keeps ``debug_page_failed_playwright.html``, T-477):
# its path from the root of the project. The next run that times out overwrites it.
KEPT_CHECK_PAGE = "data/kdnuggets/kdnuggets_check_timeout.html"


def browser_check(response: requests.Response) -> bool:
    """Whether an answer is the page of the check of the browser (T-500), known by its script and whatever its status."""
    return CHECK_MARK in response.content[:CHECKED_BYTES]


def _open(page: Page, url: str) -> requests.Response:
    """What the browser is answered at ``url``, in the shape the plain client hands to ``refusal`` and ``parse``.

    Args:
        page: The page of the browser that asks.
        url: The address of the feed. It is asked for and never logged.

    Returns:
        The status, the headers and the bytes of the navigation.

    Raises:
        PlaywrightError: The page could not be opened, or its answer could not be read.
    """
    navigation = page.goto(url, timeout=NAVIGATION_TIMEOUT_MS)
    if navigation is None:  # a navigation inside the same document: no answer comes back
        raise PlaywrightError("The page was answered no response")
    response = requests.Response()
    response.status_code = navigation.status
    response.headers.update(navigation.headers)
    response._content = navigation.body()  # the bytes as they came: there is no socket behind this answer to read them from
    response.url = url
    return response


def _keep_the_page_of_the_check(page: Page, label: str, elapsed_ms: int) -> None:
    """Keep what the page of the check held when the budget for it ran out, as evidence, under its fixed name.

    One line of warning says what was kept and why, and the milliseconds the wait really took; a value of the page never enters the
    line (the text of a page may quote the address). When the page cannot be read or the file written, one line says so instead: the
    evidence never decides how the run ends (T-477).

    Args:
        page: The page of the browser, still holding the check.
        label: What names the feed in the log: its host.
        elapsed_ms: The milliseconds the wait for the check really took.
    """
    try:
        held = page.content()  # what the browser holds, read before the file is opened: a page that cannot be read leaves no empty evidence behind
        kept = os.path.join(get_project_root(), KEPT_CHECK_PAGE)
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        with open(kept, "w", encoding="utf-8") as evidence:
            evidence.write(held)
    except (PlaywrightError, OSError) as exc:
        # The class of the error alone: the message of the browser quotes the address (T-410).
        logger.warning(f"{label}: the check of the browser was not answered in {elapsed_ms} ms and its page could not be kept ({type(exc).__name__})")
        return
    logger.warning(f"{label}: the check of the browser was not answered in {elapsed_ms} ms; the page it held is kept as {KEPT_CHECK_PAGE}")


def _feed_through_the_browser(url: str, label: str) -> feedparser.FeedParserDict | str:
    """The feed at ``url``, read through the Chromium of the image, which answers the check of the server (T-500).

    The browser opens the address under its own name. When it is answered the page of the check, the reading waits until the
    page is gone and the address is opened again. When the budget of the wait runs out, the page is kept as evidence first
    (``_keep_the_page_of_the_check``), and the address is asked for again as it is. That answer is judged as the answer of the
    plain client is (the same refusals, and never a second chance), after the one of its own: the page of the check again. The
    browser is the Chromium of the image alone: no remote browser is tried.

    Args:
        url: The address of the feed. It is opened and never logged.
        label: What names the feed in the log: its host.

    Returns:
        The feed, parsed; or the cause of the failure, for the line of error that closes a failed run. The cause names a
        status or the class of an error, never the address nor the message of an error of the browser.
    """
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except PlaywrightError as exc:
            # The first line of Playwright's message says what is missing. It can only name an executable of this machine: the
            # launch never reaches the network.
            reason = str(exc).partition("\n")[0]
            named = f"{type(exc).__name__}: {reason}" if reason else type(exc).__name__
            logger.warning(f"Could not launch the browser of the image ({named})")
            return f"the browser of the image could not be launched ({type(exc).__name__})"
        cause = ""
        try:
            page = browser.new_context().new_page()
            response = _open(page, url)
            if browser_check(response):
                started = time.monotonic()
                try:
                    page.wait_for_function(CHECK_ANSWERED, timeout=CHECK_TIMEOUT_MS)
                except PlaywrightTimeoutError:
                    _keep_the_page_of_the_check(page, label, round((time.monotonic() - started) * 1000))
                response = _open(page, url)
        except PlaywrightError as exc:
            # What the browser says of a page it could not open quotes the address: the class of the error alone.
            cause = f"the browser could not read the feed ({type(exc).__name__})"
        finally:
            browser.close()
    if cause:
        return cause
    if browser_check(response):
        return "the browser did not pass the check of the server"
    verdict = refusal(response)
    if verdict is not None:
        return f"the browser was answered {verdict[0]}"
    return parse(response)


def process_kdnuggets_articles(
    articles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Process and transform KDnuggets articles into a standardized format.

    Args:
        articles: List of raw article dictionaries from KDnuggets

    Returns:
        List of processed article dictionaries
    """
    logger.info(f"Processing {len(articles)} KDnuggets articles")
    processed_articles: list[dict[str, Any]] = []

    for article in articles:
        try:
            processed_article = {
                "title": article.get("title", ""),
                "url": article.get("url", ""),
                "source": article.get("source", "kdnuggets.com"),
                "published_at": article.get("published_at", ""),
                "metadata": {
                    "api_source": "kdnuggets_rss",
                    "processed_at": datetime.now(UTC).isoformat(),
                },
            }

            # Include summary and tags in metadata if present
            if "summary" in article:
                processed_article["metadata"]["summary"] = article["summary"]
            if "tags" in article:
                processed_article["metadata"]["tags"] = article["tags"]

            processed_articles.append(processed_article)
            logger.debug(f"Processed article: {processed_article['title']}")
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            # The type of the error alone: its message may quote an address (T-397).
            logger.error(f"Error processing article: {type(e).__name__}")
            continue

    logger.info(f"Successfully processed {len(processed_articles)} articles")
    return processed_articles


def main():
    """Main function to fetch and process KDnuggets articles."""
    logger.info("Starting KDnuggets ETL process")
    try:
        project_root = get_project_root()
        output_dir = os.path.join(project_root, "data/kdnuggets")
        ensure_directories(["data/kdnuggets"])

        articles = get_kdnuggets_data()
        if not articles:
            logger.warning("No articles retrieved, ETL process cannot continue")
            raise RuntimeError("KDnuggets ETL read nothing: no entries from the feed; nothing was saved and the previous file is kept")

        processed_articles = process_kdnuggets_articles(articles)

        # Save to JSON file (stable path the dashboard reads + timestamped
        # snapshot so trend analyses have history — spec 13 M5)
        output_file = os.path.join(output_dir, "kdnuggets.json")
        write_json_whole(output_file, processed_articles)
        logger.debug(f"Saved JSON data to {output_file}")

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        snapshot_file = os.path.join(output_dir, f"kdnuggets_{timestamp}.json")
        write_json_whole(snapshot_file, processed_articles)
        logger.debug(f"Saved timestamped snapshot to {snapshot_file}")

        # Also save as CSV for easier viewing
        csv_file = os.path.join(output_dir, "kdnuggets.csv")
        import pandas as pd

        pd.DataFrame(processed_articles).to_csv(csv_file, index=False)
        logger.debug(f"Saved CSV data to {csv_file}")

        logger.info(f"Saved {len(processed_articles)} processed articles to {output_file} and {csv_file}")
    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save) incl. pandas save
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Error in KDnuggets ETL process: {type(e).__name__}")
        raise


if __name__ == "__main__":
    logger.info("KDnuggets ETL script started")
    main()
    logger.info("KDnuggets ETL script completed")
