"""Tests for the skills.sh ETL (T-141).

Fixture-based: nothing touches the network (a real ``requests.get`` fails the test). The pages under
``Tests/etl/fixtures/skills_sh_*.html`` are the three ranking pages of skills.sh (trending, hot and all time)
captured on 2026-12-01: the flight pushes are the pages' own, with the skills list cut to the first six
(all time keeps, as its sixth, the first skill whose source is a domain rather than owner/repo).

A run whose three rankings could neither be read, or that hold no skill, ends with a ``RuntimeError`` and writes
nothing: the previous files stay, as after a refusal. A run that read one ranking ends as it always did. The helper
that ends such a run is tested in ``test_skills_mcp_common.py``.
"""

import json
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import requests

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.skills_mcp import common
from src.etl.skills_mcp import skills_sh_etl as etl
from src.models.skills_mcp import SkillsShSkillModel
from Tests.etl.skills_mcp_support import SNAPSHOT, SNAPSHOT_STAMP, SNAPSHOT_TEXT, fixture_text, isolated_project_root, no_network, no_polite_wait, retry_without_waiting
from Tests.etl.skills_mcp_support import response as _response
from Tests.etl.skills_mcp_support import serve as _serve

PERIODS = ("trending", "hot", "all_time")
URLS = {"trending": "https://www.skills.sh/trending", "hot": "https://www.skills.sh/hot", "all_time": "https://www.skills.sh/"}
STEMS = {"trending": "skills_sh_trending", "hot": "skills_sh_hot", "all_time": "skills_sh_all_time"}
READ_NOTHING = f"skills.sh ETL read nothing: no record from {', '.join(STEMS.values())}; nothing was saved and the previous file is kept"

# The skills of each fixture, in page order: (source, skill id).
RANKINGS = {
    "trending": [
        ("uxpilot-ai/frontend-design-skill", "ui-design"),
        ("beltsh/superpowers", "ai-video-generation"),
        ("beltsh/superpowers", "ai-avatar-video"),
        ("beltsh/superpowers", "ai-image-generation"),
        ("beltsh/superpowers", "twitter-automation"),
        ("designed-by-ai/skills", "design-mobile-apps"),
    ],
    "hot": [
        ("uxpilot-ai/frontend-design-skill", "ui-design"),
        ("vercel-labs/agent-browser", "agent-browser"),
        ("designed-by-ai/skills", "design-mobile-apps"),
        ("gencraft-labs/skills", "ai-music"),
        ("mitsuhiko/gh-issue-sync", "gh-issue-sync"),
        ("mattpocock/skills", "perfect-docs"),
    ],
    "all_time": [
        ("vercel-labs/skills", "find-skills"),
        ("vercel-labs/agent-browser", "agent-browser"),
        ("heygen-com/hyperframes", "hyperframes-cli"),
        ("heygen-com/hyperframes", "hyperframes"),
        ("designed-by-ai/skills", "design-mobile-apps"),
        ("uizze.sh", "ui-taste"),
    ],
}


def _page(period: str) -> str:
    return fixture_text(f"skills_sh_{period}.html")


def _entries(period: str) -> list[dict[str, Any]]:
    return etl.parse_skills_sh_page(_page(period))


def _entry(period: str, skill_id: str) -> dict[str, Any]:
    return next(entry for entry in _entries(period) if entry["skillId"] == skill_id)


def _serve_pages(monkeypatch: pytest.MonkeyPatch, *periods: str) -> list[dict[str, Any]]:
    return _serve(monkeypatch, *(_response(_page(period)) for period in periods))


def _records(period: str) -> list[dict[str, Any]]:
    return etl.build_records(_entries(period), period, snapshot_at=SNAPSHOT)


def _page_with(skills: list[dict[str, Any]]) -> str:
    """A well-formed page of the source whose list is ``skills``; one push, as the captured pages carry it."""
    payload = "53:" + json.dumps({"before": 1, "initialSkills": skills, "totalSkills": len(skills)})
    return f"<script>self.__next_f.push([1,{json.dumps(payload)}])</script>"


def _previous_rankings(folder: Path) -> None:
    """The last good file of each ranking, as a previous run left it."""
    for stem in STEMS.values():
        (folder / f"{stem}_latest.json").write_text(f'[{{"title": "the old {stem}"}}]', encoding="utf-8")


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, by name and byte for byte."""
    return {path.name: path.read_bytes() for path in folder.iterdir()}


class TestThePage:
    """The payload of a page: its ``self.__next_f.push`` strings decoded, and the skills list among them."""

    @pytest.mark.parametrize("period", PERIODS)
    def test_the_skills_of_each_ranking_in_page_order(self, period: str):
        assert [(entry["source"], entry["skillId"]) for entry in _entries(period)] == RANKINGS[period]

    def test_what_the_source_says_of_a_skill_is_kept_as_it_writes_it(self):
        trending = _entry("trending", "ui-design")
        hot = _entry("hot", "agent-browser")
        all_time = _entry("all_time", "find-skills")

        assert trending == {"source": "uxpilot-ai/frontend-design-skill", "skillId": "ui-design", "name": "ui-design", "installs": 41707}
        assert hot == {"source": "vercel-labs/agent-browser", "skillId": "agent-browser", "name": "agent-browser", "installs": 620, "installsYesterday": 411, "change": 209, "isOfficial": True}
        assert all_time["weeklyInstalls"] == [110524, 121189, 121665, 115285, 110096, 109742, 112607, 108632] and all_time["isOfficial"] is True

    @pytest.mark.parametrize("period", PERIODS)
    def test_the_page_props_beside_the_list(self, period: str):
        props = etl.page_props(etl.flight_chunks(_page(period)))

        assert props["view"] == {"trending": "trending", "hot": "hot", "all_time": "all-time"}[period]
        assert props["totalSkills"] == {"trending": 9980, "hot": 8166, "all_time": 9907}[period] and props["allTimeTotal"] == 1578325

    def test_a_page_without_the_list_gives_nothing(self):
        assert etl.parse_skills_sh_page("<html><body><h1>Moved</h1></body></html>") == []
        assert etl.page_props([]) == {}

    def test_the_list_is_read_where_it_lies_among_the_other_props(self):
        html = '<script>self.__next_f.push([1,"53:[\\"$\\",\\"$L61\\",null,{\\"before\\":1,\\"initialSkills\\":[{\\"source\\":\\"a/b\\",\\"skillId\\":\\"c\\",\\"name\\":\\"c\\",\\"installs\\":3}],\\"totalSkills\\":1}]")</script>'

        assert _entries_of(html) == [{"source": "a/b", "skillId": "c", "name": "c", "installs": 3}]

    def test_a_skill_listed_twice_is_kept_once_and_one_without_a_name_is_left_out(self, caplog: pytest.LogCaptureFixture):
        good = _entries("trending")[0]
        broken = [{**good, "skillId": ""}, {**good, "skillId": None}, "a string", None]

        with caplog.at_level(logging.WARNING, logger=etl.logger.name):
            parsed = etl.extract_initial_skills([json.dumps({"initialSkills": [good, *broken, good]})])

        assert parsed == [good]
        assert "4 skills.sh entries without a usable skill id were left out" in caplog.text


def _entries_of(html: str) -> list[dict[str, Any]]:
    return etl.parse_skills_sh_page(html)


class TestTheRecords:
    """The stored record: what the ranking says, a rank, and dates that claim nothing."""

    def test_a_complete_record_of_the_trending_ranking(self):
        record = _records("trending")[0]

        assert record == {
            "source": "skills.sh",
            "title": "ui-design",
            "url": "https://www.skills.sh/uxpilot-ai/frontend-design-skill/ui-design",
            "author": "uxpilot-ai",
            "description": "",
            "platform": "skills.sh",
            "rank": 1,
            "snapshot_at": SNAPSHOT_TEXT,
            "first_seen": SNAPSHOT_TEXT,
            "skill_id": "ui-design",
            "repository": "uxpilot-ai/frontend-design-skill",
            "period": "trending",
            "installs": 41707,
            "installs_yesterday": None,
            "change": None,
            "weekly_installs": [],
            "is_official": False,
        }

    def test_hot_keeps_its_own_figures(self):
        record = _records("hot")[1]

        assert (record["period"], record["rank"], record["installs"], record["installs_yesterday"], record["change"], record["is_official"]) == ("hot", 2, 620, 411, 209, True)

    def test_all_time_keeps_the_weekly_figure(self):
        record = _records("all_time")[0]

        assert (record["installs"], record["weekly_installs"], record["installs_yesterday"]) == (4615522, [110524, 121189, 121665, 115285, 110096, 109742, 112607, 108632], None)

    def test_a_skill_whose_source_is_a_domain(self):
        record = _records("all_time")[5]

        assert (record["title"], record["author"], record["repository"], record["url"]) == ("ui-taste", "uizze.sh", "", "https://www.skills.sh/site/uizze.sh/ui-taste")

    def test_the_rank_is_the_position_on_the_page_and_the_first_seen_comes_from_the_previous_file(self):
        older = SNAPSHOT - timedelta(days=2)
        records = etl.build_records(_entries("trending"), "trending", snapshot_at=SNAPSHOT, first_seen={"https://www.skills.sh/beltsh/superpowers/ai-video-generation": older})

        assert [record["rank"] for record in records] == [1, 2, 3, 4, 5, 6]
        assert records[1]["first_seen"] == "2026-11-29T06:00:00Z" and records[0]["first_seen"] == SNAPSHOT_TEXT

    def test_every_record_follows_the_model(self):
        for period in PERIODS:
            for record in _records(period):
                SkillsShSkillModel.model_validate(record)


class TestTheRun:
    """Three periods, one request each, a file each; what is refused stays as it was."""

    def test_the_three_rankings_are_fetched_in_order_with_a_pause_between(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_polite_wait):
        calls = _serve_pages(monkeypatch, "trending", "hot", "all_time")

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {STEMS["trending"]: 6, STEMS["hot"]: 6, STEMS["all_time"]: 6}
        assert [call["url"] for call in calls] == [URLS["trending"], URLS["hot"], URLS["all_time"]]
        assert all(call["headers"]["User-Agent"] == SCRAPER_BRANDED_USER_AGENT for call in calls)
        assert no_polite_wait == [common.REQUEST_DELAY_SECONDS] * 2
        names = sorted(path.name for path in tmp_path.iterdir())
        assert names == sorted([f"{stem}_latest.json" for stem in STEMS.values()] + [f"{stem}_{SNAPSHOT_STAMP}.json" for stem in STEMS.values()])
        assert [record["title"] for record in json.loads((tmp_path / "skills_sh_hot_latest.json").read_text(encoding="utf-8"))] == [
            "ui-design",
            "agent-browser",
            "design-mobile-apps",
            "ai-music",
            "gh-issue-sync",
            "perfect-docs",
        ]

    def test_the_files_under_the_data_domain_by_default(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
        _serve_pages(monkeypatch, "trending")

        etl.run(now=SNAPSHOT, periods=("trending",))

        assert (tmp_path / "data" / "skills_mcp" / "skills_sh_trending_latest.json").exists()

    def test_a_refused_ranking_keeps_its_previous_file_and_the_others_are_written(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        previous = tmp_path / "skills_sh_hot_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        _serve(monkeypatch, _response(_page("trending")), _response("", 429), _response(_page("all_time")))

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {STEMS["trending"]: 6, STEMS["hot"]: 0, STEMS["all_time"]: 6}
        assert previous.read_text(encoding="utf-8") == '[{"title": "the old file"}]'
        assert not (tmp_path / f"skills_sh_hot_{SNAPSHOT_STAMP}.json").exists()

    def test_two_rankings_refused_leave_their_files_and_the_third_is_written(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        _previous_rankings(tmp_path)
        _serve(monkeypatch, _response("", 404), _response(_page("hot")), _response("", 404))

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {STEMS["trending"]: 0, STEMS["hot"]: 6, STEMS["all_time"]: 0}  # one ranking read: the run ends as usual
        for period in ("trending", "all_time"):
            assert (tmp_path / f"{STEMS[period]}_latest.json").read_text(encoding="utf-8") == f'[{{"title": "the old {STEMS[period]}"}}]'
        assert len(json.loads((tmp_path / "skills_sh_hot_latest.json").read_text(encoding="utf-8"))) == 6

    def test_a_blocked_page_on_every_ranking_is_not_retried_and_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_polite_wait):
        _previous_rankings(tmp_path)
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, _response("<html><title>Just a moment</title></html>", 403, {"cf-mitigated": "challenge"}))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 3  # one per period, none repeated
        assert no_polite_wait == [common.REQUEST_DELAY_SECONDS] * 2  # the pauses between the requests stay
        assert _tree(tmp_path) == before  # no snapshot of nothing

    def test_a_network_error_on_every_ranking_fails_the_run_without_writing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        _previous_rankings(tmp_path)
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, requests.ConnectionError("name or service not known"))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 3 * 4 and _tree(tmp_path) == before  # one attempt and three retries per ranking

    @pytest.mark.parametrize(
        "page",
        [
            _page_with([]),  # a well-formed page whose list is empty
            _page_with([{"source": "a/b", "skillId": ""}]),
            "<html><body><h1>Moved</h1></body></html>",  # a page without the list: the page changed
        ],
        ids=["no-skill", "no-usable-skill", "page-without-the-list"],
    )
    def test_a_page_without_a_skill_on_every_ranking_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, page: str):
        _previous_rankings(tmp_path)
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, _response(page))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 3 and _tree(tmp_path) == before

    def test_first_seen_survives_a_second_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        _serve_pages(monkeypatch, "trending", "hot", "all_time")
        etl.run(now=SNAPSHOT, output_dir=tmp_path)
        later = SNAPSHOT.replace(hour=8)
        _serve_pages(monkeypatch, "trending", "hot", "all_time")

        etl.run(now=later, output_dir=tmp_path)

        trending = json.loads((tmp_path / "skills_sh_trending_latest.json").read_text(encoding="utf-8"))
        assert {record["snapshot_at"] for record in trending} == {"2026-12-01T08:00:00Z"} and {record["first_seen"] for record in trending} == {SNAPSHOT_TEXT}
        assert len(list(tmp_path.glob("skills_sh_trending_2026*.json"))) == 2

    def test_main_runs_the_three_rankings(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        """The real entry point end to end: only the three fetches are doubled.

        It used to replace ``run`` with a stand-in that called the run loop itself, so nothing here ran the real
        ``run``: one that read a single ranking instead of three still passed.
        """
        calls = _serve_pages(monkeypatch, "trending", "hot", "all_time")
        folder = tmp_path / "data" / "skills_mcp"  # the autouse isolated_project_root sends the default folder under tmp_path

        etl.main()

        assert [call["url"] for call in calls] == [URLS["trending"], URLS["hot"], URLS["all_time"]]
        assert sorted(path.name for path in folder.glob("*_latest.json")) == sorted(f"{stem}_latest.json" for stem in STEMS.values())
        assert [len(json.loads(path.read_text(encoding="utf-8"))) for path in sorted(folder.glob("*_latest.json"))] == [6, 6, 6]

    def test_main_fails_when_nothing_was_read_and_keeps_the_previous_files(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        _previous_rankings(tmp_path)
        before = _tree(tmp_path)
        real = etl.run
        monkeypatch.setattr(etl, "run", lambda *args, **kwargs: real(*args, output_dir=str(tmp_path), **kwargs))
        _serve(monkeypatch, _response("", 429))

        with caplog.at_level("ERROR", logger=etl.logger.name), pytest.raises(RuntimeError) as failed:
            etl.main()

        assert str(failed.value) == READ_NOTHING
        assert f"skills.sh ETL failed: RuntimeError: {READ_NOTHING}" in caplog.text
        assert _tree(tmp_path) == before
