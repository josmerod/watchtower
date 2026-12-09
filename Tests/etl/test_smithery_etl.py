"""Tests for the Smithery ETL (T-141).

Fixture-based: nothing touches the network. ``Tests/etl/fixtures/smithery_servers.json`` is the answer of the
Smithery registry to one page of 100 servers, captured on 2026-12-01 and cut to its first five servers; the
registry answers its own ranking (verified servers first), which is not the order of the use counts.

A run whose ranking could not be read, or that holds no server, ends with a ``RuntimeError`` and writes nothing:
the previous file stays, as after a refusal. The helper that ends such a run is tested in ``test_skills_mcp_common.py``.
"""

import json
from datetime import timedelta
from pathlib import Path

import pytest
import requests

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.skills_mcp import smithery_etl as etl
from src.models.skills_mcp import SmitheryServerModel
from Tests.etl.skills_mcp_support import SNAPSHOT, SNAPSHOT_STAMP, SNAPSHOT_TEXT, fixture_text, isolated_project_root, json_response, no_network, no_polite_wait, retry_without_waiting
from Tests.etl.skills_mcp_support import response as _response
from Tests.etl.skills_mcp_support import serve as _serve

STEM = "smithery_servers"
URL = "https://registry.smithery.ai/servers?page=1&pageSize=100"
READ_NOTHING = f"Smithery ETL read nothing: no record from {STEM}; nothing was saved and the previous file is kept"


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, by name and byte for byte."""
    return {path.name: path.read_bytes() for path in folder.iterdir()}

# The servers of the fixture in the registry's own order: (qualified name, use count).
REGISTRY_ORDER = [("brave", 87579), ("gmail", 57738), ("onesignal/onesignal", 22491), ("theagenttimes/news", 43392), ("subwayinfo", 16873)]


def _document() -> str:
    return fixture_text("smithery_servers.json")


def _entries() -> list[dict]:
    return etl.parse_registry(_document())


def _records() -> list[dict]:
    return etl.build_records(_entries(), snapshot_at=SNAPSHOT)


class TestTheDocument:
    def test_the_servers_by_use_count_which_is_not_the_order_the_registry_answers(self):
        entries = _entries()

        assert [(entry["qualifiedName"], entry["useCount"]) for entry in entries] == [("brave", 87579), ("gmail", 57738), ("theagenttimes/news", 43392), ("onesignal/onesignal", 22491), ("subwayinfo", 16873)]
        assert [(entry["qualifiedName"], entry["registryRank"]) for entry in entries] == [("brave", 1), ("gmail", 2), ("theagenttimes/news", 4), ("onesignal/onesignal", 3), ("subwayinfo", 5)]

    def test_what_the_source_says_is_kept_as_it_writes_it(self):
        brave = _entries()[0]

        assert brave["displayName"] == "Brave Search" and brave["verified"] is True and brave["bySmithery"] is True
        assert brave["description"].startswith("Search the web with Brave's independent index")
        assert brave["createdAt"] == "2025-09-05T18:07:47.018Z" and brave["homepage"] == "https://brave.com/search/api/"

    def test_a_server_without_a_name_is_left_out_and_one_listed_twice_is_kept_once(self, caplog):
        document = json.loads(_document())
        good = document["servers"][0]
        document["servers"] = [good, {"displayName": "No name"}, "a string", None, {**good, "useCount": 1}, good]

        with caplog.at_level("WARNING", logger=etl.logger.name):
            entries = etl.parse_registry(json.dumps(document))

        assert [entry["qualifiedName"] for entry in entries] == ["brave"]
        assert "3 smithery servers without a usable name were left out" in caplog.text

    def test_a_use_count_that_is_not_a_number_ranks_last_and_keeps_the_registry_order(self):
        document = json.loads(_document())
        for server, count in zip(document["servers"], ["many", None, True, 5, 5], strict=False):
            server["useCount"] = count

        entries = etl.parse_registry(json.dumps(document))

        assert [entry["qualifiedName"] for entry in entries] == ["theagenttimes/news", "subwayinfo", "brave", "gmail", "onesignal/onesignal"]

    def test_a_document_that_is_not_the_registry_answer(self):
        assert etl.parse_registry(json.dumps({"servers": "not a list"})) == []
        assert etl.parse_registry(json.dumps([])) == []
        assert etl.parse_registry(json.dumps({"servers": []})) == []
        with pytest.raises(ValueError):
            etl.parse_registry("<html><h1>Moved</h1></html>")  # the run loop treats it as no ranking


class TestTheRecords:
    def test_a_complete_record(self):
        record = _records()[0]

        assert record == {
            "source": "Smithery",
            "title": "Brave Search",
            "url": "https://brave.com/search/api/",  # the homepage the registry gives, not a page of smithery.ai
            "author": "",
            "description": "Search the web with Brave's independent index — web, news, images, and videos. Bring your own subscription token from the [Brave Search API dashboard](https://api-dashboard.search.brave.com).",
            "platform": "Smithery",
            "rank": 1,
            "snapshot_at": SNAPSHOT_TEXT,
            "first_seen": SNAPSHOT_TEXT,
            "qualified_name": "brave",
            "use_count": 87579,
            "registry_rank": 1,
            "verified": True,
            "by_smithery": True,
            "homepage": "https://brave.com/search/api/",
            "registered_at": "2025-09-05T18:07:47.018000Z",  # to the millisecond, as the registry dates it
        }

    def test_the_rank_is_by_use_count_and_the_registry_rank_is_kept(self):
        news = _records()[2]

        assert (news["title"], news["rank"], news["registry_rank"], news["use_count"], news["author"], news["verified"], news["by_smithery"]) == ("Agent News", 3, 4, 43392, "theagenttimes", True, False)
        assert [record["rank"] for record in _records()] == [1, 2, 3, 4, 5]

    def test_a_server_without_an_external_homepage_links_to_its_registry_document(self):
        gmail, news = _records()[1], _records()[2]

        assert gmail["url"] == "https://registry.smithery.ai/servers/gmail"
        assert gmail["homepage"] == ""  # the registry names its own page as the homepage: nothing external to show
        assert (news["url"], news["homepage"]) == ("https://theagenttimes.com", "https://theagenttimes.com")

    def test_a_homepage_on_the_site_itself_is_not_an_external_one(self):
        entries = _entries()
        entries[0] = {**entries[0], "homepage": "https://www.smithery.ai/servers/brave"}

        (record,) = etl.build_records(entries[:1], snapshot_at=SNAPSHOT)

        assert (record["url"], record["homepage"]) == ("https://registry.smithery.ai/servers/brave", "")

    def test_a_display_name_that_is_missing_falls_back_to_the_qualified_name(self):
        entries = _entries()
        del entries[0]["displayName"]

        (record,) = etl.build_records(entries[:1], snapshot_at=SNAPSHOT)

        assert record["title"] == "brave"

    def test_every_record_follows_the_model(self):
        for record in _records():
            SmitheryServerModel.model_validate(record)

    def test_first_seen_comes_from_the_previous_file(self):
        older = SNAPSHOT - timedelta(days=5)
        records = etl.build_records(_entries(), snapshot_at=SNAPSHOT, first_seen={"https://subwayinfo.nyc": older, "https://registry.smithery.ai/servers/gmail": older})

        assert records[-1]["first_seen"] == older.isoformat().replace("+00:00", "Z") and records[1]["first_seen"] == "2026-11-26T06:00:00Z" and records[0]["first_seen"] == SNAPSHOT_TEXT


class TestTheRun:
    def test_one_request_asking_for_json_and_one_file(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_polite_wait):
        calls = _serve(monkeypatch, json_response(json.loads(_document())))

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {STEM: 5}
        assert len(calls) == 1 and calls[0]["url"] == URL
        assert calls[0]["headers"] == {"User-Agent": SCRAPER_BRANDED_USER_AGENT, "Accept": "application/json"}
        assert no_polite_wait == []  # one request: no pause
        assert sorted(path.name for path in tmp_path.iterdir()) == [f"smithery_servers_{SNAPSHOT_STAMP}.json", f"{STEM}_latest.json"]
        saved = json.loads((tmp_path / f"{STEM}_latest.json").read_text(encoding="utf-8"))
        assert [record["title"] for record in saved] == ["Brave Search", "Gmail", "Agent News", "OneSignal", "SubwayInfo NYC"]

    def test_a_refusal_leaves_the_previous_file_and_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, _response("", 429))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 1 and _tree(tmp_path) == before  # a refusal is not retried, and no snapshot of nothing

    def test_a_network_error_is_retried_four_times_and_then_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, requests.ConnectionError("name or service not known"))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 4 and _tree(tmp_path) == before  # one attempt and three retries

    def test_a_cloudflare_challenge_on_a_server_error_is_asked_once_and_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        """A challenge answered with a 5xx is a refusal, recognised before the status is raised: asked once and never retried.

        It used to be asked four times, as any server error: three more waits for the same interstitial.
        """
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, _response("<html><title>Just a moment</title></html>", 503, {"cf-mitigated": "challenge"}))

        with caplog.at_level("WARNING", logger=etl.logger.name), pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 1 and _tree(tmp_path) == before  # one attempt: the challenge will not lift, and no snapshot of nothing
        assert "Smithery did not answer the ranking (HTTP 503, Cloudflare challenge); not retrying this run" in caplog.text

    @pytest.mark.parametrize("servers", [[], [{"displayName": "No name"}]], ids=["no-server", "no-usable-server"])
    def test_a_registry_without_a_server_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, servers: list[dict]):
        document = json.loads(_document())
        document["servers"] = servers  # a well-formed answer with no server, or none with a name
        previous = tmp_path / f"{STEM}_latest.json"
        previous.write_text('[{"title": "the old file"}]', encoding="utf-8")
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, json_response(document))

        with pytest.raises(RuntimeError) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == READ_NOTHING
        assert len(calls) == 1 and _tree(tmp_path) == before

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
        assert f"Smithery ETL failed: RuntimeError: {READ_NOTHING}" in caplog.text
        assert _tree(tmp_path) == before
