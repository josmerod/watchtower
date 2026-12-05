"""Mi stack release radar ETL — GitHub releases of the self-hosted stack.

Tracks new releases of the services that power the homelab (n8n, Home
Assistant, Immich, Jellyfin, ArchiSteamFarm, Tdarr) through GitHub's keyless
``releases.atom`` feeds, feeding the Tech Radar tab's "Mi stack" subtab
(spec 13 TR-F4).

A feed that cannot be read, or that holds no release, leaves its repository
out and the run goes on. With fewer than half of the repositories read the
previous files stay, and the run ends as a partial one; when not one
repository gives a release, the run fails instead of exiting 0: a dead
source is not a quiet day.

Usage:
    uv run python -m src.etl.github.stack_releases_etl

Output:
    data/github/stack_releases_{timestamp}.json + stack_releases_latest.json
    + run_summary_latest.json (beside the data files, as it always was)
    data/github/output/run_summary_{timestamp}.json + run_summary_latest.json

The run summary the Metrics tab reads is the one under ``output/``: the fields
``BaseETL`` writes, with the naive UTC times every summary there carries. A run
that fails leaves only that one, saying that it failed; a partial run writes
nothing, as before.
"""

import html
import json
import os
import re
import shutil
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

import feedparser
import requests

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.utils.datetime_utils import utc_now
from src.utils.file_system import ensure_directories, get_project_root
from src.utils.logging import get_logger
from src.utils.retry import with_retry

logger = get_logger("StackReleasesETL")

OUTPUT_SUBDIR = "data/github"
ETL_NAME = "stack_releases"
SUMMARY_SUBDIR = "output"  # under OUTPUT_SUBDIR: where the Metrics tab reads the run summaries of every ETL
DEFAULT_MAX_RELEASES = 5  # per-repo cap keeping the feed signal > noise
SUMMARY_MAX_CHARS = 200
FEED_DELAY_SECONDS = 1.0  # polite pacing between GitHub feed fetches
REQUEST_TIMEOUT = 30

# The self-hosted stack (spec 13 TR-F4). Repo choices, probed live
# 2026-08-28 (all feeds exist and return atom with ``updated_parsed``):
# - n8n-io/n8n — automation; versioned releases plus rolling "beta"/"stable"
#   tags, the cap filters the noise.
# - home-assistant/core — chosen over operating-system/addons: the stack runs
#   HA as a container, so core is the version that actually updates (the OS
#   repo only matters for HAOS appliance installs and moves ~monthly). Core
#   publishes often (patch + beta cadence), so it gets a tighter cap of 3.
# - immich-app/immich, jellyfin/jellyfin — media stack.
# - JustArchiNET/ArchiSteamFarm — frequent stable releases.
# - HaveAGitGat/Tdarr — the feed exists but GitHub releases stopped in 2020
#   (updates ship through the app's own channel); kept for completeness, the
#   stale entries simply sort last by date.
STACK_REPOS: list[dict[str, Any]] = [
    {"owner": "n8n-io", "repo": "n8n", "label": "n8n", "max_releases": DEFAULT_MAX_RELEASES},
    {"owner": "home-assistant", "repo": "core", "label": "home-assistant", "max_releases": 3},
    {"owner": "immich-app", "repo": "immich", "label": "immich", "max_releases": DEFAULT_MAX_RELEASES},
    {"owner": "jellyfin", "repo": "jellyfin", "label": "jellyfin", "max_releases": DEFAULT_MAX_RELEASES},
    {"owner": "JustArchiNET", "repo": "ArchiSteamFarm", "label": "ArchiSteamFarm", "max_releases": DEFAULT_MAX_RELEASES},
    {"owner": "HaveAGitGat", "repo": "Tdarr", "label": "Tdarr", "max_releases": DEFAULT_MAX_RELEASES},
]


def _releases_atom_url(owner: str, repo: str) -> str:
    """Return the keyless GitHub releases.atom URL for one repository."""
    return f"https://github.com/{owner}/{repo}/releases.atom"


@with_retry
def _fetch_feed(url: str) -> bytes:
    """Fetch one atom feed, retrying transient network/HTTP errors."""
    response = requests.get(url, headers={"User-Agent": SCRAPER_DEFAULT_USER_AGENT}, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.content


def _tag_from_link(link: str) -> str:
    """Extract the tag from a releases.atom entry link/id URL.

    Links look like ``https://github.com/{owner}/{repo}/releases/tag/{tag}``
    with the tag percent-encoded; returns ``""`` for unexpected shapes.
    """
    match = re.search(r"/releases/tag/([^/?#]+)$", link or "")
    return unquote(match.group(1)) if match else ""


def _version_from_tag(tag: str) -> str:
    """Normalize a release tag into a bare version string.

    Strips scoped-package prefixes (``n8n@2.36.8`` → ``2.36.8``) and a
    leading ``v``/``V`` (``v3.1.0`` → ``3.1.0``); falls back to the raw tag.
    """
    version = re.sub(r"^[^@]*@", "", tag).lstrip("vV")
    return version or tag


def _summarize(notes_html: str) -> str:
    """Reduce release-note HTML/markdown to a short plain-text first sentence.

    Strips HTML tags and entities, removes common markdown decoration,
    collapses whitespace and keeps at most the first sentence (hard-capped
    at ``SUMMARY_MAX_CHARS`` characters).
    """
    text = re.sub(r"<[^>]+>", " ", notes_html or "")
    text = html.unescape(text)
    # Markdown decoration that survives tag stripping (links, images,
    # emphasis, inline code, headings, bullet dashes).
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)  # images
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)  # links -> label
    text = re.sub(r"[`*_#>|]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    first_sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    summary = first_sentence or text
    if len(summary) > SUMMARY_MAX_CHARS:
        summary = summary[: SUMMARY_MAX_CHARS - 1].rstrip() + "…"
    return summary


def _iso_from_parsed(parsed: Any, fallback_raw: str) -> str:
    """Convert feedparser's ``updated_parsed``/``published_parsed`` to ISO UTC.

    Atom feeds expose ``<updated>`` instead of ``<published>`` — prefer
    ``updated_parsed`` and fall back to ``published_parsed``, then to the raw
    string (mirrors ``reddit_unified_etl``). Returns ``""`` when undatable.
    """
    if isinstance(parsed, time.struct_time):
        try:
            return datetime(*parsed[:6], tzinfo=UTC).isoformat()
        except (TypeError, IndexError, ValueError):
            return ""
    return fallback_raw or ""


def parse_repo_releases(content: bytes, repo_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse one repo's releases.atom body into normalized release items."""
    feed = feedparser.parse(content)
    releases: list[dict[str, Any]] = []
    for entry in feed.entries[: repo_cfg.get("max_releases", DEFAULT_MAX_RELEASES)]:
        link = entry.get("link", "") or entry.get("id", "")
        tag = _tag_from_link(link)
        parsed_date = getattr(entry, "updated_parsed", None) or getattr(entry, "published_parsed", None)
        releases.append(
            {
                "repo": repo_cfg["repo"],
                "owner": repo_cfg["owner"],
                "tag": tag,
                "version": _version_from_tag(tag),
                "title": entry.get("title", tag) or tag,
                "link": link,
                "published": _iso_from_parsed(parsed_date, entry.get("updated", "") or entry.get("published", "")),
                "summary": _summarize(entry.get("summary", "")),
                "source": "github_releases",
                "source_category": "mi_stack",
                "fetched_at": datetime.now(UTC).isoformat(),
            }
        )
    return releases


def _note_error(stats: dict[str, Any] | None, repo_cfg: dict[str, Any], url: str, exc: Exception) -> None:
    """Keep one failed reading for the run summary, as ``BaseETL`` keeps its errors: when, what, the type, and which repository.

    ``stats`` is ``None`` for a caller that asks for one repository alone and keeps no count.
    """
    if stats is not None:
        stats["errors_detail"].append(
            {"timestamp": utc_now().isoformat(), "message": f"Could not fetch {url}: {exc}", "type": type(exc).__name__, "context": {"repo": f"{repo_cfg['owner']}/{repo_cfg['repo']}"}}
        )


def fetch_repo_releases(repo_cfg: dict[str, Any], *, stats: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Fetch and parse one stack repo's releases feed; failures return ``[]`` and are counted in ``stats`` when it is given."""
    url = _releases_atom_url(repo_cfg["owner"], repo_cfg["repo"])
    logger.info(f"Fetching releases feed for {repo_cfg['owner']}/{repo_cfg['repo']}")
    try:
        content = _fetch_feed(url)
    except requests.RequestException as exc:
        logger.error(f"Could not fetch {url}: {exc}")
        _note_error(stats, repo_cfg, url, exc)
        return []
    releases = parse_repo_releases(content, repo_cfg)
    logger.info(f"Retrieved {len(releases)} releases from {repo_cfg['owner']}/{repo_cfg['repo']}")
    return releases


def fetch_stack_releases() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch every stack repo feed; return date-sorted releases plus stats.

    A dead feed yields an empty list instead of aborting the run, so one
    flaky repo never takes the whole radar down. ``stats["errors_detail"]``
    holds one entry per feed that could not be read; a feed that answers
    without a release is not an error, only a repository not read.
    """
    all_releases: list[dict[str, Any]] = []
    stats: dict[str, Any] = {"repos_total": len(STACK_REPOS), "repos_ok": 0, "releases_per_repo": {}, "errors_detail": []}
    for index, repo_cfg in enumerate(STACK_REPOS):
        releases = fetch_repo_releases(repo_cfg, stats=stats)
        stats["releases_per_repo"][repo_cfg["repo"]] = len(releases)
        if releases:
            stats["repos_ok"] += 1
        all_releases.extend(releases)
        if index < len(STACK_REPOS) - 1:
            time.sleep(FEED_DELAY_SECONDS)
    all_releases.sort(key=lambda r: r.get("published") or "", reverse=True)
    logger.info(f"Fetched {len(all_releases)} releases across {stats['repos_ok']}/{stats['repos_total']} stack repos")
    return all_releases, stats


def _counts(stats: dict[str, Any]) -> dict[str, Any]:
    """This ETL's own figures for a run summary: the repositories, how many gave a release, and what each gave."""
    return {
        "repos_total": stats.get("repos_total", 0),
        "repos_ok": stats.get("repos_ok", 0),
        "releases_per_repo": stats.get("releases_per_repo", {}),
        "repos": [f"{cfg['owner']}/{cfg['repo']}" for cfg in STACK_REPOS],
    }


def _run_summary(status: str, started: datetime, records: int, errors: list[dict[str, Any]], counts: dict[str, Any], output_dir: str) -> dict[str, Any]:
    """The run summary in the shape ``BaseETL.run()`` writes, plus the figures of this ETL (``counts``).

    ``status`` is ``ok`` (the releases were saved) or ``failed``: this ETL never ends a saved run empty, it fails
    instead. The times are naive UTC, as in every summary under ``output/``: the orchestrator compares them with
    its own clock. A saved run is a success even with errors in it, as the summary beside the data files says;
    only a run that read nothing fails.
    """
    ended = utc_now()
    begin = started.replace(tzinfo=None) if started.tzinfo else started
    return {
        "etl_name": ETL_NAME,
        "start_time": begin.isoformat(),
        "end_time": ended.isoformat(),
        "duration_seconds": (ended - begin).total_seconds(),
        "records_extracted": records,
        "records_transformed": records,
        "records_loaded": records,
        "records_failed": 0,
        "error_count": len(errors),
        "errors_detail": errors,
        "checkpoint_status": None,
        "success": status == "ok",
        "status": status,
        "empty_streak": 0,
        "last_records_at": ended.isoformat() if records else None,
        **counts,
        "output_dir": output_dir,
    }


def _write_run_summaries(output_dir: str, run_summary: dict[str, Any]) -> None:
    """Write the run summary where the Metrics tab reads it: a dated file and its ``run_summary_latest.json`` twin, the same bytes."""
    folder = os.path.join(output_dir, SUMMARY_SUBDIR)
    ensure_directories([folder])
    text = json.dumps(run_summary, indent=2, ensure_ascii=False)
    for name in (f"run_summary_{utc_now().strftime('%Y%m%d_%H%M%S')}.json", "run_summary_latest.json"):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write(text)


def _note_failed_run(start_time: datetime, stats: dict[str, Any], errors: list[dict[str, Any]], exc: Exception) -> None:
    """Leave the summary of a run that raised under ``output/``: what was read until then, and the error itself.

    Best-effort: a summary that cannot be written is logged, and never replaces the error of the run.
    """
    if not errors:
        errors = [{"timestamp": utc_now().isoformat(), "message": str(exc), "type": type(exc).__name__}]
    output_dir = os.path.join(get_project_root(), OUTPUT_SUBDIR)
    try:
        _write_run_summaries(output_dir, _run_summary("failed", start_time, 0, errors, _counts(stats), output_dir))
    except OSError as failure:
        logger.error(f"Could not write the run summary of the failed run: {failure}")


def save_stack_releases(releases: list[dict[str, Any]], stats: dict[str, Any], start_time: datetime | None = None) -> bool:
    """Persist releases under ``data/github/``; return whether files were written.

    Writes a timestamped snapshot, ``stack_releases_latest.json``, a
    ``run_summary_latest.json`` beside them with the fields other ETLs expose,
    and the same run as ``BaseETL`` writes it under ``output/``. Graceful
    failure: an empty run or a partial run (less than half the repos answered)
    keeps the previous last-good ``*_latest.json`` untouched.
    """
    if not releases:
        logger.warning("No releases fetched — keeping previous latest file")
        return False
    if stats.get("repos_ok", 0) < (stats.get("repos_total", 0) + 1) // 2:
        logger.warning(f"Partial run ({stats.get('repos_ok', 0)}/{stats.get('repos_total', 0)} repos) — keeping previous latest file")
        return False

    output_dir = os.path.join(get_project_root(), OUTPUT_SUBDIR)
    ensure_directories([output_dir])
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    snapshot_file = os.path.join(output_dir, f"stack_releases_{timestamp}.json")
    with open(snapshot_file, "w", encoding="utf-8") as f:
        json.dump(releases, f, indent=2, ensure_ascii=False)

    latest_file = os.path.join(output_dir, "stack_releases_latest.json")
    shutil.copy2(snapshot_file, latest_file)

    end_time = datetime.now(UTC)
    started = start_time or end_time
    run_summary = {
        "etl_name": ETL_NAME,
        "start_time": started.isoformat(),
        "end_time": end_time.isoformat(),
        "duration_seconds": (end_time - started).total_seconds(),
        "records_extracted": len(releases),
        "records_transformed": len(releases),
        "records_loaded": len(releases),
        "records_failed": 0,
        "error_count": stats.get("repos_total", 0) - stats.get("repos_ok", 0),
        "success": True,
        **_counts(stats),
        "output_dir": output_dir,
    }
    with open(os.path.join(output_dir, "run_summary_latest.json"), "w", encoding="utf-8") as f:
        json.dump(run_summary, f, indent=2, ensure_ascii=False)
    _write_run_summaries(output_dir, _run_summary("ok", started, len(releases), stats.get("errors_detail", []), _counts(stats), output_dir))

    logger.info(f"Saved {len(releases)} stack releases to {latest_file}")
    return True


def main() -> None:
    """Run the mi-stack GitHub releases ETL.

    Raises:
        RuntimeError: When not one repository gives a release. Nothing was saved, and the previous files are
            left in place. A partial run (some repositories, fewer than half) ends as it always did.
    """
    logger.info("Starting mi-stack GitHub releases ETL")
    start_time = datetime.now(UTC)
    stats: dict[str, Any] = {}
    errors: list[dict[str, Any]] = []
    try:
        releases, stats = fetch_stack_releases()
        errors = stats["errors_detail"]
        if not stats["repos_ok"]:
            raise RuntimeError(f"Mi-stack releases ETL read nothing: {stats['repos_ok']}/{stats['repos_total']} stack repos gave a release; nothing was saved and the previous file is kept")
        if save_stack_releases(releases, stats, start_time=start_time):
            logger.info(f"Mi-stack ETL complete: {len(releases)} releases from {stats['repos_ok']}/{stats['repos_total']} repos.")
        else:
            logger.warning("Mi-stack ETL produced no usable data; previous outputs kept.")
    except Exception as exc:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        logger.error(f"Mi-stack ETL failed: {exc}")
        _note_failed_run(start_time, stats, errors, exc)
        raise


if __name__ == "__main__":
    main()
