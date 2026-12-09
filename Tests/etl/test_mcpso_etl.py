"""Tests for the mcp.so ETL (T-141): the Top 100 MCP servers of mcp.so.

Fixture-based: nothing touches the network. ``Tests/etl/fixtures/mcpso_rankings.html`` is the ranking page of
2026-12-01 with its JSON-LD list cut to three servers and its first three cards, verbatim.

A run whose ranking could not be read, or that holds no server, ends with a ``RuntimeError`` and writes nothing:
the previous file stays, as after a refusal. The helper that ends such a run is tested in ``test_skills_mcp_common.py``.
"""

import json
from datetime import timedelta
from pathlib import Path

import pytest
import requests

from Tests.etl.skills_mcp_support import SNAPSHOT, SNAPSHOT_STAMP, SNAPSHOT_TEXT, fixture_text, isolated_project_root, no_network, no_polite_wait, retry_without_waiting
from Tests.etl.skills_mcp_support import response as _response
from Tests.etl.skills_mcp_support import serve as _serve
from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.skills_mcp import mcpso_etl as etl
from src.models.skills_mcp import McpSoServerModel

PAGE = "mcpso_rankings.html"
URL = "https://mcp.so/rankings/servers"
STEM = "mcpso_top_servers"
SLUGS = ["playwright-mcp", "github-mcp-server", "figma-context-mcp"]
CARDS = '<div class="flex flex-col gap-3"><a class="group border-border" href="/servers/playwright-mcp"><span class="size-9 tabular-nums">1</span><div class="min-w-0 flex-1"><div><h3>Playwright MCP Server</h3><span>microsoft</span></div><p>Playwright MCP server</p></div><div><span><svg class="lucide-search"></svg>12.1K/mo searches</span><span><svg class="lucide-star"></svg>34.8K</span></div><div class="font-mono">84</div></a></div>'
JSONLD = '<script type="application/ld+json">{"@context":"https://schema.org","@type":"ItemList","itemListElement":[{"@type":"ListItem","position":1,"url":"https://mcp.so/servers/playwright-mcp","name":"Playwright MCP Server"}]}</script>'
EMPTY_LIST = '<script type="application/ld+json">{"@context":"https://schema.org","@type":"ItemList","itemListElement":[]}</script>'
CHALLENGE = "<html><head><title>Just a moment...</title></head><body></body></html>"
READ_NOTHING = f"mcp.so ETL read nothing: no record from {STEM}; nothing was saved and the previous file is kept"


def _page() -> str:
    return fixture_text(PAGE)


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, by name and byte for byte."""
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def _entries() -> list[dict]:
    return etl.parse_ranking(_page())


class TestThePage:
    def test_the_servers_of_the_cards_in_rank_order(self):
        entries = _entries()

        assert [entry["slug"] for entry in entries] == SLUGS
        assert [entry["position"] for entry in entries] == [1, 2, 3]

    def test_what_a_card_and_the_list_give_for_one_server(self):
        entry = _entries()[0]

        assert (entry["name"], entry["url"], entry["owner"], entry["description"], entry["searches"], entry["stars"], entry["score"], entry["dataAsOf"]) == (
            "Playwright MCP Server",
            "https://mcp.so/servers/playwright-mcp",
            "microsoft",
            "Playwright MCP server",
            "12.1K",
            "34.8K",
            84,
            "2026-12-01",
        )

    def test_the_entities_of_a_description_are_decoded(self):
        entries = _entries()

        assert entries[1]["description"] == "GitHub's official MCP Server" and entries[1]["owner"] == "github"
        assert (entries[2]["owner"], entries[2]["searches"], entries[2]["stars"], entries[2]["score"]) == ("GLips", "9.9K", "15.3K", 80)

    def test_a_page_whose_cards_are_gone_still_ranks_the_list(self):
        entries = etl.parse_ranking(JSONLD)

        assert [(entry["slug"], entry["position"], entry["name"], entry["stars"]) for entry in entries] == [("playwright-mcp", 1, "Playwright MCP Server", "")]

    def test_a_page_whose_list_is_gone_still_reads_the_cards(self):
        entries = etl.parse_ranking(CARDS)

        assert [(entry["slug"], entry["position"], entry["owner"], entry["stars"], entry["dataAsOf"]) for entry in entries] == [("playwright-mcp", 1, "microsoft", "34.8K", "")]

    def test_a_server_only_one_of_the_two_knows_is_kept(self):
        listed = JSONLD.replace("servers/playwright-mcp", "servers/other-server").replace("Playwright MCP Server", "Other Server")
        entries = etl.parse_ranking(CARDS + listed)

        assert [(entry["slug"], entry["position"], entry["name"]) for entry in entries] == [("other-server", 1, "Other Server"), ("playwright-mcp", 1, "Playwright MCP Server")]

    def test_a_page_that_is_not_the_ranking_gives_nothing(self):
        assert etl.parse_ranking(CHALLENGE) == []
        assert etl.parse_ranking("") == []
        assert etl.parse_ranking('<script type="application/ld+json">{"@type":"ItemList", "itemListElement": "x"}</script>') == []
        assert etl.parse_ranking('<script type="application/ld+json">[1,</script>') == []


class TestTheValues:
    def test_a_count_as_the_page_rounds_it(self):
        count = etl.count_or_none
        assert count("12.1K") == 12100 and count("1.2M") == 1200000 and count("850") == 850 and count("2.5k") == 2500
        assert count("") is None and count("n/a") is None and count(None) is None
        assert count(12000) == 12000 and count(True) is None

    def test_the_day_the_figures_are_of(self):
        assert etl.data_as_of("<li>Computed live from the mcp.so directory; data as of 2026-12-01.</li>") == "2026-12-01"
        assert etl.data_as_of("<li>Computed live.</li>") == ""


class TestTheRecords:
    def test_a_complete_record(self):
        record = etl.build_records(_entries(), snapshot_at=SNAPSHOT)[0]

        assert record == {
            "source": "mcp.so",
            "title": "Playwright MCP Server",
            "url": "https://mcp.so/servers/playwright-mcp",
            "author": "microsoft",
            "description": "Playwright MCP server",
            "platform": "mcp.so",
            "rank": 1,
            "snapshot_at": SNAPSHOT_TEXT,
            "first_seen": SNAPSHOT_TEXT,
            "slug": "playwright-mcp",
            "searches_per_month": 12100,
            "stars": 34800,
            "score": 84,
            "data_as_of": "2026-12-01",
        }

    def test_what_the_page_does_not_give_stays_empty(self):
        (record,) = etl.build_records(etl.parse_ranking(JSONLD), snapshot_at=SNAPSHOT)

        assert (record["author"], record["description"], record["searches_per_month"], record["stars"], record["score"], record["data_as_of"]) == ("", "", None, None, None, "")

    def test_a_server_seen_before_keeps_its_date(self):
        older = "2026-11-20T06:00:00Z"
        entries = _entries()[:1]

        (record,) = etl.build_records(entries, snapshot_at=SNAPSHOT, first_seen={"https://mcp.so/servers/playwright-mcp": SNAPSHOT - timedelta(days=11)})

        assert record["first_seen"] == older and record["snapshot_at"] == SNAPSHOT_TEXT

    def test_every_record_follows_the_model(self):
        for record in etl.build_records(_entries(), snapshot_at=SNAPSHOT):
            McpSoServerModel.model_validate(record)


class TestTheRun:
    def test_one_request_one_file(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        calls = _serve(monkeypatch, _response(_page()))

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"mcpso_top_servers": 3}
        assert [call["url"] for call in calls] == [URL]
        assert calls[0]["headers"]["User-Agent"] == SCRAPER_BRANDED_USER_AGENT
        assert sorted(path.name for path in tmp_path.iterdir()) == ["mcpso_top_servers_20261201_060000.json", "mcpso_top_servers_latest.json"]

    def test_a_refusal_keeps_the_previous_file_and_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, _response(CHALLENGE, 403, {"cf-mitigated": "challenge"}))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 1 and _tree(tmp_path) == before  # a challenge is not retried, and no snapshot of nothing
        assert "Cloudflare challenge" in caplog.text and "mcpso_top_servers_latest.json is left as it was" in caplog.text

    def test_a_network_error_is_retried_four_times_and_then_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, requests.ConnectionError("name or service not known"))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 4 and _tree(tmp_path) == before  # one attempt and three retries

    @pytest.mark.parametrize("page", [EMPTY_LIST, "<html><body><h1>Rankings</h1></body></html>"], ids=["empty-list", "page-without-the-ranking"])
    def test_a_page_without_a_server_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, page: str):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, _response(page))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 1 and _tree(tmp_path) == before

    def test_a_second_run_keeps_the_first_sighting(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        _serve(monkeypatch, _response(_page()))
        etl.run(now=SNAPSHOT, output_dir=tmp_path)
        later = SNAPSHOT.replace(hour=9)

        etl.run(now=later, output_dir=tmp_path)

        records = json.loads((tmp_path / "mcpso_top_servers_latest.json").read_text(encoding="utf-8"))
        assert [record["first_seen"] for record in records] == [SNAPSHOT_TEXT] * 3 and records[0]["snapshot_at"] == "2026-12-01T09:00:00Z"

    def test_main_runs_the_ranking(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        real = etl.run
        monkeypatch.setattr(etl, "run", lambda *args, **kwargs: real(*args, output_dir=str(tmp_path), **kwargs))
        _serve(monkeypatch, _response(_page()))

        etl.main()

        assert (tmp_path / f"{STEM}_latest.json").exists()

    def test_main_fails_when_nothing_was_read_and_keeps_the_previous_file(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        real = etl.run
        monkeypatch.setattr(etl, "run", lambda *args, **kwargs: real(*args, output_dir=str(tmp_path), **kwargs))
        _serve(monkeypatch, _response("", 429))

        with caplog.at_level("ERROR", logger=etl.logger.name), pytest.raises(RuntimeError) as failed:
            etl.main()

        assert str(failed.value) == READ_NOTHING
        assert f"mcp.so ETL failed: RuntimeError: {READ_NOTHING}" in caplog.text
        assert _tree(tmp_path) == before
