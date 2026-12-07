"""ABTorrents, a private tracker of audiobooks, read through its RSS feed (T-135).

The address of the feed carries the account's passkey, so it comes from the environment as ``ABTORRENTS_RSS_URL``
and is handled as the secret it is:

- the log names the host of the tracker and the status of an answer, never the address; the exceptions of the
  HTTP library quote it, so they are handled where they are raised and never leave ``fetch_feed``;
- a record keeps no link with the passkey: a parameter called like a credential (``passkey``, ``auth_key``, ...)
  loses its value in every link, and every value of the feed address that looks like a key is replaced by
  ``<passkey>`` wherever the feed repeats it, in a link as in a description;
- the body is parsed from bytes, so the address is never handed to the parser;
- urllib3 writes the request line, passkey included, at DEBUG: its logger is kept at INFO for the run.

Without the variable the run skips, like the opt-in game trackers: one line in the log, exit code 0, nothing
written, and the previous file stays. With it, one request a run and no retry: a tracker that refuses (4xx), does
not answer, answers something that is not a feed, or a feed that stops before its first entry is a failed run (exit
1), and the previous file stays too. A feed that is read and lists no entry is an answer: an empty list is written,
and the exit code is 0.

Usage:
    uv run python src/etl/goldigging/abtorrents_etl.py

Output:
    - data/goldigging_scavenging/output/abtorrents_rss_entries.json, one record per torrent: the display shape
      of the «Shopping + Scavenging» tab (title, link, published, summary, category, source) and what the feed
      says of the torrent (size, type, tags, author, guid, comments link). The size leads the summary.
"""

import json
import logging
import os
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

import feedparser
import requests

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.exceptions.base import error_text
from src.utils.file_system import get_project_root
from src.utils.logging import get_logger
from src.utils.text import html_to_text

logger = get_logger("src.etl.goldigging.abtorrents_etl")

ENV_KEY = "ABTORRENTS_RSS_URL"
CATEGORY = "abtorrents"
OUTPUT_FILE = Path("data/goldigging_scavenging/output/abtorrents_rss_entries.json")
HEADERS = {"User-Agent": SCRAPER_BRANDED_USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8"}
REQUEST_TIMEOUT = 30
REDACTED = "<passkey>"

# The names a tracker gives the account's credentials in the links of its feed.
CREDENTIAL_PARAMS = frozenset(
    {"passkey", "pass", "password", "passwd", "pw", "auth", "auth_key", "authkey", "api_key", "apikey", "key", "token", "secret", "rsskey", "rss_key", "u", "uid", "user", "user_id", "userid", "tp"}
)
# Below this length a value of the feed address is a category or a label, not a key.
KEY_LENGTH = 12

_QUERY_VALUE = re.compile(r"([?&])([^=&#]+)=([^&#]*)")


class ABTorrentsError(Exception):
    """The feed could not be read. The message names the host and the status, or the class of the failure: never the address."""


# --- The secret ---


def _looks_like_key(value: str) -> bool:
    """A value long enough to be a key and mixed like one: a plain word of the same length is a label."""
    return len(value) >= KEY_LENGTH and not value.isalpha() and any(character.isdigit() for character in value)


def secret_values(url: str) -> list[str]:
    """What in the feed address identifies the account, longest first: the address, its user info, and every parameter value and path segment that looks like a key."""
    parts = urlsplit(url)
    secrets = {url}
    secrets.update(value for _, value in parse_qsl(parts.query, keep_blank_values=True) if _looks_like_key(value))
    secrets.update(segment for segment in parts.path.split("/") if _looks_like_key(segment))
    if "@" in parts.netloc and len(parts.netloc.rsplit("@", 1)[0]) >= KEY_LENGTH:
        secrets.add(parts.netloc.rsplit("@", 1)[0])
    return sorted((secret for secret in secrets if secret), key=len, reverse=True)


def _redactor(url: str, secrets: list[str]) -> Callable[[str], str]:
    """A function that replaces every secret in a text, the longest first.

    The address itself counts only whole: a link that starts with it and goes on is not the address, and its key
    is replaced on its own.
    """
    if not secrets:
        return lambda text: text
    alternatives = [re.escape(url) + r"(?![\w/?&#=%~-])", *(re.escape(secret) for secret in secrets if secret != url)]
    pattern = re.compile("|".join(alternatives))
    return lambda text: pattern.sub(REDACTED, text)


def _clean_url(url: str) -> str:
    """A link of the feed with the value of every credential parameter replaced, whatever that value is; the rest byte for byte."""
    return _QUERY_VALUE.sub(lambda match: f"{match[1]}{match[2]}={REDACTED if match[2].lower() in CREDENTIAL_PARAMS else match[3]}", url)


def _location(url: str) -> str:
    """Where the feed lives, without its query and its user info: what feedparser needs to complete a relative link."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.hostname or "", parts.path, "", ""))


# --- The feed ---


def _text(value: Any) -> str:
    """A field of the feed as plain text: markup out, entities decoded, whitespace collapsed."""
    return html_to_text(value) if isinstance(value, str) else ""


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _human_size(size_bytes: int) -> str:
    size = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}".replace(".", ",")
        size /= 1024
    return f"{size:.1f} TB".replace(".", ",")


def _published(entry: Any) -> str:
    """The date of an entry as ISO 8601 in UTC; the raw text when the date of the feed could not be read."""
    moment = entry.get("published_parsed") or entry.get("updated_parsed")
    if moment:
        return datetime(moment.tm_year, moment.tm_mon, moment.tm_mday, moment.tm_hour, moment.tm_min, moment.tm_sec, tzinfo=UTC).isoformat()
    return str(entry.get("published") or entry.get("updated") or "")


def _enclosure(entry: Any) -> dict[str, Any]:
    """The enclosure of an entry: feedparser keeps it under ``links`` with rel ``enclosure``, older versions under ``enclosures``."""
    for link in entry.get("links") or []:
        if isinstance(link, dict) and link.get("rel") == "enclosure":
            return link
    return next((item for item in entry.get("enclosures") or [] if isinstance(item, dict)), {})


def build_record(entry: Any, redact: Callable[[str], str]) -> dict[str, Any] | None:
    """One torrent of the feed in the display shape of the tab, with what the feed says of it; None without a title."""
    title = redact(_text(entry.get("title")))
    if not title:
        return None
    enclosure = _enclosure(entry)
    size_bytes = _int(enclosure.get("length"))
    size = _human_size(size_bytes) if size_bytes is not None else ""
    description = redact(_text(entry.get("summary") or entry.get("description")))
    summary = " · ".join(part for part in (f"Tamaño: {size}" if size else "", description) if part)
    return {
        "title": title,
        "link": _clean_url(redact(str(entry.get("link") or ""))),
        "published": redact(_published(entry)),
        "summary": summary,
        "category": CATEGORY,
        "source": CATEGORY,
        "size": size,
        "size_bytes": size_bytes,
        "torrent_type": str(enclosure.get("type") or ""),
        "tags": [tag for tag in (redact(_text(item.get("term"))) for item in entry.get("tags") or [] if isinstance(item, dict)) if tag],
        "author": redact(_text(entry.get("author"))),
        "guid": redact(str(entry.get("id") or "")),
        "comments": _clean_url(redact(str(entry.get("comments") or ""))),
    }


def build_records(parsed: Any, url: str) -> list[dict[str, Any]]:
    """The records of a parsed feed, in its order, with the secrets of ``url`` taken out; an entry without a title is left out."""
    redact = _redactor(url, secret_values(url))
    return [record for entry in parsed.entries if (record := build_record(entry, redact))]


def fetch_feed(url: str) -> Any:
    """One request, no retry. ABTorrentsError when the tracker refused, did not answer, answered something that is not a feed or a feed that stops before its first entry.

    The error is raised outside the ``except``: the exception of the library, which quotes the address, is not kept
    in the chain of ours, not even hidden there.
    """
    host = urlsplit(url).hostname or "?"
    failure = None
    try:
        response = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        failure = f"no answer ({type(exc).__name__})"
    if failure is None:
        if response.status_code != 200:
            failure = f"HTTP {response.status_code}"
        else:
            return _parse(response, url, host)
    raise ABTorrentsError(f"{host}: {failure}")


def _parse(response: requests.Response, url: str, host: str) -> Any:
    """The body as a feed; the location of the feed completes relative links and carries no query."""
    parsed = feedparser.parse(
        BytesIO(response.content),
        response_headers={"content-type": response.headers.get("Content-Type") or "application/xml", "content-location": _location(url)},
    )
    if not parsed.get("version"):  # a login or error page: feedparser recognized no feed
        raise ABTorrentsError(f"{host}: the answer is not a feed")
    if parsed.get("bozo") and not parsed.entries:  # the header names a feed and the body ends before any entry: nothing was read
        raise ABTorrentsError(f"{host}: the feed is not well formed and no entry could be read")
    if parsed.get("bozo"):
        logger.warning(f"ABTorrents: {host}: the feed is not well formed; {len(parsed.entries)} of its entries could be read")
    return parsed


# --- Output ---


def _save(records: list[dict[str, Any]], output_path: Path) -> None:
    """Write the file in one step, so that a failed write leaves the previous file whole for the dashboard."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    partial_path = output_path.with_name(output_path.name + ".partial")
    try:
        partial_path.write_text(json.dumps(records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(partial_path, output_path)
    except OSError:
        partial_path.unlink(missing_ok=True)
        raise


def main() -> None:
    """Read the feed once; the exit code tells the scheduler whether the file is fresh."""
    url = (os.getenv(ENV_KEY) or "").strip()
    if not url:
        logger.info(f"ABTorrents ETL skipped: {ENV_KEY} is not set")
        return

    logger.info("Starting ABTorrents ETL")
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ABTorrentsError(f"{ENV_KEY} is not an http(s) address")
        logging.getLogger("urllib3").setLevel(logging.INFO)
        records = build_records(fetch_feed(url), url)
    except ABTorrentsError as e:
        # The class of the error, then its message: the host of the tracker without its scheme, and the status or the class of the failure.
        # Never the address, which carries the passkey (T-410)
        logger.error(f"ABTorrents ETL failed: {error_text(e)}")
        sys.exit(1)
    except Exception as e:  # broad by design: an error of the parser may quote the feed, so only its class is logged
        logger.error(f"ABTorrents ETL failed: {type(e).__name__}")
        sys.exit(1)

    output_path = Path(get_project_root()) / OUTPUT_FILE
    try:
        _save(records, output_path)
    except OSError as e:
        logger.error(f"ABTorrents ETL failed: cannot write {output_path} ({type(e).__name__})")
        sys.exit(1)
    if not records:
        logger.warning(f"ABTorrents: the feed lists no entry; an empty list is written to {output_path}")
    logger.info(f"Saved {len(records)} ABTorrents entries to {output_path}")


if __name__ == "__main__":
    main()
