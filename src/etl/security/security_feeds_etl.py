"""Security intelligence ETL — CISA KEV + The Hacker News + SecurityWeek + Krebs on Security.

Four keyless sources merged into one feed (T-050), KEV first:
- CISA Known Exploited Vulnerabilities catalog (official JSON) — the CVEs
  actively exploited in the wild, newest first. Directly relevant to a homelab
  with exposed services.
- The Hacker News RSS — offensive/defensive security research news.
- SecurityWeek RSS — security news and threat research.
- Krebs on Security RSS — security and crime reporting.
(BleepingComputer was evaluated and skipped: Cloudflare challenge, 403.)

A listing that fails is logged and skipped, and the others are still saved. A
run where nothing at all could be read ends with an error and saves nothing.
When the KEV listing is the one that failed, the stack-CVE alert rules are
left as they are until a run reads it again: not read is not "none matches".

A listing that gives nothing, because it failed or because it answered with no
item, costs that listing alone (T-519): the file of the run keeps the items it
had in the previous ``security_latest.json``, as they are there and in its
place (KEV first), and a warning says how many were kept and which listing it
was, or that the previous file held none of it. The kept KEV items are crossed
with the stack like the read ones, so the tab keeps its table and its matches;
the alert rules are synced only when the KEV listing was read, as before.

Since T-081 the KEV records are also crossed against the self-hosted stack
(:mod:`src.etl.security.stack_cves`) and the matches mirrored as HIGH alert
rules (:mod:`src.alerts.rules_store`) — CVEs actively exploited that hit one
of the homelab's own services. The rules are half of what the run owes
(T-386): they are synced before the feeds are saved, and a store that cannot
be read or written ends the run with its error, the previous feeds kept.

Usage:
    uv run python -m src.etl.security.security_feeds_etl

Output:
    data/security/security_latest.json (+ timestamped snapshot) — an envelope
    ``{"generated_at", "items": [...], "stack_matches": [...]}`` where
    ``items`` is the flat merged feed (unchanged shape per record) and
    ``stack_matches`` the per-repo KEV cross matches.
"""

import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any

import feedparser
import requests

from src.alerts import rules_store
from src.alerts.rules_store import sync_stack_cve_rules
from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.news._feed import each_feed_in_its_place, kept_of_missing_feeds
from src.etl.security.stack_cves import match_stack_to_kev, total_stack_matches
from src.exceptions.base import error_text
from src.utils.datetime_utils import zone_name_as_offset
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("src.etl.security.security_feeds_etl")

CISA_KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
# BleepingComputer evaluated and skipped: Cloudflare challenge (403) against
# the scraper UA. These three parse cleanly with the shared UA.
RSS_FEEDS: list[dict[str, str]] = [
    {"url": "https://feeds.feedburner.com/TheHackersNews", "source": "thehackernews", "platform": "thehackernews"},
    {"url": "https://www.securityweek.com/feed/", "source": "securityweek", "platform": "securityweek"},
    {"url": "https://krebsonsecurity.com/feed/", "source": "krebs", "platform": "krebsonsecurity"},
]
KEV_ITEMS_KEPT = 60
LATEST_FILE = "security_latest.json"
# How the warning of a listing that gave nothing ends, by the way it gave nothing (T-519).
COULD_NOT_BE_READ = "the listing could not be read in this run"
GAVE_NO_ITEM = "the listing gave no item in this run"


@with_retry
def fetch_kev() -> list[dict[str, Any]]:
    """Fetch the CISA KEV catalog, newest entries first, as article records."""
    records: list[dict[str, Any]] = []
    logger.info(f"Fetching CISA KEV catalog from {CISA_KEV_URL}")
    try:
        response = requests.get(CISA_KEV_URL, headers={"User-Agent": SCRAPER_DEFAULT_USER_AGENT}, timeout=60)
        response.raise_for_status()
        vulns = response.json().get("vulnerabilities", [])
    except (requests.RequestException, ValueError) as exc:
        logger.error(f"Could not fetch CISA KEV: {error_text(exc)}")  # the class and the status: the message of a request error repeats the address (T-410)
        raise

    vulns.sort(key=lambda v: v.get("dateAdded", ""), reverse=True)
    for vuln in vulns[:KEV_ITEMS_KEPT]:
        cve = vuln.get("cveID", "")
        product = vuln.get("product", "")
        vendor = vuln.get("vendor", "")
        summary = vuln.get("description", "")
        ransomware = vuln.get("knownRansomwareCampaignUse", "Unknown")
        summary_line = f"{summary} — vendor: {vendor} · ransomware use: {ransomware}"
        records.append(
            {
                "source": "cisa_kev",
                "source_category": "vulnerability",
                "title": f"🔴 {cve} — {product}",
                "link": f"https://nvd.nist.gov/vuln/detail/{cve}" if cve else "",
                "published": vuln.get("dateAdded", ""),
                "summary": summary_line[:500],
                "severity": "known-exploited",
                "cve": cve,
                "vendor": vendor,
                "product": product,
                "ransomware_use": ransomware,
                "due_date": vuln.get("dueDate", ""),
                "required_action": vuln.get("requiredAction", "")[:300],
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": "cisa",
                "content_type": "vulnerability_alert",
                "language": "en",
                "region": "global",
            }
        )
    logger.info(f"Retrieved {len(records)} recent KEV entries (catalog: {len(vulns)} total)")
    return records


def _parse_date(published_raw: str) -> str:
    """Parse an RSS date string to ISO format, falling back to the raw value.

    A date that ends in a zone name of the table (``GMT``, ``UT``, ``CET``) keeps its offset, on every machine (T-390, T-482). Until
    T-482 this reader asked ``strptime`` with ``%Z`` as well, which reads ``GMT`` without its zone and knows no other name but
    those of the machine. One that ends in any other zone name stays as it was written, and one line names the zone.
    """
    if not published_raw:
        return ""
    offset_form = zone_name_as_offset(published_raw, logger=logger)
    for fmt in ("%a, %d %b %Y %H:%M:%S %z",):
        try:
            return datetime.strptime(offset_form, fmt).isoformat()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(published_raw.replace("Z", "+00:00")).isoformat()
    except ValueError:
        return published_raw


def _fetch_rss_feed(feed: dict[str, str]) -> list[dict[str, Any]]:
    """Fetch and normalize one security news RSS feed."""
    entries: list[dict[str, Any]] = []
    logger.info(f"Fetching security feed {feed['source']} from {feed['url']}")
    try:
        response = requests.get(feed["url"], headers={"User-Agent": SCRAPER_DEFAULT_USER_AGENT}, timeout=30)
        response.raise_for_status()
        parsed = feedparser.parse(response.content)
        if parsed.bozo:
            # The class of the error, and its message when it quotes no address (T-410)
            logger.warning(f"Feed parse warning ({feed['source']}): {error_text(parsed.bozo_exception)}")
    except requests.RequestException as exc:
        logger.error(f"Could not fetch {feed['source']}: {error_text(exc)}")  # the class and the status: the message of a request error repeats the address (T-410)
        raise

    for entry in parsed.entries:
        summary = ""
        if hasattr(entry, "summary") and entry.summary:
            summary = re.sub(r"<[^>]+>", "", entry.summary).strip()
        entries.append(
            {
                "source": feed["source"],
                "source_category": "security_news",
                "title": entry.get("title", ""),
                "link": entry.get("link", ""),
                "published": _parse_date(entry.get("published", "")),
                "summary": summary[:500],
                "severity": "news",
                "fetched_at": datetime.now(UTC).isoformat(),
                "platform": feed["platform"],
                "content_type": "news_article",
                "language": "en",
                "region": "global",
            }
        )
    logger.info(f"Retrieved {len(entries)} items from {feed['source']}")
    return entries


def _read_listing(source: str, listing: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]] | None:
    """Read one listing of the merged feed, skipping it when it fails.

    The listing logs its own error before it raises; a failed one costs only
    itself, the other sources are still merged and saved. ``None`` is a listing
    that failed; an empty list is one that answered with no item.
    """
    try:
        return listing()
    except (requests.RequestException, ValueError):  # what a listing logs before it raises; anything else still fails the whole run, as it always did
        logger.warning(f"Skipping {source} in the security feed: it could not be read, the other sources are still saved")
        return None


def fetch_security_feed(missing: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], bool]:
    """Fetch every security source and merge into one feed (KEV first).

    A listing that fails is logged and skipped so the others are still saved.
    An empty answer means nothing at all could be read: ``main`` fails the run.
    Returns the merged entries and whether the KEV listing was read: when it was
    not, its matches are unknown, and unknown must not pass for "none".

    Args:
        missing: A dict the caller owns. Each listing that gave no item in this run, because it could not be read or
            because it answered with nothing, gets an item: the ``source`` of its records, and the words that end its
            warning, for ``keep_missing_feeds`` (T-519). Nothing is written when it is None.
    """
    read = [("cisa_kev", _read_listing("CISA KEV", fetch_kev)), *((feed["source"], _read_listing(feed["source"], partial(_fetch_rss_feed, feed))) for feed in RSS_FEEDS)]
    entries = [entry for _, items in read for entry in items or []]
    if missing is not None:
        missing.update((source, COULD_NOT_BE_READ if items is None else GAVE_NO_ITEM) for source, items in read if not items)
    logger.info(f"Security feed merged: {len(entries)} items")
    return entries, read[0][1] is not None


def keep_missing_feeds(entries: list[dict[str, Any]], missing: dict[str, str]) -> list[dict[str, Any]]:
    """The entries of the run with those of the listings that gave nothing, kept from the previous file (T-519).

    A listing that failed, or that answered with no item, took its items out of the file until it gave some again, and the
    run ended well: without KEV the tab was left without its table and without its matches with the stack. Each listing of
    ``missing`` now gives the items it has in the previous ``security_latest.json``, the ones under ``items``, as they are
    there, dates and all, in its place: KEV first, then the feeds in the order of ``RSS_FEEDS``, as every run. One warning
    per listing names it and says how many were kept, or that the previous file held none of them (T-438): never an
    address. A previous file that is there and cannot be read whole ends the run with its error before anything is written
    (T-496). The previous file is not read while ``missing`` is empty. The reading and the warnings are those of the helper
    of ``src.etl.news._feed``.

    Args:
        entries: The entries that were read.
        missing: The ``source`` of each listing that gave nothing in this run, with the words that end its warning.

    Returns:
        ``entries`` with the kept ones, each listing in its place.

    Raises:
        ETLError: The previous file is there and cannot be read whole.
    """
    if not missing:
        return entries
    previous_file = os.path.join(get_project_root(), "data", "security", LATEST_FILE)
    kept = kept_of_missing_feeds(
        missing, previous_file, by="source", record="item", records="items", logger=logger, named={"cisa_kev": "CISA KEV"}, under="items"
    )  # the KEV listing is named as its other lines name it
    return each_feed_in_its_place(entries, kept, ("cisa_kev", *(feed["source"] for feed in RSS_FEEDS)), "source")


def save_security_entries(entries: list[dict[str, Any]], stack_matches: list[dict[str, Any]] | None = None) -> None:
    """Persist the security feed under ``data/security/`` as an envelope.

    The payload is ``{"generated_at", "items", "stack_matches"}`` — the flat
    merged feed plus the KEV-vs-stack cross matches (T-081). Readers that only
    need the feed consume ``items``; the Security tab shows both.
    """
    if not entries:
        logger.info("No security entries to save. Skipping.")
        return
    payload: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "items": entries,
        "stack_matches": stack_matches or [],
    }
    output_dir = os.path.join(get_project_root(), "data", "security")
    ensure_directories([output_dir])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    latest = os.path.join(output_dir, LATEST_FILE)
    snapshot = os.path.join(output_dir, f"security_{timestamp}.json")
    for path in (snapshot, latest):
        write_json_whole(path, payload)
    logger.info(f"Saved {len(entries)} security entries ({total_stack_matches(payload['stack_matches'])} stack matches) to {latest}")


def _sync_stack_cve_alerts(stack_matches: list[dict[str, Any]]) -> None:
    """Mirror stack-matching KEV CVEs into the shared alert store, before the feeds are saved.

    The rules are half of what the run owes (T-386): a store that cannot be
    read or written raises here and the run ends with that error, the previous
    feeds kept. Only the store's own error is caught, to log its type; nothing
    else is taken from the caller.
    """
    try:
        counts = sync_stack_cve_rules(stack_matches)
    except rules_store.RulesStoreError as exc:  # the type alone: it is what the common log keeps of the failure
        logger.error(f"Security feeds ETL: the stack-CVE alert rules were not synced ({type(exc).__name__}); the store stays as it was")
        raise
    logger.info(
        f"Stack CVE alert rules: {counts['created']} created, {counts['updated']} updated, {counts['unchanged']} unchanged, {counts['resolved']} resolved ({total_stack_matches(stack_matches)} active matches)"
    )


def main() -> None:
    """Run the security feeds ETL.

    Raises:
        RuntimeError: When not one listing could be read. Nothing was saved and the previous file is kept.
        rules_store.RulesStoreError: When the alert-rule store cannot be read or written. Nothing was saved
            either: the rules are synced before the feeds.
    """
    logger.info("Starting security feeds ETL")
    try:
        missing: dict[str, str] = {}  # the listings that gave nothing, and why: their items of the previous file are kept (T-519)
        entries, kev_read = fetch_security_feed(missing)
        if not entries:
            raise RuntimeError("Security feeds ETL read nothing: every source failed or answered with no items (see the errors above); nothing was saved and the previous file is kept")
        entries = keep_missing_feeds(entries, missing)  # what was read alone decides whether the run fails: a kept item never saves it
        stack_matches = match_stack_to_kev([e for e in entries if e.get("source") == "cisa_kev"])  # the kept KEV items too: the file keeps its matches with the stack
        if kev_read:
            _sync_stack_cve_alerts(stack_matches)  # before the save: a store that fails ends the run with the previous feeds kept
        else:
            # No KEV entry because the listing failed, not because none matches: syncing would retire every stack-CVE alert rule
            logger.warning("CISA KEV could not be read: the stack-CVE alert rules are left as they are until it is")
        save_security_entries(entries, stack_matches)
        logger.info(f"Security feeds ETL complete: {len(entries)} items, {total_stack_matches(stack_matches)} stack matches.")
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + alert sync + save)
        logger.error(f"Security feeds ETL failed: {error_text(exc)}")  # the class and the status: the message of a request error repeats the address (T-410)
        raise


if __name__ == "__main__":
    main()
