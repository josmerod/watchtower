"""Tests for the Linkly ETL (T-141): the Best 100 skills and the top skill repositories of LinklyAI/best-skills.

Fixture-based: nothing touches the network. ``Tests/etl/fixtures/linkly_best_100.csv`` and
``linkly_top_repos.csv`` are the two lists of 2026-12-01, cut to their first rows (the repositories list keeps
rank 8 as well: a repository new on the list). The rows are the CSV's own, Chinese text included.

A run whose two lists could neither be read, or that hold no row, ends with a ``RuntimeError`` and writes nothing:
the previous files stay, as after a refusal. A run that read one list ends as it always did. The helper that ends
such a run is tested in ``test_skills_mcp_common.py``.
"""

import csv
import io
import json
from datetime import timedelta
from pathlib import Path

import pytest
import requests

from Tests.etl.skills_mcp_support import SNAPSHOT, SNAPSHOT_STAMP, SNAPSHOT_TEXT, fixture_text, isolated_project_root, no_network, no_polite_wait, retry_without_waiting
from Tests.etl.skills_mcp_support import response as _response
from Tests.etl.skills_mcp_support import serve as _serve
from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.skills_mcp import linkly_etl as etl
from src.models.skills_mcp import LinklyRepoModel, LinklySkillModel

BASE = "https://raw.githubusercontent.com/LinklyAI/best-skills/main/data/latest/rankings"
URLS = {"linkly_best_skills": f"{BASE}/best-100.csv", "linkly_top_repos": f"{BASE}/top-repos.csv"}
SKILLS = ["agent-browser", "frontend-design", "find-skills", "nano-banana-pro", "remotion-best-practices", "grill-me"]
REPOS = ["mattpocock/skills", "obra/superpowers", "affaan-m/ECC", "anthropics/skills", "DietrichGebert/ponytail", "anthropics/claude-code", "Graphify-Labs/graphify"]
READ_NOTHING = f"Linkly ETL read nothing: no record from {', '.join(URLS)}; nothing was saved and the previous file is kept"


def _document(name: str) -> str:
    return fixture_text(name)


def _header(name: str) -> str:
    """A well-formed list of the source that holds no row: the header of the captured document."""
    return _document(name).splitlines()[0] + "\n"


def _previous_lists(folder: Path) -> None:
    """The last good file of each list, as a previous run left it."""
    for stem in URLS:
        (folder / f"{stem}_latest.json").write_text(f'[{{"title": "the old {stem}"}}]', encoding="utf-8")


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, by name and byte for byte."""
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def _skill_entries() -> list[dict]:
    return etl.parse_skills(_document("linkly_best_100.csv"))


def _repo_entries() -> list[dict]:
    return etl.parse_repos(_document("linkly_top_repos.csv"))


def _csv(rows: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


class TestTheDocuments:
    def test_the_skills_in_rank_order_as_the_csv_writes_them(self):
        entries = _skill_entries()

        assert [entry["skill"] for entry in entries] == SKILLS
        assert entries[0]["installs_skillssh"] == "1787832" and entries[0]["wis"] == "77.3"  # the CSV's text, as it is

    def test_the_repositories_in_rank_order_with_their_topics(self):
        entries = _repo_entries()

        assert [entry["repo"] for entry in entries] == REPOS
        assert [entry["rank"] for entry in entries] == ["1", "2", "3", "4", "5", "6", "8"]

    def test_a_row_without_a_name_is_left_out_and_one_listed_twice_is_kept_once(self, caplog):
        rows = _skill_entries()
        document = _csv([rows[0], {**rows[1], "skill": ""}, {**rows[2], "skill_key": rows[0]["skill_key"]}, rows[0]])

        with caplog.at_level("WARNING", logger=etl.logger.name):
            entries = etl.parse_skills(document)

        assert [entry["skill"] for entry in entries] == ["agent-browser"]
        assert "1 linkly skill rows without a usable name were left out" in caplog.text

    def test_a_document_that_is_not_a_list_gives_nothing(self):
        assert etl.parse_skills("<html><h1>Moved</h1></html>") == []
        assert etl.parse_repos("") == []
        assert etl.parse_repos("rank,repo\n1,\n") == []  # a row without a repository


class TestTheSkillRecords:
    def test_a_complete_record_of_a_skills_sh_skill(self):
        record = etl.build_skill_records(_skill_entries(), snapshot_at=SNAPSHOT)[0]

        assert record == {
            "source": "Linkly",
            "title": "agent-browser",
            "url": "https://www.skills.sh/vercel-labs/agent-browser/agent-browser",
            "author": "vercel-labs",
            "description": "",
            "platform": "skills.sh",
            "rank": 1,
            "snapshot_at": SNAPSHOT_TEXT,
            "first_seen": SNAPSHOT_TEXT,
            "skill_key": "ss:vercel-labs/agent-browser/agent-browser",
            "listing": "best_100",
            "skill": "agent-browser",
            "vendor": "vercel-labs",
            "repository": "vercel-labs/agent-browser",
            "repo_url": "https://github.com/vercel-labs/agent-browser",
            "installs": 1787832,
            "downloads_clawhub": None,
            "downloads_skillhub": None,
            "score": 77.3,
            "category": "ai-agent",
            "rank_change_7d": None,
        }

    def test_a_clawhub_skill_with_its_description_and_platform(self):
        record = etl.build_skill_records(_skill_entries(), snapshot_at=SNAPSHOT)[3]

        assert (record["title"], record["platform"], record["author"], record["url"], record["repository"], record["repo_url"]) == ("nano-banana-pro", "ClawHub", "steipete", "https://clawhub.ai/steipete/skills/nano-banana-pro", "", "")
        assert record["description"] == "Generate/edit images with Nano Banana Pro (Gemini 3 Pro Image). Use for image create/modify requests incl. edits. Supports text-to-image + image-to-image; 1K/2K/4K; use --input-image."
        assert (record["installs"], record["downloads_clawhub"], record["downloads_skillhub"], record["score"], record["rank"]) == (None, 109120, 242088, 66.3, 4)

    def test_a_skillhub_only_skill_has_no_address_and_is_known_by_its_name(self):
        rows = _skill_entries()
        rows[0] = {**rows[0], "platform": "skillhub-cn", "url": "", "repo_url": "", "source_skillssh": "", "vendor": "成都智创未来教育管理合伙企业", "installs_skillssh": "", "downloads_skillhub_cn": "12432675"}
        older = SNAPSHOT - timedelta(days=1)

        (record,) = etl.build_skill_records(rows[:1], snapshot_at=SNAPSHOT, first_seen={"#agent-browser": older})

        assert (record["url"], record["platform"], record["author"], record["repository"], record["first_seen"], record["downloads_skillhub"]) == ("", "skillhub.cn", "成都智创未来教育管理合伙企业", "", "2026-11-30T06:00:00Z", 12432675)

    def test_a_skills_sh_skill_without_a_registry_page_links_to_its_repository(self):
        rows = _skill_entries()
        rows[0] = {**rows[0], "url": ""}

        (record,) = etl.build_skill_records(rows[:1], snapshot_at=SNAPSHOT)

        assert record["url"] == "https://github.com/vercel-labs/agent-browser"

    def test_every_record_follows_the_model(self):
        for record in etl.build_skill_records(_skill_entries(), snapshot_at=SNAPSHOT):
            LinklySkillModel.model_validate(record)


class TestTheRepositoryRecords:
    def test_a_complete_record(self):
        record = etl.build_repo_records(_repo_entries(), snapshot_at=SNAPSHOT)[0]

        assert record == {
            "source": "Linkly",
            "title": "mattpocock/skills",
            "url": "https://github.com/mattpocock/skills",
            "author": "mattpocock",
            "description": "",
            "platform": "GitHub",
            "rank": 1,
            "snapshot_at": SNAPSHOT_TEXT,
            "first_seen": SNAPSHOT_TEXT,
            "repository": "mattpocock/skills",
            "stars": 336417,
            "stars_1d": 829,
            "pushed_at": "2026-11-30T00:00:00Z",
            "skills_tracked": 55,
            "topics": [],
            "rank_change_7d": 0,
        }

    def test_the_topics_of_a_repository(self):
        record = etl.build_repo_records(_repo_entries(), snapshot_at=SNAPSHOT)[1]

        assert record["topics"] == ["ai", "brainstorming", "coding", "obra", "sdlc", "skills", "superpowers", "subagent-driven-development"]
        assert record["pushed_at"] == "2026-11-28T00:00:00Z"

    def test_a_repository_new_on_the_list_has_no_stars_of_the_day_and_no_rank_change(self):
        record = etl.build_repo_records(_repo_entries(), snapshot_at=SNAPSHOT)[-1]

        assert (record["title"], record["rank"], record["stars_1d"], record["rank_change_7d"], record["stars"]) == ("Graphify-Labs/graphify", 8, None, None, 155452)

    def test_a_repository_without_tracked_skills(self):
        record = etl.build_repo_records(_repo_entries(), snapshot_at=SNAPSHOT)[5]

        assert (record["title"], record["skills_tracked"], record["topics"]) == ("anthropics/claude-code", None, [])

    def test_every_record_follows_the_model(self):
        for record in etl.build_repo_records(_repo_entries(), snapshot_at=SNAPSHOT):
            LinklyRepoModel.model_validate(record)


class TestTheRun:
    def test_two_lists_two_requests_one_pause_and_a_file_each(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request):
        calls = _serve(monkeypatch, _response(_document("linkly_best_100.csv")), _response(_document("linkly_top_repos.csv")))

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"linkly_best_skills": 6, "linkly_top_repos": 7}
        assert [call["url"] for call in calls] == [URLS["linkly_best_skills"], URLS["linkly_top_repos"]]
        assert all(call["headers"]["User-Agent"] == SCRAPER_BRANDED_USER_AGENT for call in calls)
        assert request.getfixturevalue("no_polite_wait") == [1.0]
        assert sorted(path.name for path in tmp_path.iterdir()) == sorted([f"{stem}_latest.json" for stem in URLS] + [f"{stem}_{SNAPSHOT_STAMP}.json" for stem in URLS])

    def test_the_second_list_refused_leaves_its_file_and_the_first_is_written(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        previous = tmp_path / "linkly_top_repos_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        _serve(monkeypatch, _response(_document("linkly_best_100.csv")), _response("", 404))

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"linkly_best_skills": 6, "linkly_top_repos": 0}
        assert previous.read_text(encoding="utf-8") == '[{"title": "the old file"}]'
        assert len(json.loads((tmp_path / "linkly_best_skills_latest.json").read_text(encoding="utf-8"))) == 6

    def test_the_first_list_refused_leaves_its_file_and_the_second_is_written(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        previous = tmp_path / "linkly_best_skills_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        _serve(monkeypatch, _response("", 429), _response(_document("linkly_top_repos.csv")))

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"linkly_best_skills": 0, "linkly_top_repos": 7}  # one list read: the run ends as usual
        assert previous.read_text(encoding="utf-8") == '[{"title": "the old file"}]'
        assert len(json.loads((tmp_path / "linkly_top_repos_latest.json").read_text(encoding="utf-8"))) == 7

    def test_a_refusal_on_every_list_fails_the_run_and_keeps_the_previous_files(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request):
        _previous_lists(tmp_path)
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, _response("", 403), _response("", 403))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert [call["url"] for call in calls] == list(URLS.values())  # a refusal is not retried
        assert request.getfixturevalue("no_polite_wait") == [1.0]  # the pause between the two requests stays
        assert _tree(tmp_path) == before  # no snapshot of nothing

    def test_a_network_error_on_every_list_fails_the_run_without_writing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        _previous_lists(tmp_path)
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, requests.ConnectionError("name or service not known"))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 2 * 4 and _tree(tmp_path) == before  # one attempt and three retries per list

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (_header("linkly_best_100.csv"), _header("linkly_top_repos.csv")),  # well-formed lists that hold no row
            ("rank,skill\n1,\n", "rank,repo\n1,\n"),  # rows without a usable name
        ],
        ids=["no-row", "no-usable-row"],
    )
    def test_a_list_without_a_row_on_every_list_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, first: str, second: str):
        _previous_lists(tmp_path)
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, _response(first), _response(second))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 2 and _tree(tmp_path) == before

    def test_main_fails_when_nothing_was_read_and_keeps_the_previous_files(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        _previous_lists(tmp_path)
        before = _tree(tmp_path)
        real = etl.run
        monkeypatch.setattr(etl, "run", lambda *args, **kwargs: real(*args, output_dir=str(tmp_path), **kwargs))
        _serve(monkeypatch, _response("", 503))  # a server error on both lists: retried, then given up

        with caplog.at_level("ERROR", logger=etl.logger.name), pytest.raises(RuntimeError) as failed:
            etl.main()

        assert str(failed.value) == READ_NOTHING
        assert f"Linkly ETL failed: RuntimeError: {READ_NOTHING}" in caplog.text
        assert _tree(tmp_path) == before

    def test_the_attribution_the_license_asks_for(self):
        assert "Best Skills by Linkly AI" in etl.ATTRIBUTION and "https://github.com/LinklyAI/best-skills" in etl.ATTRIBUTION and "CC BY 4.0" in etl.ATTRIBUTION

    def test_main_runs_the_two_lists(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        real = etl.run
        monkeypatch.setattr(etl, "run", lambda *args, **kwargs: real(*args, output_dir=str(tmp_path), **kwargs))
        _serve(monkeypatch, _response(_document("linkly_best_100.csv")), _response(_document("linkly_top_repos.csv")))

        etl.main()

        assert (tmp_path / "linkly_top_repos_latest.json").exists()
