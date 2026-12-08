"""FutureTools News ETL — AI news from futuretools.io/news, read from the site itself.

What the source gives (checked on 2026-11-30 with ``requests`` and a browser's
User-Agent: no key, no login, no browser; the same page under the project's own
agent, compared on 2026-12-06, which the module sends since T-406):

- ``https://www.futuretools.io/news`` is a Next.js page that the server renders
  whole, so the news is in the HTML and one GET is enough.
- The list is cut in date groups, each with a heading ("Tuesday, November 24,
  2026") and its cards. A card carries the title and the link of the article,
  the name of its publisher ("openai.com", "Thariq on X"), its date, a summary
  the site writes itself, and two markers: "Paywalled" and Matt's pick.
- Pages: ``/news?page=2`` and so on. On 2026-11-30 the first page held 12 cards
  over three days and the second 48 over six more.

What it does not give:

- A time: a card has a date, so ``published`` is that date at 00:00 UTC.
- An author, or the tags the old feed carried: ``author`` and ``categories``
  stay empty.

Until 2026-11-30 this script read ``news.futuretools.io/feed/``, an RSS feed
whose last entry is from 2024-05-01, so every cycle wrote the same old entries
under a new file time (T-129). The site is the source now, and a run that cannot
read the list fails: the script exits with 1, the cycle lists it, and the
previous files stay where they were.

The link of a record is the article's address without the ``utm_*`` parameters
the site adds to count the clicks made from its own page.

Usage:
    uv run python src/etl/news/news_get_futuretools.py

Output:
    - data/futuretools/futuretoolsnews.json  (latest, read by the dashboard)
    - data/futuretools/futuretoolsnews_<timestamp>.json
    - data/futuretools/futuretoolsnews_<timestamp>.csv
"""

import csv
import os
import re
import time
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("src.etl.news.news_get_futuretools")

NEWS_URL = "https://www.futuretools.io/news"
PAGES_TO_READ = 2
PAUSE_BETWEEN_PAGES_SECONDS = 1.0
REQUEST_TIMEOUT_SECONDS = 30

# The markers of a card: the word the site prints next to a paywalled article, and the dot of Matt's picks.
_PAYWALLED_TEXT = "Paywalled"
_PICK_DOT_SELECTOR = "span.rounded-full.bg-highlight"

# Cloudflare's interstitial. A plain client never passes it, so such an answer is not retried.
_CHALLENGE_HEADER = "cf-mitigated"
_CHALLENGE_VALUE = "challenge"
_CHALLENGE_TITLE = "<title>Just a moment"

_WHITESPACE = re.compile(r"\s+")
# "Thu, Nov 26, 2026" on a card; "Thursday, November 26, 2026" as a group heading. The day name is optional.
_DAY = re.compile(r"^(?:[A-Za-z]+,\s*)?([A-Za-z]+)\s+(\d{1,2}),?\s*(\d{4})$")
_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}


class FutureToolsUnavailable(RuntimeError):
    """The news list could not be read: the site refused the request, or the page is not the list this script parses."""


def _text(node: Tag | None) -> str:
    """The plain text of a node, entities decoded and whitespace collapsed; empty when there is no node."""
    if node is None:
        return ""
    return _WHITESPACE.sub(" ", node.get_text()).strip()


def _attribute(node: Tag | None, name: str) -> str:
    """The value of an attribute as text; empty when the node or the attribute is missing or is not text."""
    value = node.get(name) if node is not None else None
    return value.strip() if isinstance(value, str) else ""


def _day(value: str) -> date | None:
    """The date a heading or a card prints ("Thu, Nov 26, 2026", "Thursday, November 26, 2026"); ``None`` when the text is not a date.

    The month is read from an English table, not from the machine's locale: the site is in English whatever
    language the host speaks.
    """
    match = _DAY.match(value.strip())
    if match is None:
        return None
    month = _MONTHS.get(match.group(1)[:3].lower())
    if month is None:
        return None
    try:
        return date(int(match.group(3)), month, int(match.group(2)))
    except ValueError:
        return None


def _published_iso(day: date | None) -> str:
    """A date as ISO 8601 at 00:00 UTC, zone written out; empty without a date."""
    return datetime(day.year, day.month, day.day, tzinfo=UTC).isoformat() if day else ""


def _article_link(href: str) -> str:
    """The article's address: the site's link without its ``utm_*`` parameters; the other parameters stay."""
    parts = urlsplit(href)
    query = urlencode([(name, value) for name, value in parse_qsl(parts.query, keep_blank_values=True) if not name.lower().startswith("utm_")])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _summary_of(card: Tag, link: Tag) -> tuple[str, date | None]:
    """The summary a card prints and the date its box carries; empty and ``None`` when the card has no such box.

    The summary box is built with a line of its own right above the text, which opens on the date ("Wed,
    Nov 25, 2026"). A last paragraph without that line is not the summary, whatever the card added there.
    """
    summary = ""
    day = None
    for paragraph in card.find_all("p"):
        if link in paragraph.parents:
            continue
        line = paragraph.find_previous("div")
        first = line.find("span") if line is not None else None
        day = _day(_text(first)) if first is not None else None
        summary = _text(paragraph) if day else ""
    return summary, day


def _entry_of(card: Tag, heading_day: date | None, fetched_at: str) -> dict[str, Any] | None:
    """The record of one card, or ``None`` when the card is not built as the list builds it.

    A card counts when its link holds exactly two paragraphs: the title, then the
    publisher's line (where the site marks a paywalled article). Any other count
    means the card changed, and a changed card is left out rather than read
    under a guess. The date is the one the card's summary box prints; a card
    without the box takes the date of its group. The publisher and the markers
    are kept under ``metadata``.
    """
    link = card.find("a", href=True)
    if link is None:
        return None
    href = _attribute(link, "href")
    paragraphs = link.find_all("p")
    title = _text(paragraphs[0]) if len(paragraphs) == 2 else ""
    if not href.startswith("http") or not title:
        return None

    summary, day = _summary_of(card, link)

    publisher_line = paragraphs[1]
    publisher = _WHITESPACE.sub(" ", "".join(str(piece) for piece in publisher_line.children if isinstance(piece, NavigableString) and not isinstance(piece, Comment))).strip()
    paywalled = any(_text(marker) == _PAYWALLED_TEXT for marker in publisher_line.find_all("span"))

    return {
        "source": "futuretools",
        "source_category": "ai_tools",
        "title": title,
        "link": _article_link(href),
        "published": _published_iso(day or heading_day),
        "summary": summary,
        "author": "",
        "categories": [],
        "guid": _article_link(href),
        "fetched_at": fetched_at,
        "platform": "futuretools",
        "content_type": "news_article",
        "language": "en",
        "region": "global",
        "metadata": {
            "api_source": "futuretools_site",
            "publisher": publisher,
            "paywalled": paywalled,
            "matt_pick": card.select_one(_PICK_DOT_SELECTOR) is not None,
        },
    }


def parse_news_page(html: str, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """The entries of one news page, in the page's order (newest group first), each once.

    A card that is not built as the list builds it (no link, or a link without
    its title and publisher's line) is left out and counted. A card without a
    summary box is kept, with an empty ``summary``.

    Args:
        html: The page as the site serves it.
        now: The time of the run, for ``fetched_at``; now (UTC) by default. A
            value without a zone is taken as UTC.

    Returns:
        One record per card.

    Raises:
        FutureToolsUnavailable: When the page has no date heading (a redesigned
            page, a bot check), when no heading has a card under it, or when no
            card yields an entry.
    """
    moment = now or datetime.now(UTC)
    fetched_at = (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).isoformat()
    soup = BeautifulSoup(html, "html.parser")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    headings = 0
    cards_read = 0
    left_out = 0
    without_summary = 0
    for heading in soup.find_all("h2"):
        heading_day = _day(_text(heading))
        if heading_day is None:
            continue
        headings += 1
        # The heading sits in a block of its own (with the sort control on the first group); the cards come next to that block.
        block = heading.parent
        holder = block.find_next_sibling("div") if block is not None else None
        if holder is None:
            continue
        for card in holder.find_all("div", recursive=False):
            cards_read += 1
            entry = _entry_of(card, heading_day, fetched_at)
            if entry is None:
                left_out += 1
                continue
            if not entry["summary"]:
                without_summary += 1
            if entry["link"] in seen:
                continue
            seen.add(entry["link"])
            entries.append(entry)
    if not headings:
        raise FutureToolsUnavailable(f"{NEWS_URL} has no date heading ({len(html)} characters read): the page changed or is not the news list")
    if not cards_read:
        raise FutureToolsUnavailable(f"{NEWS_URL}: no card under its {headings} date headings: the list changed")
    if not entries:
        raise FutureToolsUnavailable(f"{NEWS_URL}: none of its {cards_read} cards carries a link with a title and a publisher's line: the card changed")
    if left_out:
        logger.warning(f"Cards left out, not built as the list builds them: {left_out}")
    if without_summary:
        logger.warning(f"Entries without a summary: {without_summary}")
    logger.info(f"Parsed {len(entries)} FutureTools entries")
    return entries


@with_retry
def _get(url: str) -> requests.Response:
    """One GET. Network and server errors are retried with a backoff; a refusal is returned as it is."""
    response = requests.get(url, headers={"User-Agent": WATCHTOWER_USER_AGENT}, timeout=REQUEST_TIMEOUT_SECONDS)
    if response.status_code >= 500:
        response.raise_for_status()
    return response


def refused_reason(response: requests.Response) -> str | None:
    """Why an answer is not the page asked for, or ``None`` when it may be."""
    status = response.status_code
    head = response.content[:4000].decode("utf-8", errors="replace")
    if response.headers.get(_CHALLENGE_HEADER, "").lower() == _CHALLENGE_VALUE or _CHALLENGE_TITLE in head:
        return f"HTTP {status}, Cloudflare challenge"
    if status == 429:
        return "HTTP 429, rate limited"
    if status >= 400:
        return f"HTTP {status}"
    return None


def page_url(page: int) -> str:
    """The address of a page of the list; the first one is the list itself."""
    return NEWS_URL if page == 1 else f"{NEWS_URL}?page={page}"


def fetch_news_pages() -> list[dict[str, Any]]:
    """The entries of the first ``PAGES_TO_READ`` pages, one request per page, a pause between two.

    Returns:
        The records as ``parse_news_page`` builds them, each link once.

    Raises:
        FutureToolsUnavailable: When a page could not be fetched after the
            retries, was refused, or is not the list. Nothing is returned then:
            a run is whole or fails.
    """
    moment = datetime.now(UTC)
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(1, PAGES_TO_READ + 1):
        if page > 1:
            time.sleep(PAUSE_BETWEEN_PAGES_SECONDS)
        url = page_url(page)
        logger.info(f"Fetching {url}")
        try:
            response = _get(url)
        except requests.RequestException as exc:
            raise FutureToolsUnavailable(f"{url} could not be fetched: {exc}") from exc
        reason = refused_reason(response)
        if reason:
            raise FutureToolsUnavailable(f"{url} did not answer the news list ({reason})")
        page_entries = parse_news_page(response.content.decode("utf-8", errors="replace"), now=moment)
        new = 0
        for entry in page_entries:
            if entry["link"] in seen:
                continue
            seen.add(entry["link"])
            entries.append(entry)
            new += 1
        logger.info(f"Page {page}: {new} new entries")
    return entries


def save_futuretools_entries(entries: list[dict[str, Any]]) -> None:
    """Persist entries to ``data/futuretools/``: a JSON and a CSV file per run, and ``futuretoolsnews.json`` for the dashboard.

    The CSV has one column per field, the metadata flattened into it.
    """
    if not entries:
        raise ValueError("Nothing to save: the entries are empty")

    project_root = get_project_root()
    output_dir = os.path.join(project_root, "data", "futuretools")
    ensure_directories([output_dir])

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_file = os.path.join(output_dir, f"futuretoolsnews_{timestamp}.json")
    csv_file = os.path.join(output_dir, f"futuretoolsnews_{timestamp}.csv")
    # The dashboard reads this fixed filename (per src/services/data_loader.py).
    latest_json = os.path.join(output_dir, "futuretoolsnews.json")

    for path in (json_file, latest_json):
        write_json_whole(path, entries)

    rows = []
    for entry in entries:
        flat: dict[str, Any] = {}
        for key, value in entry.items():
            if key == "categories":
                flat[key] = ", ".join(value)
            elif key != "metadata":
                flat[key] = value
        flat.update(entry["metadata"])
        rows.append(flat)
    with open(csv_file, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    logger.info(f"Saved {len(entries)} FutureTools entries to {json_file}, {csv_file} and {latest_json}")


def main() -> int:
    """Read the news pages and save them.

    Returns:
        0 when the files were written; 1 when the list could not be read, in
        which case nothing is written and the previous files are left as they
        were.
    """
    logger.info("Starting FutureTools ETL process")
    try:
        entries = fetch_news_pages()
        save_futuretools_entries(entries)
    except FutureToolsUnavailable as exc:
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"FutureTools ETL failed: {type(exc).__name__}. futuretoolsnews.json is left as it was")
        return 1
    logger.info(f"FutureTools ETL complete: {len(entries)} articles.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
