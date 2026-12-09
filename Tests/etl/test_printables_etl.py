"""Tests for the Printables ETL (T-152).

All tests are fixture-based: nothing here touches the network (a real
``requests.post`` fails the test). The two answers under
``Tests/etl/fixtures/`` are what ``api.printables.com/graphql/`` gave an
anonymous client on 2026-12-01 for the ``popular`` and the ``latest``
ordering of ``searchPrints2``, with the query the ETL sends, trimmed to the
first six models each: every kept model is the API's own.
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import requests

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.previous_file import ENDS_HERE
from src.etl.stl import common
from src.etl.stl import printables_etl as etl
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError

FIXTURES_DIR = Path(__file__).parent / "fixtures"
LISTINGS = ("popular", "newest")
# The ordering of the API's ``SearchChoicesEnum`` each listing is read with.
ORDERINGS = {"popular": "popular", "newest": "latest"}
# The source key of each listing in ``KNOWLEDGE_SOURCES_CONFIG`` and ``SOURCE_FILES``.
SOURCE_KEYS = {"popular": "printables_popular", "newest": "printables_newest"}
SNAPSHOT = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
SNAPSHOT_TEXT = "2026-12-01T06:00:00Z"

# The models of the fixtures: (rank, id) in the site's order.
MODELS = {
    "popular": [(1, "152592"), (2, "3161"), (3, "981111"), (4, "258431"), (5, "122894"), (6, "593185")],
    "newest": [(1, "1936892"), (2, "1936890"), (3, "1936887"), (4, "1936888"), (5, "1936886"), (6, "1936884")],
}
HONEYCOMB = "https://www.printables.com/model/152592-honeycomb-storage-wall"


def _payload(listing: str) -> dict[str, Any]:
    with open(FIXTURES_DIR / f"printables_{ORDERINGS[listing]}.json", encoding="utf-8") as f:
        return json.load(f)


def _items(listing: str = "popular") -> list[dict[str, Any]]:
    return etl.parse_printables_listing(_payload(listing))


def _response(body: Any = "", status: int = 200, headers: dict[str, str] | None = None) -> Mock:
    """A fake ``requests.Response`` carrying a JSON document (or whatever ``body`` is)."""
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    response = Mock()
    response.status_code = status
    response.content = text.encode("utf-8")
    response.text = text
    response.headers = headers or {}
    response.json.side_effect = lambda: json.loads(text)
    if status >= 500:
        response.raise_for_status.side_effect = requests.HTTPError(f"{status} Server Error")
    else:
        response.raise_for_status.return_value = None
    return response


def _serve(monkeypatch: pytest.MonkeyPatch, *answers: Mock | Exception) -> list[dict[str, Any]]:
    """Make ``requests.post`` answer with ``answers`` in order (the last one repeats); returns the calls."""

    def fake_post(url: str, **kwargs: Any) -> Mock:
        calls.append({"url": url, **kwargs})
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(requests, "post", fake_post)
    return calls


def _serve_listings(monkeypatch: pytest.MonkeyPatch, *listings: str) -> list[dict[str, Any]]:
    """Serve the fixture answers of ``listings`` in order, then repeat the last one."""
    return _serve(monkeypatch, *(_response(_payload(listing)) for listing in listings))


def _latest(tmp_path: Path, listing: str) -> Path:
    return tmp_path / f"printables_{listing}_latest.json"


READ_NOTHING = "Printables ETL read nothing: "
CUT = b'[{"url": "https://www.printables.com/model/1-kept", "first_seen": "2026-11-3'  # cut where a run died while writing: not JSON
HOW_IT_IS_READ = "The file of the run before (printables_newest_latest.json) could not be read whole (JSONDecodeError: "  # the line of the day, without what the decoder says
OLD_FILE = '[{"url": "https://www.printables.com/model/0-kept", "first_seen": "2026-11-30T06:00:00Z"}]'  # what a previous ``_latest`` file holds: records, as the ETL writes them


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, with its bytes."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def _previous_listings(folder: Path) -> None:
    """A previous ``_latest`` file per listing, as a run that read nothing must leave them: records, as the ETL writes them."""
    folder.mkdir(parents=True, exist_ok=True)
    for listing in LISTINGS:
        _latest(folder, listing).write_text(OLD_FILE, encoding="utf-8")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The Printables ETL tests never touch the network")

    monkeypatch.setattr(requests, "post", refused)
    monkeypatch.setattr(requests, "get", refused)


@pytest.fixture(autouse=True)
def _retry_without_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(etl._post.retry, "sleep", lambda seconds: None)


@pytest.fixture(autouse=True)
def _no_polite_wait(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the pauses between two requests instead of waiting them out."""
    sleeps: list[float] = []
    monkeypatch.setattr(etl.time, "sleep", sleeps.append)
    return sleeps


class TestParseListing:
    """The answer of the API: the models of one listing, in the site's order."""

    @pytest.mark.parametrize("listing", LISTINGS)
    def test_reads_the_models_in_the_order_of_the_site(self, listing: str):
        assert [(rank, item["id"]) for rank, item in enumerate(_items(listing), 1)] == MODELS[listing]

    def test_a_model_is_the_api_s_own(self):
        first = _items("popular")[0]

        assert first["name"] == "Honeycomb storage wall"
        assert first["likesCount"] == 62892 and first["downloadCount"] == 287671 and first["makesCount"] == 2548 and first["remixCount"] == 3174 and first["collectionsCount"] == 31068
        assert first["user"] == {"handle": "RostaP", "publicUsername": "RostaP"}
        assert first["license"] == {"name": "Creative Commons — Attribution  — Noncommercial"}
        assert [tag["name"] for tag in first["tags"]] == ["organizer", "wall", "hooks", "storrage"]

    def test_a_model_twice_on_a_listing_is_kept_once(self):
        items = _items("popular")

        assert [item["id"] for item in etl.parse_printables_listing({"data": {"searchPrints2": {"items": items + items[:2]}}})] == [item["id"] for item in items]

    def test_a_model_without_a_usable_id_or_name_is_left_out(self, caplog: pytest.LogCaptureFixture):
        items = _items("popular")
        items[1]["id"] = ""
        items[2]["name"] = None
        items.append("not a model")

        with caplog.at_level(logging.WARNING):
            kept = etl.parse_printables_listing({"data": {"searchPrints2": {"items": items}}})

        assert [item["id"] for item in kept] == ["152592", "258431", "122894", "593185"]
        assert any("3" in record.message and "without a usable" in record.message for record in caplog.records)

    @pytest.mark.parametrize("payload", [{}, {"data": None}, {"data": {"searchPrints2": None}}, {"data": {"searchPrints2": {"items": None}}}, {"data": {"searchPrints2": {"items": []}}}, "not a document", None])
    def test_an_answer_without_models_gives_nothing(self, payload: Any):
        assert etl.parse_printables_listing(payload) == []


class TestNormalize:
    """A model of the API as the shared module stores it."""

    def test_the_first_model_of_the_popular_listing(self):
        (item,) = etl.normalize_printables(_items("popular")[:1])

        assert item == {
            "rank": 1,
            "title": "Honeycomb storage wall",
            "url": HONEYCOMB,
            "summary": "Wall for attaching hooks and holders for your tools. You will create the wall according to your own idea.",
            "author": "RostaP",
            "author_handle": "RostaP",
            "likes_count": 62892,
            "downloads_count": 287671,
            "makes_count": 2548,
            "remixes_count": 3174,
            "collections_count": 31068,
            "license": "Creative Commons — Attribution  — Noncommercial",
            "tags": ["organizer", "wall", "hooks", "storrage"],
            "model_published_at": datetime(2023, 8, 12, 17, 12, 11, 88131, tzinfo=timezone.utc),
            "model_id": "152592",
            "nsfw": False,
        }

    def test_the_ranks_are_the_positions_on_the_listing(self):
        assert [item["rank"] for item in etl.normalize_printables(_items("newest"))] == [1, 2, 3, 4, 5, 6]

    def test_the_summary_is_one_paragraph(self):
        items = etl.normalize_printables(_items("popular"))

        assert items[1]["summary"] == "Author: CreativeTools 3DBenchy is a 3D model specifically designed for testing and benchmarking 3D printers."

    def test_the_author_is_the_display_name_and_falls_back_to_the_handle(self):
        items = _items("popular")
        (first, second, *_) = etl.normalize_printables(items[:2])

        assert (first["author"], first["author_handle"]) == ("RostaP", "RostaP")
        assert (second["author"], second["author_handle"]) == ("Prusa Research", "Prusa3D")
        items[1]["user"]["publicUsername"] = ""
        assert etl.normalize_printables(items[1:2])[0]["author"] == "Prusa3D"

    def test_what_the_api_leaves_out_stays_empty(self):
        item = _items("popular")[0]
        for key in ("summary", "likesCount", "downloadCount", "makesCount", "remixCount", "collectionsCount", "datePublished", "nsfw", "license", "tags", "user"):
            item.pop(key)

        (normalized,) = etl.normalize_printables([item])

        assert (normalized["summary"], normalized["likes_count"], normalized["downloads_count"], normalized["makes_count"], normalized["remixes_count"], normalized["collections_count"]) == ("", None, None, None, None, None)
        assert (normalized["license"], normalized["tags"], normalized["author"], normalized["author_handle"], normalized["model_published_at"], normalized["nsfw"]) == ("", [], "", "", None, None)

    def test_the_site_flag_is_read_as_it_is(self):
        items = _items("popular")
        items[0]["nsfw"] = True

        assert [item["nsfw"] for item in etl.normalize_printables(items[:2])] == [True, False]

    def test_a_long_summary_is_cut(self):
        items = _items("popular")
        items[0]["summary"] = "word " * 200

        (normalized,) = etl.normalize_printables(items[:1])

        assert common.SUMMARY_MAX_CHARS - 3 < len(normalized["summary"]) <= common.SUMMARY_MAX_CHARS and normalized["summary"].endswith("…")

    def test_a_date_the_api_misprints_leaves_no_publication_date(self):
        items = _items("popular")
        items[0]["datePublished"] = "yesterday"

        assert etl.normalize_printables(items[:1])[0]["model_published_at"] is None


class TestBuildRecords:
    def test_the_records_name_the_site_and_the_listing_and_are_dated_as_detected_now(self):
        records = etl.build_records(_items("newest"), "newest", snapshot_at=SNAPSHOT)

        assert [(record["rank"], record["model_id"]) for record in records] == MODELS["newest"]
        assert {(record["source"], record["site"], record["listing"], record["snapshot_at"], record["first_seen"]) for record in records} == {("Printables", "printables", "newest", SNAPSHOT_TEXT, SNAPSHOT_TEXT)}
        assert records[0]["url"] == "https://www.printables.com/model/1936892-streetwear-donald-duck"


class TestFetchListing:
    @pytest.mark.parametrize("listing", LISTINGS)
    def test_the_request(self, monkeypatch: pytest.MonkeyPatch, listing: str):
        calls = _serve_listings(monkeypatch, listing)

        assert len(etl.fetch_printables_listing(listing) or []) == 6
        (call,) = calls
        assert call["url"] == "https://api.printables.com/graphql/"
        assert call["headers"] == {"User-Agent": SCRAPER_BRANDED_USER_AGENT, "Accept": "application/json", "Content-Type": "application/json"}
        assert call["timeout"] == common.REQUEST_TIMEOUT_SECONDS
        assert call["json"] == {"operationName": "StlListing", "variables": {"limit": 24, "offset": 0, "ordering": ORDERINGS[listing]}, "query": etl.SEARCH_QUERY}

    def test_asks_for_no_key_and_no_cookie(self, monkeypatch: pytest.MonkeyPatch):
        calls = _serve_listings(monkeypatch, "popular")

        etl.fetch_printables_listing("popular")

        assert not {"cookies", "auth", "params"} & set(calls[0])

    @pytest.mark.parametrize(
        "answer",
        [
            _response("", 403, {"cf-mitigated": "challenge"}),
            _response("<html><head><title>Just a moment...</title></head></html>", 403),
            _response("", 429),
            _response("", 404),
            _response({"errors": [{"message": "Cannot query field 'x' on type 'PrintType'."}], "data": None}),
            _response("<html>not the API</html>"),
            _response({"data": {"searchPrints2": {"items": []}}}),
        ],
    )
    def test_a_refused_or_unusable_answer_gives_nothing_and_is_not_retried(self, monkeypatch: pytest.MonkeyPatch, answer: Mock):
        calls = _serve(monkeypatch, answer)

        assert etl.fetch_printables_listing("popular") is None
        assert len(calls) == 1

    def test_a_graphql_error_is_logged_with_its_message(self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
        _serve(monkeypatch, _response({"errors": [{"message": "Cannot query field 'x' on type 'PrintType'."}], "data": None}))

        with caplog.at_level(logging.WARNING):
            etl.fetch_printables_listing("popular")

        assert any("Cannot query field 'x'" in record.message for record in caplog.records)

    def test_a_server_error_is_retried_then_gives_up(self, monkeypatch: pytest.MonkeyPatch):
        calls = _serve(monkeypatch, _response("", 502))

        assert etl.fetch_printables_listing("popular") is None
        assert len(calls) == 4

    def test_a_server_error_that_heals_is_read(self, monkeypatch: pytest.MonkeyPatch):
        calls = _serve(monkeypatch, _response("", 503), _response(_payload("popular")))

        assert len(etl.fetch_printables_listing("popular") or []) == 6
        assert len(calls) == 2

    def test_a_network_error_after_the_retries_gives_nothing(self, monkeypatch: pytest.MonkeyPatch):
        calls = _serve(monkeypatch, requests.ConnectionError("name not resolved"))

        assert etl.fetch_printables_listing("popular") is None
        assert len(calls) == 4


class TestRun:
    def test_a_previous_file_that_cannot_be_read_ends_the_run_before_any_listing_is_asked(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
        """The first sightings are nowhere else once the files are written again: a run that cannot read one of them ends there, through the wrapper of
        ``main()``, asks nothing and writes nothing (T-496)."""
        calls = _serve_listings(monkeypatch, "popular", "newest")
        monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
        cut = tmp_path / "data" / "stl" / "printables_newest_latest.json"
        cut.parent.mkdir(parents=True)
        cut.write_bytes(CUT)
        before = _tree(tmp_path)

        with caplog.at_level(logging.WARNING, logger=common.logger.name), pytest.raises(ETLError) as caught:
            etl.main()

        reason = f"{HOW_IT_IS_READ}{_what_the_decoder_says(CUT.decode('utf-8'))}): {ENDS_HERE}"
        assert error_text(caught.value) == f"ETLError: {reason}"
        loud = [(record.levelno, record.name, record.getMessage()) for record in caplog.records if record.levelno >= logging.WARNING]
        assert loud == [(logging.ERROR, common.logger.name, reason), (logging.ERROR, etl.logger.name, f"Printables ETL failed: ETLError: {reason}")]
        assert calls == []
        assert _tree(tmp_path) == before

    def test_both_listings(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _no_polite_wait: list[float]):
        calls = _serve_listings(monkeypatch, "popular", "newest")

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"popular": 6, "newest": 6}
        assert [call["json"]["variables"]["ordering"] for call in calls] == ["popular", "latest"]
        assert _no_polite_wait == [common.REQUEST_DELAY_SECONDS]
        for listing in LISTINGS:
            records = json.loads(_latest(tmp_path, listing).read_text(encoding="utf-8"))
            assert [(record["rank"], record["model_id"]) for record in records] == MODELS[listing]
            assert {record["first_seen"] for record in records} == {SNAPSHOT_TEXT}
            assert (tmp_path / f"printables_{listing}_20261201_060000.json").exists()

    def test_the_default_folder_is_data_stl_of_the_project(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _serve_listings(monkeypatch, "popular", "newest")
        monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))

        etl.run(now=SNAPSHOT)

        assert _latest(tmp_path / "data" / "stl", "popular").exists() and _latest(tmp_path / "data" / "stl", "newest").exists()

    def test_first_seen_is_kept_from_the_previous_files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _serve_listings(monkeypatch, "popular", "newest")
        _latest(tmp_path, "popular").write_text(json.dumps([{"url": HONEYCOMB, "first_seen": "2026-11-30T06:00:00Z"}, {"url": "https://www.printables.com/model/1-gone", "first_seen": "2026-11-29T06:00:00Z"}]), encoding="utf-8")

        etl.run(now=SNAPSHOT, output_dir=tmp_path)

        records = json.loads(_latest(tmp_path, "popular").read_text(encoding="utf-8"))
        assert [record["first_seen"] for record in records] == ["2026-11-30T06:00:00Z"] + [SNAPSHOT_TEXT] * 5

    def test_a_refused_listing_leaves_its_file_as_it_was(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _serve(monkeypatch, _response(_payload("popular")), _response("", 403, {"cf-mitigated": "challenge"}))
        _latest(tmp_path, "newest").write_text(OLD_FILE, encoding="utf-8")

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"popular": 6, "newest": 0}
        assert _latest(tmp_path, "newest").read_text(encoding="utf-8") == OLD_FILE
        assert sorted(path.name for path in tmp_path.iterdir()) == ["printables_newest_latest.json", "printables_popular_20261201_060000.json", "printables_popular_latest.json"]

    def test_a_listing_with_nothing_left_after_the_blocklist_keeps_its_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        payload = _payload("popular")
        for item in payload["data"]["searchPrints2"]["items"]:
            item["nsfw"] = True
        _serve(monkeypatch, _response(payload), _response(_payload("newest")))
        _latest(tmp_path, "popular").write_text(OLD_FILE, encoding="utf-8")

        assert etl.run(now=SNAPSHOT, output_dir=tmp_path) == {"popular": 0, "newest": 6}
        assert _latest(tmp_path, "popular").read_text(encoding="utf-8") == OLD_FILE

    def test_a_refusal_on_every_listing_fails_the_run_and_keeps_the_previous_files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
        """Every listing refused: nothing is written, the files stay as they were, and the run ends with an error, not with exit 0."""
        calls = _serve(monkeypatch, _response("", 403, {"cf-mitigated": "challenge"}))
        _previous_listings(tmp_path)
        before = _tree(tmp_path)

        with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(RuntimeError, match=READ_NOTHING) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == "Printables ETL read nothing: none of the 2 listings asked (most popular, newest) gave a model; nothing was saved and the previous file is kept"
        assert len(calls) == 2  # one request per listing: a refusal is not retried
        assert "Printables did not answer the most popular listing (HTTP 403, Cloudflare challenge); not retrying this run" in caplog.text
        assert _tree(tmp_path) == before

    def test_a_network_error_on_every_listing_fails_the_run_without_writing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        calls = _serve(monkeypatch, requests.ConnectionError("name not resolved"))
        _previous_listings(tmp_path)
        before = _tree(tmp_path)

        with pytest.raises(RuntimeError, match=READ_NOTHING):
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert len(calls) == 4 * len(LISTINGS)  # every listing is tried four times, none is answered
        assert _tree(tmp_path) == before

    def test_an_answer_without_models_on_every_listing_fails_the_run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
        """The API answered both listings, and neither carried a model: nothing was read, and the run says so."""
        calls = _serve(monkeypatch, _response({"data": {"searchPrints2": {"items": []}}}))
        _previous_listings(tmp_path)
        before = _tree(tmp_path)

        with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(RuntimeError, match=READ_NOTHING):
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert len(calls) == 2  # a well-formed answer is not retried
        assert "The Printables most popular listing carries no model: the API changed or is blocked" in caplog.text
        assert _tree(tmp_path) == before

    def test_listings_that_only_hold_excluded_models_were_read_and_end_the_run_as_usual(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """The site answered both listings: the blocklist, not a dead source, left nothing to store."""
        payload = _payload("popular")
        for item in payload["data"]["searchPrints2"]["items"]:
            item["nsfw"] = True
        _serve(monkeypatch, _response(payload))

        assert etl.run(now=SNAPSHOT, output_dir=tmp_path) == {"popular": 0, "newest": 0}
        assert list(tmp_path.iterdir()) == []

    def test_the_latest_path_of_a_listing(self, tmp_path: Path):
        assert etl.latest_path(tmp_path, "newest") == tmp_path / "printables_newest_latest.json"

    def test_main_runs_the_etl(self, monkeypatch: pytest.MonkeyPatch):
        runs = []
        monkeypatch.setattr(etl, "run", lambda **kwargs: runs.append(kwargs))

        etl.main()

        assert runs == [{}]

    def test_main_does_not_swallow_an_unexpected_error(self, monkeypatch: pytest.MonkeyPatch):
        def broken(**kwargs: Any) -> None:
            raise RuntimeError("disk full")

        monkeypatch.setattr(etl, "run", broken)
        with pytest.raises(RuntimeError, match="disk full"):
            etl.main()

    def test_main_fails_when_nothing_was_read_and_keeps_the_previous_files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
        _serve(monkeypatch, _response("", 429))
        _previous_listings(tmp_path / "data" / "stl")
        before = _tree(tmp_path)

        with pytest.raises(RuntimeError, match=READ_NOTHING):
            etl.main()

        assert _tree(tmp_path) == before


class TestWiring:
    """What production needs so the listings run, are read and do not go stale unseen."""

    def test_the_orchestrator_runs_the_etl_once(self):
        import run_all_etl_orchestrator as orchestrator

        assert orchestrator.ETL_SCRIPTS.count("src/etl/stl/printables_etl.py") == 1

    def test_the_dashboard_reads_the_files_the_etl_writes(self):
        from src.services.data_loader import KNOWLEDGE_SOURCES_CONFIG

        assert etl.FETCH_LISTINGS == LISTINGS
        for listing, key in SOURCE_KEYS.items():
            source = KNOWLEDGE_SOURCES_CONFIG[key]
            assert source["name"].startswith("Printables")
            assert etl.latest_path(Path(source["path"]).parent, listing) == Path(source["path"])

    def test_the_freshness_watcher_dates_each_file_by_its_snapshot(self, tmp_path: Path):
        from src.watchers.data_freshness_watcher import SOURCE_FILES, newest_item_epoch

        entries = {source["key"]: source for source in SOURCE_FILES if source["key"].startswith("printables_")}

        assert set(entries) == set(SOURCE_KEYS.values())
        for listing, key in SOURCE_KEYS.items():
            entry = entries[key]
            assert entry["path"] == f"stl/printables_{listing}_latest.json"
            # The daily rule: the ETL rewrites each file on a cycle, so a day without a snapshot is news.
            assert (entry["warn_hours"], entry["critical_hours"]) == (26, 168)
            assert entry["content_date"] == "snapshot_at"
            stored = tmp_path / entry["path"]
            stored.parent.mkdir(parents=True, exist_ok=True)
            stored.write_text(json.dumps(common.build_records(etl.normalize_printables(_items(listing)), "printables", listing, snapshot_at=SNAPSHOT)), encoding="utf-8")

            assert newest_item_epoch(stored, entry["content_date"]) == SNAPSHOT.timestamp()

    def test_the_api_lists_the_sources(self):
        from fastapi.testclient import TestClient

        from src.api.main import app

        response = TestClient(app).get("/api/v1/sources")

        assert response.status_code == 200
        garden = response.json()["knowledge_garden"]
        assert (garden["printables_popular"], garden["printables_newest"]) == ("Printables (populares)", "Printables (nuevos)")
