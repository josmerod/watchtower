"""Registry-truthfulness and process-tree tests for the root ETL orchestrator.

T-110: a script registered in ``ETL_SCRIPTS`` without an ``if __name__ ==``
guard exits 0 doing nothing — the orchestrator reports fake SUCCESS while no
data is written. T-111: the data-freshness watcher must run after the pool, not
inside it. T-112: the timeout path must kill the whole child tree on every
platform. T-106: the backup after the cycle reports what it did. No network:
the kill test spawns a local sleep-only Python child.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import IO
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import run_all_etl_orchestrator as orch


def test_every_registered_script_exists() -> None:
    """No dead entries: every path in ETL_SCRIPTS must exist on disk."""
    assert len(orch.ETL_SCRIPTS) >= 95  # 98 after the RapidAPI mock went and two dead scripts were left out (T-204)
    missing = [s for s in orch.ETL_SCRIPTS if not (REPO_ROOT / s).exists()]
    assert missing == [], f"registered but missing on disk: {missing}"


def test_every_registered_script_has_entrypoint() -> None:
    """A script without a ``__main__`` guard fakes SUCCESS each cycle (T-110)."""
    no_guard = [s for s in orch.ETL_SCRIPTS if "__main__" not in (REPO_ROOT / s).read_text(encoding="utf-8", errors="replace")]
    assert no_guard == [], f"registered without __main__ guard: {no_guard}"


def test_shoppy_mock_is_gone() -> None:
    """The shoppy stub wrote mock 'Placeholder' data every cycle (T-110)."""
    assert not any("shoppy" in s for s in orch.ETL_SCRIPTS)
    assert not (REPO_ROOT / "src/etl/ecommerce/shoppy_etl.py").exists()


LINKEDIN_LEARNING = "src/etl/courses/linkedin_learning_etl.py"


def test_linkedin_learning_runs_now_that_its_output_is_read() -> None:
    """It was listed by mistake on 2026-11-25 with nothing reading it, and left out (T-124).

    Since then the Learning tab loads its catalog, the courses watcher diffs it and the freshness
    watcher dates it, so it runs — before the courses watcher, which reads what it wrote.
    """
    assert LINKEDIN_LEARNING in orch.ETL_SCRIPTS
    assert orch.ETL_SCRIPTS.index(LINKEDIN_LEARNING) < orch.ETL_SCRIPTS.index("src/watchers/courses_watcher.py")
    # The consumers the entry depends on (the tab is read as text: importing it loads every catalog).
    from src.watchers.courses_watcher import COURSE_SOURCES
    from src.watchers.data_freshness_watcher import SOURCE_FILES

    assert COURSE_SOURCES["linkedin_learning"]["path"] == "linkedin_learning/linkedin_learning_courses.json"
    assert any(entry["key"] == "linkedin_learning" and entry["path"] == "linkedin_learning/linkedin_learning_courses.json" for entry in SOURCE_FILES)
    tab = (REPO_ROOT / "src/web/dashboard/components/courses_tab.py").read_text(encoding="utf-8")
    assert 'get_data_path("linkedin_learning", "linkedin_learning_courses.json")' in tab and '"linkedin_learning"' in tab


UNEED = "src/etl/news/news_get_uneed.py"


def test_uneed_is_listed_and_its_output_is_read() -> None:
    """It had run in every cycle since 2026-02 with nothing reading its file (T-362).

    Since T-362 the Shopping + Scavenging tab shows it and the freshness watcher dates it.
    """
    assert UNEED in orch.ETL_SCRIPTS
    # The consumers the entry depends on (the tab is read as text: importing it loads every catalog).
    from src.watchers.data_freshness_watcher import SOURCE_FILES

    assert any(entry["key"] == "uneed" and entry["path"] == "uneed/uneed_latest.json" for entry in SOURCE_FILES)
    tab = (REPO_ROOT / "src/web/dashboard/components/scavenging_tab.py").read_text(encoding="utf-8")
    assert 'get_data_path("uneed", "uneed_latest.json")' in tab and '"uneed"' in tab


@pytest.mark.parametrize(
    ("script", "file_name"),
    [
        ("src/etl/deals/lifetimo_etl.py", "lifetimo_deals.json"),
        ("src/etl/news/news_get_producthunt_radar.py", "producthunt_radar_latest.json"),
        ("src/etl/benchmarks/livebench_etl.py", "livebench_latest.json"),
    ],
)
def test_a_watched_file_is_the_one_its_etl_writes(script: str, file_name: str) -> None:
    """The freshness watcher dates these three by the age of their file (T-363), so the path has to be the one the ETL writes."""
    from src.watchers.data_freshness_watcher import SOURCE_FILES

    assert script in orch.ETL_SCRIPTS
    assert f'"{file_name}"' in (REPO_ROOT / script).read_text(encoding="utf-8")
    watched = [entry["path"] for entry in SOURCE_FILES if Path(entry["path"]).name == file_name]
    assert len(watched) == 1  # exactly one entry ends in that file: the watcher test pins its folder


def test_rapidapi_mock_is_gone() -> None:
    """rapidapi_etl.py answered a fake "Sample API 1/2" every cycle and nothing read it (T-204)."""
    assert not any("rapidapi" in s for s in orch.ETL_SCRIPTS)
    assert not (REPO_ROOT / "src/etl/expanded/rapidapi_etl.py").exists()
    assert not (REPO_ROOT / "src/models/rapidapi.py").exists()


def test_the_simulated_sentiment_miner_is_not_listed() -> None:
    """crypto_sentiment_miner.py wrote three files every cycle from hard-coded demonstration posts stamped with the time of the
    run, and nothing read them; its one live source was Reddit's anonymous JSON, which answers nothing since 2026-11-17
    (seen on 2026-12-05). The module stays until the user decides between deleting it and giving it real sources and a
    consumer: relist it only with those.
    """
    assert "src/miners/crypto_sentiment_miner.py" not in orch.ETL_SCRIPTS


def test_the_ms_skills_watcher_is_not_listed() -> None:
    """ms_skills_watcher.py spent 349.6 s of every cycle reading Microsoft Learn with a browser, printed its result as JSON into
    the log file of the script, which nothing reads, and always exited 0 (seen on 2026-12-05): no state, no event. The Learning
    tab reads the file of ms_applied_skills_etl.py and courses_watcher.py watches it. The module stays for run_watcher.py.
    """
    assert "src/watchers/ms_skills_watcher.py" not in orch.ETL_SCRIPTS


def test_dead_product_hunt_etl_is_gone() -> None:
    """The GraphQL-with-token ETL answered "No products fetched" every cycle (no token) and its RSS fallback read an Atom feed as RSS (T-132).

    Its file stayed mock data from May. The keyless ``news_get_producthunt_radar.py`` feeds the radar and Shopping + Scavenging.
    """
    assert not any(s.endswith("news/news_get_producthunt.py") for s in orch.ETL_SCRIPTS)
    assert not (REPO_ROOT / "src/etl/news/news_get_producthunt.py").exists()
    assert "src/etl/news/news_get_producthunt_radar.py" in orch.ETL_SCRIPTS


def test_scripts_that_produce_nothing_are_not_registered() -> None:
    """NewsAPI answers nothing without a key and Hashnode's GraphQL API needs a paid plan since 2026-05-13; nothing reads either output (T-204).

    Relist one together with what makes it produce data and a consumer of it.
    """
    assert not {"src/etl/expanded/newsapi_etl.py", "src/etl/expanded/hashnode_etl.py"} & set(orch.ETL_SCRIPTS)


def test_the_dead_game_feeds_are_gone_and_the_keyed_trackers_are_listed() -> None:
    """Metacritic's RSS answers 410 Gone and GOG's new-releases feed 404: both ran every cycle for nothing, and Metacritic kept an always-empty subtab (T-196).

    Fanatical stays listed although it skips itself without ``FANATICAL_API_KEY`` (T-225), as IsThereAnyDeal does: the key the user opted into activates them.
    """
    dead = ("src/etl/games/games_get_metacritic_rss.py", "src/etl/games/games_get_gog_rss.py")
    assert not set(dead) & set(orch.ETL_SCRIPTS)
    assert not any((REPO_ROOT / script).exists() for script in dead)
    assert {"src/etl/games/games_get_fanatical.py", "src/etl/games/games_get_isthereanydeal_api.py"} <= set(orch.ETL_SCRIPTS)


def test_freshness_watcher_not_in_pool() -> None:
    """The MUST BE LAST watcher must not compete inside the pool (T-111)."""
    assert "src/watchers/data_freshness_watcher.py" not in orch.ETL_SCRIPTS
    main_src = (REPO_ROOT / "run_all_etl_orchestrator.py").read_text(encoding="utf-8")
    assert main_src.index("as_completed(futures)") < main_src.index("freshness_ok = run_freshness_watcher("), "post-pool freshness step must come after the pool block"


def test_freshness_watcher_runs_after_the_pool_and_reports_its_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-111: it runs on its own after the pool and its outcome reaches the cycle summary."""
    ran: list[str] = []
    monkeypatch.setattr(orch, "run_script", lambda script: (ran.append(script) or True, script, 1.0))

    assert orch.run_freshness_watcher([]) is True
    assert ran == ["src/watchers/data_freshness_watcher.py"]

    monkeypatch.setattr(orch, "run_script", lambda script: (False, script, 1.0))
    assert orch.run_freshness_watcher([]) is False  # a failing watcher is a failed step, not silence


def test_freshness_watcher_honors_exclude(monkeypatch: pytest.MonkeyPatch) -> None:
    """``--exclude data_freshness_watcher.py`` skips it: nothing runs, nothing counts."""
    ran: list[str] = []
    monkeypatch.setattr(orch, "run_script", lambda script: (ran.append(script) or True, script, 1.0))

    assert orch.run_freshness_watcher(["data_freshness_watcher.py"]) is None
    assert orch.run_freshness_watcher(["src/watchers/"]) is None
    assert ran == []


def test_the_empty_runs_of_the_cycle_reach_the_cycle_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """T-214: a run without records exits 0 until the third in a row; the first two are named in the cycle log."""
    monkeypatch.chdir(tmp_path)  # the summaries are read under data/ of the working directory
    cycle_start = datetime(2026, 11, 30, 9, 0)

    def summary(name: str, status: str, ended: str, streak: int = 1) -> None:
        folder = tmp_path / "data" / name / "output"
        folder.mkdir(parents=True)
        (folder / "run_summary_latest.json").write_text(json.dumps({"etl_name": name, "status": status, "end_time": ended, "empty_streak": streak}), encoding="utf-8")

    summary("lifetimo_deals", "empty", "2026-11-30T09:40:00")
    summary("kaggle", "empty", "2026-11-30T09:41:00", streak=2)
    summary("arxiv", "ok", "2026-11-30T09:41:00")
    summary("cinema", "empty", "2026-11-28T07:50:00")  # an earlier cycle: the script did not run in this one
    broken = tmp_path / "data" / "broken" / "output"
    broken.mkdir(parents=True)
    (broken / "run_summary_latest.json").write_text("{", encoding="utf-8")

    assert orch.report_empty_runs(cycle_start) == [("kaggle", 2), ("lifetimo_deals", 1)]
    assert "No records this cycle (a third empty run in a row counts as failed): kaggle (2), lifetimo_deals (1)" in capsys.readouterr().out
    assert orch.report_empty_runs(datetime(2026, 12, 1)) == []  # nothing of this cycle, and nothing printed
    assert "No records" not in capsys.readouterr().out


def test_a_script_that_exits_nonzero_is_a_failed_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The exit code is what the cycle counts: the third empty run of a BaseETL raises, and that is a Failed."""
    monkeypatch.chdir(tmp_path)  # run_script writes its logs under the working directory
    script = tmp_path / "quiet_etl.py"
    script.write_text("", encoding="utf-8")
    process = MagicMock(returncode=1)
    monkeypatch.setattr(orch.subprocess, "Popen", lambda *args, **kwargs: process)

    assert orch.run_script(str(script))[0] is False
    process.returncode = 0
    assert orch.run_script(str(script))[0] is True


class _EachWrite:
    """A stdout that notes every write on its own, as the unbuffered one of the container hands each to the system."""

    def __init__(self) -> None:
        self.pieces: list[str] = []

    def write(self, text: str) -> int:
        self.pieces.append(text)
        return len(text)

    def flush(self) -> None:
        pass


def test_a_row_of_the_pool_is_one_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-403: the workers of the pool print at once, and ``print`` writes a line in two pieces, the text and then its newline.

    On 2026-12-05 two rows ended glued on one line of the cycle's log, and a reader of it lost one.
    """
    monkeypatch.chdir(tmp_path)  # run_script writes its logs under the working directory
    stdout = _EachWrite()
    monkeypatch.setattr(sys, "stdout", stdout)
    script = tmp_path / "quiet_etl.py"
    script.write_text("", encoding="utf-8")
    monkeypatch.setattr(orch.subprocess, "Popen", lambda *args, **kwargs: MagicMock(returncode=0))

    assert orch.run_script(str(script))[0] is True

    assert len(stdout.pieces) == 2  # "Starting" and "SUCCESS": one write each
    assert all(piece.endswith("\n") for piece in stdout.pieces)
    assert [piece.split("] ", 1)[1].startswith(word) for piece, word in zip(stdout.pieces, ("Starting ", "SUCCESS: "), strict=True)] == [True, True]


def test_kill_process_tree_kills_live_child() -> None:
    """T-112: platform-appropriate tree kill leaves no orphan behind."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert child.poll() is None
        orch.kill_process_tree(child)
        child.wait(timeout=15)
    finally:
        if child.poll() is None:  # pragma: no cover - only if kill_process_tree failed
            child.kill()
            child.wait(timeout=15)
    assert child.returncode is not None


# ---------------------------------------------------------------------------
# Backup after the cycle (T-106)
# ---------------------------------------------------------------------------


def _ship_backup_script(root: Path) -> None:
    """Make ``run_backup.py`` exist where the orchestrator looks for it."""
    (root / "run_backup.py").write_text("", encoding="utf-8")


def test_backup_runs_after_retention() -> None:
    """The archive is taken from the pruned tree, never from a half-written one."""
    main_src = (REPO_ROOT / "run_all_etl_orchestrator.py").read_text(encoding="utf-8")
    assert main_src.index("as_completed(futures)") < main_src.index("Snapshot retention failed") < main_src.index("run_backup()")


def test_backup_without_the_script_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """T-106: the backups had stopped silently when the script stopped shipping."""
    monkeypatch.chdir(tmp_path)

    assert orch.run_backup(tmp_path / "backup.log") is None
    assert "not found: no backup this cycle" in capsys.readouterr().out


def test_backup_asks_for_an_archive_a_day_and_repeats_the_outcome(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The script decides by ``--max-age-hours``; its result line is what the cycle log shows."""
    monkeypatch.chdir(tmp_path)
    _ship_backup_script(tmp_path)
    calls: list[list[str]] = []

    def run(cmd: list[str], stdout: IO[str], stderr: int) -> subprocess.CompletedProcess:
        calls.append(cmd)
        stdout.write('log\nBACKUP_RESULT {"status": "skipped", "reason": "the newest verified archive is 2.8 h old (limit 20 h)"}\n')
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(orch.subprocess, "run", run)

    assert orch.run_backup(tmp_path / "backup.log") is True
    assert calls == [["uv", "run", "python", "run_backup.py", "--max-age-hours", str(orch.BACKUP_MAX_AGE_HOURS)]]
    assert "Backup skipped: the newest verified archive is 2.8 h old (limit 20 h)." in capsys.readouterr().out


@pytest.mark.parametrize(
    ("result_line", "returncode", "expected", "ok"),
    [
        ('BACKUP_RESULT {"status": "created", "archive": "backup_data_logs_20261127_135350.zip", "size_mib": 512.3, "files": 59129, "verified": true}', 0, "Backup created backup_data_logs_20261127_135350.zip (512.3 MiB, 59129 files, verified).", True),
        ('BACKUP_RESULT {"status": "failed", "archive": "backup_data_logs_20261127_135350.zip", "errors": ["CRC check failed on data/x.json"]}', 2, "Backup failed: CRC check failed on data/x.json. Check logs/backup_process.log.", False),
        ("", 1, "Backup exit code 1, no result line. Check logs/backup_process.log.", False),
    ],
)
def test_backup_outcome_reaches_the_cycle_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], result_line: str, returncode: int, expected: str, ok: bool) -> None:
    """Created, failed, or dead without a result: each one reads differently in the cycle log."""
    monkeypatch.chdir(tmp_path)
    _ship_backup_script(tmp_path)

    def run(cmd: list[str], stdout: IO[str], stderr: int) -> subprocess.CompletedProcess:
        stdout.write(f"log line\n{result_line}\n")
        return subprocess.CompletedProcess(cmd, returncode)

    monkeypatch.setattr(orch.subprocess, "run", run)

    assert orch.run_backup(tmp_path / "backup.log") is ok
    assert expected in capsys.readouterr().out


def test_youtube_runs_by_group_and_the_single_script_is_unlisted() -> None:
    """T-174: one process per group of themes, each with the 4500 s limit; the single-process script stays runnable by hand."""
    from src.etl.goldigging import theme_groups

    groups = [f"src/etl/goldigging/goldigging_youtube_{group}.py" for group in theme_groups.GROUPS]
    assert [s for s in orch.ETL_SCRIPTS if "goldigging_youtube_" in s] == groups  # in registry order, in place of the single script
    assert "src/etl/goldigging/goldigging_youtube_posts.py" not in orch.ETL_SCRIPTS  # listed next to the groups, it would fetch every theme a second time
    slow = (REPO_ROOT / "run_all_etl_orchestrator.py").read_text(encoding="utf-8").split("slow_etls = {", 1)[1].split("}", 1)[0]
    assert all(f'"{Path(s).name}"' in slow for s in groups), "a group killed at 1800 s never reaches its own 45-minute deadline"
