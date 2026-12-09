"""Tests for the GitHub MCP Registry ETL (T-141): the servers of github.com/mcp, by stars.

Fixture-based: nothing touches the network. ``Tests/etl/fixtures/github_mcp_registry.html`` is the embedded data
block of the page of 2026-12-01, with its first three servers and its metadata (922 listed, 31 pages).

A run whose ranking could not be read, or that holds no server, ends with a ``RuntimeError`` and writes nothing:
the previous file stays, as after a refusal. The helper that ends such a run is tested in ``test_skills_mcp_common.py``.
"""

import json
from datetime import timedelta
from pathlib import Path

import pytest
import requests

from Tests.etl.skills_mcp_support import SNAPSHOT, SNAPSHOT_TEXT, fixture_text, isolated_project_root, no_network, no_polite_wait, retry_without_waiting
from Tests.etl.skills_mcp_support import response as _response
from Tests.etl.skills_mcp_support import serve as _serve
from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.skills_mcp import github_mcp_etl as etl
from src.models.skills_mcp import GithubMcpServerModel

URL = "https://github.com/mcp"
STEM = "github_mcp_registry"
NAMES = ["io.github.microsoft/markitdown", "io.github.netdata/mcp-server", "io.github.upstash/context7"]
READ_NOTHING = f"GitHub MCP ETL read nothing: no record from {STEM}; nothing was saved and the previous file is kept"


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, by name and byte for byte."""
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def _block(payload: object) -> str:
    return f'<script type="application/json" data-target="react-app.embeddedData">{json.dumps(payload)}</script>'


def _servers_payload(servers: list[dict], total: int = 922) -> dict:
    return {"payload": {"mcpRegistryRoute": {"serversData": {"servers": servers, "metadata": {"count": len(servers), "total": total, "total_pages": 31}}}}}


def _page() -> str:
    return fixture_text("github_mcp_registry.html")


def _entries() -> list[dict]:
    return etl.parse_registry_page(_page())


class TestThePage:
    def test_the_servers_in_the_page_order_best_starred_first(self):
        entries = _entries()

        assert [entry["fullName"] for entry in entries] == NAMES
        assert [entry["stargazer_count"] for entry in entries] == [199164, 81717, 65693]

    def test_what_the_page_gives_for_one_server(self):
        entry = _entries()[1]

        assert (entry["fullName"], entry["name_with_owner"], entry["url"], entry["display_name"], entry["created_at"], entry["pushed_at"], entry["listedTotal"]) == (
            "io.github.netdata/mcp-server",
            "netdata/netdata",
            "https://github.com/netdata/netdata",
            "Netdata",
            "2.13.0",
            "2026-11-30T17:45:24Z",
            922,
        )
        assert entry["repository"]["subfolder"] == "docs/netdata-ai/mcp"  # the server lives in a folder of its repository

    def test_a_server_without_a_name_is_left_out_and_one_listed_twice_is_kept_once(self, caplog: pytest.LogCaptureFixture):
        first = _entries()[0]
        nameless = {key: value for key, value in first.items() if key not in ("fullName", "full_name", "name", "id")}

        with caplog.at_level("WARNING", logger=etl.logger.name):
            entries = etl.parse_registry_page(_block(_servers_payload([first, nameless, first])))

        assert [entry["fullName"] for entry in entries] == ["io.github.microsoft/markitdown"]
        assert "1 github mcp servers without a usable name were left out" in caplog.text

    def test_a_page_without_the_block_or_with_a_broken_one_gives_nothing(self):
        assert etl.parse_registry_page("<html><body><h1>MCP Registry</h1><div id=\"root\"></div></body></html>") == []
        assert etl.parse_registry_page('<script type="application/json" data-target="react-app.embeddedData">{"payload":</script>') == []
        assert etl.parse_registry_page(_block({"payload": {"otherRoute": {}}})) == []
        assert etl.parse_registry_page(_block(_servers_payload([]))) == []
        assert etl.parse_registry_page("") == []

    def test_a_block_escaped_like_html_still_reads(self):
        first = {**_entries()[0], "description": "Search & fetch <issues>"}
        body = json.dumps(_servers_payload([first])).replace("&", "&amp;").replace('"', "&quot;")
        escaped = f'<script type="application/json" data-target="react-app.embeddedData">{body}</script>'

        (entry,) = etl.parse_registry_page(escaped)

        assert (entry["fullName"], entry["description"]) == ("io.github.microsoft/markitdown", "Search & fetch <issues>")

    def test_an_entry_without_metadata_lists_no_total(self):
        first = _entries()[0]
        payload = {"payload": {"mcpRegistryRoute": {"serversData": {"servers": [first]}}}}

        (entry,) = etl.parse_registry_page(_block(payload))

        assert entry["listedTotal"] is None


class TestTheRecords:
    def test_a_complete_record(self):
        record = etl.build_records(_entries(), snapshot_at=SNAPSHOT)[0]

        assert record == {
            "source": "GitHub MCP",
            "title": "Markitdown",
            "url": "https://github.com/microsoft/markitdown",
            "author": "microsoft",
            "description": "Convert various file formats (PDF, Word, Excel, images, audio) to Markdown.",
            "platform": "GitHub MCP",
            "rank": 1,
            "snapshot_at": SNAPSHOT_TEXT,
            "first_seen": SNAPSHOT_TEXT,
            "registry_name": "io.github.microsoft/markitdown",
            "repository": "microsoft/markitdown",
            "version": "1.0.0",
            "stars": 199164,
            "language": "Python",
            "license": "MIT License",
            "topics": ["langchain", "openai", "autogen-extension", "autogen", "markdown", "microsoft-office", "pdf"],
            "pushed_at": "2026-11-07T00:14:01Z",
            "repo_updated_at": "2026-11-07T00:14:01Z",
            "listed_total": 922,
        }

    def test_the_author_is_the_owner_of_the_repository_and_the_title_its_display_name(self):
        records = etl.build_records(_entries(), snapshot_at=SNAPSHOT)

        assert [(record["author"], record["title"], record["language"], record["rank"]) for record in records] == [("microsoft", "Markitdown", "Python", 1), ("netdata", "Netdata", "Go", 2), ("upstash", "Context7", "TypeScript", 3)]

    def test_what_the_source_leaves_out_stays_empty(self):
        entry = {key: value for key, value in _entries()[2].items() if key in ("fullName", "name_with_owner", "url")}

        (record,) = etl.build_records([entry], snapshot_at=SNAPSHOT)

        assert (record["title"], record["description"], record["version"], record["stars"], record["language"], record["license"], record["topics"], record["pushed_at"], record["listed_total"]) == ("upstash/context7", "", "", None, "", "", [], None, None)

    def test_a_server_seen_before_keeps_its_date(self):
        (record,) = etl.build_records(_entries()[:1], snapshot_at=SNAPSHOT, first_seen={"https://github.com/microsoft/markitdown": SNAPSHOT - timedelta(days=30)})

        assert record["first_seen"] == "2026-11-01T06:00:00Z"

    def test_every_record_follows_the_model(self):
        for record in etl.build_records(_entries(), snapshot_at=SNAPSHOT):
            GithubMcpServerModel.model_validate(record)


class TestTheRun:
    def test_one_request_one_file(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        calls = _serve(monkeypatch, _response(_page()))

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"github_mcp_registry": 3}
        assert [call["url"] for call in calls] == [URL]
        assert calls[0]["headers"]["User-Agent"] == SCRAPER_BRANDED_USER_AGENT
        assert sorted(path.name for path in tmp_path.iterdir()) == ["github_mcp_registry_20261201_060000.json", "github_mcp_registry_latest.json"]

    def test_a_refusal_keeps_the_previous_file_and_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, _response("", 429))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 1 and _tree(tmp_path) == before  # a refusal is not retried, and no snapshot of nothing
        assert "rate limited" in caplog.text

    def test_a_network_error_is_retried_four_times_and_then_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, requests.ConnectionError("name or service not known"))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 4 and _tree(tmp_path) == before  # one attempt and three retries

    @pytest.mark.parametrize(
        "page",
        [
            '<html><body><h1>MCP Registry</h1><div id="root"></div></body></html>',  # a page without the block: the page changed
            _block(_servers_payload([])),  # a well-formed block that lists no server
            _block(_servers_payload([{"display_name": "No name"}])),
        ],
        ids=["page-without-the-block", "no-server", "no-usable-server"],
    )
    def test_a_page_without_a_server_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, page: str):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, _response(page))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 1 and _tree(tmp_path) == before

    def test_main_fails_when_nothing_was_read_and_keeps_the_previous_file(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        real = etl.run
        monkeypatch.setattr(etl, "run", lambda *args, **kwargs: real(*args, output_dir=str(tmp_path), **kwargs))
        _serve(monkeypatch, _response("", 403))

        with caplog.at_level("ERROR", logger=etl.logger.name), pytest.raises(RuntimeError) as failed:
            etl.main()

        assert str(failed.value) == READ_NOTHING
        assert f"GitHub MCP Registry ETL failed: RuntimeError: {READ_NOTHING}" in caplog.text
        assert _tree(tmp_path) == before

    def test_main_runs_the_ranking(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        real = etl.run
        monkeypatch.setattr(etl, "run", lambda *args, **kwargs: real(*args, output_dir=str(tmp_path), **kwargs))
        _serve(monkeypatch, _response(_page()))

        etl.main()

        assert (tmp_path / "github_mcp_registry_latest.json").exists()
