"""Weekly digest ETL (T-054) — "last week" summary compiled from local files.

Reads the latest snapshots produced by other ETLs and watchers (cross-source
trends, tech radar sources, CoinGecko markets, courses watcher, data
freshness) and writes a single digest document rendered by the 📅 Digest
dashboard tab.

No network access: this ETL only reads other components' JSON outputs, so it
is idempotent, cheap and safe to run on every orchestrator cycle. Missing
inputs degrade to empty sections — never a crash.

Usage:
    uv run python src/etl/analytics/weekly_digest_etl.py

Output:
    - data/insights/digest_latest.json
    - data/insights/digest_<YYYYMMDD>.json
    - data/insights/run_summary_latest.json (beside the digest, as it always was)
    - data/insights/output/run_summary_<timestamp>.json + run_summary_latest.json

The run summary the Metrics tab reads is the one under ``output/``: the fields
``BaseETL`` writes, with the times every summary there carries, each naming its zone (T-409), around
the figures of the digest. A digest with not one item is an ``empty`` run that
ends well; a run that raises leaves only a summary saying that it failed.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.etl.analytics.trends_etl import tokenize_title
from src.etl.run_summary import build_run_summary, note_failed_run, previous_run_summary, the_error_itself, write_run_summaries
from src.exceptions.base import error_text
from src.utils.datetime_utils import in_utc, sortable_date, utc_now, utc_stamp
from src.utils.file_system import get_project_root, write_json_whole
from src.utils.logging import get_logger

logger = get_logger("src.etl.analytics.weekly_digest_etl")

ETL_NAME = "weekly_digest"
LOOKBACK_DAYS = 7
MAX_TERMS = 10
MAX_RADAR_ITEMS = 10
MAX_MOVERS = 3
# The calendar day of the digest is València's; its stamps are aware instants in UTC, as every stamp since T-390.
_VALENCIA = ZoneInfo("Europe/Madrid")

# Radar source files mirrored from tech_radar_tab.RADAR_SOURCES (paths and
# labels only). The ETL layer must not import dashboard components, so keep
# this list in sync with the tab when a source is added or moved.
RADAR_FILES: list[dict[str, str]] = [
    {"key": "google_ai", "label": "Google AI Blog", "file": "news/google_ai_blog_latest.json"},
    {"key": "verge_ai", "label": "The Verge AI", "file": "news/verge_ai_latest.json"},
    {"key": "kdnuggets", "label": "KDnuggets", "file": "kdnuggets/kdnuggets.json"},
    {"key": "cloud_updates", "label": "Cloud Updates", "file": "cloud_updates/cloud_updates_latest.json"},
    {"key": "selfhosted", "label": "Self-Hosted", "file": "selfhosted/selfhosted_latest.json"},
    {"key": "reddit_selfhosted", "label": "r/SelfHosted", "file": "reddit_unified/SelfHosted_latest.json"},
    {"key": "reddit_homelab", "label": "r/homelab", "file": "reddit_unified/homelab_latest.json"},
    {"key": "infoq", "label": "InfoQ", "file": "infoq/infoq_news.json"},
    {"key": "thenewstack", "label": "The New Stack", "file": "thenewstack/thenewstack_news.json"},
    {"key": "changelog", "label": "Changelog", "file": "changelog/changelog_news.json"},
    {"key": "hn_frontpage", "label": "Hacker News", "file": "news/hn_frontpage_latest.json"},
    {"key": "wired", "label": "Wired", "file": "news/wired_latest.json"},
    {"key": "mit_techreview", "label": "MIT Tech Review", "file": "news/mit_techreview_latest.json"},
]


def _data_dir(data_root: Path | None) -> Path:
    """Resolve the project ``data/`` directory (injectable for tests)."""
    return Path(data_root) if data_root is not None else Path(get_project_root()) / "data"


def _read_json(path: Path, missing: list[str] | None = None) -> Any:
    """Read a JSON file tolerantly; missing/corrupt files yield None."""
    if not path.exists():
        if missing is not None:
            missing.append(str(path))
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        logger.warning(f"Skipping unreadable file {path}: {e}")
        return None


def load_trends_terms(data_root: Path | None = None, max_terms: int = MAX_TERMS, missing: list[str] | None = None) -> tuple[list[dict[str, Any]], dict[str, dict[str, int]]]:
    """Aggregate the trends snapshot into top terms plus a term→stats map.

    Returns:
        Tuple of (top_terms, hot_terms). ``top_terms`` is the ranked digest
        slice; ``hot_terms`` maps every trending term to its mentions/sources
        so the radar section can score articles by 🔥 badge weight.
    """
    trends = _read_json(_data_dir(data_root) / "analytics" / "trends" / "latest_trends.json", missing)
    hot_terms: dict[str, dict[str, int]] = {}
    for record in trends if isinstance(trends, list) else []:
        if not isinstance(record, dict) or not record.get("term"):
            continue
        term = str(record["term"])
        stats = {"mentions": int(record.get("mentions") or 0), "sources": int(record.get("sources_count") or 0)}
        # Records repeat each term per item; keep the fullest stats seen.
        if term not in hot_terms or stats["mentions"] > hot_terms[term]["mentions"]:
            hot_terms[term] = stats
    top_terms = sorted(hot_terms.items(), key=lambda kv: (-kv[1]["mentions"] * kv[1]["sources"], -kv[1]["mentions"], kv[0]))
    return ([{"term": term, "mentions": stats["mentions"], "sources": stats["sources"]} for term, stats in top_terms[:max_terms]], hot_terms)


def _now_in_utc(now: datetime | None) -> datetime:
    """The moment of the digest with its zone: the clock's, in UTC, when none is given.

    A ``now`` without a zone is an instant in UTC, as every stamp without a zone is read (T-390). ``timestamp()`` alone
    would take it as the local time of the process: the window of the digest began an hour or two earlier in the
    container (``Europe/Madrid``) than on a machine in UTC.
    """
    return datetime.now(UTC) if now is None else in_utc(now)


def load_radar_best(
    data_root: Path | None = None, hot_terms: dict[str, dict[str, int]] | None = None, max_items: int = MAX_RADAR_ITEMS, now: datetime | None = None, missing: list[str] | None = None
) -> list[dict[str, Any]]:
    """Pick the week's best radar articles, ranked by 🔥 mentions then recency.

    Articles whose title matches a trending term (or whose URL is directly
    badged in the trends snapshot) rank by mention count; the rest fall back
    to recency. Articles dated within the lookback window are preferred, but
    stale files still contribute when the window is thin.
    """
    hot_terms = hot_terms or {}
    now = _now_in_utc(now)
    cutoff = now.timestamp() - LOOKBACK_DAYS * 86400
    root = _data_dir(data_root)
    trending_urls: dict[str, str] = {}
    url_badged = _read_json(root / "analytics" / "trends" / "latest_trends.json")
    for record in url_badged if isinstance(url_badged, list) else []:
        if isinstance(record, dict) and record.get("url") and record.get("term"):
            trending_urls[str(record["url"])] = str(record["term"])

    candidates: list[dict[str, Any]] = []
    for source in RADAR_FILES:
        articles = _read_json(root / source["file"], missing)
        for article in articles if isinstance(articles, list) else []:
            if not isinstance(article, dict):
                continue
            title = str(article.get("title") or article.get("name") or "").strip()
            url = article.get("link") or article.get("url") or ""
            if not title or not url:
                continue
            published = str(article.get("published") or article.get("published_at") or article.get("fetched_at") or "")
            matched: set[str] = set()
            badge_term = trending_urls.get(str(url))
            if badge_term:
                matched.add(badge_term)
            matched.update(token for token in tokenize_title(title) if token in hot_terms)
            score = max((hot_terms[t]["mentions"] for t in matched), default=0)
            candidates.append(
                {
                    "title": title,
                    "url": str(url),
                    "source": source["label"],
                    "source_key": source["key"],
                    "published": published,
                    "trending_terms": sorted(matched),
                    "score": score,
                    "_epoch": sortable_date(published),
                }
            )
    # De-duplicate across sources that may mirror the same article.
    seen: set[str] = set()
    unique = [c for c in candidates if not (c["url"] in seen or seen.add(c["url"]))]  # type: ignore[func-returns-value]  # dedup idiom: add() returns None (falsy) by design
    recent = [c for c in unique if c["_epoch"] >= cutoff]
    pool = recent if len(recent) >= max_items else unique
    pool.sort(key=lambda c: (-c["score"], -c["_epoch"]))
    for item in pool:
        item.pop("_epoch", None)
    return pool[:max_items]


def load_market_movers(data_root: Path | None = None, max_movers: int = MAX_MOVERS, missing: list[str] | None = None) -> dict[str, list[dict[str, Any]]]:
    """Top 24h gainers and losers from the CoinGecko snapshot."""
    coins = _read_json(_data_dir(data_root) / "markets" / "coingecko_latest.json", missing)
    priced = [c for c in coins if isinstance(c, dict) and isinstance(c.get("change_24h_pct"), (int, float))] if isinstance(coins, list) else []

    def _row(coin: dict[str, Any]) -> dict[str, Any]:
        return {"name": str(coin.get("name") or coin.get("id") or "?"), "symbol": str(coin.get("symbol") or ""), "change_24h_pct": coin["change_24h_pct"]}

    gainers = sorted((c for c in priced if c["change_24h_pct"] > 0), key=lambda c: c["change_24h_pct"], reverse=True)
    losers = sorted((c for c in priced if c["change_24h_pct"] < 0), key=lambda c: c["change_24h_pct"])
    return {"gainers": [_row(c) for c in gainers[:max_movers]], "losers": [_row(c) for c in losers[:max_movers]]}


def load_courses_context(data_root: Path | None = None, now: datetime | None = None, missing: list[str] | None = None) -> dict[str, Any] | None:
    """Count courses-watcher events in the lookback window (None when absent)."""
    watcher_dir = _data_dir(data_root) / "watchers" / "courses"
    now = _now_in_utc(now)
    if not watcher_dir.exists():
        if missing is not None:
            missing.append(str(watcher_dir))
        return None
    events_dir = watcher_dir / "events"
    total = 0
    in_window = 0
    if events_dir.exists():
        for event_file in events_dir.glob("*.json"):
            total += 1
            stamp = event_file.name.split("_", 1)[0]
            try:
                event_time = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=UTC).timestamp()  # named in UTC (T-334)
            except ValueError:
                continue
            if event_time >= now.timestamp() - LOOKBACK_DAYS * 86400:
                in_window += 1
    state = _read_json(watcher_dir / "state.json")
    return {"events_last_week": in_window, "total_events": total, "last_check": str(state.get("last_check") or "") if isinstance(state, dict) else ""}


def load_freshness_context(data_root: Path | None = None, missing: list[str] | None = None) -> dict[str, Any] | None:
    """Freshness snapshot counts (None when the watcher has not run yet)."""
    freshness = _read_json(_data_dir(data_root) / "watchers" / "data_freshness" / "freshness_latest.json", missing)
    if not isinstance(freshness, dict):
        return None
    raw_counts = freshness.get("counts")
    counts = raw_counts if isinstance(raw_counts, dict) else {}
    return {"checked_at": str(freshness.get("checked_at") or ""), "counts": {k: int(counts.get(k) or 0) for k in ("fresh", "stale", "critical")}}


def build_digest(data_root: Path | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Compile the full weekly digest document from local snapshots.

    Args:
        data_root: The ``data/`` folder to read; the project's by default.
        now: The moment of the digest. The clock's in UTC by default; a ``now`` without a zone is an instant in UTC.

    Returns:
        The digest. ``generated_at`` and both ends of ``period`` are aware instants in UTC; ``date`` is the calendar
        day of València, the one the dated copy is named after.
    """
    now = _now_in_utc(now)
    missing: list[str] = []
    top_terms, hot_terms = load_trends_terms(data_root, missing=missing)
    digest = {
        "generated_at": now.isoformat(),
        "date": now.astimezone(_VALENCIA).strftime("%Y-%m-%d"),
        "period": {"start": (now - timedelta(days=LOOKBACK_DAYS)).isoformat(), "end": now.isoformat(), "days": LOOKBACK_DAYS},
        "top_terms": top_terms,
        "radar_best": load_radar_best(data_root, hot_terms=hot_terms, now=now, missing=missing),
        "market_movers": load_market_movers(data_root, missing=missing),
        "courses_watcher": load_courses_context(data_root, now=now, missing=missing),
        "freshness": load_freshness_context(data_root, missing=missing),
        "_missing_inputs": sorted(set(missing)),
    }
    return digest


def _digest_items(digest: dict[str, Any]) -> int:
    """How many items the digest holds: top terms, radar picks, and market movers of both kinds."""
    movers = digest["market_movers"]
    return len(digest["top_terms"]) + len(digest["radar_best"]) + len(movers["gainers"]) + len(movers["losers"])


def _run_summary(out: Path, started: datetime, items: int, digest_summary: dict[str, Any]) -> dict[str, Any]:
    """The run summary in the shape ``BaseETL.run()`` writes, around the digest's own figures (``digest_summary``).

    A digest with one item or more is ``ok``. One without is ``empty``: the run ends well, and the summary says
    so with the streak of empty runs in a row, read from the summary of the run before. ``last_records_at`` is an
    instant in UTC with its zone; a run without items keeps the one of the run before, as it came. The other
    times name their zone too, as every summary under ``output/`` does (T-409): the orchestrator reads them
    through ``read_stamp()`` before it compares them with its own clock.
    """
    ended = utc_now()
    previous = previous_run_summary(out)
    status: str
    streak: int
    last_records_at: str | None
    if items:
        status, streak, last_records_at = "ok", 0, utc_stamp(ended)
    else:
        before = previous.get("empty_streak")
        status, streak, last_records_at = "empty", (before if isinstance(before, int) else 0) + 1, previous.get("last_records_at")
    return {
        **build_run_summary(
            etl_name=ETL_NAME,
            started=started,
            ended=ended,
            status=status,
            records=items,
            records_failed=0,
            errors=[],
            last_records_at=last_records_at,
            empty_streak=streak,
        ),
        "output_dir": str(out),
        **digest_summary,
    }


def _note_failed_run(started: datetime, exc: Exception) -> None:
    """Leave the summary of a run that raised under ``data/insights/output/``: no record, and the error itself.

    Best-effort: a summary that cannot be written is logged, and never replaces the error of the run.
    """
    ended = utc_now()
    out = Path(get_project_root()) / "data" / "insights"
    note_failed_run(
        logger,
        out,
        {
            **build_run_summary(
                etl_name=ETL_NAME,
                started=started,
                ended=ended,
                status="failed",
                records=0,
                records_failed=0,
                errors=[the_error_itself(exc, ended)],
                last_records_at=previous_run_summary(out).get("last_records_at"),
            ),
            "output_dir": str(out),
        },
    )


def save_digest(digest: dict[str, Any], output_dir: Path | None = None, start_time: datetime | None = None) -> list[Path]:
    """Persist the digest (latest + dated copies) and its run summary, beside the digest and where the Metrics tab reads it.

    Args:
        digest: What :func:`build_digest` returned.
        output_dir: The digest's folder; ``data/insights/`` of the project by default.
        start_time: When the run began, for the run summary; the moment of this call when it is not given.

    Returns:
        The paths written beside the digest: the dated copy, the latest one and the run summary. The run summary
        under ``output/`` (a dated file and its latest twin) is not in the list.
    """
    started = start_time or utc_now()
    out = Path(output_dir) if output_dir is not None else Path(get_project_root()) / "data" / "insights"
    out.mkdir(parents=True, exist_ok=True)
    payload = {k: v for k, v in digest.items() if not k.startswith("_")}
    paths = []
    for name in (f"digest_{digest['date'].replace('-', '')}.json", "digest_latest.json"):
        path = out / name
        write_json_whole(path, payload)
        paths.append(path)
    summary = {
        "ran_at": digest["generated_at"],
        "period_days": digest["period"]["days"],
        "sections": {
            "top_terms": len(digest["top_terms"]),
            "radar_best": len(digest["radar_best"]),
            "market_movers": len(digest["market_movers"]["gainers"]) + len(digest["market_movers"]["losers"]),
            "courses_watcher": digest["courses_watcher"],
            "freshness": digest["freshness"],
        },
        "missing_inputs": digest.get("_missing_inputs", []),
        "outputs": [str(p) for p in paths],
    }
    summary_path = out / "run_summary_latest.json"
    write_json_whole(summary_path, summary)
    paths.append(summary_path)
    write_run_summaries(out, _run_summary(out, started, _digest_items(digest), summary))
    return paths


def run() -> dict[str, Any]:
    """Run the weekly digest pipeline end to end.

    Raises:
        Exception: Whatever the pipeline raises, after it is logged and a run summary saying that the run failed
            is left under ``data/insights/output/``. No digest is written then, and the previous one stays.
    """
    start_time = utc_now()
    try:
        digest = build_digest()
        paths = save_digest(digest, start_time=start_time)
    except Exception as exc:  # broad by design: whole-pipeline wrapper (read inputs + save)
        logger.error(f"Weekly digest ETL failed: {error_text(exc)}")
        _note_failed_run(start_time, exc)
        raise
    summary = {
        "ran_at": digest["generated_at"],
        "top_terms": len(digest["top_terms"]),
        "radar_best": len(digest["radar_best"]),
        "market_movers": {k: len(v) for k, v in digest["market_movers"].items()},
        "courses_watcher": digest["courses_watcher"],
        "freshness": digest["freshness"],
        "missing_inputs": digest.get("_missing_inputs", []),
        "outputs": [str(p) for p in paths],
    }
    logger.info(f"Weekly digest: {summary['top_terms']} terms, {summary['radar_best']} radar picks, {summary['market_movers']} movers ({len(summary['missing_inputs'])} missing inputs)")
    return summary


if __name__ == "__main__":
    run()
