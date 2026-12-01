"""Tests for the artifacta ETL (T-141).

Fixture-based: nothing touches the network. ``Tests/etl/fixtures/artifacta_data.json`` is the Top 100 document of
artifacta.io captured on 2026-11-29T15:02:43Z: its metadata as it is and its first four servers, plus the first
server without an npm package (rank 10) moved up.
"""

import json
from pathlib import Path

import pytest

from Tests.etl.skills_mcp_support import SNAPSHOT, SNAPSHOT_STAMP, SNAPSHOT_TEXT, fixture_text, isolated_project_root, json_response, no_network, no_polite_wait, retry_without_waiting
from Tests.etl.skills_mcp_support import response as _response
from Tests.etl.skills_mcp_support import serve as _serve
from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.skills_mcp import artifacta_etl as etl
from src.models.skills_mcp import ArtifactaServerModel

STEM = "artifacta_top_servers"
URL = "https://artifacta.io/mcp-leaderboard/data.json"
RANKS = [1, 2, 3, 4, 10]


def _document() -> str:
    return fixture_text("artifacta_data.json")


def _entries() -> list[dict]:
    return etl.parse_leaderboard(_document())


def _records() -> list[dict]:
    return etl.build_records(_entries(), snapshot_at=SNAPSHOT)


class TestTheDocument:
    def test_the_servers_in_their_rank_order_with_what_the_document_says_of_itself(self):
        entries = _entries()

        assert [(entry["rank"], entry["repo"]) for entry in entries] == [(1, "ChromeDevTools/chrome-devtools-mcp"), (2, "DeusData/codebase-memory-mcp"), (3, "DayuanJiang/next-ai-draw-io"), (4, "GLips/Figma-Context-MCP"), (10, "browser-use/browser-use")]
        assert {entry["generatedAt"] for entry in entries} == {"2026-11-29T15:02:43Z"}
        assert {entry["serversRanked"] for entry in entries} == {14152}

    def test_the_document_is_ordered_by_rank_whatever_order_it_arrives_in(self):
        document = json.loads(_document())
        document["servers"] = list(reversed(document["servers"][:3]))

        assert [entry["rank"] for entry in etl.parse_leaderboard(json.dumps(document))] == [1, 2, 3]

    def test_a_server_without_a_repository_is_left_out_and_one_listed_twice_is_kept_once(self, caplog):
        document = json.loads(_document())
        good = document["servers"][0]
        document["servers"] = [good, {"display_name": "No repository"}, {**good, "rank": 99}, None]

        with caplog.at_level("WARNING", logger=etl.logger.name):
            entries = etl.parse_leaderboard(json.dumps(document))

        assert [entry["rank"] for entry in entries] == [1]
        assert "2 artifacta servers without a usable repository were left out" in caplog.text

    def test_a_document_that_is_not_the_leaderboard(self):
        assert etl.parse_leaderboard(json.dumps({"servers": "not a list"})) == []
        assert etl.parse_leaderboard(json.dumps({"servers": []})) == []
        with pytest.raises(ValueError):
            etl.parse_leaderboard("<html><h1>Moved</h1></html>")  # the run loop treats it as no ranking


class TestTheRecords:
    def test_a_complete_record(self):
        record = _records()[0]

        assert record == {
            "source": "Artifacta",
            "title": "Chrome DevTools MCP",
            "url": "https://github.com/ChromeDevTools/chrome-devtools-mcp",
            "author": "ChromeDevTools",
            "description": "MCP server for Chrome DevTools",
            "platform": "Artifacta",
            "rank": 1,
            "snapshot_at": SNAPSHOT_TEXT,
            "first_seen": SNAPSHOT_TEXT,
            "registry_name": "io.github.ChromeDevTools/chrome-devtools-mcp",
            "repository": "ChromeDevTools/chrome-devtools-mcp",
            "stars": 59786,
            "npm_package": "chrome-devtools-mcp",
            "weekly_downloads": 2941333,
            "pushed_at": "2026-11-29T03:06:01Z",
            "score": 96.3,
            "generated_at": "2026-11-29T15:02:43Z",
        }

    def test_the_rank_is_the_one_of_the_source_and_gaps_stay(self):
        assert [record["rank"] for record in _records()] == RANKS

    def test_a_server_without_an_npm_package(self):
        record = _records()[-1]

        assert (record["npm_package"], record["weekly_downloads"], record["score"], record["repository"]) == ("", None, 74.8, "browser-use/browser-use")

    def test_a_display_name_that_is_missing_falls_back_to_the_registry_name(self):
        entries = _entries()
        del entries[1]["display_name"]

        (record,) = etl.build_records(entries[1:2], snapshot_at=SNAPSHOT)

        assert record["title"] == "io.github.DeusData/codebase-memory-mcp"

    def test_a_repository_url_that_is_missing_is_built_from_the_repository(self):
        entries = _entries()
        del entries[2]["repo_url"]

        (record,) = etl.build_records(entries[2:3], snapshot_at=SNAPSHOT)

        assert record["url"] == "https://github.com/DayuanJiang/next-ai-draw-io"

    def test_every_record_follows_the_model(self):
        for record in _records():
            ArtifactaServerModel.model_validate(record)


class TestTheRun:
    def test_one_request_asking_for_json_and_one_file(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request):
        calls = _serve(monkeypatch, json_response(json.loads(_document())))

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {STEM: 5}
        assert len(calls) == 1 and calls[0]["url"] == URL
        assert calls[0]["headers"] == {"User-Agent": SCRAPER_BRANDED_USER_AGENT, "Accept": "application/json"}
        assert request.getfixturevalue("no_polite_wait") == []  # one request: no pause
        assert sorted(path.name for path in tmp_path.iterdir()) == [f"artifacta_top_servers_{SNAPSHOT_STAMP}.json", f"{STEM}_latest.json"]

    def test_a_refusal_leaves_the_previous_file_and_is_not_retried(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        calls = _serve(monkeypatch, _response("", 403))

        assert etl.run(now=SNAPSHOT, output_dir=tmp_path) == {STEM: 0}

        assert len(calls) == 1 and previous.read_text(encoding="utf-8") == '[{"title": "the old file"}]'

    def test_an_answer_that_is_not_json_leaves_the_previous_file(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text("[1]", encoding="utf-8")
        _serve(monkeypatch, _response("<html><h1>Moved</h1></html>"))

        assert etl.run(now=SNAPSHOT, output_dir=tmp_path) == {STEM: 0}
        assert previous.read_text(encoding="utf-8") == "[1]"

    def test_the_files_under_the_data_domain_by_default(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        from src.etl.skills_mcp import common

        monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
        _serve(monkeypatch, json_response(json.loads(_document())))

        etl.run(now=SNAPSHOT)

        assert (tmp_path / "data" / "skills_mcp" / f"{STEM}_latest.json").exists()

    def test_main_runs_the_ranking(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        real = etl.run
        monkeypatch.setattr(etl, "run", lambda *args, **kwargs: real(*args, output_dir=str(tmp_path), **kwargs))
        _serve(monkeypatch, json_response(json.loads(_document())))

        etl.main()

        assert (tmp_path / f"{STEM}_latest.json").exists()
