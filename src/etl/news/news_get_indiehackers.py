"""Indie Hackers ETL — the newest posts of indiehackers.com, read from the site itself.

What the source gives (checked on 2026-11-30 with ``requests`` and a browser's
User-Agent: no key, no login, no browser; the same page under the project's own
agent, compared on 2026-12-06, which the module sends since T-406):

- ``https://www.indiehackers.com/newest`` is a plain HTML page, "Every post,
  newest first.", that the server renders with 20 posts. The site runs on
  Astro: there is no ``__NEXT_DATA__`` or ``self.__next_f`` payload to decode,
  and it publishes no feed (``/feed.xml``, ``/index.xml``, ``/new.xml`` and
  ``/feed`` answer 404).
- Each post is one card with its title and link (``/post/<slug>-<id>``), the
  author's username, the upvotes, the number of comments and the instant it
  was published (ISO 8601). The page has had two designs, and both are read:
  until 2026-12-15 a ``div.story`` under ``.feed-page__list`` (the date in
  ``a.story__time-ago[data-t]``); since that day, an ``article.sfp-post`` under
  ``.sfp-feed`` (the title in ``h3.sfp-title``, the author in ``a.sfp-user``,
  written ``@name``, the date in ``time[datetime]``). The site keeps its pages
  at the edge for days after a deploy, so the old one can still come back.
  The Build Board keeps ``div.story`` cards of its own, now inside the
  container of the list: they are products, and carry no date.

What it does not give:

- The text of a post, which the script does not read: no card carried it
  until 2026-12-15; the new card prints it under ``p.sfp-body``, and
  ``description`` stays empty.
- ``/new``. That address is the profile page of a member named "new" (the
  route ``/[username]`` wins over it) and holds no post: the newest list is
  ``/newest``.

Until 2026-11-30 this script did not read Indie Hackers at all: it called
``reddit.com/r/<sub>/hot.json`` for seven subreddits, an API that has answered
403 since 2026-08-27, so every cycle ended with nothing written and exit code
0, and the tab went on showing the posts of 2026-05-11 (T-153). The site is
the source now, and a run that cannot read the list fails: the script exits
with 1, the cycle lists it, and the previous file stays where it was.

Usage:
    uv run python src/etl/news/news_get_indiehackers.py

Output:
    - JSON file: data/indie_hackers/posts.json (the file the News tab reads)
    - CSV file: data/indie_hackers/posts.csv
"""

import os
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup, Tag

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("src.etl.news.news_get_indiehackers")

NEWEST_URL = "https://www.indiehackers.com/newest"
SOURCE_NAME = "Indie Hackers"
REQUEST_TIMEOUT_SECONDS = 30

# Where the list lives on the page: its container and one card per post, in both designs. The two are pairs: the
# Build Board keeps ``div.story`` cards inside the container of the new list, and they are not posts.
_CARD_SELECTOR = ".feed-page__list .story, .sfp-feed article.sfp-post"

# Cloudflare's interstitial. A plain client never passes it, so such an answer is not retried.
_CHALLENGE_HEADER = "cf-mitigated"
_CHALLENGE_VALUE = "challenge"
_CHALLENGE_TITLE = "<title>Just a moment"

_WHITESPACE = re.compile(r"\s+")


class IndieHackersUnavailable(RuntimeError):
    """The newest list could not be read: the site refused the request, or the page is not the list this script parses."""


def _text(node: Tag | None) -> str:
    """The plain text of a node, entities decoded and whitespace collapsed; empty when there is no node."""
    if node is None:
        return ""
    return _WHITESPACE.sub(" ", node.get_text()).strip()


def _attribute(node: Tag | None, name: str) -> str:
    """The value of an attribute as text; empty when the node or the attribute is missing or is not text."""
    value = node.get(name) if node is not None else None
    return value.strip() if isinstance(value, str) else ""


def _count(node: Tag | None) -> int | None:
    """A count as the card prints it; ``None`` when the card leaves it out or prints something that is not a whole number."""
    if node is None:
        return None
    digits = _text(node).replace(",", "")
    return int(digits) if digits.isdigit() else None


def _published_iso(value: str | None) -> str:
    """The instant of ``data-t`` as ISO 8601 in UTC, to the second; empty when the value is missing or is not an instant."""
    if not value:
        return ""
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).replace(microsecond=0).isoformat()


def _post_of(card: Tag, processed_at: str) -> dict[str, Any] | None:
    """The record of one card, or ``None`` when the card carries neither a title nor a link.

    What the card leaves out stays empty. The counts and the author are kept
    where the tab's search and the CSV export can read them (``author``) and
    under ``metadata`` (``score`` is the upvotes), as the records of this
    source always did.
    """
    link = card.select_one("a.story__text-link, .sfp-title a")  # around the title until 2026-12-15, inside it since
    title = _text(card.select_one(".story__title, .sfp-title"))
    href = _attribute(link, "href")
    if not title or not href:
        return None
    moment = card.select_one("a.story__time-ago, time")
    return {
        "title": title,
        "url": urljoin(NEWEST_URL, href),
        "source": SOURCE_NAME,
        "published_at": _published_iso(_attribute(moment, "data-t") or _attribute(moment, "datetime")),
        "description": "",
        "author": _text(card.select_one(".story__byline .user-link__name--username, a.sfp-user")).lstrip("@ "),
        "metadata": {
            "api_source": "indiehackers_site",
            "processed_at": processed_at,
            "score": _count(card.select_one("a.story__count--likes .story__count-number")),
            "num_comments": _count(card.select_one("a.story__count--comments .story__count-number")),
        },
    }


def parse_newest_page(html: str, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """The posts of the newest page, in the page's order (newest first), each once.

    A card without a title or a link is left out and counted. A post whose
    date is missing or unreadable is kept, with an empty ``published_at``,
    and counted in a warning.

    Args:
        html: The page as the site serves it.
        now: The time of the run, for ``processed_at``; now (UTC) by default.
            A value without a zone is taken as UTC.

    Returns:
        One record per post.

    Raises:
        IndieHackersUnavailable: When the page carries no list (a redesigned
            page, a profile, a bot check), when no card yields a post, or when
            no post carries its date.
    """
    moment = now or datetime.now(UTC)
    processed_at = (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).isoformat()
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select(_CARD_SELECTOR)
    if not cards:
        raise IndieHackersUnavailable(f"{NEWEST_URL} carries no post list ({len(html)} characters read): the page changed or is not the list")
    posts: list[dict[str, Any]] = []
    seen: set[str] = set()
    left_out = 0
    for card in cards:
        post = _post_of(card, processed_at)
        if post is None:
            left_out += 1
            continue
        if post["url"] in seen:
            continue
        seen.add(post["url"])
        posts.append(post)
    if not posts:
        raise IndieHackersUnavailable(f"{NEWEST_URL}: none of its {len(cards)} post cards carries a title and a link: the card changed")
    undated = sum(1 for post in posts if not post["published_at"])
    if undated == len(posts):
        raise IndieHackersUnavailable(f"{NEWEST_URL}: no post card carries its date: the card changed")
    if left_out:
        logger.warning(f"Post cards without a title and a link, left out: {left_out}")
    if undated:
        logger.warning(f"Posts without a date: {undated}")
    logger.info(f"Parsed {len(posts)} Indie Hackers posts")
    return posts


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


def fetch_newest_posts() -> list[dict[str, Any]]:
    """The newest posts, read from the site in one request.

    Returns:
        The records as ``parse_newest_page`` builds them.

    Raises:
        IndieHackersUnavailable: When the site could not be reached after the
            retries, refused the request, or answered a page that is not the
            list.
    """
    logger.info(f"Fetching {NEWEST_URL}")
    try:
        response = _get(NEWEST_URL)
    except requests.RequestException as exc:
        raise IndieHackersUnavailable(f"{NEWEST_URL} could not be fetched: {exc}") from exc
    reason = refused_reason(response)
    if reason:
        raise IndieHackersUnavailable(f"{NEWEST_URL} did not answer the newest list ({reason})")
    return parse_newest_page(response.content.decode("utf-8", errors="replace"))


def save_posts(posts: list[dict[str, Any]]) -> str:
    """Write the posts to ``data/indie_hackers/posts.json`` and ``posts.csv``.

    Returns:
        The path of the JSON file.
    """
    output_dir = os.path.join(get_project_root(), "data", "indie_hackers")
    ensure_directories(["data/indie_hackers"])

    output_file = os.path.join(output_dir, "posts.json")
    write_json_whole(output_file, posts)
    logger.info(f"Saved {len(posts)} posts to {output_file}")

    csv_file = os.path.join(output_dir, "posts.csv")
    import pandas as pd

    pd.DataFrame(posts).to_csv(csv_file, index=False, encoding="utf-8")
    logger.debug(f"Saved CSV data to {csv_file}")
    return output_file


def main() -> int:
    """Read the newest posts and save them.

    Returns:
        0 when the files were written; 1 when the list could not be read, in
        which case nothing is written and the previous files are left as they
        were.
    """
    logger.info("Starting Indie Hackers ETL process")
    try:
        posts = fetch_newest_posts()
    except IndieHackersUnavailable as exc:
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Indie Hackers ETL failed: {type(exc).__name__}. posts.json is left as it was")
        return 1
    save_posts(posts)
    logger.info(f"Indie Hackers ETL complete: {len(posts)} posts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
