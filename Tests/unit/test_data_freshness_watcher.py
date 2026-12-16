"""Unit tests for the Data Freshness Watcher (T-042, alert wiring in T-052)."""

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import requests

from src.watchers import base_watcher
from src.watchers.data_freshness_watcher import SOURCE_FILES, _date_epoch, assess_freshness

# The checkout, where the scripts of the cycle are read: the project root of a test session is a folder of its own (T-461).
CHECKOUT = Path(__file__).resolve().parents[2]

# Fixed epoch so staleness math and alert messages are deterministic.
NOW = 1_800_000_000.0


def _touch(path, age_hours, now=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[]", encoding="utf-8")
    stamp = (now if now is not None else time.time()) - age_hours * 3600
    os.utime(path, (stamp, stamp))


def _registry(path_rel):
    return [{"key": "t", "label": "Test", "path": path_rel, "warn_hours": 26, "critical_hours": 168}]


def _hermetic_watcher(tmp_path: Path, statuses: dict[str, str] | None = None):
    """Build a DataFreshnessWatcher whose state/events/output live under tmp_path.

    ``get_project_root()`` resolves from the module location (not the cwd), so
    chdir-based isolation does not work — paths are injected explicitly and the
    in-memory previous state is reset so no real ``data/`` file is read or written.
    The constructor itself anchors to the project root and creates its folders
    there, so it runs with that root pointed at tmp_path and its folder creation
    left to this helper (T-218).
    """
    from src.watchers.data_freshness_watcher import DataFreshnessWatcher

    with patch.object(base_watcher, "get_project_root", return_value=tmp_path), patch.object(base_watcher, "ensure_directories"):
        watcher = DataFreshnessWatcher()
    watcher.data_dir = tmp_path / "watchers" / "data_freshness"
    watcher.events_dir = watcher.data_dir / "events"
    watcher.state_file = watcher.data_dir / "state.json"
    watcher.output_file = watcher.data_dir / "freshness_latest.json"
    watcher.events_dir.mkdir(parents=True, exist_ok=True)
    watcher.previous_state = {"statuses": statuses or {}, "first_seen": "2026-08-28T00:00:00"}
    return watcher


def _run_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age_hours: float, statuses: dict[str, str] | None = None):
    """One hermetic check over a single-source registry; returns (watcher, rules, rules_file)."""
    from src.watchers import data_freshness_watcher as dfw

    monkeypatch.setattr(dfw, "SOURCE_FILES", _registry("news/x_latest.json"))
    data_dir = tmp_path / "data"
    _touch(data_dir / "news" / "x_latest.json", age_hours, now=NOW)
    rules_file = tmp_path / "alerts" / "rules.json"
    watcher = _hermetic_watcher(tmp_path, statuses)
    watcher.check_freshness(data_dir=data_dir, now=NOW, rules_file=rules_file)
    rules = json.loads(rules_file.read_text(encoding="utf-8")) if rules_file.exists() else []
    return watcher, rules, rules_file


def test_fresh_stale_critical_thresholds(tmp_path):
    rel = "news/x_latest.json"
    srcs = _registry(rel)
    _touch(tmp_path / rel, 1)
    assert assess_freshness(srcs, data_dir=tmp_path)["sources"][0]["status"] == "fresh"
    _touch(tmp_path / rel, 30)
    assert assess_freshness(srcs, data_dir=tmp_path)["sources"][0]["status"] == "stale"
    _touch(tmp_path / rel, 200)
    assert assess_freshness(srcs, data_dir=tmp_path)["sources"][0]["status"] == "critical"


def test_missing_file_is_critical(tmp_path):
    summary = assess_freshness(_registry("news/never.json"), data_dir=tmp_path)
    rec = summary["sources"][0]
    assert rec["status"] == "critical" and rec["exists"] is False and rec["age_hours"] is None
    assert rec["missing"] is True and summary["counts"]["missing"] == 1  # T-249: told apart from a file that grew old


def test_a_missing_file_is_counted_apart_from_a_stale_one(tmp_path, monkeypatch, caplog):
    """T-249: a file that was never there and a file that grew old are both critical, but the summary and the log say which is which."""
    from src.watchers import data_freshness_watcher as dfw

    stale = "news/old.json"
    _touch(tmp_path / stale, 200, now=NOW)
    sources = [{**_registry(stale)[0], "key": "old"}, _registry("news/never.json")[0]]

    summary = assess_freshness(sources, data_dir=tmp_path, now=NOW)

    assert summary["counts"] == {"fresh": 0, "stale": 0, "critical": 2, "missing": 1}
    assert [record["missing"] for record in summary["sources"]] == [False, True]
    monkeypatch.setattr(dfw, "SOURCE_FILES", sources)  # the watcher's check reads the registry itself
    watcher = _hermetic_watcher(tmp_path)
    with caplog.at_level("INFO", logger=_watcher_logger()):
        watcher.check_freshness(data_dir=tmp_path, now=NOW, rules_file=tmp_path / "alerts" / "rules.json")
    line = next(record.message for record in caplog.records if record.message.startswith("Freshness check:"))
    assert "2 critical (1 sin fichero)" in line, line


def test_a_source_that_requires_an_opt_in_file_is_left_out_until_it_exists(tmp_path):
    """The price watch: without the user's list its ETL writes nothing, and a missing file must not alarm."""
    entry = {**_registry("price_watch/price_watch_latest.json")[0], "requires": "price_watch/products.json"}

    summary = assess_freshness([entry], data_dir=tmp_path)
    assert summary["sources"] == [] and summary["counts"] == {"fresh": 0, "stale": 0, "critical": 0, "missing": 0}

    (tmp_path / "price_watch").mkdir()
    (tmp_path / "price_watch" / "products.json").write_text("{}", encoding="utf-8")
    summary = assess_freshness([entry], data_dir=tmp_path)
    assert summary["counts"] == {"fresh": 0, "stale": 0, "critical": 1, "missing": 1}  # the list is there and nothing was read yet

    _touch(tmp_path / "price_watch" / "price_watch_latest.json", 1)
    assert assess_freshness([entry], data_dir=tmp_path)["sources"][0]["status"] == "fresh"


def test_a_file_written_with_a_key_is_watched_once_it_is_on_disk(tmp_path):
    """T-394 (1): Fanatical and IsThereAnyDeal write nothing without their key, so nothing alarms while their files are absent.

    A file that stays after its key is gone is watched like any other, by when its items were last seen: before, nothing
    named it and it grew old inside the table of the key shops.
    """
    from src.watchers.data_freshness_watcher import SOURCE_FILES

    keyed = {entry["path"]: entry for entry in SOURCE_FILES if entry["path"] in {"games/fanatical_deals.json", "games/isthereanydeal_deals.json"}}

    assert [entry["label"] for entry in keyed.values()] == ["Fanatical deals", "IsThereAnyDeal deals"]
    for path, entry in keyed.items():
        assert entry["requires"] == path  # the file itself decides: no key, no file, no entry in the assessment
        assert entry["content_date"] == "last_seen_at"
        assert (entry["warn_hours"], entry["content_warn_hours"], entry["critical_hours"], entry["content_critical_hours"]) == (26, 26, 168, 168)
    assert assess_freshness(list(keyed.values()), data_dir=tmp_path, now=NOW)["sources"] == []

    seen = datetime.fromtimestamp(NOW - 200 * 3600, tz=timezone.utc).isoformat()
    (tmp_path / "games").mkdir()
    (tmp_path / "games" / "fanatical_deals.json").write_text(json.dumps([{"title": "A bundle", "last_seen_at": seen}]), encoding="utf-8")
    assessed = assess_freshness(list(keyed.values()), data_dir=tmp_path, now=NOW)["sources"]
    assert [(record["key"], record["status"], record["exists"], round(record["content_age_hours"])) for record in assessed] == [("games_fanatical_deals", "critical", True, 200)]


def _ggdeals_file(file: Path, seen_hours: float, written_hours: float | None = None, active: bool = True) -> None:
    """The file the ETL writes: built by the ETL itself, with its bundle last seen ``seen_hours`` ago, and written ``written_hours`` ago.

    One run stamps and writes, so the two are the same unless the test says otherwise. ``active`` false is the file of a day when no bundle
    is active: the empty list.
    """
    from src.etl.games import games_get_ggdeals_bundles as ggdeals

    seen = datetime.fromtimestamp(NOW - seen_hours * 3600, tz=timezone.utc).isoformat()
    bundles = [{"title": "Indie Gems Bundle", "url": None, "dateFrom": "2026-12-01 10:00:00", "dateTo": None, "tiers": [{"price": "1.49", "currency": "EUR", "gamesCount": 1, "games": [{"title": "Aldrin's Reach", "url": None}]}]}] if active else []
    records = [record for record in map(ggdeals.build_record, bundles) if record is not None]
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(ggdeals.stamp(records, [], seen)), encoding="utf-8")
    stamp = NOW - (seen_hours if written_hours is None else written_hours) * 3600
    os.utime(file, (stamp, stamp))


def test_the_bundles_of_ggdeals_are_watched_once_their_file_is_on_disk(tmp_path):
    """T-405: GG.deals writes its bundles only with a key the user may not have set (GGDEALS_API_KEY), so nothing alarms while the file is absent.

    Once the file is there it is judged like the two keyed trackers above: by the age of the file and by when its bundles were last seen, the
    worse of the two verdicts winning. The file is the ETL's own (T-395: a rule once named a date no record carried). The ETL writes an empty
    list when no bundle is active; that file is judged by its age alone.
    """
    from src.watchers.data_freshness_watcher import SOURCE_FILES

    (entry,) = [source for source in SOURCE_FILES if source["key"] == "games_ggdeals_bundles"]

    assert (entry["label"], entry["path"], entry["requires"]) == ("GG.deals bundles", "games/ggdeals_bundles.json", "games/ggdeals_bundles.json")
    assert entry["content_date"] == "last_seen_at"
    assert (entry["warn_hours"], entry["content_warn_hours"], entry["critical_hours"], entry["content_critical_hours"]) == (26, 26, 168, 168)
    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"] == []  # no file: no entry in the assessment, no alarm

    file = tmp_path / "games" / "ggdeals_bundles.json"
    _ggdeals_file(file, 1)
    (record,) = json.loads(file.read_text(encoding="utf-8"))
    assert entry["content_date"] in record, f"the rule names {entry['content_date']!r}: no record of the ETL carries it"
    # (when its bundles were last seen, when the file was written) → status; the age that decided is the older of the two
    for seen_hours, written_hours, status in (
        (1, 1, "fresh"),  # a run of an hour ago
        (30, 30, "stale"),  # a day and a quarter without a run
        (200, 200, "critical"),  # more than a week
        (30, 1, "stale"),  # the file rewritten, its bundles not seen again since: the items decide
        (200, 1, "critical"),
        (1, 30, "stale"),  # bundles of an hour ago on a file a day old: the file decides
        (1, 200, "critical"),
    ):
        _ggdeals_file(file, seen_hours, written_hours)
        assessed = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"]
        assert [(seen["key"], seen["status"], seen["exists"], round(seen["content_age_hours"]), seen["age_hours"]) for seen in assessed] == [("games_ggdeals_bundles", status, True, seen_hours, max(seen_hours, written_hours))], (seen_hours, written_hours)

    for written_hours, status in ((1, "fresh"), (30, "stale"), (200, "critical")):
        _ggdeals_file(file, written_hours, active=False)  # no bundle is active: nothing to date, so the age of the file decides
        seen = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
        assert (seen["status"], "content_age_hours" in seen) == (status, False), written_hours


def test_the_keyed_newsapi_and_replicate_outputs_are_watched_once_their_files_are_on_disk(tmp_path):
    """T-407: NewsAPI's ETL and Replicate's trending write only with the key the user opted into, so "requires" leaves each
    out of the assessment while its file is absent — as the keyed game trackers above. A news feed: a day without a write is
    stale, a week dead; the NewsAPI items are dated by their own "published_at", and Replicate's file by its age alone, since
    "fetched_at" is the clock of the run. The ETL of the base class (newsapi_expanded) left the cycle on 2026-12-16, and
    has no row here."""
    paths = {
        "newsapi": "raw/newsapi/newsapi_latest.json",
        "replicate_trending": "ai_platforms/replicate_trending_latest.json",
    }
    assert "newsapi_expanded/output/newsapi_latest.json" not in {entry["path"] for entry in SOURCE_FILES}
    entries = {entry["path"]: entry for entry in SOURCE_FILES}
    for key, path in paths.items():
        entry = entries[path]
        assert entry["key"] == key and entry["requires"] == path
        assert (entry["warn_hours"], entry["critical_hours"]) == (26, 168)
        assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"] == []  # no key yet: no file, no alarm

    trending = entries[paths["replicate_trending"]]
    _touch(tmp_path / trending["path"], 30, now=NOW)
    seen = assess_freshness([trending], data_dir=tmp_path, now=NOW)["sources"][0]
    assert (seen["status"], seen["age_hours"]) == ("stale", 30.0) and "content_age_hours" not in seen  # by its file alone

    for path in paths.values():
        entry = entries[path]
        if path == paths["replicate_trending"]:
            assert "content_date" not in entry  # "fetched_at" is the clock of the run: the file alone is judged
            continue
        assert entry["content_date"] == "published_at"
        _write_items(tmp_path / path, [_ago(1)], age_hours=1, field="published_at")
        seen = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
        assert (seen["status"], seen["age_hours"], seen["content_age_hours"]) == ("fresh", 1.0, 1.0)


def test_the_keyed_alphaxiv_hot_feed_is_watched_once_its_file_is_on_disk(tmp_path):
    """T-356: the «Hot» feed of alphaXiv writes only with the key the user opted into, like the three above. Its row went
    without "requires" from PR 172 (2026-12-10) until this test, and the watcher listed the source as critical, with no
    file and no age, in every assessment. The file alone is judged: its items carry no date the watcher reads."""
    (entry,) = [entry for entry in SOURCE_FILES if entry["key"] == "alphaxiv_hot"]

    assert entry["requires"] == entry["path"] == "arxiv/alphaxiv_hot_latest.json"
    assert "content_date" not in entry
    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"] == []  # no key yet: no file, no alarm

    _touch(tmp_path / entry["path"], 31, now=NOW)
    seen = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
    assert (seen["status"], seen["age_hours"]) == ("stale", 31.0) and "content_age_hours" not in seen  # 30 hours warn


def test_the_price_watch_is_registered_and_requires_the_products_list():
    entry = next(source for source in SOURCE_FILES if source["key"] == "price_watch")
    assert entry["path"] == "price_watch/price_watch_latest.json" and entry["requires"] == "price_watch/products.json"
    assert entry["content_date"] == "checked_at"


def test_counts_and_checked_at(tmp_path):
    rel = "a.json"
    _touch(tmp_path / rel, 2)
    summary = assess_freshness([*_registry(rel), *_registry("missing.json")], data_dir=tmp_path)
    assert summary["counts"] == {"fresh": 1, "stale": 0, "critical": 1, "missing": 1}
    assert summary["checked_at"]


def test_registry_paths_are_registry_shaped():
    assert len(SOURCE_FILES) >= 15
    for src in SOURCE_FILES:
        assert {"key", "label", "path", "warn_hours", "critical_hours"} <= set(src)
        assert src["path"].endswith(".json") and not src["path"].startswith("/")
        assert 0 < src["warn_hours"] < src["critical_hours"]


def test_every_aid_file_is_registered():
    """Each portal ETL of the Ayudas tab keeps its previous file when it reads nothing: only the registry's eye catches that."""
    from src.services.data_loader import SPANISH_AID_SOURCES_CONFIG

    registered = {entry["path"]: entry for entry in SOURCE_FILES}
    missing = []
    for key, config in SPANISH_AID_SOURCES_CONFIG.items():
        rel = Path(config["path"]).as_posix().split("/data/")[-1]
        if rel not in registered:
            missing.append(key)
    assert not missing, f"without an entry in SOURCE_FILES: {missing}"
    assert len({entry["key"] for entry in SOURCE_FILES}) == len(SOURCE_FILES)  # one alert rule per source


def test_the_gva_calls_are_watched_by_the_age_of_their_newest_call():
    """The Generalitat's calls (T-245) are a portal file like the others: judged by its age, and by the registration day of its newest call."""
    entry = {entry["key"]: entry for entry in SOURCE_FILES}["spanish_aid_gva_convocatorias"]

    assert entry["path"] == "spanish_public_aid/output/spanish_public_aid_gva_convocatorias_latest.json"
    assert (entry["warn_hours"], entry["critical_hours"], entry["content_date"]) == (26, 168, "published_date")
    assert entry.get("content_warn_hours", 168) == 168 and entry.get("content_critical_hours", 720) == 720  # a week and a month, the defaults


def test_the_bridgebench_file_is_judged_by_when_its_models_were_last_read():
    """BridgeBench (T-047) is rewritten after every cycle that reads it: the file's age says whether the ETL writes, "generated_at" when a model was last read."""
    entry = {entry["key"]: entry for entry in SOURCE_FILES}["bridgebench"]

    assert entry["path"] == "benchmarks/bridgebench_overall.json"
    assert (entry["warn_hours"], entry["critical_hours"], entry["content_date"]) == (26, 168, "generated_at")
    assert (entry["content_warn_hours"], entry["content_critical_hours"]) == (168, 336)  # a week and two: the file may be rewritten, the read may not be fresh


def test_the_homelab_pulse_is_watched_like_its_three_siblings():
    """The radar's community pulse (`homelab_latest.json`, the fourth file of the Reddit ETL) was the only one without an entry."""
    entry = {entry["key"]: entry for entry in SOURCE_FILES}["homelab"]
    assert (entry["path"], entry["warn_hours"], entry["critical_hours"], entry["content_date"]) == ("reddit_unified/homelab_latest.json", 26, 168, "published")


def test_watcher_writes_summary_and_state(tmp_path, monkeypatch):
    """Summary, state, and initial-alert event land under the injected tmp dirs."""
    watcher, _, _ = _run_check(tmp_path, monkeypatch, age_hours=30)
    summary = json.loads((watcher.data_dir / "freshness_latest.json").read_text(encoding="utf-8"))
    assert set(summary) == {"checked_at", "counts", "sources"}  # schema unchanged for Metrics tab card
    assert watcher.state_file.exists()
    state = json.loads(watcher.state_file.read_text(encoding="utf-8"))
    assert set(state["statuses"]) == {s["key"] for s in summary["sources"]}
    events = list(watcher.events_dir.glob("*_freshness_initial_alert.json"))
    assert len(events) == 1  # the synthetic stale file


# --- Alert-rule wiring (T-052): watcher -> data/alerts/rules.json -> Notifications tab ---


def test_stale_source_creates_exactly_one_medium_rule(tmp_path, monkeypatch):
    _, rules, _ = _run_check(tmp_path, monkeypatch, age_hours=30)
    assert len(rules) == 1
    rule = rules[0]
    assert rule["id"] == "data_freshness_t"
    assert rule["severity"] == "medium"
    assert rule["active"] is True
    assert rule["description"].startswith("Fuente Test sin datos desde ")
    assert rule["description"].endswith("(30 h)")


def test_critical_source_creates_high_severity_rule(tmp_path, monkeypatch):
    _, rules, _ = _run_check(tmp_path, monkeypatch, age_hours=200)
    assert len(rules) == 1
    assert rules[0]["severity"] == "high"
    assert rules[0]["description"].endswith("(200 h)")


def test_missing_source_file_alerts_as_high(tmp_path, monkeypatch):
    """A missing file is critical by definition — rule exists with the no-file message."""
    from src.watchers import data_freshness_watcher as dfw

    monkeypatch.setattr(dfw, "SOURCE_FILES", _registry("news/never.json"))
    rules_file = tmp_path / "alerts" / "rules.json"
    watcher = _hermetic_watcher(tmp_path)
    watcher.check_freshness(data_dir=tmp_path / "data", now=NOW, rules_file=rules_file)
    rules = json.loads(rules_file.read_text(encoding="utf-8"))
    assert len(rules) == 1
    assert rules[0]["severity"] == "high"
    assert rules[0]["description"] == "Fuente Test sin datos (archivo ausente)"


def test_recheck_with_same_freshness_upserts_without_duplicates(tmp_path, monkeypatch):
    """Repeated checks with unchanged freshness keep exactly one identical rule."""
    watcher, rules, rules_file = _run_check(tmp_path, monkeypatch, age_hours=30)
    assert len(rules) == 1
    first_created, first_updated = rules[0]["created_at"], rules[0]["updated_at"]

    watcher.check_freshness(data_dir=tmp_path / "data", now=NOW, rules_file=rules_file)
    rules_again = json.loads(rules_file.read_text(encoding="utf-8"))
    assert len(rules_again) == 1  # no duplicate
    assert rules_again[0]["id"] == "data_freshness_t"
    assert rules_again[0]["created_at"] == first_created
    assert rules_again[0]["updated_at"] == first_updated  # unchanged pass leaves the rule untouched


def test_recovery_to_fresh_resolves_rule_and_records_event(tmp_path, monkeypatch):
    watcher, rules, rules_file = _run_check(tmp_path, monkeypatch, age_hours=30)
    assert len(rules) == 1

    _touch(tmp_path / "data" / "news" / "x_latest.json", 1, now=NOW)  # fresh again
    watcher.check_freshness(data_dir=tmp_path / "data", now=NOW, rules_file=rules_file)
    assert json.loads(rules_file.read_text(encoding="utf-8")) == []  # rule resolved/cleared
    assert list(watcher.events_dir.glob("*_freshness_stale_to_fresh.json"))  # transition event kept


def test_all_fresh_sources_create_no_rules(tmp_path, monkeypatch):
    _, rules, rules_file = _run_check(tmp_path, monkeypatch, age_hours=1)
    assert rules == []
    assert not rules_file.exists()  # nothing to alert on — store not even created


def test_manual_rules_are_preserved(tmp_path, monkeypatch):
    """The sync only manages data_freshness_* rules; user rules pass through untouched."""
    from src.watchers import data_freshness_watcher as dfw

    monkeypatch.setattr(dfw, "SOURCE_FILES", _registry("news/x_latest.json"))
    rules_file = tmp_path / "alerts" / "rules.json"
    manual = {"id": "rule_manual", "name": "Manual rule", "active": True}
    rules_file.parent.mkdir(parents=True, exist_ok=True)
    rules_file.write_text(json.dumps([manual]), encoding="utf-8")

    data_dir = tmp_path / "data"
    _touch(data_dir / "news" / "x_latest.json", 30, now=NOW)
    watcher = _hermetic_watcher(tmp_path)
    watcher.check_freshness(data_dir=data_dir, now=NOW, rules_file=rules_file)
    assert sorted(r["id"] for r in json.loads(rules_file.read_text(encoding="utf-8"))) == ["data_freshness_t", "rule_manual"]

    _touch(data_dir / "news" / "x_latest.json", 1, now=NOW)  # recover
    watcher.check_freshness(data_dir=data_dir, now=NOW, rules_file=rules_file)
    assert json.loads(rules_file.read_text(encoding="utf-8")) == [manual]


def test_a_damaged_store_fails_the_run_after_the_check_is_saved(tmp_path, monkeypatch, caplog):
    """T-386: a store that cannot be read ends the run with the error of the store, not with a line of error and exit 0.

    The check itself is not lost: its summary is written and its state saved before the sync, and the store keeps its text.
    """
    from src.alerts.rules_store import RulesStoreCorrupt
    from src.watchers import data_freshness_watcher as dfw

    monkeypatch.setattr(dfw, "SOURCE_FILES", _registry("news/x_latest.json"))
    data_dir = tmp_path / "data"
    _touch(data_dir / "news" / "x_latest.json", 200, now=NOW)
    rules_file = tmp_path / "alerts" / "rules.json"
    rules_file.parent.mkdir(parents=True)
    damaged = "{not a list of rules"
    rules_file.write_text(damaged, encoding="utf-8")
    watcher = _hermetic_watcher(tmp_path)

    with caplog.at_level("INFO", logger=_watcher_logger()):
        with pytest.raises(RulesStoreCorrupt):
            watcher.check_freshness(data_dir=data_dir, now=NOW, rules_file=rules_file)

    assert rules_file.read_text(encoding="utf-8") == damaged  # nothing was written over it, and no lock was left
    assert not (rules_file.parent / "rules.json.lock").exists()
    assert json.loads(watcher.output_file.read_text(encoding="utf-8"))["counts"]["critical"] == 1  # the summary of this check
    assert json.loads(watcher.state_file.read_text(encoding="utf-8"))["statuses"] == {"t": "critical"}  # and its state
    assert [record.message for record in caplog.records if record.levelname == "ERROR"] == ["Failed to sync freshness alert rules: RulesStoreCorrupt"]  # the type alone


# --- The age of the content (T-176): a file rewritten every cycle can hold years-old items ---


def _dated_source(path_rel, field="published_at"):
    return [{"key": "t", "label": "Test", "path": path_rel, "warn_hours": 26, "critical_hours": 168, "content_date": field}]


def _ago(hours, form="iso"):
    """A date ``hours`` before NOW, in the form a feed writes it."""
    moment = datetime.fromtimestamp(NOW - hours * 3600, tz=timezone.utc)
    if form == "rfc":
        return moment.strftime("%a, %d %b %Y %H:%M:%S +0000")
    if form == "naive":
        return moment.strftime("%Y-%m-%dT%H:%M:%S")
    return moment.isoformat()


def _write_items(path, dates, age_hours=1, field="published_at"):
    """A file rewritten ``age_hours`` ago whose items carry the given dates."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([{"title": f"item {i}", field: date} for i, date in enumerate(dates)]), encoding="utf-8")
    stamp = NOW - age_hours * 3600
    os.utime(path, (stamp, stamp))


def test_a_file_rewritten_every_cycle_with_old_items_is_critical(tmp_path):
    """FutureTools in 2026: written every 2 h, newest item from 2024-05."""
    rel = "futuretools/news.json"
    newest = datetime(2024, 5, 1, 16, 7, 36, tzinfo=timezone.utc)
    _write_items(tmp_path / rel, ["2024-04-28T18:12:13+00:00", newest.isoformat(), "2024-03-11T17:32:49Z"])

    record = assess_freshness(_dated_source(rel), data_dir=tmp_path, now=NOW)["sources"][0]

    expected = round((NOW - newest.timestamp()) / 3600, 1)
    assert record["status"] == "critical"
    assert record["content_age_hours"] == expected
    assert record["age_hours"] == expected  # the age that decided is the one the alert shows


def test_nothing_new_for_a_week_is_stale(tmp_path):
    rel = "tldr/news.json"
    _write_items(tmp_path / rel, [_ago(400), _ago(200)])

    record = assess_freshness(_dated_source(rel), data_dir=tmp_path, now=NOW)["sources"][0]

    assert record["status"] == "stale"
    assert record["content_age_hours"] == 200.0
    assert record["age_hours"] == 200.0


def test_a_digest_that_publishes_twice_a_week_stays_fresh(tmp_path):
    rel = "bensbites/news.json"
    _write_items(tmp_path / rel, [_ago(500), _ago(60)])

    record = assess_freshness(_dated_source(rel), data_dir=tmp_path, now=NOW)["sources"][0]

    assert record["status"] == "fresh"
    assert record["content_age_hours"] == 60.0
    assert record["age_hours"] == 1.0  # the file is what was written an hour ago


def test_the_age_of_the_file_still_decides_when_its_items_are_new(tmp_path):
    rel = "hackernews/news.json"
    _write_items(tmp_path / rel, [_ago(1)], age_hours=200)

    record = assess_freshness(_dated_source(rel), data_dir=tmp_path, now=NOW)["sources"][0]

    assert record["status"] == "critical"
    assert record["age_hours"] == 200.0
    assert record["content_age_hours"] == 1.0


def test_dates_are_read_in_the_forms_the_feeds_write_them(tmp_path):
    rel = "news/mixed.json"
    _write_items(tmp_path / rel, [_ago(100), _ago(50, "naive"), _ago(30, "rfc")], field="published")

    record = assess_freshness(_dated_source(rel, field="published"), data_dir=tmp_path, now=NOW)["sources"][0]

    assert record["content_age_hours"] == 30.0


def _half_a_second_later(hours_ago: float) -> datetime:
    """The instant ``hours_ago`` before NOW and half a second, so that no way of saying it drops the fraction."""
    return datetime.fromtimestamp(NOW - hours_ago * 3600, tz=timezone.utc) + timedelta(microseconds=500_000)


def _say_the_instant(moment: datetime, way: str) -> str:
    """The same instant said ``way``: with its offset, with ``Z``, or without its zone, which is UTC."""
    if way == "offset":
        return moment.isoformat()
    if way == "Z":
        return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")


# The same three instants, 100, 60 and 30 hours old, each file saying them its way (T-409).
CONTENT_COLUMNS = {"all with a zone": ("offset", "Z", "offset"), "all without": ("naked", "naked", "naked"), "MIXED": ("naked", "Z", "offset")}


@pytest.mark.parametrize("ways", CONTENT_COLUMNS.values(), ids=list(CONTENT_COLUMNS))
def test_the_newest_item_is_the_newest_whichever_way_its_date_says_it(tmp_path, ways):
    """T-409: from now on a file mixes the rows a run kept, written without their zone, with the ones it rebuilt, written with it."""
    rel = "courses/catalog.json"
    _write_items(tmp_path / rel, [_say_the_instant(_half_a_second_later(hours_ago), way) for hours_ago, way in zip([100, 60, 30], ways)], field="scraped_at")

    record = assess_freshness(_dated_source(rel, field="scraped_at"), data_dir=tmp_path, now=NOW)["sources"][0]

    assert (record["status"], record["content_age_hours"], record["age_hours"]) == ("fresh", 30.0, 1.0)  # the item of 30 hours, and the file written an hour ago


def test_a_date_without_a_zone_is_utc_for_the_dashboard_as_it_is_here():
    """T-215: the dashboard took a naive stamp as the local time of its process, an hour or two off what this watcher shows."""
    from src.web.dashboard.utils import parse_date_universal

    naive = "2026-11-28T09:48:00"

    assert parse_date_universal(naive) == datetime(2026, 11, 28, 9, 48, tzinfo=timezone.utc)
    assert parse_date_universal(naive).timestamp() == _date_epoch(naive)
    assert parse_date_universal("2026-11-28") == datetime(2026, 11, 28, tzinfo=timezone.utc)  # a bare date is that day, not the evening before
    assert parse_date_universal("2026-11-28T10:48:00+01:00") == datetime(2026, 11, 28, 9, 48, tzinfo=timezone.utc)  # a zone is honoured as before


def test_a_date_with_another_offset_is_its_instant_here_as_it_is_for_the_dashboard():
    """T-428: ``_date_epoch`` reads an ISO date through ``read_stamp()``. ``+02:00`` is the instant it names: the same epoch as in
    UTC or without a zone; stamps of every kind side by side are epochs, sorted by their instants, and nothing raises.
    """
    from src.web.dashboard.utils import parse_date_universal

    two_hours_ahead = datetime(2026, 11, 28, 14, 20, tzinfo=timezone(timedelta(hours=2)))
    the_instant = datetime(2026, 11, 28, 12, 20, tzinfo=timezone.utc).timestamp()

    assert [_date_epoch(text) for text in (two_hours_ahead.isoformat(), "2026-11-28T12:20:00+00:00", "2026-11-28T12:20:00")] == [the_instant] * 3
    assert parse_date_universal(two_hours_ahead.isoformat()).timestamp() == _date_epoch(two_hours_ahead.isoformat())
    texts = ["2026-11-27T12:20:00", two_hours_ahead.isoformat(), "2026-11-28T12:20:00+00:00", "2026-11-26T12:20:00.000Z"]

    assert sorted(_date_epoch(text) for text in texts) == [datetime(2026, 11, day, 12, 20, tzinfo=timezone.utc).timestamp() for day in (26, 27, 28, 28)]


def test_a_date_that_names_a_month_is_its_first_instant_for_the_dashboard_too():
    """T-398: the dashboard read no date out of "2026-11", so the record sorted last and showed «Sin fecha». A month is now the instant it
    began, as this watcher reads it; a record that carries one sorts and shows by it, through the loader.
    """
    from src.services.data_loader import format_article_date, get_sortable_date
    from src.web.dashboard.utils import parse_date_universal

    assert parse_date_universal("2026-11") == datetime(2026, 11, 1, tzinfo=timezone.utc)
    assert parse_date_universal("2026-11").timestamp() == _date_epoch("2026-11")  # the same instant as here

    # What such a date is not: an impossible month, and a date with a day, which is read as before.
    assert parse_date_universal("2026-13") is None and parse_date_universal("0000-11") is None
    assert parse_date_universal("2026-11-26") == datetime(2026, 11, 26, tzinfo=timezone.utc)
    assert parse_date_universal("2026-11-26T10:00:00+01:00") == datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)

    record = {"title": "A model", "release_date": "2026-11"}
    assert get_sortable_date(record) == datetime(2026, 11, 1, tzinfo=timezone.utc)
    assert format_article_date(record) == "2026-11"  # as it came: the first of the month is how it sorts, not a day it named
    assert get_sortable_date({"title": "Undated", "published": "2026-13"}) == datetime.min.replace(tzinfo=timezone.utc)  # still no date: last


def test_a_year_alone_is_its_first_of_january_not_half_an_hour_into_1970():
    """T-398: "2026" fell to the branch of the timestamps of the dashboard's reader, 2026 seconds into 1970. A year is now its first of
    January, the oldest the record can be. This watcher reads no year alone: as an alarm it would fire up to a year early.
    """
    from src.services.data_loader import format_article_date, get_sortable_date
    from src.web.dashboard.utils import parse_date_universal

    assert parse_date_universal("2026") == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert parse_date_universal("1999") == datetime(1999, 1, 1, tzinfo=timezone.utc)
    assert parse_date_universal("0000") is None  # there is no year zero

    assert get_sortable_date({"title": "A year", "published": "2026"}) == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert format_article_date({"title": "A year", "published": "2026"}) == "2026"


def test_items_without_a_readable_date_are_not_judged(tmp_path):
    rel = "news/undated.json"
    _write_items(tmp_path / rel, ["", "yesterday", None])

    record = assess_freshness(_dated_source(rel), data_dir=tmp_path, now=NOW)["sources"][0]

    assert record["status"] == "fresh"
    assert "content_age_hours" not in record


def test_every_file_the_garden_and_the_feeds_read_is_watched():
    """T-213: eleven garden files had no entry, so a source that stopped writing left its subtab without a word."""
    from src.services.data_loader import FEEDS_SOURCES_CONFIG, KNOWLEDGE_SOURCES_CONFIG
    from src.utils.file_system import get_project_root

    watched = {entry["path"] for entry in SOURCE_FILES}
    data_root = Path(get_project_root()) / "data"
    unread = sorted(
        f"{key} ({Path(source['path']).name})"
        for config in (KNOWLEDGE_SOURCES_CONFIG, FEEDS_SOURCES_CONFIG)
        for key, source in config.items()
        if Path(source["path"]).relative_to(data_root).as_posix() not in watched
    )

    assert unread == []


def test_the_quieter_garden_sources_warn_only_after_their_own_gaps():
    """The thresholds of T-213 for what does not publish several items an hour; a day would have warned a quarter of the time."""
    by_key = {entry["key"]: entry for entry in SOURCE_FILES}

    assert (by_key["gooddevs"]["warn_hours"], by_key["gooddevs"]["content_date"]) == (96, "published_at")
    assert (by_key["podcasts"]["warn_hours"], by_key["podcasts"]["content_date"]) == (72, "published_at")
    assert (by_key["substack"]["warn_hours"], by_key["substack"]["content_date"]) == (168, "published_at")
    assert (by_key["rss_feeds"]["warn_hours"], by_key["rss_feeds"]["content_date"]) == (96, "published_at")
    assert by_key["lobsters"]["warn_hours"] == 26 and by_key["lesswrong"]["content_date"] == "published"
    assert by_key["hackernews_ask"]["content_date"] == "created_at"


def test_a_file_that_is_not_json_is_judged_by_its_age_only(tmp_path):
    rel = "news/broken.json"
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('["cut in the middle of', encoding="utf-8")
    os.utime(path, (NOW - 3600, NOW - 3600))

    record = assess_freshness(_dated_source(rel), data_dir=tmp_path, now=NOW)["sources"][0]

    assert record["status"] == "fresh"  # by the file's own age (written an hour ago)
    assert "content_age_hours" not in record


def test_an_object_holding_one_list_of_items_is_read(tmp_path):
    rel = "news/wrapped.json"
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fetched_at": _ago(1), "articles": [{"title": "a", "published_at": _ago(300)}]}), encoding="utf-8")
    os.utime(path, (NOW - 3600, NOW - 3600))

    record = assess_freshness(_dated_source(rel), data_dir=tmp_path, now=NOW)["sources"][0]

    assert record["status"] == "stale"
    assert record["content_age_hours"] == 300.0


def test_every_news_source_is_registered_with_its_content_date():
    """No file of the News tab may sit outside the registry: three dead ones went unnoticed for months."""
    from src.services.data_loader import NEWS_SOURCES_CONFIG

    registered = {entry["path"]: entry for entry in SOURCE_FILES}
    missing = []
    for key, config in NEWS_SOURCES_CONFIG.items():
        rel = Path(config["path"]).as_posix().split("/data/")[-1]
        if rel not in registered or not registered[rel].get("content_date"):
            missing.append(key)
    assert not missing, f"without a dated entry in SOURCE_FILES: {missing}"
    assert len({entry["key"] for entry in SOURCE_FILES}) == len(SOURCE_FILES)  # one alert rule per source


def test_the_game_deal_feeds_are_watched_by_the_age_of_their_items(tmp_path):
    """deals.json and bundles.json kept July data for four months: never rewritten, and watched by nobody (T-192)."""
    registered = {entry["key"]: entry for entry in SOURCE_FILES}
    for key in ("games_deals", "games_bundles"):
        assert registered[key]["content_date"] == "published"

    entry = dict(registered["games_deals"], path="games/deals.json")
    _write_items(tmp_path / "games/deals.json", [_ago(48)], field="published")  # the file is an hour old
    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "stale"  # a week for the others

    _write_items(tmp_path / "games/deals.json", [_ago(128 * 24)], field="published")  # the file as found on 2026-11-27
    record = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
    assert record["status"] == "critical"
    assert record["age_hours"] == 128 * 24  # the rule shows the age of the deals, not of the file


def test_the_giveaways_file_is_watched_by_the_age_of_the_file(tmp_path):
    """The third file of games_get_deals.py — deals.json and bundles.json were watched — had no entry until the read-only
    classification of 2026-12-05 found it: only the Games tab reads it. Judged by the age of the file alone: a week without a live
    giveaway is normal, and the module rewrites its file on every run, empty or not."""
    import run_all_etl_orchestrator as orch

    (entry,) = [entry for entry in SOURCE_FILES if entry["path"] == "games/giveaways.json"]
    assert entry["key"] == "games_giveaways"
    assert (entry["warn_hours"], entry["critical_hours"]) == (26, 168) and "content_date" not in entry
    script = "src/etl/games/games_get_deals.py"
    assert script in orch.ETL_SCRIPTS and '"giveaways"' in (CHECKOUT / script).read_text(encoding="utf-8")

    def status() -> dict:
        return assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]

    never = status()  # as on a fresh install, before the first run
    assert (never["status"], never["exists"], never["missing"]) == ("critical", False, True)
    _touch(tmp_path / "games/giveaways.json", 1, now=NOW)  # rewritten this cycle, with no live giveaway: "[]"
    quiet_week = status()
    assert (quiet_week["status"], quiet_week["age_hours"]) == ("fresh", 1.0) and "content_age_hours" not in quiet_week
    _touch(tmp_path / "games/giveaways.json", 200, now=NOW)  # the ETL stopped rewriting it
    assert status()["status"] == "critical"


def test_a_source_keeps_the_common_thresholds_unless_it_sets_its_own(tmp_path):
    entry = {**_dated_source("games/b.json", field="published")[0], "content_warn_hours": 72, "content_critical_hours": 336}
    _write_items(tmp_path / "games/b.json", [_ago(100)], field="published")

    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "stale"
    assert assess_freshness([{k: v for k, v in entry.items() if not k.startswith("content_") or k == "content_date"}], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "fresh"


def test_linkedin_learning_is_watched_by_its_file_and_by_when_its_courses_were_last_seen(tmp_path):
    """Class Central sits behind Cloudflare: a challenge or a changed page makes the ETL read nothing and keep its file (T-124)."""
    (entry,) = [entry for entry in SOURCE_FILES if entry["key"] == "linkedin_learning"]
    assert entry["path"] == "linkedin_learning/linkedin_learning_courses.json"
    assert entry["content_date"] == "scraped_at"
    assert (entry["warn_hours"], entry["critical_hours"]) == (26, 168)  # a day missed, a week dead: like the game trackers
    assert (entry["content_warn_hours"], entry["content_critical_hours"]) == (26, 168)

    def status(courses_age_hours, file_age_hours):
        # The ETL writes "scraped_at" as str(datetime.utcnow()): a space, microseconds, no zone.
        stamp = datetime.fromtimestamp(NOW - courses_age_hours * 3600, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
        _write_items(tmp_path / entry["path"], [stamp], age_hours=file_age_hours, field="scraped_at")
        return assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]

    assert status(2, 2)["status"] == "fresh"
    assert status(30, 30)["status"] == "stale"
    dead = status(200, 200)  # the ETL stopped reading the site a week ago: its file kept the stamps of the last good run
    assert dead["status"] == "critical" and dead["age_hours"] == 200
    restored = status(200, 1)  # a file restored from a backup is new on disk with old stamps
    assert restored["status"] == "critical" and restored["age_hours"] == 200


def _assert_watched_by_the_age_of_its_file(tmp_path, key: str, path: str, run_date: str) -> None:
    """The entry ``key`` watches ``path`` by the age of its file alone: never written is critical, a day missed stale, a week dead.

    ``run_date`` is the field the ETL stamps every record with: the time of its own run, so the age of the file told again.
    """
    (entry,) = [entry for entry in SOURCE_FILES if entry["key"] == key]
    assert entry["path"] == path
    assert (entry["warn_hours"], entry["critical_hours"]) == (26, 168)
    assert "content_date" not in entry and "requires" not in entry

    never = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
    assert never["status"] == "critical" and never["exists"] is False and never["missing"] is True  # the ETL has not written yet
    for age, expected in ((2, "fresh"), (30, "stale"), (200, "critical")):
        _touch(tmp_path / entry["path"], age, now=NOW)
        seen = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
        assert (seen["status"], seen["age_hours"]) == (expected, float(age))

    # What "the age of the file alone" costs: a file restored from a backup is an hour old on disk with records dated a month ago.
    _write_items(tmp_path / entry["path"], [_ago(30 * 24)], age_hours=1, field=run_date)
    restored = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
    assert restored["status"] == "fresh" and restored["age_hours"] == 1.0 and "content_age_hours" not in restored


def test_uneed_is_watched_by_the_age_of_its_file(tmp_path):
    """T-362: the ETL of uneed.best ran in the cycle since February 2026 with nothing reading its file, so nobody saw whether it still wrote.

    It dates every record with the time of its own run ("created_at"): the age of the file told again, and not a launch date that
    could age on its own. So the file alone is judged: a day without a write is stale, a week dead.
    """
    _assert_watched_by_the_age_of_its_file(tmp_path, "uneed", "uneed/uneed_latest.json", "created_at")


@pytest.mark.parametrize(
    ("key", "path", "run_date"),
    [
        ("lifetimo", "deals/lifetimo_deals.json", "last_checked_at"),
        ("producthunt_radar", "news/producthunt_radar_latest.json", "fetched_at"),
        ("livebench", "benchmarks/livebench_latest.json", "fetched_at"),
    ],
)
def test_a_source_that_writes_only_what_it_reads_is_watched_by_the_age_of_its_file(tmp_path, key, path, run_date):
    """Lifetimo, the Product Hunt radar and LiveBench had no entry here, seen on 2026-12-05 (T-363).

    Each writes its file only when a run reads something and keeps the previous one otherwise: the Product Hunt radar ends a failed
    fetch at exit code 0, and LiveBench kept a run empty on 2026-12-03 the same way. Their tabs show the items, so the file going
    stale shows as old rows, with nothing that says so. Each stamps every record with the time of its own run (``run_date``), so
    the age of the file is the one measure: a day without a write is stale, a week dead.
    """
    _assert_watched_by_the_age_of_its_file(tmp_path, key, path, run_date)


def test_a_source_with_old_items_gets_a_high_rule_that_names_the_date(tmp_path, monkeypatch):
    from src.watchers import data_freshness_watcher as dfw

    rel = "futuretools/news.json"
    monkeypatch.setattr(dfw, "SOURCE_FILES", _dated_source(rel))
    newest = datetime(2024, 5, 1, 16, 7, 36, tzinfo=timezone.utc)
    _write_items(tmp_path / "data" / rel, [newest.isoformat()])
    rules_file = tmp_path / "alerts" / "rules.json"
    watcher = _hermetic_watcher(tmp_path)
    watcher.check_freshness(data_dir=tmp_path / "data", now=NOW, rules_file=rules_file)
    rules = json.loads(rules_file.read_text(encoding="utf-8"))

    age = round((NOW - newest.timestamp()) / 3600, 1)
    # the rule dates the source from the age it is given, rounded to a tenth of an hour
    since = datetime.fromtimestamp(NOW - age * 3600, tz=timezone.utc)
    assert [(rule["id"], rule["severity"]) for rule in rules] == [("data_freshness_t", "high")]
    assert rules[0]["description"] == f"Fuente Test sin datos desde {since:%Y-%m-%d %H:%M} UTC ({age:g} h)"
    assert age > 23_000  # the date in the message is the item's, not the file's (written an hour ago)
    event = json.loads(next(watcher.events_dir.glob("*_freshness_initial_alert.json")).read_text(encoding="utf-8"))
    assert event["details"]["content_age_hours"] == age


def test_the_open_source_file_is_watched_by_the_age_of_its_items(tmp_path):
    """latest.json kept a post from 2026-04-29 for seven months while its ETL ended every cycle at zero (T-204)."""
    entry = {entry["key"]: entry for entry in SOURCE_FILES}["opensource_projects"]
    assert entry["path"] == "open_source_intelligence/output/latest.json"
    assert entry["content_date"] == "published_at"

    # The site skips two or three days between batches every few weeks: four days are still fresh.
    _write_items(tmp_path / entry["path"], [_ago(96, "naive")], age_hours=1)
    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "fresh"

    # A quiet weekend: nothing new to write, so the file itself is two days old too.
    _write_items(tmp_path / entry["path"], [_ago(48, "naive")], age_hours=48)
    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "fresh"

    # Six days without a post happened once in seventeen months: stale, not critical.
    _write_items(tmp_path / entry["path"], [_ago(6 * 24, "naive")], age_hours=1)
    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "stale"

    # The ETL keeps rewriting the file while GitHub answers: three days without a write are stale.
    _write_items(tmp_path / entry["path"], [_ago(2, "naive")], age_hours=72)
    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "stale"

    # The file as found on 2026-11-28, rewritten by the cycle a minute earlier: the rule shows the age of the post.
    _write_items(tmp_path / entry["path"], ["2026-04-29 07:26:03.537000"], age_hours=1 / 60)
    record = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
    assert record["status"] == "critical"
    assert record["age_hours"] == record["content_age_hours"] > 240


def test_the_cinema_and_valencia_listings_are_watched_by_their_first_detection(tmp_path):
    """A screening day and an event day lie ahead and never age; what ages is the day a session or an event was first listed (T-151, T-143)."""
    entries = {entry["key"]: entry for entry in SOURCE_FILES}
    for key, path in (("cinema", "cinema/cinema_sessions_latest.json"), ("valencia_events", "valencia_events/valencia_events.json")):
        assert entries[key]["path"] == path
        assert entries[key]["content_date"] == "first_detected_at"

        # Something was first listed three days ago, and the file was rewritten a minute ago: the listings still change.
        _write_items(tmp_path / path, [_ago(72)], age_hours=1 / 60, field="first_detected_at")
        assert assess_freshness([entries[key]], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "fresh"

        # Two weeks without a session or an event nobody had seen, file rewritten a minute ago: the listings
        # no longer change, or are no longer parsed. The age that decided is the age of the listing.
        _write_items(tmp_path / path, [_ago(14 * 24)], age_hours=1 / 60, field="first_detected_at")
        record = assess_freshness([entries[key]], data_dir=tmp_path, now=NOW)["sources"][0]
        assert record["status"] == "stale"
        assert record["age_hours"] == record["content_age_hours"] > 168

        # The file itself a day and a quarter old: every run failed. A Valencia run in which no source gives
        # an event fails instead of writing a thinner file.
        _write_items(tmp_path / path, [_ago(1)], age_hours=30, field="first_detected_at")
        record = assess_freshness([entries[key]], data_dir=tmp_path, now=NOW)["sources"][0]
        assert record["status"] == "stale" and record["age_hours"] == 30.0


def test_the_youtube_state_is_watched_by_its_age_alone(tmp_path):
    """The Videos tab dates its themes with the state files of its groups under data/youtube/etl_state/ (T-174), rewritten after every fetch
    that counts: each file maps themes to dates, it is not a list of items, so only its age can say whether YouTube still answers."""
    entries = {entry["key"]: entry for entry in SOURCE_FILES}
    from src.etl.goldigging.theme_groups import GROUPS

    assert len(GROUPS) >= 5
    for group in GROUPS:  # one entry per state file: a group that stops answering is seen alone (main_0 and main_1 are aa-dev's two shards, T-327)
        assert entries[f"youtube_state_{group}"]["path"] == f"youtube/etl_state/{group}/etl_state.json"
    entry = entries["youtube_state_main_1"]
    assert "content_date" not in entry

    path = tmp_path / entry["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"themes": {"aa-dev": _ago(200)}}), encoding="utf-8")

    os.utime(path, (NOW - 60, NOW - 60))  # rewritten a minute ago; the stamp inside is eight days old and says nothing
    record = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
    assert record["status"] == "fresh"
    assert "content_age_hours" not in record

    os.utime(path, (NOW - 30 * 3600, NOW - 30 * 3600))  # a day and a quarter without one dated theme
    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "stale"

    os.utime(path, (NOW - 8 * 24 * 3600, NOW - 8 * 24 * 3600))  # a week without one dated theme
    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "critical"


def test_the_epic_free_offers_are_watched_on_the_rhythm_of_their_weekly_rotation(tmp_path):
    """Epic's offers rotate on Thursdays at 16:00 UTC and the ETL rewrites its file after every run (T-157).

    The age of the file says whether the ETL still writes, on a weekly rhythm's thresholds: four days without a
    rewrite is stale while the offers on show may still be claimable, eight days is a whole rotation passed. The
    age of the newest offer covers the worst case, an ETL that stopped right before a rotation.
    """
    entry = {entry["key"]: entry for entry in SOURCE_FILES}["epic_free"]
    assert entry["path"] == "epic_free_games/output/epic_free_games_latest.json"
    assert (entry["warn_hours"], entry["critical_hours"]) == (96, 192) and entry["content_date"] == "published"
    path = tmp_path / entry["path"]

    def status() -> str:
        return assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"]

    # The week's offers, the newest one six days old, and the file rewritten a minute ago: on time.
    _write_items(path, [_ago(6 * 24), _ago(7 * 24 + 2)], age_hours=1 / 60, field="published")
    assert status() == "fresh"

    # The ETL stopped right after a rotation, when its offers were new: four days later the age of the file
    # says stale (the offers on show are four days old and may still be claimable); after eight days, a whole
    # rotation passed, critical. The age of the offers alone would say nothing yet.
    _write_items(path, [_ago(4 * 24)], age_hours=4 * 24, field="published")
    record = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
    assert record["status"] == "stale" and record["age_hours"] == 96.0
    _write_items(path, [_ago(8 * 24)], age_hours=8 * 24, field="published")
    assert status() == "critical"

    # The ETL stopped right before a rotation: a day later its file is young, but the offers it holds ended and
    # a rotation was missed. The age of the file alone would wait three more days.
    _write_items(path, [_ago(8 * 24)], age_hours=24, field="published")
    record = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
    assert record["status"] == "stale" and record["age_hours"] == record["content_age_hours"] == 192.0

    # The ETL runs but the mirror has given nothing new for two rotations.
    _write_items(path, [_ago(14 * 24)], age_hours=1 / 60, field="published")
    assert status() == "critical"

    # No offer is live (the hour of a rotation): an empty file is judged by its age alone.
    path.write_text("[]", encoding="utf-8")
    os.utime(path, (NOW - 60, NOW - 60))
    assert status() == "fresh"


# --- Skills & MCPs (T-141): nine rankings whose ETLs keep the last good file when the source refuses ---


def test_every_file_the_skills_and_mcp_tab_reads_is_watched():
    from src.services.data_loader import SKILLS_MCP_SOURCES_CONFIG
    from src.utils.file_system import get_project_root

    watched = {entry["path"] for entry in SOURCE_FILES}
    data_root = Path(get_project_root()) / "data"
    unread = sorted(f"{key} ({Path(source['path']).name})" for key, source in SKILLS_MCP_SOURCES_CONFIG.items() if Path(source["path"]).relative_to(data_root).as_posix() not in watched)

    assert unread == []
    assert len(SKILLS_MCP_SOURCES_CONFIG) == 9


def test_the_skills_and_mcp_rankings_are_watched_by_the_age_of_their_file(tmp_path):
    """Each ETL rewrites its file on every cycle whatever the cadence of its site (Linkly is daily, Artifacta every other day), so a day without a new snapshot means the page was not answered; the ranking's own age would only say that the site is quiet. The snapshot inside is dated like Trendshift's, as a second witness."""
    entries = {entry["key"]: entry for entry in SOURCE_FILES}
    for key in ("skills_sh_trending", "skills_sh_hot", "skills_sh_all_time", "linkly_best_skills", "linkly_top_repos", "smithery_servers", "mcpso_top_servers", "github_mcp_registry", "artifacta_top_servers"):
        assert (entries[key]["path"], entries[key]["warn_hours"], entries[key]["critical_hours"], entries[key]["content_date"]) == (f"skills_mcp/{key}_latest.json", 26, 168, "snapshot_at")

    # A source that stopped answering: its ETL leaves the file as it was, the file ages and the file's age decides.
    entry = entries["mcpso_top_servers"]
    _write_items(tmp_path / entry["path"], [_ago(1)], age_hours=30, field="snapshot_at")
    record = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
    assert record["status"] == "stale" and record["age_hours"] == 30.0 and record["content_age_hours"] == 1.0

    _write_items(tmp_path / entry["path"], [_ago(1)], age_hours=8 * 24, field="snapshot_at")
    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "critical"

    # Rewritten a minute ago: the source answered this cycle.
    _write_items(tmp_path / entry["path"], [_ago(1 / 60)], age_hours=1 / 60, field="snapshot_at")
    assert assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "fresh"


def test_the_latest_cves_of_nvd_are_watched_by_the_age_of_their_file_and_of_its_newest_cve(tmp_path):
    """T-261: the Security tab reads ``nvd_cve_latest.json``. The ETL rewrites it only when a run brings records, so the file's age says
    whether the ETL saved anything (three empty cycles in a row were the finding of T-258); and the age of its newest CVE says whether what it
    saved is the newest page, which is what the tab shows. NVD publishes dozens of CVEs a day, so both warn after a day, as a feed with
    several items an hour does."""
    entry = {src["key"]: src for src in SOURCE_FILES}["nvd_cve"]
    assert (entry["path"], entry["warn_hours"], entry["critical_hours"], entry["content_date"]) == ("nvd_cve/output/nvd_cve_latest.json", 26, 168, "published")
    assert (entry["content_warn_hours"], entry["content_critical_hours"]) == (26, 168)

    def nvd_stamp(hours):
        return datetime.fromtimestamp(NOW - hours * 3600, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000")  # the form NVD writes: no zone, UTC

    def status():
        return assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]

    path = tmp_path / entry["path"]
    assert status()["status"] == "critical" and status()["exists"] is False  # never written: before the first run with records

    _write_items(path, [nvd_stamp(1)], age_hours=1, field="published")  # rewritten an hour ago with a CVE published an hour ago
    assert status()["status"] == "fresh"

    _write_items(path, [nvd_stamp(72)], age_hours=0, field="published")  # rewritten just now, but its newest CVE is three days old
    record = status()
    assert (record["status"], record["age_hours"], record["content_age_hours"]) == ("stale", 72.0, 72.0)  # the page of the oldest CVEs of T-258

    _write_items(path, [nvd_stamp(48)], age_hours=48, field="published")  # not rewritten for two days: the ETL brought nothing, cycle after cycle
    assert status()["status"] == "stale"
    _write_items(path, [nvd_stamp(200)], age_hours=200, field="published")
    assert status()["status"] == "critical"


# --- T-234: the ArXiv categories, the BridgeBench categories, the expanded route, Replicate and Valencia local ---


def _files_under_data(config: dict[str, dict]) -> dict[str, str]:
    """Key → path under ``data/`` of every source of a ``*_SOURCES_CONFIG`` of src/services/data_loader.py."""
    from src.utils.file_system import get_project_root

    data_root = Path(get_project_root()) / "data"
    return {key: Path(source["path"]).relative_to(data_root).as_posix() for key, source in config.items()}


def _remaining_configurations() -> tuple[dict[str, dict], ...]:
    """The configurations whose files the guards above did not cover, the aid files included as a check."""
    from src.services.data_loader import (
        AI_PLATFORMS_SOURCES_CONFIG,
        ARXIV_SOURCES_CONFIG,
        BENCHMARKS_SOURCES_CONFIG,
        EXPANDED_SOURCES_CONFIG,
        SPANISH_AID_SOURCES_CONFIG,
        VALENCIA_LOCAL_SOURCES_CONFIG,
    )

    return (ARXIV_SOURCES_CONFIG, BENCHMARKS_SOURCES_CONFIG, EXPANDED_SOURCES_CONFIG, AI_PLATFORMS_SOURCES_CONFIG, SPANISH_AID_SOURCES_CONFIG, VALENCIA_LOCAL_SOURCES_CONFIG)


def test_every_file_of_the_remaining_configurations_is_watched():
    """T-234: the ten ArXiv categories, the five BridgeBench categories, the five sources of the expanded route, Replicate's explore page and
    Valencia local news had no entry, so a file that stopped being written was silent. The aid files were registered by T-213; they are
    listed here so that they stay so."""
    registered = {entry["path"] for entry in SOURCE_FILES}
    unread = [f"{key} ({rel})" for config in _remaining_configurations() for key, rel in _files_under_data(config).items() if rel not in registered]
    assert unread == [], f"without an entry in SOURCE_FILES: {unread}"


def test_the_new_content_dates_name_a_date_of_the_real_files():
    """T-234: a "content_date" that no item of the real file carries would judge nothing. Reads a copy of the production ``data/`` named
    by WATCHTOWER_REHEARSAL_DATA; without the variable, or without a file in the copy, that file is skipped."""
    copy = os.environ.get("WATCHTOWER_REHEARSAL_DATA")
    if not copy or not Path(copy).is_dir():
        pytest.skip("WATCHTOWER_REHEARSAL_DATA does not name a copy of the real data/")
    registered = {entry["path"]: entry for entry in SOURCE_FILES}
    checked = []
    for config in _remaining_configurations():
        for key, rel in _files_under_data(config).items():
            entry, path = registered.get(rel), Path(copy) / rel
            if not entry or not entry.get("content_date") or not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data if isinstance(data, list) else next((value for value in data.values() if isinstance(value, list)), [])
            dated = [item for item in items if isinstance(item, dict) and _date_epoch(item.get(entry["content_date"])) is not None]
            assert dated, f"{key}: no item of {rel} carries a readable {entry['content_date']!r}"
            checked.append(f"{key} {len(dated)}/{len(items)}")
    if not checked:
        pytest.skip("none of the files is in the copy")
    print(f"content dates checked in the real files: {checked}")


def test_the_arxiv_files_are_watched_on_the_rhythm_of_arxiv_announcements(tmp_path):
    """T-234: one ETL writes the eleven ArXiv files in the same run, so the age of a file says whether the run wrote. arXiv announces
    from Sunday to Thursday evening (US time) and skips holidays: the newest paper ("published": its submission) is about four and a
    half days old on the morning after a holiday Monday and twelve days at the end of its Christmas break, and it was 19 h old when
    the files of 2026-12-01 were written. A week without a newer paper is stale (around Christmas that is the holiday, not a fault)
    and two weeks critical."""
    entries = {entry["key"]: entry for entry in SOURCE_FILES}
    paths = {
        "arxiv": "arxiv/arxiv_papers_latest.json",
        "arxiv_machine_learning": "arxiv/arxiv_machine_learning_latest.json",
        "arxiv_computer_vision": "arxiv/arxiv_computer_vision_latest.json",
        "arxiv_nlp": "arxiv/arxiv_natural_language_latest.json",
        "arxiv_neural_networks": "arxiv/arxiv_neural_networks_latest.json",
        "arxiv_robotics": "arxiv/arxiv_robotics_latest.json",
        "arxiv_reinforcement_learning": "arxiv/arxiv_reinforcement_learning_latest.json",
        "arxiv_security": "arxiv/arxiv_security_latest.json",
        "arxiv_systems_cloud": "arxiv/arxiv_systems_cloud_latest.json",
        "arxiv_quantum": "arxiv/arxiv_quantum_latest.json",
        "arxiv_data_engineering": "arxiv/arxiv_data_engineering_latest.json",
    }
    for key, path in paths.items():
        entry = entries[key]
        assert (entry["path"], entry["warn_hours"], entry["critical_hours"], entry["content_date"]) == (path, 26, 168, "published")
        assert (entry["content_warn_hours"], entry["content_critical_hours"]) == (168, 336)

    def status(entry: dict, newest_hours: float, age_hours: float) -> str:
        _write_items(tmp_path / entry["path"], [_ago(newest_hours)], age_hours=age_hours, field="published")
        return assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]["status"]

    entry = entries["arxiv_nlp"]
    assert status(entry, 6 * 24, 2) == "fresh"  # the morning after a holiday Monday: the newest paper is from Thursday
    assert status(entry, 8 * 24, 2) == "stale"  # a week without a newer paper
    assert status(entry, 12 * 24, 2) == "stale"  # the end of the Christmas break: stale, which is the holiday, and never critical before two weeks
    assert status(entry, 15 * 24, 2) == "critical"
    assert status(entry, 1, 30) == "stale"  # the file a day and a quarter old: the run wrote nothing
    assert status(entry, 1, 8 * 24) == "critical"

    path = tmp_path / entry["path"]  # a category without papers this week is judged by its age alone
    path.write_text("[]", encoding="utf-8")
    os.utime(path, (NOW - 60, NOW - 60))
    record = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
    assert record["status"] == "fresh" and "content_age_hours" not in record


def test_the_benchmark_categories_are_judged_by_their_age(tmp_path):
    """T-234, then T-047: the V3 ETL writes the security and reasoning rankings next to the overall one, every cycle it reads the
    leaderboard (debugging, refactoring and hallucination went with V2, and their entries with them). No date in their items:
    the age of the file, on the overall ranking's thresholds."""
    entries = {entry["key"]: entry for entry in SOURCE_FILES}
    assert not {"bridgebench_debugging", "bridgebench_refactoring", "bridgebench_hallucination"} & entries.keys()  # never written again
    for category in ("security", "reasoning"):
        entry = entries[f"bridgebench_{category}"]
        assert (entry["path"], entry["warn_hours"], entry["critical_hours"]) == (f"benchmarks/bridgebench_{category}.json", 26, 168)
        assert "content_date" not in entry

    entry = entries["bridgebench_reasoning"]
    for age, expected in ((2, "fresh"), (30, "stale"), (200, "critical")):
        _touch(tmp_path / entry["path"], age, now=NOW)
        record = assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]
        assert (record["status"], record["age_hours"]) == (expected, float(age))


def test_the_research_and_listing_sources_are_watched_on_their_measured_gaps(tmp_path, monkeypatch):
    """T-234: the five sources of /api/v1/expanded, Replicate's explore page and Valencia local news, measured on 2026-12-01. GitHub Trending,
    the package registries and Replicate rewrite their file on every run, and the dates in their items are a repository's creation or the
    ETL's own fetch: the file's age alone. Stack Exchange dates its questions by their last activity, on a day's rule. OpenAlex keeps its
    previous file once its daily quota is spent: stale after a day and a half. Valencia local news: median gap 2.5 h, longest 74 h."""
    entries = {entry["key"]: entry for entry in SOURCE_FILES}
    expected = {
        "github_analytics": ("github_analytics/output/github_analytics_latest.json", 26, 168, None),
        "stackexchange": ("stackexchange/output/stackexchange_latest.json", 26, 168, "last_activity_at"),
        "openalex": ("openalex/output/openalex_latest.json", 36, 168, None),
        "package_registry": ("package_registry/output/packages_latest.json", 26, 168, None),
        "kaggle": ("kaggle/output/kaggle_latest.json", 26, 168, None),
        "replicate": ("ai_platforms/replicate_explore_latest.json", 26, 168, None),
        "valencia_local": ("valencia_local/valencia_local_latest.json", 26, 168, "published"),
    }
    for key, (path, warn, critical, field) in expected.items():
        entry = entries[key]
        assert (entry["path"], entry["warn_hours"], entry["critical_hours"], entry.get("content_date")) == (path, warn, critical, field)
        assert ("content_warn_hours" in entry) == (field is not None)
    assert (entries["stackexchange"]["content_warn_hours"], entries["stackexchange"]["content_critical_hours"]) == (26, 168)
    assert (entries["valencia_local"]["content_warn_hours"], entries["valencia_local"]["content_critical_hours"]) == (120, 336)

    # Stack Exchange: the file rewritten a minute ago, but its newest question had its last activity a day and a quarter ago.
    _write_items(tmp_path / entries["stackexchange"]["path"], [_ago(30)], age_hours=1 / 60, field="last_activity_at")
    record = assess_freshness([entries["stackexchange"]], data_dir=tmp_path, now=NOW)["sources"][0]
    assert (record["status"], record["content_age_hours"]) == ("stale", 30.0)

    # OpenAlex: a file 30 h old is still fresh (one good run a day is its budget), 40 h is stale.
    for age, expected_status in ((30, "fresh"), (40, "stale")):
        _touch(tmp_path / entries["openalex"]["path"], age, now=NOW)
        assert assess_freshness([entries["openalex"]], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == expected_status

    # Valencia local: the newest item four days old is on time, five days is stale, two weeks critical; the file itself 30 h old, stale (a day missed).
    # Until the audit of 2026-12-05 this fixture wrote "published_at", the key the rule named and the ETL never writes, so it proved nothing.
    # The file is the ETL's own output now (``_valencia_local_file``, in the last section of this file).
    for newest, expected_status in ((4 * 24, "fresh"), (5 * 24 + 1, "stale"), (14 * 24 + 1, "critical")):
        _valencia_local_file(monkeypatch, tmp_path / entries["valencia_local"]["path"], [newest])
        assert assess_freshness([entries["valencia_local"]], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == expected_status
    _touch(tmp_path / entries["valencia_local"]["path"], 30, now=NOW)
    assert assess_freshness([entries["valencia_local"]], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "stale"


# --- The Reddit pulse and the unified Reddit file: a date window for the union, the age alone for the pulse ---


def test_the_reddit_pulse_is_judged_by_its_age_and_the_unified_file_by_its_newest_post(tmp_path):
    """The Reddit ETL rewrites SelfHosted_latest.json only when r/SelfHosted's own feed gives posts, so the age of the pulse file is the time
    since that feed last answered: the file's age is the signal, and a date window would add a second way to be wrong. It rewrites the
    combined file only when at least seven of the fifteen feeds answer, so that file's age says whether Reddit answers at all, and its
    newest post ("published", 9 min old on 2026-08-27 and about an hour old on 2026-11-17) whether what answered is new: a day without a
    newer post across all of Reddit is stale, a week critical."""
    entries = {entry["key"]: entry for entry in SOURCE_FILES}
    pulse, unified = entries["reddit_pulse"], entries["reddit_unified"]
    assert (pulse["path"], pulse["warn_hours"], pulse["critical_hours"]) == ("reddit_unified/SelfHosted_latest.json", 26, 168)
    assert "content_date" not in pulse
    assert (unified["path"], unified["warn_hours"], unified["critical_hours"], unified["content_date"]) == ("reddit_unified/reddit_unified_latest.json", 26, 168, "published")
    assert (unified["content_warn_hours"], unified["content_critical_hours"]) == (26, 168)

    # The unified file rewritten a minute ago whose newest post is a day and a quarter old: Reddit answered, with nothing new.
    _write_items(tmp_path / unified["path"], [_ago(30)], age_hours=1 / 60, field="published")
    record = assess_freshness([unified], data_dir=tmp_path, now=NOW)["sources"][0]
    assert (record["status"], record["age_hours"], record["content_age_hours"]) == ("stale", 30.0, 30.0)

    # A partial run (fewer than seven feeds) keeps the previous combined file: its age decides, as before.
    _write_items(tmp_path / unified["path"], [_ago(1)], age_hours=30, field="published")
    record = assess_freshness([unified], data_dir=tmp_path, now=NOW)["sources"][0]
    assert (record["status"], record["age_hours"]) == ("stale", 30.0)

    # The pulse file is judged by its age alone, whatever its posts say: written an hour ago, the feed answered an hour ago.
    _write_items(tmp_path / pulse["path"], [_ago(30 * 24)], age_hours=1, field="published")
    record = assess_freshness([pulse], data_dir=tmp_path, now=NOW)["sources"][0]
    assert (record["status"], record["age_hours"]) == ("fresh", 1.0) and "content_age_hours" not in record
    _touch(tmp_path / pulse["path"], 200, now=NOW)
    assert assess_freshness([pulse], data_dir=tmp_path, now=NOW)["sources"][0]["status"] == "critical"


# --- T-038: the model leaderboard and the two Arena boards ---


def _write_board(path, dates, age_hours, field):
    """A leaderboard file as the model leaderboard ETL writes it: an object whose one list holds the rows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fetched_at": _ago(age_hours), "count": len(dates), "models": [{"name": f"model {i}", field: date} for i, date in enumerate(dates)]}), encoding="utf-8")
    stamp = NOW - age_hours * 3600
    os.utime(path, (stamp, stamp))


def _record(entry, tmp_path):
    return assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]


def _assert_an_arena_board_that_publishes_weekly(key, name, tmp_path):
    """What both Arena entries must hold and do (the text board and the image board are judged alike)."""
    entry = {entry["key"]: entry for entry in SOURCE_FILES}[key]
    assert (entry["path"], entry["warn_hours"], entry["critical_hours"], entry["content_date"]) == (f"benchmarks/{name}", 48, 336, "leaderboard_publish_date")
    assert (entry["content_warn_hours"], entry["content_critical_hours"]) == (240, 504)
    path = tmp_path / "benchmarks" / name

    assert _record(entry, tmp_path)["status"] == "critical" and _record(entry, tmp_path)["exists"] is False  # never written
    _write_board(path, [_ago(6 * 24)], age_hours=1, field="leaderboard_publish_date")  # Saturday: last Sunday's board, six days old
    assert _record(entry, tmp_path)["status"] == "fresh"
    _write_board(path, [_ago(8 * 24)], age_hours=1, field="leaderboard_publish_date")  # the Monday after a skipped week: eight days old, still on time
    assert _record(entry, tmp_path)["status"] == "fresh"
    _write_board(path, [_ago(11 * 24)], age_hours=1, field="leaderboard_publish_date")  # rewritten just now, but no new board for eleven days
    stale = _record(entry, tmp_path)
    assert (stale["status"], stale["age_hours"], stale["content_age_hours"]) == ("stale", 264.0, 264.0)
    _write_board(path, [_ago(22 * 24)], age_hours=1, field="leaderboard_publish_date")
    assert _record(entry, tmp_path)["status"] == "critical"
    _write_board(path, [_ago(6 * 24)], age_hours=3 * 24, field="leaderboard_publish_date")  # a board on time, but the ETL has not written for three days
    not_written = _record(entry, tmp_path)
    assert (not_written["status"], not_written["age_hours"]) == ("stale", 72.0)


def test_the_model_leaderboard_is_watched_by_its_age_and_by_its_newest_model(tmp_path):
    """T-038: the Ranking de modelos tab reads ``model_leaderboard_latest.json``, which the keyless ETL rewrites on every
    cycle while OpenRouter answers: a day without a rewrite is stale and a week dead, like a feed. The rows are dated by
    the release of their newest model (46 of the 469 models came out in the 30 days to 2026-12-01, with at most six days
    between two release days in the last ninety): a fortnight without a new model is stale, a month critical, which covers
    an ETL that keeps saving the same page."""
    entry = {entry["key"]: entry for entry in SOURCE_FILES}["model_leaderboard"]
    assert (entry["path"], entry["warn_hours"], entry["critical_hours"], entry["content_date"]) == ("benchmarks/model_leaderboard_latest.json", 26, 168, "release_date")
    assert (entry["content_warn_hours"], entry["content_critical_hours"]) == (336, 720)
    path = tmp_path / entry["path"]

    assert _record(entry, tmp_path)["status"] == "critical" and _record(entry, tmp_path)["exists"] is False  # never written: before the first run, or OpenRouter down for every run
    _write_board(path, [_ago(300), _ago(2)], age_hours=1, field="release_date")  # rewritten an hour ago; its newest model came out two hours ago
    assert _record(entry, tmp_path)["status"] == "fresh"
    _write_board(path, [_ago(2)], age_hours=2 * 24, field="release_date")  # not rewritten for two days: OpenRouter down, or the cycle not running
    stale = _record(entry, tmp_path)
    assert (stale["status"], stale["age_hours"]) == ("stale", 48.0)
    _write_board(path, [_ago(2)], age_hours=8 * 24, field="release_date")
    assert _record(entry, tmp_path)["status"] == "critical"
    _write_board(path, [_ago(15 * 24), _ago(20 * 24)], age_hours=1, field="release_date")  # rewritten just now, but its newest model is a fortnight old
    frozen = _record(entry, tmp_path)
    assert (frozen["status"], frozen["age_hours"], frozen["content_age_hours"]) == ("stale", 360.0, 360.0)
    _write_board(path, [_ago(31 * 24)], age_hours=1, field="release_date")
    assert _record(entry, tmp_path)["status"] == "critical"


def test_the_text_arena_board_is_watched_on_its_weekly_publication(tmp_path):
    """T-038: ``llm_leaderboard.json`` holds LMArena's text boards, which publish weekly, on Sundays, and the ETL rewrites the
    file whenever its boards answer (in one of six live runs a board answered 5xx for the whole run): two days without a
    rewrite is stale, two weeks critical. The publication date on the rows says whether LMArena still publishes: ten days
    without a new board is stale (one missed publication is on time), three weeks critical."""
    _assert_an_arena_board_that_publishes_weekly("llm_leaderboard", "llm_leaderboard.json", tmp_path)


def test_the_image_arena_board_is_watched_on_its_weekly_publication(tmp_path):
    """T-038: ``arena_image_latest.json`` holds LMArena's text-to-image board, judged like the text board: by the age of the
    file the ETL rewrites (two days stale, two weeks critical) and by the date of the board's last publication (ten days
    stale, three weeks critical)."""
    _assert_an_arena_board_that_publishes_weekly("arena_image", "arena_image_latest.json", tmp_path)


# --- T-365: sixteen outputs that no entry watched (the audit of the 125 scripts of the cycle, 2026-12-05) ---


def _files_of(source: dict) -> list[str]:
    """The files a source of the Tech Radar reads: one ("file") or several merged ("files")."""
    return [source["file"]] if "file" in source else list(source.get("files", []))


def test_every_file_the_tech_radar_tab_reads_is_watched():
    """T-365: eight columns of the Tech Radar had no entry — six feeds that also answer the public API, the Ollama library and GitHub
    trending — although the guards above cover the configurations of the News, Knowledge and Skills tabs. A column whose file
    stopped being written went silent: its ETL logs the error and ends at exit code 0."""
    from src.web.dashboard.components.tech_radar_tab import RADAR_SOURCES

    watched = {entry["path"] for entry in SOURCE_FILES}
    unread = sorted(f"{source['key']} ({rel})" for source in RADAR_SOURCES for rel in _files_of(source) if rel not in watched)
    assert unread == []
    assert sum(len(_files_of(source)) for source in RADAR_SOURCES) == 23  # 23 columns with one file each: Replicate's trending came (T-407) and the community pulse of Reddit, which read two, left (T-260)


# The sixteen outputs, each with the script of the cycle that writes it.
_UNWATCHED = [
    ("phoronix", "news/phoronix_latest.json", "src/etl/news/news_get_phoronix.py"),
    ("unraid_forums", "news/unraid_forums_latest.json", "src/etl/news/news_get_unraid_forums.py"),
    ("servethehome", "news/servethehome_latest.json", "src/etl/news/news_get_sth.py"),
    ("xataka", "news/xataka_latest.json", "src/etl/news/news_get_xataka.py"),
    ("lemmy", "news/lemmy_latest.json", "src/etl/news/news_get_lemmy.py"),
    ("azure_blog", "news/azure_blog_latest.json", "src/etl/news/news_get_azure_blog.py"),
    ("coursera", "coursera/coursera_courses.json", "src/etl/goldigging/goldigging_coursera_courses.py"),
    ("classcentral", "classcentral/coursera_courses.json", "src/etl/goldigging/goldigging_deeplearningai_courses.py"),
    ("pluralsight", "pluralsight_courses/output/pluralsight_courses.json", "src/etl/goldigging/goldigging_pluralsight_courses.py"),
    ("ollama", "ai_platforms/ollama_library_latest.json", "src/etl/ai_platforms/ollama_library_etl.py"),
    ("github_trending", "github/github_trending_latest.json", "src/etl/github/github_trending_etl.py"),
    ("mi_stack", "github/stack_releases_latest.json", "src/etl/github/stack_releases_etl.py"),
    ("weekly_digest", "insights/digest_latest.json", "src/etl/analytics/weekly_digest_etl.py"),
    ("osv_stack", "security/osv_stack_latest.json", "src/etl/security/osv_stack_advisories_etl.py"),
    ("stack_eol", "stack/eol_latest.json", "src/etl/github/stack_eol_etl.py"),
    ("openrouter_models", "benchmarks/openrouter_models_latest.json", "src/etl/benchmarks/openrouter_models_etl.py"),
]

# The two quiet feeds, with the gaps measured on the production files on 2026-12-05: Unraid's announcements come out every week
# or three (the longest gap of the last eight months was 41 days) and the Azure blog publishes in bursts two or three times a
# month (twelve days between its last two bursts). A week without news, the common threshold, would keep both stale for good.
_QUIET_FEEDS = {"unraid_forums": (1080, 2160), "azure_blog": (504, 1080)}


@pytest.mark.parametrize(("key", "path", "script"), _UNWATCHED)
def test_the_file_a_source_writes_is_watched_by_its_whole_path(key, path, script):
    """Each of the sixteen had no entry in SOURCE_FILES before T-365. The path is pinned whole and tied to the script of the cycle
    that writes it: two of them end in the same file name (``coursera_courses.json`` under ``coursera/`` and under
    ``classcentral/``), so a guard that matches by file name alone could not tell them apart."""
    import run_all_etl_orchestrator as orch

    assert [entry["key"] for entry in SOURCE_FILES if entry["path"] == path] == [key]  # watched once, under this key
    (entry,) = [entry for entry in SOURCE_FILES if entry["key"] == key]
    assert (entry["warn_hours"], entry["critical_hours"]) == (26, 168)  # each runs every cycle: a day missed, a week dead
    assert script in orch.ETL_SCRIPTS
    assert f'"{Path(path).name}"' in (CHECKOUT / script).read_text(encoding="utf-8")


def _status_of(entry: dict, tmp_path: Path) -> dict:
    return assess_freshness([entry], data_dir=tmp_path, now=NOW)["sources"][0]


@pytest.mark.parametrize(("key", "path"), [(key, path) for key, path, _script in _UNWATCHED[:6]])
def test_the_six_feeds_of_the_radar_are_watched_by_their_file_and_by_their_newest_item(tmp_path, key, path):
    """The six feeds are judged like every other feed of the tab (T-176). The ETL rewrites its file each cycle whatever the date
    of its items, so the date of the newest one says whether the source still publishes, and the file's age whether it still runs:
    a day without a write is stale and a week critical. Four publish several items a day and take the common thresholds of the
    content (a week stale, a month critical); the two quiet ones are measured below."""
    (entry,) = [entry for entry in SOURCE_FILES if entry["key"] == key]
    assert entry["content_date"] == "published"
    warn, critical = _QUIET_FEEDS.get(key, (168, 720))
    assert (entry.get("content_warn_hours", 168), entry.get("content_critical_hours", 720)) == (warn, critical)

    never = _status_of(entry, tmp_path)
    assert (never["status"], never["exists"], never["missing"]) == ("critical", False, True)
    # (age of the newest item, age of the file) → status, and the age that decided
    for newest_hours, file_age, expected, age in ((1, 1, "fresh", 1.0), (1, 30, "stale", 30.0), (1, 200, "critical", 200.0), (warn - 1, 1, "fresh", 1.0), (warn, 1, "stale", float(warn)), (critical, 1, "critical", float(critical))):
        _write_items(tmp_path / path, [_ago(newest_hours)], age_hours=file_age, field="published")
        seen = _status_of(entry, tmp_path)
        assert (seen["status"], seen["age_hours"]) == (expected, age), (newest_hours, file_age, seen)


def test_the_two_quiet_feeds_warn_only_after_their_own_gaps():
    """Their own thresholds, written in the entries: a day without a write is still stale for them (the file is judged as for any
    other source); only the date of their newest item waits longer."""
    by_key = {entry["key"]: entry for entry in SOURCE_FILES}

    for key, (warn, critical) in _QUIET_FEEDS.items():
        entry = by_key[key]
        assert (entry["warn_hours"], entry["critical_hours"]) == (26, 168) and entry["content_date"] == "published"
        assert (entry["content_warn_hours"], entry["content_critical_hours"]) == (warn, critical)
    quiet = {key for key, entry in by_key.items() if entry.get("content_warn_hours", 168) > 168 and entry.get("content_date") == "published" and entry["path"].startswith("news/")}
    assert quiet == set(_QUIET_FEEDS)  # the other feeds of the folder keep the common threshold


@pytest.mark.parametrize(("key", "path"), [(key, path) for key, path, _script in _UNWATCHED[6:9]])
def test_the_three_course_catalogs_are_watched_by_their_file_and_by_when_a_course_was_last_seen(tmp_path, key, path):
    """The two scrapers of Class Central's Coursera catalog (the Learning tab prefers one and falls back to the other) and
    Pluralsight's catalog, like the LinkedIn Learning file of the same tab (T-124). Each is rewritten only when a run read courses:
    the file's age says whether the site is still read, and "scraped_at" is when a course was last seen on it, so a file restored
    from a backup, new on disk with old stamps, is not taken for a live catalog."""
    (entry,) = [entry for entry in SOURCE_FILES if entry["key"] == key]
    assert entry["content_date"] == "scraped_at"
    assert (entry["content_warn_hours"], entry["content_critical_hours"]) == (26, 168)

    def status(courses_age_hours, file_age_hours):
        _write_items(tmp_path / path, [_ago(courses_age_hours)], age_hours=file_age_hours, field="scraped_at")  # ISO, as the three scrapers write it
        return _status_of(entry, tmp_path)

    assert status(2, 2)["status"] == "fresh"
    assert status(30, 30)["status"] == "stale"
    dead = status(200, 200)  # the ETL stopped reading the site a week ago: its file kept the stamps of the last good run
    assert dead["status"] == "critical" and dead["age_hours"] == 200
    restored = status(200, 1)  # a file restored from a backup is new on disk with old stamps
    assert restored["status"] == "critical" and restored["age_hours"] == 200


@pytest.mark.parametrize(("key", "path"), [(key, path) for key, path, _script in _UNWATCHED[9:]])
def test_the_other_seven_are_watched_by_the_age_of_their_file_alone(tmp_path, key, path):
    """Six of the seven write their file only when a run read something and keep the previous one otherwise, so the age of the file is
    the time since the source was last read; the weekly digest is rewritten every run whatever its inputs gave. Never written is
    critical, a day missed stale, a week dead. Judged by that age alone: their items carry dates of their own (a release's, a model's)
    that a quiet week would turn into a false alarm."""
    (entry,) = [entry for entry in SOURCE_FILES if entry["key"] == key]
    assert entry["path"] == path and "content_date" not in entry and "requires" not in entry

    never = _status_of(entry, tmp_path)
    assert (never["status"], never["exists"], never["missing"]) == ("critical", False, True)
    for age, expected in ((2, "fresh"), (30, "stale"), (200, "critical")):
        _touch(tmp_path / path, age, now=NOW)
        seen = _status_of(entry, tmp_path)
        assert (seen["status"], seen["age_hours"]) == (expected, float(age)) and "content_age_hours" not in seen


# --- T-393: the two Coursera files are told apart by the script that writes each ---


@pytest.mark.parametrize(
    ("key", "folder", "script"),
    [
        ("classcentral", "classcentral", "goldigging_deeplearningai_courses.py"),
        ("coursera", "coursera", "goldigging_coursera_courses.py"),
    ],
)
def test_the_two_coursera_entries_name_the_script_that_writes_each_file(key, folder, script):
    """T-393: two files with the same name, ``coursera_courses.json``, come out of two scrapers of the same page of Class Central, and
    the name of neither module says which: ``goldigging_deeplearningai_courses.py`` has not touched DeepLearning.AI for a long time.
    Until now both entries said only "catalog", so an alert could not say which of the two had stopped being written.

    Each entry names its script, and that script is the one that writes the entry's path. The guard of T-365 above cannot tell
    them apart: both scripts name the file.
    """
    (entry,) = [entry for entry in SOURCE_FILES if entry["key"] == key]
    assert entry["path"] == f"{folder}/coursera_courses.json"
    assert script in entry["label"]
    text = (CHECKOUT / "src" / "etl" / "goldigging" / script).read_text(encoding="utf-8")
    assert f'BASE_OUTPUT_DIR = "data/{folder}"' in text and "coursera_courses.json" in text  # that script writes this path, and its sibling does not

    (sibling,) = [other for other in SOURCE_FILES if other["path"].endswith("/coursera_courses.json") and other is not entry]
    assert script not in sibling["label"]  # two files, two scripts: each entry names its own


# --- The content date names the key the ETL writes (the audit of the 140 entries of SOURCE_FILES, 2026-12-05) ---
# A rule that names a key no record carries never fires, and nothing in the suite said so: the fixtures were written by hand,
# after the rule and not after the file. The files of this section come out of the ETLs' own code.


def _valencia_local_file(monkeypatch: pytest.MonkeyPatch, path: Path, ages: list[int | None], file_age_hours: float = 1) -> list[dict]:
    """Write ``path`` as the Valencia local ETL writes it, from feeds whose items carry the given dates; returns the records.

    ``ages`` are hours before NOW, one item each, spread over the ETL's two feeds; ``None`` is an item whose feed gives no date.
    The records come from the ETL's own ``fetch_feeds`` over two faked feeds, so the file holds the keys and the date form it
    writes. Only ``fetched_at`` is set by hand: the ETL stamps the clock of the run, which here was ``file_age_hours`` ago.
    """
    from src.etl.news import news_get_valencia_local as etl

    def item(age: int | None) -> str:
        date = "" if age is None else f"<pubDate>{_ago(age, 'rfc')}</pubDate>"
        return f"<item><title>item {age}</title><link>https://example.invalid/{age}</link>{date}<description>text</description></item>"

    first, second = list(etl.FEEDS)
    bodies = {
        etl.FEEDS[first]: "".join(item(age) for age in ages[::2]),
        etl.FEEDS[second]: "".join(item(age) for age in ages[1::2]),
    }

    class _Response:
        def __init__(self, body: str):
            self.content = f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>feed</title>{body}</channel></rss>'.encode("utf-8")

        def raise_for_status(self) -> None:
            return None

    def fake_get(url: str, headers=None, timeout=None) -> _Response:
        assert url in bodies, "the ETL asked for a feed this fixture does not serve: no request leaves the test"
        return _Response(bodies[url])

    monkeypatch.setattr(etl.requests, "get", fake_get)
    records = etl.fetch_feeds()
    for record in records:
        record["fetched_at"] = _ago(file_age_hours)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    stamp = NOW - file_age_hours * 3600
    os.utime(path, (stamp, stamp))
    return records


def test_valencia_local_is_dated_by_the_published_its_etl_writes(tmp_path, monkeypatch):
    """Until the audit of 2026-12-05 the rule named "published_at" and the ETL writes "published": no record carried the key, so
    the rule that should say when Valencia's news stopped never fired, and the file was judged by its age alone."""
    entry = {entry["key"]: entry for entry in SOURCE_FILES}["valencia_local"]
    records = _valencia_local_file(monkeypatch, tmp_path / entry["path"], [8 * 24, 6 * 24])

    assert [record["published"] for record in records] == [_ago(8 * 24), _ago(6 * 24)]  # ISO 8601, as the ETL writes it
    assert {"published", "fetched_at"} <= set(records[0]) and "published_at" not in records[0]
    assert entry["content_date"] in records[0], f"the rule names {entry['content_date']!r}: no record of the ETL carries it"

    seen = _status_of(entry, tmp_path)
    assert (seen["status"], seen["age_hours"], seen["content_age_hours"]) == ("stale", 144.0, 144.0)  # six days without news, on a file an hour old


def test_an_entry_of_valencia_local_without_a_date_is_not_dated_by_the_run(tmp_path, monkeypatch):
    """The ETL saves "" as the date of an item whose feed gives none, and leaves it to ``fetched_at``, by which the other readers
    sort and show such an entry. The watcher takes the newest of the dates, and ``fetched_at`` is the clock of the run, not of a
    publication: taken for a date, one undated item would read as news of the hour for as long as the ETL keeps saving it, and
    the rule would never fire again. An undated item dates nothing: the dated ones decide, and without any, the file."""
    entry = {entry["key"]: entry for entry in SOURCE_FILES}["valencia_local"]
    path = tmp_path / entry["path"]

    records = _valencia_local_file(monkeypatch, path, [None, 6 * 24])
    assert [record["published"] for record in records] == ["", _ago(6 * 24)] and {record["fetched_at"] for record in records} == {_ago(1)}
    seen = _status_of(entry, tmp_path)
    assert (seen["status"], seen["age_hours"], seen["content_age_hours"]) == ("stale", 144.0, 144.0)  # not fresh by the undated item, fetched an hour ago

    _valencia_local_file(monkeypatch, path, [None])  # nothing dated in the file: the age of the file decides
    seen = _status_of(entry, tmp_path)
    assert (seen["status"], seen["age_hours"]) == ("fresh", 1.0) and "content_age_hours" not in seen
    _valencia_local_file(monkeypatch, path, [None], file_age_hours=30)
    seen = _status_of(entry, tmp_path)
    assert (seen["status"], seen["age_hours"]) == ("stale", 30.0) and "content_age_hours" not in seen


def test_valencia_local_is_watched_by_its_file_and_by_its_newest_item(tmp_path, monkeypatch):
    """T-395: the test per source that Valencia Local lacked. The guard that reads the real files needs a copy of ``data/`` and skips in CI,
    so only a test per source says there whether the rule reads the date the ETL writes: without one, the misnamed key above lasted
    from T-234 to PR 121.

    The file is the ETL's own output (``_valencia_local_file``). Its 38 items of 2026-12-01 had a median gap of 2.5 h and a longest
    one of 74 h, so the file is judged like any feed (a day without a write is stale, a week dead) and its newest item is given five
    days before stale and two weeks before critical.
    """
    entry = {entry["key"]: entry for entry in SOURCE_FILES}["valencia_local"]
    assert (entry["path"], entry["warn_hours"], entry["critical_hours"], entry["content_date"]) == ("valencia_local/valencia_local_latest.json", 26, 168, "published")
    assert (entry["content_warn_hours"], entry["content_critical_hours"]) == (120, 336) and "requires" not in entry
    path = tmp_path / entry["path"]

    never = _status_of(entry, tmp_path)
    assert (never["status"], never["exists"], never["missing"]) == ("critical", False, True)  # never written: before the first run, or every run failed

    # (age of the newest item, age of the file) → status, and the age that decided, which is the one the alert rule shows
    for newest, file_age, expected, age in (
        (1, 1, "fresh", 1.0),
        (74, 1, "fresh", 1.0),  # the longest gap measured between two items: still on time
        (119, 1, "fresh", 1.0),  # just under five days without news
        (120, 1, "stale", 120.0),  # five days without news on a file an hour old: the item's age is the one that decided
        (335, 1, "stale", 335.0),
        (336, 1, "critical", 336.0),  # two weeks without news
        (1, 30, "stale", 30.0),  # the file a day and a quarter old: the ETL wrote nothing, whatever its items say
        (1, 200, "critical", 200.0),
    ):
        records = _valencia_local_file(monkeypatch, path, [newest, newest + 2], file_age)  # two items over the two feeds: the older one says nothing
        assert [record["published"] for record in records] == [_ago(newest), _ago(newest + 2)]
        seen = _status_of(entry, tmp_path)
        assert (seen["status"], seen["age_hours"]) == (expected, age), (newest, file_age, seen)


def test_a_date_the_source_gives_without_its_day_is_read_as_the_first_of_its_month(tmp_path):
    """models.dev dates a model "YYYY-MM-DD", or "YYYY-MM" when it knows no day, and the leaderboard ETL keeps what it is given
    (``clean_release_date``); the publication date of the two Arena boards validates against the same pattern. Until the audit
    of 2026-12-05 the watcher read the day and not the month: such a row dated nothing, and the rule fell to an older row or
    to the age of the file. A month is read as the instant it began, as a day is read as its midnight."""
    from src.etl.benchmarks.model_leaderboard_etl import clean_release_date
    from src.models.benchmarks import ArenaImageEntryModel, ArenaTextEntryModel

    month = clean_release_date("2027-01")
    assert month == "2027-01"  # what the ETL writes when models.dev gives no day
    assert ArenaTextEntryModel(model="A", leaderboard_publish_date=month).leaderboard_publish_date == month  # and what its models let into the Arena files
    assert ArenaImageEntryModel(model_name="A", rating=1.0, votes=1, rank=1, leaderboard_publish_date=month).leaderboard_publish_date == month

    now = datetime(2027, 1, 11, 12, tzinfo=timezone.utc).timestamp()  # the month began ten days and a half ago

    def seen(key: str, dates: list[str]) -> tuple:
        """(status, age that decided, age of the newest dated row) of the entry's file, written an hour before ``now``."""
        entry = {entry["key"]: entry for entry in SOURCE_FILES}[key]
        _write_board(tmp_path / entry["path"], dates, age_hours=1, field=entry["content_date"])
        os.utime(tmp_path / entry["path"], (now - 3600, now - 3600))
        record = assess_freshness([entry], data_dir=tmp_path, now=now)["sources"][0]
        return (record["status"], record["age_hours"], record.get("content_age_hours"))

    # A model of this month beside one of the first of December: on the December model alone the rule said critical.
    assert seen("model_leaderboard", ["2026-12-01", month]) == ("fresh", 1.0, 252.0)
    assert seen("model_leaderboard", ["2026-11", "2026-12"]) == ("critical", 996.0, 996.0)  # nothing but month-precision rows: the newest began on the first of December
    assert seen("llm_leaderboard", [month]) == ("stale", 252.0, 252.0)  # ten days and a half without a new board: ten days is the line
    assert seen("arena_image", [month]) == ("stale", 252.0, 252.0)

    assert _date_epoch(month) == datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp() == _date_epoch("2027-01-01")  # a month is its first day, as a day is its midnight
    assert _date_epoch("2026-12") == datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()
    for unread in ("2027", "2027-1", "2027-00", "2027-13", "0000-01"):  # a year alone, a month of one digit, no such month, no year zero: none raises
        assert _date_epoch(unread) is None, unread


# --- A file of several feeds is judged by its worst feed (T-439) ---
# Self-Hosted merges feeds into one file that is rewritten whenever one of them answers, so the age of the file said whether the ETL ran
# and never whether each feed was alive: on 2026-12-06 it passed as fresh with a feed down and its newest entry months old. An entry of a
# merged file names the feed of each entry ("content_feed") and its feeds ("content_feeds"): the newest entry of each, and the oldest of
# those against the thresholds. The files of this section come out of the ETLs' own code, over faked feeds, so the keys the registry
# names are the keys the ETLs write. No request leaves a test: ``requests.get`` is faked, and no file lands under the checkout.

def _watcher_logger() -> str:
    """The name the watcher gives its logger. Read off the module and never typed: it is the path of its module now (T-474), and the tests of T-439 had typed the name of its class, so the two changes met and four of them read no line."""
    from src.watchers import data_freshness_watcher

    return data_freshness_watcher.logger.name


def _rss(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed holding ``items``."""
    return f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>A feed for the tests</title><link>https://example.invalid/</link><description>Made up for the tests</description>{"".join(items)}</channel></rss>'.encode()


def _entry(feed: str, age: int | None) -> str:
    """One entry of ``feed``, published ``age`` hours before NOW (``None``: the feed gives no date). The address is made up."""
    date = "" if age is None else f"<pubDate>{_ago(age, 'rfc')}</pubDate>"
    return f"<item><title>{feed} {age}</title><link>https://example.invalid/{feed}/{age}</link>{date}<description>A summary</description></item>"


class _Response:
    """The parts of a ``requests`` answer the three ETLs read: the body, the status and the JSON."""

    def __init__(self, body: bytes, status: int = 200) -> None:
        self.content = body
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            # The address is made up for the tests. A 4xx that is not a 429 is a refusal: the retry policy of src/utils/retry.py raises it at once and no wait is made.
            raise requests.HTTPError(f"{self.status_code} for https://example.invalid/", response=self)

    def json(self) -> dict[str, Any]:
        return json.loads(self.content)


def _serve(monkeypatch: pytest.MonkeyPatch, answers: dict[str, bytes | int]) -> list[str]:
    """Make ``requests.get`` answer each feed address with ``answers[address]``: a body, or the status of a refusal. Returns the addresses asked, in order."""
    calls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> _Response:
        assert url in answers, "a feed this fixture does not serve was asked for: no request leaves the test"
        calls.append(url)
        answer = answers[url]
        return _Response(answer) if isinstance(answer, bytes) else _Response(b"", answer)

    monkeypatch.setattr(requests, "get", fake_get)
    return calls


def _aged(path: Path) -> None:
    """Say the file was written an hour before NOW."""
    stamp = NOW - 3600
    os.utime(path, (stamp, stamp))


def _self_hosted_file(monkeypatch: pytest.MonkeyPatch, root: Path, items: dict[str, list[int | None]]) -> list[dict]:
    """One run of the Self-Hosted ETL over faked feeds, its file under ``root``: ``items`` gives, by platform, the ages in hours of the entries its feed answers with; a platform left out is a feed that could not be read in this run. Returns the entries of the file written."""
    from src.etl.news import news_get_selfhosted as etl

    answers: dict[str, bytes | int] = {feed["url"]: _rss(*(_entry(feed["platform"], age) for age in items[feed["platform"]])) if feed["platform"] in items else 404 for feed in etl.RSS_FEEDS}
    monkeypatch.setattr(etl, "get_project_root", lambda: str(root))
    _serve(monkeypatch, answers)
    missing: dict[str, str] = {}
    entries = etl.fetch_selfhosted_feed(missing)
    assert entries, "the fixture served no entry: the run would fail and write nothing"
    etl.save_selfhosted_entries(etl.keep_missing_feeds(entries, missing))
    latest = root / "data" / "selfhosted" / "selfhosted_latest.json"
    _aged(latest)
    return json.loads(latest.read_text(encoding="utf-8"))


def _seen(entry: dict, root: Path) -> dict:
    """What the watcher says of ``entry`` over the ``data/`` under ``root``."""
    return assess_freshness([entry], data_dir=root / "data", now=NOW)["sources"][0]


def _said(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the watcher wrote, in order."""
    return [record.getMessage() for record in caplog.records if record.name == _watcher_logger()]


def test_self_hosted_is_registered_by_the_feed_keys_its_etl_writes(tmp_path, monkeypatch):
    """The entry names the key that dates an entry and the key that names its feed: both are read in a file the ETL's own code wrote, and the feeds are the ETL's."""
    from src.etl.news import news_get_selfhosted as etl

    entry = {entry["key"]: entry for entry in SOURCE_FILES}["selfhosted"]
    first, second = (feed["platform"] for feed in etl.RSS_FEEDS)
    records = _self_hosted_file(monkeypatch, tmp_path, {first: [2], second: [3]})

    assert (entry["path"], entry["content_date"], entry["content_feed"]) == ("selfhosted/selfhosted_latest.json", "published", "platform")
    assert entry["content_feeds"] == [feed["platform"] for feed in etl.RSS_FEEDS]
    assert {record["platform"] for record in records} == {first, second} and {record["published"] for record in records} == {_ago(2), _ago(3)}  # the keys the ETL writes
    assert (entry.get("content_warn_hours", 168), entry.get("content_critical_hours", 720)) == (168, 720)  # a week and a month, the defaults


def test_two_feeds_one_fresh_and_one_four_months_old_are_judged_by_the_worst_one(tmp_path, monkeypatch):
    """The day of the row: the file an hour old, one feed answering, the other four months without news. Until 2026-12-07 the entry had no
    "content_date" and the file was fresh as often as it was written. Since T-490 linuxserver.io is exempt from the age: four months
    without a release age nothing there, and the feed beside it decides."""
    from src.etl.news import news_get_selfhosted as etl

    entry = {entry["key"]: entry for entry in SOURCE_FILES}["selfhosted"]
    first, second = (feed["platform"] for feed in etl.RSS_FEEDS)
    _self_hosted_file(monkeypatch, tmp_path, {first: [4 * 30 * 24], second: [2]})
    record = _seen(entry, tmp_path)
    assert (record["status"], record.get("content_age_hours"), record["age_hours"]) == ("critical", 2880.0, 2880.0)  # selfh.st four months without news, next to a feed on time

    _self_hosted_file(monkeypatch, tmp_path, {first: [2], second: [4 * 30 * 24]})
    record = _seen(entry, tmp_path)
    assert (record["status"], record.get("content_age_hours"), record["age_hours"]) == ("fresh", 2.0, 1.0)  # LS.io four months without a release: exempt, it ages nothing

    _self_hosted_file(monkeypatch, tmp_path, {first: [2, 5], second: [3]})
    record = _seen(entry, tmp_path)
    assert (record["status"], record.get("content_age_hours"), record["age_hours"]) == ("fresh", 2.0, 1.0)  # both on time: the file is an hour old and LS.io ages nothing


def test_the_slow_feed_is_exempt_from_the_age_and_its_sibling_decides(tmp_path, monkeypatch):
    """T-490: linuxserver.io publishes 4-5 times a year and dragged its source to critical all year. It is exempt from the age: only selfh.st,
    the feed beside it in the same file, is levelled, by the source's week and month; and a source that exempts no feed keeps them."""
    from src.etl.news import news_get_selfhosted as etl

    entry = {entry["key"]: entry for entry in SOURCE_FILES}["selfhosted"]
    first, second = (feed["platform"] for feed in etl.RSS_FEEDS)
    assert first == "selfh.st" and second == "linuxserver.io"
    assert entry["content_age_exempt"] == ["linuxserver.io"]  # one feed of the file, never the whole source
    assert set(entry["content_age_exempt"]) < {feed["platform"] for feed in etl.RSS_FEEDS}

    _self_hosted_file(monkeypatch, tmp_path, {first: [200], second: [20 * 24]})  # selfh.st beyond its week, LS.io twenty days
    record = _seen(entry, tmp_path)
    assert (record["status"], record.get("content_age_hours")) == ("stale", 200.0)  # the sibling alone decides

    _self_hosted_file(monkeypatch, tmp_path, {first: [2], second: [121 * 24]})
    record = _seen(entry, tmp_path)
    assert (record["status"], record.get("content_age_hours")) == ("fresh", 2.0)  # four months without a release: neither stale nor critical any more

    # The defaults still hold for a source that exempts no feed: a Cloud Updates feed silent for a month is critical, as before.
    from src.etl.news import news_get_cloud_updates as cloud

    feeds = list(cloud.FEEDS)
    cloud_entry = {cloud_entry["key"]: cloud_entry for cloud_entry in SOURCE_FILES}["cloud_updates"]
    _cloud_updates_file(monkeypatch, tmp_path, {feeds[0]: [2], feeds[1]: [4 * 30 * 24]})
    record = _seen(cloud_entry, tmp_path)
    assert (record["status"], record.get("content_age_hours")) == ("critical", 2880.0)


def test_an_exempt_feed_that_stopped_answering_is_named_by_the_clock_of_its_entries(tmp_path, monkeypatch, caplog):
    """The ETL keeps the entries of a feed that gives nothing, with the ``fetched_at`` of the run that fetched them (T-413). An exempt feed is never
    judged by its age, so this is what says it stopped answering: its entries were last fetched long before the run that wrote the file. A feed
    fetched in that run says nothing."""
    entry = {entry["key"]: entry for entry in SOURCE_FILES}["selfhosted"]

    def file_with_lsio_fetched(hours_ago: int) -> None:
        latest = tmp_path / "data" / "selfhosted" / "selfhosted_latest.json"
        latest.parent.mkdir(parents=True, exist_ok=True)
        latest.write_text(json.dumps([{"platform": "selfh.st", "published": _ago(2), "fetched_at": _ago(0)}, {"platform": "linuxserver.io", "published": _ago(20 * 24), "fetched_at": _ago(hours_ago)}]), encoding="utf-8")
        _aged(latest)

    file_with_lsio_fetched(200)  # beyond the week of the source's warn threshold
    with caplog.at_level("WARNING", logger=_watcher_logger()):
        record = _seen(entry, tmp_path)
    assert (record["status"], record.get("content_age_hours")) == ("fresh", 2.0)  # said, and still not aged
    assert _said(caplog) == [f"Freshness of {entry['label']}: linuxserver.io, exempt from the age, was last fetched 200 h before the run that wrote selfhosted_latest.json: it gave nothing in the runs since"]

    caplog.clear()
    file_with_lsio_fetched(2)  # fetched in the run before this one: a feed that publishes little, not one that stopped answering
    with caplog.at_level("WARNING", logger=_watcher_logger()):
        _seen(entry, tmp_path)
    assert _said(caplog) == []


def test_what_a_feed_that_gives_nothing_kept_from_the_previous_file_dates_it(tmp_path, monkeypatch):
    """Since T-413 the entries a feed had in the previous file are kept, with their dates, when it could not be read. Those entries are what the
    watcher finds: the feed is in the file, so it is not missing and no line names it. The kept feed is the exempt one (T-490): its two days
    age nothing, and the feed that answered decides."""
    from src.etl.news import news_get_selfhosted as etl

    entry = {entry["key"]: entry for entry in SOURCE_FILES}["selfhosted"]
    first, second = (feed["platform"] for feed in etl.RSS_FEEDS)
    _self_hosted_file(monkeypatch, tmp_path, {first: [2], second: [2 * 24]})
    kept = _self_hosted_file(monkeypatch, tmp_path, {first: [3]})  # the second run: the other feed could not be read
    assert [record["platform"] for record in kept] == [first, second]  # newest first: what the run read, then what it kept

    with patch("src.watchers.data_freshness_watcher.logger") as watcher:
        record = _seen(entry, tmp_path)
    assert (record["status"], record["content_age_hours"]) == ("fresh", 3.0)  # not fresh by the kept feed, and not missing: the feed that answered decides
    assert [call.args[0] for call in watcher.warning.call_args_list] == []


def test_a_feed_missing_from_the_file_is_not_a_date_and_the_line_says_so(tmp_path, monkeypatch, caplog):
    """A feed that failed and that the previous file had nothing of is not in the file. It is not a date either: the feeds that are there decide, and one line names it."""
    from src.etl.news import news_get_selfhosted as etl

    entry = {entry["key"]: entry for entry in SOURCE_FILES}["selfhosted"]
    first, second = (feed["platform"] for feed in etl.RSS_FEEDS)
    records = _self_hosted_file(monkeypatch, tmp_path, {first: [2]})  # no previous file, and the second feed could not be read
    assert [record["platform"] for record in records] == [first]

    with caplog.at_level("WARNING", logger=_watcher_logger()):
        record = _seen(entry, tmp_path)
    assert (record["status"], record.get("content_age_hours"), record["age_hours"]) == ("fresh", 2.0, 1.0)  # said, and not counted as a feed forever old
    assert _said(caplog) == [f"Freshness of {entry['label']}: 1 of its 2 feeds dates nothing in selfhosted_latest.json: {second} (missing from the file)"]


def test_a_feed_whose_entries_carry_no_readable_date_is_said_and_dates_nothing(tmp_path, monkeypatch, caplog):
    """A feed can answer with entries that carry no date: it is in the file and dates nothing. The line says which one is not; the other feed is the exempt one (T-490), so the file's own date decides."""
    from src.etl.news import news_get_selfhosted as etl

    entry = {entry["key"]: entry for entry in SOURCE_FILES}["selfhosted"]
    first, second = (feed["platform"] for feed in etl.RSS_FEEDS)
    records = _self_hosted_file(monkeypatch, tmp_path, {first: [None], second: [2]})
    assert [record["published"] for record in records if record["platform"] == first] == [""]  # the ETL saves "" and leaves it to "fetched_at", the clock of the run

    with caplog.at_level("WARNING", logger=_watcher_logger()):
        record = _seen(entry, tmp_path)
    assert (record["status"], record["age_hours"]) == ("fresh", 1.0) and "content_age_hours" not in record  # the only dated feed is the exempt one: the file's own date decides; "fetched_at" is never taken for a date
    assert _said(caplog) == [f"Freshness of {entry['label']}: 1 of its 2 feeds dates nothing in selfhosted_latest.json: {first} (no readable 'published')"]


def test_a_file_no_entry_of_which_carries_a_readable_date_is_judged_by_its_own_date_and_says_so(tmp_path, monkeypatch, caplog):
    """Nothing dated in the file: the file's own date decides, as it did before there was a "content_date", and the watcher says that it is so."""
    from src.etl.news import news_get_selfhosted as etl

    entry = {entry["key"]: entry for entry in SOURCE_FILES}["selfhosted"]
    platforms = [feed["platform"] for feed in etl.RSS_FEEDS]
    _self_hosted_file(monkeypatch, tmp_path, {platform: [None] for platform in platforms})

    with caplog.at_level("WARNING", logger=_watcher_logger()):
        record = _seen(entry, tmp_path)
    assert (record["status"], record["age_hours"]) == ("fresh", 1.0) and "content_age_hours" not in record
    assert _said(caplog) == [f"Freshness of {entry['label']}: no entry of selfhosted_latest.json carries a readable 'published'; the file's own date decides"]


def _cloud_updates_file(monkeypatch: pytest.MonkeyPatch, root: Path, items: dict[str, list[int | None]]) -> list[dict]:
    """One run of the Cloud Updates ETL over faked feeds, its file under ``root``; ``items`` as in ``_self_hosted_file``, by the key of the feed in the ETL. Returns the entries of the file written."""
    from src.etl.news import news_get_cloud_updates as etl

    answers = {url: _rss(*(_entry(source, age) for age in items[source])) if source in items else 404 for source, url in etl.FEEDS.items()}
    monkeypatch.setattr(etl, "get_project_root", lambda: str(root))
    _serve(monkeypatch, answers)
    etl.save_entries(etl.fetch_feeds())
    latest = root / "data" / "cloud_updates" / "cloud_updates_latest.json"
    _aged(latest)
    return json.loads(latest.read_text(encoding="utf-8"))


def _security_file(monkeypatch: pytest.MonkeyPatch, root: Path, kev: list[int] | None, items: dict[str, list[int | None]]) -> dict:
    """One run of the security feeds ETL over a faked KEV catalog and faked feeds, its file under ``root``: ``kev`` are the ages in hours of the vulnerabilities the catalog lists (``None``: the catalog could not be read); ``items`` as in ``_self_hosted_file``, by the source of the feed in the ETL. Returns the file written, an envelope whose "items" are the merged feed."""
    from src.etl.security import security_feeds_etl as etl

    answers: dict[str, bytes | int] = {feed["url"]: _rss(*(_entry(feed["source"], age) for age in items[feed["source"]])) if feed["source"] in items else 404 for feed in etl.RSS_FEEDS}
    # The catalog dates a vulnerability by the day it was added ("dateAdded"), which the ETL keeps as "published": made up here, CVE ids of 2027 included
    answers[etl.CISA_KEV_URL] = 404 if kev is None else json.dumps({"vulnerabilities": [{"cveID": f"CVE-2027-{i:04d}", "product": f"Product {i}", "vendor": "A vendor", "dateAdded": _ago(age)[:10]} for i, age in enumerate(kev)]}).encode()
    monkeypatch.setattr(etl, "get_project_root", lambda: str(root))
    _serve(monkeypatch, answers)
    entries, _ = etl.fetch_security_feed()
    etl.save_security_entries(entries)
    latest = root / "data" / "security" / "security_latest.json"
    _aged(latest)
    return json.loads(latest.read_text(encoding="utf-8"))


def test_cloud_updates_and_the_security_feed_are_judged_by_their_worst_feed_too(tmp_path, monkeypatch, caplog):
    """The audit of 2026-12-07 (T-439): two more files merge listings that fail one by one while the others keep the file new. Each names its feed and its date, so each is judged by its worst feed, and a listing that could not be read is said."""
    entries = {entry["key"]: entry for entry in SOURCE_FILES}
    from src.etl.news import news_get_cloud_updates as cloud
    from src.etl.security import security_feeds_etl as security

    # Cloud Updates: three feeds; "source" carries "cloud_" and the key of the feed, "published" its date
    cloud_feeds = list(cloud.FEEDS)
    assert entries["cloud_updates"]["content_date"] == "published" and entries["cloud_updates"]["content_feed"] == "source"
    assert entries["cloud_updates"]["content_feeds"] == [f"cloud_{source}" for source in cloud_feeds]
    records = _cloud_updates_file(monkeypatch, tmp_path, {cloud_feeds[0]: [2], cloud_feeds[1]: [4 * 30 * 24]})
    assert {record["source"] for record in records} == set(entries["cloud_updates"]["content_feeds"][:2])
    with caplog.at_level("WARNING", logger=_watcher_logger()):
        record = _seen(entries["cloud_updates"], tmp_path)
    assert (record["status"], record["content_age_hours"]) == ("critical", 2880.0)
    assert _said(caplog) == [f"Freshness of {entries['cloud_updates']['label']}: 1 of its 3 feeds dates nothing in cloud_updates_latest.json: {entries['cloud_updates']['content_feeds'][2]} (missing from the file)"]
    caplog.clear()

    # The security feed: the KEV catalog and three news feeds; "source" names the listing, "published" its date (the catalog's is the day a vulnerability was added)
    news = [feed["source"] for feed in security.RSS_FEEDS]
    assert entries["security"]["content_date"] == "published" and entries["security"]["content_feed"] == "source"
    assert entries["security"]["content_feeds"] == ["cisa_kev", *news]
    written = _security_file(monkeypatch, tmp_path, [10 * 24], {news[0]: [2], news[1]: [2], news[2]: [4 * 30 * 24]})
    assert [record["published"] for record in written["items"] if record["source"] == "cisa_kev"] == [_ago(10 * 24)[:10]]
    with caplog.at_level("WARNING", logger=_watcher_logger()):
        record = _seen(entries["security"], tmp_path)
    assert (record["status"], record["content_age_hours"]) == ("critical", 2880.0)  # a news feed four months silent, next to the others
    assert _said(caplog) == []  # every listing is in the file

    # The KEV catalog is added to about once a week, with longer gaps: ten days without an addition is not stale here, while the week is the line for a feed of news
    _security_file(monkeypatch, tmp_path, [10 * 24], {source: [2] for source in news})
    assert _seen(entries["security"], tmp_path)["status"] == "fresh"
    assert (entries["security"]["content_warn_hours"], entries["security"]["content_critical_hours"]) == (336, 720)

    # A listing that could not be read is out of the file: it is said, and it is not a date. So is one that answered with no date, each by its reason
    _security_file(monkeypatch, tmp_path, None, {news[0]: [None], news[1]: [2], news[2]: [2]})
    caplog.clear()
    with caplog.at_level("WARNING", logger=_watcher_logger()):
        record = _seen(entries["security"], tmp_path)
    assert record["status"] == "fresh"
    assert _said(caplog) == [f"Freshness of {entries['security']['label']}: 2 of its 4 feeds dates nothing in security_latest.json: cisa_kev (missing from the file), {news[0]} (no readable 'published')"]


def test_an_entry_that_names_the_feed_of_its_entries_names_its_date_and_its_feeds():
    """The three keys go together: "content_feed" without "content_date" judges nothing, and without "content_feeds" it could not say a feed missing from the file."""
    merged = [entry for entry in SOURCE_FILES if "content_feed" in entry]

    assert [entry["key"] for entry in merged] == ["cloud_updates", "selfhosted", "security"]  # the three the audit of 2026-12-07 found (T-439)
    for entry in merged:
        assert entry.get("content_date") and entry["content_feeds"] and len(set(entry["content_feeds"])) == len(entry["content_feeds"]), entry["key"]
