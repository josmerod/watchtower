"""Unit tests for the weekly digest ETL (T-054) — local files only, tmp_path fixtures.

The run summary has its tests at the end: the Metrics tab reads the summaries under ``data/<component>/output/``
only, and this ETL used to write its own beside the digest, where nothing read it.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import requests

from src.etl.analytics import weekly_digest_etl as wde
from src.utils import datetime_utils
from Tests.etl.clocks import madrid_clock, utc_clock

NOW = datetime(2026, 8, 28, 10, 0, 0)
# The fields ``BaseETL.run()`` writes to each of its run summaries.
RUN_SUMMARY_FIELDS = {
    "etl_name",
    "start_time",
    "end_time",
    "duration_seconds",
    "records_extracted",
    "records_transformed",
    "records_loaded",
    "records_failed",
    "error_count",
    "errors_detail",
    "checkpoint_status",
    "success",
    "status",
    "empty_streak",
    "last_records_at",
    "output_dir",
}


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _seed_data_root(tmp_path: Path) -> Path:
    """Create a realistic mini data/ tree covering every digest input."""
    root = tmp_path / "data"
    _write(
        root / "analytics" / "trends" / "latest_trends.json",
        [
            {"term": "docker", "mentions": 12, "sources_count": 4, "url": "https://x/docker-1", "is_trending": True},
            {"term": "docker", "mentions": 12, "sources_count": 4, "url": "https://x/docker-2", "is_trending": True},
            {"term": "kubernetes", "mentions": 6, "sources_count": 3, "url": "https://x/k8s", "is_trending": True},
        ],
    )
    _write(
        root / "news" / "hn_frontpage_latest.json",
        [
            {"title": "Docker ships a big release", "link": "https://x/docker-1", "published": (NOW - timedelta(days=1)).isoformat()},
            {"title": "A quiet story about knitting", "link": "https://x/knit", "published": (NOW - timedelta(days=3)).isoformat()},
            {"title": "Ancient kubernetes drama", "link": "https://x/old", "published": (NOW - timedelta(days=30)).isoformat()},
        ],
    )
    _write(
        root / "markets" / "coingecko_latest.json",
        [
            {"name": "Bitcoin", "symbol": "BTC", "change_24h_pct": 5.0},
            {"name": "Ether", "symbol": "ETH", "change_24h_pct": 2.0},
            {"name": "Solana", "symbol": "SOL", "change_24h_pct": 1.0},
            {"name": "XRP", "symbol": "XRP", "change_24h_pct": -1.5},
            {"name": "Doge", "symbol": "DOGE", "change_24h_pct": -9.9},
            {"name": "Cardano", "symbol": "ADA", "change_24h_pct": None},
        ],
    )
    events = root / "watchers" / "courses" / "events"
    events.mkdir(parents=True)
    (events / f"{(NOW - timedelta(days=2)).strftime('%Y%m%d%H%M%S')}_new_matching_course_001.json").write_text("{}", encoding="utf-8")
    (events / f"{(NOW - timedelta(days=20)).strftime('%Y%m%d%H%M%S')}_new_matching_course_001.json").write_text("{}", encoding="utf-8")
    _write(root / "watchers" / "courses" / "state.json", {"last_check": NOW.isoformat()})
    _write(root / "watchers" / "data_freshness" / "freshness_latest.json", {"checked_at": NOW.isoformat(), "counts": {"fresh": 8, "stale": 2, "critical": 1}})
    return root


def test_build_digest_compiles_all_sections(tmp_path):
    digest = wde.build_digest(data_root=_seed_data_root(tmp_path), now=NOW)

    # Top terms: docker (12 mentions · 4 sources) ranks above kubernetes
    assert [t["term"] for t in digest["top_terms"]] == ["docker", "kubernetes"]
    assert digest["top_terms"][0] == {"term": "docker", "mentions": 12, "sources": 4}

    # Radar best: 🔥-badged article first, stale story still included via recency backfill
    assert digest["radar_best"][0]["title"] == "Docker ships a big release"
    assert digest["radar_best"][0]["trending_terms"] == ["docker"]
    assert digest["radar_best"][0]["source"] == "Hacker News"
    assert digest["radar_best"][0]["url"] == "https://x/docker-1"
    assert len(digest["radar_best"]) == 3  # pool backfills beyond the 2 recent items

    # Market movers: top 3 gainers, losers exclude the None pct coin
    assert [c["name"] for c in digest["market_movers"]["gainers"]] == ["Bitcoin", "Ether", "Solana"]
    assert [c["name"] for c in digest["market_movers"]["losers"]] == ["Doge", "XRP"]

    assert digest["courses_watcher"]["events_last_week"] == 1
    assert digest["courses_watcher"]["total_events"] == 2

    assert digest["freshness"]["counts"] == {"fresh": 8, "stale": 2, "critical": 1}
    # Only the unseeded radar sources are reported missing — every seeded input counts as present
    missing = digest["_missing_inputs"]
    assert missing, "unseeded radar files should be reported"
    assert not [m for m in missing if "trends" in m or "markets" in m or "watchers" in m or "hn_frontpage" in m]


def test_build_digest_degrades_when_files_missing(tmp_path):
    digest = wde.build_digest(data_root=tmp_path / "data", now=NOW)
    assert digest["top_terms"] == []
    assert digest["radar_best"] == []
    assert digest["market_movers"] == {"gainers": [], "losers": []}
    assert digest["courses_watcher"] is None
    assert digest["freshness"] is None
    assert digest["_missing_inputs"]  # degraded inputs are reported, not fatal


def test_radar_recent_window_excludes_stale_when_full(tmp_path):
    root = tmp_path / "data"
    _write(root / "analytics" / "trends" / "latest_trends.json", [])
    articles = [
        {"title": f"Recent story number {i}", "link": f"https://x/r{i}", "published": (NOW - timedelta(days=1)).isoformat()}
        for i in range(4)
    ]
    articles.append({"title": "Ancient story", "link": "https://x/ancient", "published": (NOW - timedelta(days=90)).isoformat()})
    _write(root / "news" / "hn_frontpage_latest.json", articles)
    best = wde.load_radar_best(data_root=root, hot_terms={}, max_items=4, now=NOW)
    assert len(best) == 4
    assert all(a["title"] != "Ancient story" for a in best)


# A moment after the two articles below: the clock is fixed so that the class behaves.
AFTER = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("clock", [madrid_clock(AFTER), utc_clock(AFTER)], ids=["a machine in Madrid", "a machine in UTC"])
def test_radar_orders_two_articles_of_the_same_rank_by_their_instants(tmp_path, monkeypatch, clock):
    """The article dated ten without a zone comes first in the digest whatever the zone of the machine (T-390).

    Read as the local time in the container (``Europe/Madrid``) it was an hour older than the article dated half past
    nine with its offset, and the digest listed it after.
    """
    monkeypatch.setattr(datetime_utils, "datetime", clock)
    root = tmp_path / "data"
    _write(root / "analytics" / "trends" / "latest_trends.json", [])
    _write(
        root / "news" / "hn_frontpage_latest.json",
        [
            {"title": "Half past nine", "link": "https://x/half-past-nine", "published": "2026-12-05T09:30:00+00:00"},
            {"title": "Ten without a zone", "link": "https://x/ten", "published": "2026-12-05T10:00:00"},
        ],
    )

    best = wde.load_radar_best(data_root=root, hot_terms={}, now=NOW)

    assert [a["title"] for a in best] == ["Ten without a zone", "Half past nine"]


# --- The stamps of the digest name their zone, and its day is València's (T-390, outside ``news``) ---
# Two moments of which the day after has already begun in València: an hour ahead of UTC in winter and two in summer.
# A fixed offset would get one of the two wrong.
LATE = [
    pytest.param(datetime(2026, 12, 5, 23, 30, tzinfo=UTC), "2026-12-05T23:30:00+00:00", "2026-11-28T23:30:00+00:00", "2026-12-06", id="winter"),
    pytest.param(datetime(2026, 8, 28, 22, 30, tzinfo=UTC), "2026-08-28T22:30:00+00:00", "2026-08-21T22:30:00+00:00", "2026-08-29", id="summer"),
]
CLOCKS = [madrid_clock, utc_clock]
MACHINES = ["a machine in Madrid", "a machine in UTC"]


@pytest.mark.parametrize("clock_of", CLOCKS, ids=MACHINES)
@pytest.mark.parametrize(("moment", "stamp", "start", "day"), LATE)
def test_the_stamps_of_the_digest_name_their_zone_whatever_the_clock_of_the_machine(tmp_path, monkeypatch, clock_of, moment, stamp, start, day):
    """``generated_at`` and both ends of the period are aware instants in UTC, and ``date`` stays the calendar day of València.

    The digest took the wall clock of the machine, without a zone: in the container the hour of Madrid, written as if
    it were UTC.
    """
    monkeypatch.setattr(wde, "datetime", clock_of(moment))

    digest = wde.build_digest(data_root=tmp_path / "nowhere")

    assert digest["generated_at"] == stamp
    assert digest["period"] == {"start": start, "end": stamp, "days": 7}
    assert digest["date"] == day  # already the day after in València, and the name of the dated file


def test_a_now_without_a_zone_that_a_caller_passes_is_read_as_an_instant_in_utc(tmp_path):
    """A caller that passes ``now`` without a zone keeps working: it is an instant in UTC, as every stamp without a zone is read (T-390)."""
    digest = wde.build_digest(data_root=_seed_data_root(tmp_path), now=NOW)

    assert digest["generated_at"] == "2026-08-28T10:00:00+00:00"
    assert digest["period"] == {"start": "2026-08-21T10:00:00+00:00", "end": "2026-08-28T10:00:00+00:00", "days": 7}
    assert digest["date"] == "2026-08-28"


def _event(events: Path, moment: datetime) -> None:
    """A watcher event file named with ``moment``, as the courses watcher names them: in UTC (T-334)."""
    events.mkdir(parents=True, exist_ok=True)
    (events / f"{moment:%Y%m%d%H%M%S}_new_matching_course_001.json").write_text("{}", encoding="utf-8")


def _now_without_a_zone_read_in_madrid() -> datetime:
    """``AFTER`` as a ``now`` without a zone, whose epoch CPython reads in the hour of Madrid, as it does in the container (``Tests/etl/clocks.py``).

    Its wall clock is ``AFTER``'s in UTC. Read in Madrid, it is an hour earlier than ``AFTER``, and the window with it.
    """
    return madrid_clock(AFTER)(2026, 12, 6, 12, 0, 0)


@pytest.mark.parametrize("clock_of", CLOCKS, ids=MACHINES)
def test_the_window_of_the_courses_events_starts_from_the_clock_with_its_zone(tmp_path, monkeypatch, clock_of):
    """Seven days back from ``now`` as an instant: the event half an hour inside that edge is counted, the one half an hour before it is not."""
    monkeypatch.setattr(wde, "datetime", clock_of(AFTER))
    events = tmp_path / "watchers" / "courses" / "events"
    _event(events, AFTER - timedelta(days=7) + timedelta(minutes=30))
    _event(events, AFTER - timedelta(days=7) - timedelta(minutes=30))

    assert wde.load_courses_context(data_root=tmp_path)["events_last_week"] == 1


@pytest.mark.parametrize("clock_of", CLOCKS, ids=MACHINES)
def test_the_window_of_the_radar_starts_from_the_clock_with_its_zone(tmp_path, monkeypatch, clock_of):
    """The same edge for the radar: with the window full, the stale article is left out even with a badge, whatever its rank."""
    monkeypatch.setattr(wde, "datetime", clock_of(AFTER))
    root = tmp_path / "data"
    _write(root / "analytics" / "trends" / "latest_trends.json", [])
    _write(
        root / "news" / "hn_frontpage_latest.json",
        [
            {"title": "Docker on the edge", "link": "https://x/edge", "published": (AFTER - timedelta(days=7, minutes=30)).isoformat()},
            {"title": "A fresh story", "link": "https://x/fresh", "published": (AFTER - timedelta(minutes=30)).isoformat()},
        ],
    )

    best = wde.load_radar_best(data_root=root, hot_terms={"docker": {"mentions": 3, "sources": 1}}, max_items=1)

    assert [a["title"] for a in best] == ["A fresh story"]


def test_a_now_without_a_zone_is_the_same_instant_for_both_loaders_whatever_the_machine(tmp_path):
    """``timestamp()`` of a ``now`` without a zone follows the zone of the machine: read in Madrid, the window began an hour earlier
    and the stale item on its edge was counted. It is read in UTC now, on every machine."""
    root = tmp_path / "data"
    _event(root / "watchers" / "courses" / "events", AFTER - timedelta(days=7, minutes=30))
    _write(root / "analytics" / "trends" / "latest_trends.json", [])
    _write(
        root / "news" / "hn_frontpage_latest.json",
        [
            {"title": "Docker on the edge", "link": "https://x/edge", "published": (AFTER - timedelta(days=7, minutes=30)).isoformat()},
            {"title": "A fresh story", "link": "https://x/fresh", "published": AFTER.isoformat()},
        ],
    )

    assert wde.load_courses_context(data_root=root, now=_now_without_a_zone_read_in_madrid())["events_last_week"] == 0
    best = wde.load_radar_best(data_root=root, hot_terms={"docker": {"mentions": 3, "sources": 1}}, max_items=1, now=_now_without_a_zone_read_in_madrid())
    assert [a["title"] for a in best] == ["A fresh story"]


def test_save_writes_latest_dated_and_summary(tmp_path):
    digest = wde.build_digest(data_root=_seed_data_root(tmp_path), now=NOW)
    out = tmp_path / "out"
    paths = wde.save_digest(digest, output_dir=out)

    names = {p.name for p in paths}
    assert names == {"digest_20260828.json", "digest_latest.json", "run_summary_latest.json"}
    for p in paths:
        assert p.exists()

    latest = json.loads((out / "digest_latest.json").read_text(encoding="utf-8"))
    assert "_missing_inputs" not in latest  # internal bookkeeping stays out of the payload
    assert latest["date"] == "2026-08-28"
    assert latest["period"]["days"] == 7

    summary = json.loads((out / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert summary["sections"]["top_terms"] == 2
    assert summary["sections"]["radar_best"] == 3
    assert summary["sections"]["market_movers"] == 5


# --- The run summary the Metrics tab reads ---


def _metrics(data_root: Path):
    """What the Metrics tab builds from ``data_root``: one record per source, and its run history."""
    from src.web.dashboard.components.metrics_tab import MetricsManager

    manager = MetricsManager()
    return manager._build(manager._scan(data_root), datetime.now(UTC))


def _output_summaries(out: Path) -> list[Path]:
    return sorted((out / "output").glob("run_summary_*.json"))


def test_the_run_summary_is_written_where_the_metrics_tab_reads_it_once(tmp_path):
    out = tmp_path / "data" / "insights"
    digest = wde.build_digest(data_root=_seed_data_root(tmp_path), now=NOW)

    wde.save_digest(digest, output_dir=out)

    summaries = _output_summaries(out)
    assert len(summaries) == 2 and summaries[0].name.startswith("run_summary_2") and summaries[1].name == "run_summary_latest.json"  # a dated file and its twin
    assert summaries[0].read_bytes() == summaries[1].read_bytes()
    summary = json.loads(summaries[1].read_text(encoding="utf-8"))
    assert summary.keys() >= RUN_SUMMARY_FIELDS and summary["etl_name"] == "weekly_digest"
    assert (summary["success"], summary["status"], summary["records_loaded"], summary["error_count"]) == (True, "ok", 2 + 3 + 5, 0)
    beside = json.loads((out / "run_summary_latest.json").read_text(encoding="utf-8"))  # the summary beside the digest, still written as before
    assert (beside["sections"], beside["ran_at"], beside["missing_inputs"]) == (summary["sections"], summary["ran_at"], summary["missing_inputs"])
    records, history = _metrics(tmp_path / "data")
    assert [(event["name"], event["success"]) for event in history] == [("weekly_digest", True)]  # once, though the run is left twice
    assert [(record["name"], record["runs_7d"], record["success_count"], record["error_count"]) for record in records] == [("weekly_digest", 1, 1, 0)]


def test_a_digest_without_one_item_is_an_empty_run_that_still_ends_well(tmp_path):
    """No input at all is a legitimately empty answer: the digest is written and nothing fails, and the summary says ``empty``, as ``BaseETL`` would."""
    out = tmp_path / "data" / "insights"
    digest = wde.build_digest(data_root=tmp_path / "nowhere", now=NOW)

    wde.save_digest(digest, output_dir=out)

    summary = json.loads((out / "output" / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert (summary["success"], summary["status"], summary["records_loaded"], summary["error_count"]) == (False, "empty", 0, 0)
    assert (out / "digest_latest.json").exists()


def test_a_failed_run_leaves_a_summary_that_counts_as_failed_and_no_digest(tmp_path, monkeypatch, caplog):
    out = tmp_path / "data" / "insights"
    out.mkdir(parents=True)
    (out / "digest_latest.json").write_text('{"date": "last good"}', encoding="utf-8")
    monkeypatch.setattr(wde, "get_project_root", lambda: str(tmp_path))

    def broken(*args, **kwargs):
        raise TypeError("a changed input")

    monkeypatch.setattr(wde, "build_digest", broken)

    with caplog.at_level(logging.ERROR, logger=wde.logger.name), pytest.raises(TypeError, match="a changed input"):
        wde.run()

    assert "Weekly digest ETL failed: TypeError" in caplog.text  # the type is named, without a traceback: the raise brings it
    assert [record.getMessage() for record in caplog.records if record.name == wde.logger.name] == [
        "Weekly digest ETL failed: TypeError: a changed input"
    ]  # a local error keeps its message: what error_text says (T-410)
    assert not any(record.exc_info for record in caplog.records)
    summary = json.loads((out / "output" / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert summary.keys() >= RUN_SUMMARY_FIELDS and (summary["success"], summary["status"], summary["error_count"]) == (False, "failed", 1)
    assert [(detail["type"], detail["message"]) for detail in summary["errors_detail"]] == [("TypeError", "TypeError: a changed input")]  # the class, then the message: what error_text says (T-410)
    assert json.loads((out / "digest_latest.json").read_text(encoding="utf-8")) == {"date": "last good"}  # the previous digest as it was
    assert not list(out.glob("digest_2*.json"))  # nothing stamped with this run
    records, history = _metrics(tmp_path / "data")
    assert [(event["name"], event["success"], event["error_count"]) for event in history] == [("weekly_digest", False, 1)]
    assert [(record["name"], record["runs_7d"], record["success_count"], record["error_count"]) for record in records] == [("weekly_digest", 1, 0, 1)]


def test_a_failed_request_is_logged_by_its_type_never_by_its_address_and_the_run_raises_as_before(tmp_path, monkeypatch, caplog):
    """What the wrapper of the run says of a failed request (T-410): the class alone. The address that was asked for, the key in it and the message that repeats them are in no log line and in no record, and the run raises the same error."""
    out = tmp_path / "data" / "insights"
    out.mkdir(parents=True)
    (out / "digest_latest.json").write_text('{"date": "last good"}', encoding="utf-8")
    monkeypatch.setattr(wde, "get_project_root", lambda: str(tmp_path))
    address = "https://example.invalid/insights?key=NOT-A-REAL-KEY"  # made up: not a real address, and not a real key
    refused = requests.ConnectionError(f"connection refused for url: {address}")

    def failing(*args, **kwargs):
        raise refused

    monkeypatch.setattr(wde, "build_digest", failing)

    with caplog.at_level(logging.ERROR, logger=wde.logger.name), pytest.raises(requests.ConnectionError) as raised:
        wde.run()

    assert raised.value is refused  # the same error reaches the caller, as before
    assert [record.getMessage() for record in caplog.records if record.name == wde.logger.name] == ["Weekly digest ETL failed: ConnectionError"]
    assert not any(record.exc_info for record in caplog.records)  # no traceback: the raise brings it
    summary = json.loads((out / "output" / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert [(detail["type"], detail["message"]) for detail in summary["errors_detail"]] == [("ConnectionError", "ConnectionError")]
    said = caplog.text + json.dumps(summary)
    assert "example.invalid" not in said and "NOT-A-REAL-KEY" not in said and "connection refused" not in said
    assert json.loads((out / "digest_latest.json").read_text(encoding="utf-8")) == {"date": "last good"}  # the previous digest as it was
    assert not list(out.glob("digest_2*.json"))  # nothing stamped with this run
