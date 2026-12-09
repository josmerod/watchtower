"""Tests of the shared pieces of the Skills & MCPs ETLs (T-141): the polite GET, the refusal rule, the files, the run loop and the end of a run.

No network: a real ``requests.get`` fails the test, and the answers are fakes. Files live under tmp_path.
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import requests
import tenacity

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.previous_file import ENDS_HERE
from src.etl.skills_mcp import common
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.models.skills_mcp import RankedItemModel
from src.utils.retry import with_retry
from Tests.etl.skills_mcp_support import SNAPSHOT
from Tests.etl.skills_mcp_support import isolated_project_root as _isolated_project_root
from Tests.etl.skills_mcp_support import no_network as _no_network
from Tests.etl.skills_mcp_support import no_polite_wait as _no_polite_wait
from Tests.etl.skills_mcp_support import response as _response
from Tests.etl.skills_mcp_support import retry_without_waiting as _retry_without_waiting
from Tests.etl.skills_mcp_support import serve as _serve

URL_A, URL_B = "https://example.test/a", "https://example.test/b"
CUT = b'[{"title": "Kept from the run bef'  # cut where a run died while writing: not JSON
HOW_IT_IS_READ = "The file of the run before (toy_a_latest.json) could not be read whole (JSONDecodeError: "  # the line of the day, without what the decoder says
OLD_FILE = json.dumps([{"title": "the old file"}])  # what a previous ``_latest`` file holds: records, as the ETL writes them


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, with its bytes."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


class ToyModel(RankedItemModel):
    """A ranking's record with one field the source may leave empty."""

    installs: int | None = None


def _toy(stem: str, url: str, items: list[dict[str, Any]] | None = None) -> common.Ranking:
    """A ranking whose answer is a JSON list of ``{"title", "url", "installs"}`` (``items`` by default)."""
    return common.Ranking(
        stem=stem,
        label=stem.replace("_", " "),
        url=url,
        parse=json.loads,
        build=lambda entries, snapshot_at, first_seen: [
            ToyModel(
                source="Toy", title=entry["title"], url=entry["url"], installs=entry.get("installs"), rank=index + 1, snapshot_at=snapshot_at, first_seen=first_seen.get(entry["url"]) or snapshot_at
            ).model_dump(mode="json")
            for index, entry in enumerate(entries)
        ],
        model=ToyModel,
    )


ITEMS_A = [{"title": "First", "url": "https://example.test/items/1", "installs": 50}, {"title": "Second", "url": "https://example.test/items/2"}]
ITEMS_B = [{"title": "Third", "url": "https://example.test/items/3", "installs": 5}]


class TestTheRequest:
    def test_it_says_what_it_is_and_asks_for(self, monkeypatch: pytest.MonkeyPatch):
        calls = _serve(monkeypatch, _response("[]"))

        common.http_get(URL_A, accept="application/json")

        assert calls == [{"url": URL_A, "headers": {"User-Agent": SCRAPER_BRANDED_USER_AGENT, "Accept": "application/json"}, "timeout": common.REQUEST_TIMEOUT_SECONDS}]
        assert "Watchtower" in SCRAPER_BRANDED_USER_AGENT and "Mozilla" in SCRAPER_BRANDED_USER_AGENT

    def test_a_server_error_is_retried_four_times_and_then_raised(self, monkeypatch: pytest.MonkeyPatch):
        calls = _serve(monkeypatch, _response("", 503))

        with pytest.raises(requests.HTTPError):
            common.http_get(URL_A)

        assert len(calls) == 4

    @pytest.mark.parametrize("status", [403, 429, 500, 503])
    def test_the_error_a_fake_raises_carries_its_answer(self, status):
        """``raise_for_status()`` of a fake raises like the real one for every error status, and the error carries the answer.

        The shared retry policy reads the status on that answer to tell a refusal from a server error; an error raised
        without one counts as a failure without a status and is asked again (T-395).
        """
        answer = _response("", status)

        with pytest.raises(requests.HTTPError) as raised:
            answer.raise_for_status()

        assert raised.value.response is answer

    def test_a_refusal_raised_is_asked_once_and_a_server_error_four_times(self, monkeypatch: pytest.MonkeyPatch):
        """A client that raises on an error status, under the shared retry policy, as these ETLs are wrapped (``with_retry``).

        A 403 asked four times is what a fake whose error carries no answer used to make of a refusal (T-395).
        """

        @with_retry
        def client(url):
            answer = requests.get(url, timeout=5)
            answer.raise_for_status()
            return answer

        monkeypatch.setattr(client.retry, "wait", tenacity.wait_none())  # the shared policy waits between attempts; not here
        for status, asked in ((403, 1), (503, 4)):
            calls = _serve(monkeypatch, _response("", status))

            with pytest.raises(requests.HTTPError):
                client(URL_A)

            assert (status, len(calls)) == (status, asked)

    def test_a_refusal_is_returned_as_it_is_without_a_retry(self, monkeypatch: pytest.MonkeyPatch):
        for status in (403, 429, 404):
            calls = _serve(monkeypatch, _response("", status))

            assert common.http_get(URL_A).status_code == status
            assert len(calls) == 1

    def test_a_challenge_answered_with_a_server_error_is_returned_as_it_is_too(self, monkeypatch: pytest.MonkeyPatch):
        """Cloudflare serves its interstitial with a 503 at times: that is a refusal, not a server hiccup, so the request is not left to the retry."""
        for answer in (_response("", 503, {"cf-mitigated": "challenge"}), _response("<html><head><title>Just a moment...</title></head></html>", 503)):
            calls = _serve(monkeypatch, answer)

            assert common.http_get(URL_A) is answer
            assert len(calls) == 1

    def test_the_pause_between_two_rankings(self):
        assert common.REQUEST_DELAY_SECONDS == 1.0


class TestTheRefusalRule:
    @pytest.mark.parametrize(
        ("response", "reason"),
        [
            (_response("[]"), None),
            (_response("", 429), "HTTP 429, rate limited"),
            (_response("", 403), "HTTP 403"),
            (_response("", 404), "HTTP 404"),
            (_response("", 500), "HTTP 500"),
            (_response("", 200, {"cf-mitigated": "challenge"}), "HTTP 200, Cloudflare challenge"),
            (_response("<html><head><title>Just a moment...</title></head></html>", 403), "HTTP 403, Cloudflare challenge"),
        ],
        ids=["200", "429", "403", "404", "500", "challenge-header", "challenge-title"],
    )
    def test_why_an_answer_is_not_the_document_asked_for(self, response, reason):
        assert common.blocked_reason(response) == reason

    def test_fetch_gives_the_body_of_an_answer_that_may_be_the_document(self, monkeypatch: pytest.MonkeyPatch):
        _serve(monkeypatch, _response('[{"a": 1}]', 200, {"content-type": "application/json"}))

        assert common.fetch(URL_A, source="example.test") == '[{"a": 1}]'

    def test_fetch_gives_nothing_for_a_refusal_and_says_why(self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
        _serve(monkeypatch, _response("", 429, {"content-type": "text/html"}))

        with caplog.at_level(logging.WARNING, logger=common.logger.name):
            assert common.fetch(URL_A, source="example.test") is None

        assert "example.test did not answer the ranking (HTTP 429, rate limited); not retrying this run" in caplog.text

    def test_fetch_gives_nothing_when_the_source_cannot_be_reached(self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
        _serve(monkeypatch, requests.ConnectionError("name or service not known"))

        with caplog.at_level(logging.WARNING, logger=common.logger.name):
            assert common.fetch(URL_A, source="example.test") is None

        assert "Could not fetch the example.test ranking: ConnectionError" in caplog.text  # the source and the type of the error: the message quotes the address, and is not said (T-410)
        assert "name or service not known" not in caplog.text

    @pytest.mark.parametrize(
        ("answer", "attempts", "line"),
        [
            (_response("", 503), 4, "Could not fetch"),  # a server error: the shared retry asks again, then gives up
            (_response("", 503, {"cf-mitigated": "challenge"}), 1, "example.test did not answer the ranking (HTTP 503, Cloudflare challenge); not retrying this run"),
            (_response("<html><head><title>Just a moment...</title></head></html>", 503), 1, "example.test did not answer the ranking (HTTP 503, Cloudflare challenge); not retrying this run"),
        ],
        ids=["server-error", "challenge-header", "challenge-title"],
    )
    def test_a_server_error_is_asked_again_unless_it_is_a_challenge(self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, answer, attempts: int, line: str):
        """A challenge is recognised before the status raises: it used to be asked four times, for the same page every time."""
        calls = _serve(monkeypatch, answer)

        with caplog.at_level(logging.WARNING, logger=common.logger.name):
            assert common.fetch(URL_A, source="example.test") is None

        assert len(calls) == attempts
        assert line in caplog.text


class TestTheValues:
    def test_an_integer_as_the_source_counts(self):
        assert common.int_or_none(12) == 12
        assert common.int_or_none("12") is None and common.int_or_none(True) is None and common.int_or_none(None) is None and common.int_or_none(1.5) is None

    def test_a_non_empty_string(self):
        assert common.text("  x ") == "x"
        assert common.text("") == "" and common.text(None) == "" and common.text(3) == ""

    def test_an_iso_date_of_the_source(self):
        assert common.datetime_or_none("2026-11-29T15:02:43Z") == datetime(2026, 11, 29, 15, 2, 43, tzinfo=timezone.utc)
        assert common.datetime_or_none("2026-11-30") == datetime(2026, 11, 30, tzinfo=timezone.utc)
        assert common.datetime_or_none("2026-11-30T10:00:00") == datetime(2026, 11, 30, 10, tzinfo=timezone.utc)  # a date without a zone is UTC
        assert common.datetime_or_none("yesterday") is None and common.datetime_or_none("") is None and common.datetime_or_none(20261130) is None

    def test_a_number_as_text_or_as_a_figure(self):
        assert common.float_or_none(96.3) == 96.3 and common.float_or_none("77.3") == 77.3 and common.float_or_none(2) == 2.0
        assert common.float_or_none("") is None and common.float_or_none("new") is None and common.float_or_none(None) is None and common.float_or_none(True) is None


class TestFirstSeen:
    def test_read_from_the_previous_files_keeping_the_oldest_sighting(self, tmp_path: Path):
        older = (SNAPSHOT - timedelta(days=3)).isoformat()
        newer = (SNAPSHOT - timedelta(days=1)).isoformat()
        (tmp_path / "a_latest.json").write_text(json.dumps([{"url": URL_A, "first_seen": older}, {"url": URL_B, "first_seen": older}]), encoding="utf-8")
        (tmp_path / "b_latest.json").write_text(json.dumps([{"url": URL_A, "first_seen": newer}]), encoding="utf-8")

        stamps = common.load_first_seen([tmp_path / "a_latest.json", tmp_path / "b_latest.json", tmp_path / "missing_latest.json"])

        assert stamps == {URL_A: SNAPSHOT - timedelta(days=3), URL_B: SNAPSHOT - timedelta(days=3)}

    def test_a_file_that_cannot_be_read_ends_the_reading_and_names_it(self, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        """The table of ``test_unreadable_previous_file.py`` proves the reading way by way: here that the line names the file, which is one among the rankings'."""
        odd = tmp_path / "object.json"
        odd.write_text(json.dumps({"items": []}), encoding="utf-8")

        with caplog.at_level(logging.WARNING, logger=common.logger.name), pytest.raises(ETLError) as caught:
            common.load_first_seen([odd])

        reason = "The file of the run before (object.json) could not be read whole (ValueError: the file holds no list of records): the run ends here and leaves the file as it is"
        assert error_text(caught.value) == f"ETLError: {reason}"
        assert [record.getMessage() for record in caplog.records] == [reason]

    def test_a_record_without_a_url_or_a_date_is_skipped(self, tmp_path: Path):
        (tmp_path / "x.json").write_text(json.dumps([{"first_seen": "2026-11-01T00:00:00Z"}, {"url": URL_A}, {"url": URL_B, "first_seen": "n/a"}]), encoding="utf-8")

        assert common.load_first_seen([tmp_path / "x.json"]) == {}

    def test_an_item_without_an_address_is_known_by_its_name(self, tmp_path: Path):
        older = (SNAPSHOT - timedelta(days=2)).isoformat()
        (tmp_path / "x.json").write_text(json.dumps([{"title": "Grill Me", "first_seen": older}, {"url": "", "title": "", "first_seen": older}]), encoding="utf-8")

        assert common.load_first_seen([tmp_path / "x.json"]) == {"#Grill Me": SNAPSHOT - timedelta(days=2)}


class TestTheKey:
    def test_the_address_of_the_item_or_its_name_when_it_has_none(self):
        assert common.first_seen_key(URL_A, "A title") == URL_A
        assert common.first_seen_key("", "Grill Me") == "#Grill Me"
        assert common.first_seen_key(None, "  Grill Me  ") == "#Grill Me"
        assert common.first_seen_key("", "") == "#"  # nothing to know it by: load_first_seen skips it


class TestSaveRecords:
    def test_a_snapshot_and_the_latest_copy_written_whole(self, tmp_path: Path):
        records = _toy("a", URL_A, ITEMS_A).build(ITEMS_A, snapshot_at=SNAPSHOT, first_seen={})

        latest = common.save_records(records, "toy_a", tmp_path, now=SNAPSHOT)

        assert latest == tmp_path / "toy_a_latest.json"
        assert sorted(path.name for path in tmp_path.iterdir()) == ["toy_a_20261201_060000.json", "toy_a_latest.json"]  # no temporary file left behind
        assert json.loads(latest.read_text(encoding="utf-8")) == records
        assert latest.read_text(encoding="utf-8") == (tmp_path / "toy_a_20261201_060000.json").read_text(encoding="utf-8")

    def test_the_latest_copy_replaces_the_previous_one(self, tmp_path: Path):
        (tmp_path / "toy_a_latest.json").write_text(OLD_FILE, encoding="utf-8")

        common.save_records([], "toy_a", tmp_path, now=SNAPSHOT)

        assert json.loads((tmp_path / "toy_a_latest.json").read_text(encoding="utf-8")) == []

    def test_the_folder_is_created(self, tmp_path: Path):
        latest = common.save_records([], "toy_a", tmp_path / "skills_mcp", now=SNAPSHOT)

        assert latest.exists()

    def test_how_many_records_leave_each_field_empty(self):
        records = _toy("a", URL_A).build(ITEMS_A, snapshot_at=SNAPSHOT, first_seen={})

        assert common.empty_field_counts(records, ToyModel) == {"author": 2, "description": 2, "platform": 2, "installs": 1}


class TestTheRunLoop:
    def test_two_rankings_two_requests_one_pause_and_a_file_each(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        calls = _serve(monkeypatch, _response(json.dumps(ITEMS_A)), _response(json.dumps(ITEMS_B)))
        rankings = (_toy("toy_a", URL_A), _toy("toy_b", URL_B))

        written = common.run_rankings(rankings, source="example.test", now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"toy_a": 2, "toy_b": 1}
        assert [call["url"] for call in calls] == [URL_A, URL_B]
        first = json.loads((tmp_path / "toy_a_latest.json").read_text(encoding="utf-8"))
        assert [record["title"] for record in first] == ["First", "Second"]
        assert first[0] == {
            "source": "Toy",
            "title": "First",
            "url": "https://example.test/items/1",
            "author": "",
            "description": "",
            "platform": "",
            "rank": 1,
            "snapshot_at": "2026-12-01T06:00:00Z",
            "first_seen": "2026-12-01T06:00:00Z",
            "installs": 50,
        }
        assert [record["installs"] for record in first] == [50, None]  # what the source leaves out stays empty

    def test_the_pause_between_two_requests(self, _no_polite_wait, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        _serve(monkeypatch, _response(json.dumps(ITEMS_A)), _response(json.dumps(ITEMS_B)))

        common.run_rankings((_toy("toy_a", URL_A), _toy("toy_b", URL_B)), source="example.test", now=SNAPSHOT, output_dir=tmp_path)

        assert _no_polite_wait == [common.REQUEST_DELAY_SECONDS]

    def test_an_item_keeps_its_first_sighting_and_a_new_one_is_dated_now(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        older = SNAPSHOT - timedelta(days=10)
        (tmp_path / "toy_a_latest.json").write_text(json.dumps([{"url": "https://example.test/items/1", "first_seen": older.isoformat()}]), encoding="utf-8")
        _serve(monkeypatch, _response(json.dumps(ITEMS_A)))

        common.run_rankings((_toy("toy_a", URL_A),), source="example.test", now=SNAPSHOT, output_dir=tmp_path)

        first_seen = [record["first_seen"] for record in json.loads((tmp_path / "toy_a_latest.json").read_text(encoding="utf-8"))]
        assert first_seen == ["2026-11-21T06:00:00Z", "2026-12-01T06:00:00Z"]

    def test_every_previous_file_is_read_before_the_first_one_is_rewritten(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        older = SNAPSHOT - timedelta(days=10)
        # Item 1 leaves ranking A for ranking B in this run: the sighting of the file about to go is what it keeps.
        (tmp_path / "toy_a_latest.json").write_text(json.dumps([{"url": "https://example.test/items/1", "first_seen": older.isoformat()}]), encoding="utf-8")
        _serve(monkeypatch, _response(json.dumps([ITEMS_A[1]])), _response(json.dumps([ITEMS_A[0]])))
        rankings = (_toy("toy_a", URL_A), _toy("toy_b", URL_B))

        common.run_rankings(rankings, source="example.test", now=SNAPSHOT, output_dir=tmp_path)

        (moved,) = json.loads((tmp_path / "toy_b_latest.json").read_text(encoding="utf-8"))
        assert moved["first_seen"] == "2026-11-21T06:00:00Z"

    def test_a_refusal_leaves_the_previous_file_as_it_was(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        previous = tmp_path / "toy_a_latest.json"
        previous.write_text(json.dumps([{"title": "the old file"}]), encoding="utf-8")
        before = previous.read_bytes()
        _serve(monkeypatch, _response("", 403))

        with caplog.at_level(logging.WARNING, logger=common.logger.name):
            written = common.run_rankings((_toy("toy_a", URL_A),), source="example.test", now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"toy_a": 0}
        assert previous.read_bytes() == before
        assert [path.name for path in tmp_path.iterdir()] == ["toy_a_latest.json"]  # no snapshot of nothing
        assert "example.test did not answer the ranking (HTTP 403); not retrying this run" in caplog.text
        assert "toy_a_latest.json is left as it was" in caplog.text

    def test_the_second_ranking_refused_leaves_the_first_written_and_its_own_file_alone(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        (tmp_path / "toy_b_latest.json").write_text(json.dumps([{"title": "the old file"}]), encoding="utf-8")
        _serve(monkeypatch, _response(json.dumps(ITEMS_A)), _response("", 429))

        written = common.run_rankings((_toy("toy_a", URL_A), _toy("toy_b", URL_B)), source="example.test", now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"toy_a": 2, "toy_b": 0}
        assert json.loads((tmp_path / "toy_a_latest.json").read_text(encoding="utf-8"))[0]["title"] == "First"
        assert json.loads((tmp_path / "toy_b_latest.json").read_text(encoding="utf-8")) == [{"title": "the old file"}]

    def test_an_unreachable_source_leaves_the_previous_file_alone(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        previous = tmp_path / "toy_a_latest.json"
        previous.write_text(OLD_FILE, encoding="utf-8")
        _serve(monkeypatch, requests.ConnectionError("down"))

        assert common.run_rankings((_toy("toy_a", URL_A),), source="example.test", now=SNAPSHOT, output_dir=tmp_path) == {"toy_a": 0}
        assert previous.read_text(encoding="utf-8") == OLD_FILE

    def test_a_challenge_served_with_a_server_error_leaves_the_previous_file_alone_and_fails_the_run(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        """The reading still fails loudly: the ranking counts as not read, so a run that meets only challenges ends as one that read nothing."""
        previous = tmp_path / "toy_a_latest.json"
        previous.write_text(OLD_FILE, encoding="utf-8")
        calls = _serve(monkeypatch, _response("", 503, {"cf-mitigated": "challenge"}))

        written = common.run_rankings((_toy("toy_a", URL_A),), source="example.test", now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"toy_a": 0}
        with pytest.raises(RuntimeError, match=r"example\.test ETL read nothing"):
            common.fail_if_nothing_read("example.test", written)
        assert previous.read_text(encoding="utf-8") == OLD_FILE
        assert [path.name for path in tmp_path.iterdir()] == ["toy_a_latest.json"]  # no snapshot of nothing
        assert len(calls) == 1

    def test_an_answer_that_carries_no_ranking_counts_as_a_refusal(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        previous = tmp_path / "toy_a_latest.json"
        previous.write_text(OLD_FILE, encoding="utf-8")
        _serve(monkeypatch, _response("<html><h1>Moved</h1></html>"))

        with caplog.at_level(logging.WARNING, logger=common.logger.name):
            assert common.run_rankings((_toy("toy_a", URL_A),), source="example.test", now=SNAPSHOT, output_dir=tmp_path) == {"toy_a": 0}

        assert "carries no usable list: the page changed or is blocked" in caplog.text
        assert previous.read_text(encoding="utf-8") == OLD_FILE

    def test_an_empty_ranking_is_not_a_usable_answer_either(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        (tmp_path / "toy_a_latest.json").write_text(OLD_FILE, encoding="utf-8")
        _serve(monkeypatch, _response("[]"))

        assert common.run_rankings((_toy("toy_a", URL_A),), source="example.test", now=SNAPSHOT, output_dir=tmp_path) == {"toy_a": 0}
        assert json.loads((tmp_path / "toy_a_latest.json").read_text(encoding="utf-8")) == [{"title": "the old file"}]

    def test_a_previous_file_that_cannot_be_read_ends_the_run_before_any_ranking_is_asked(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        """The first sightings are nowhere else once the files are written again: the loop ends there, asks nothing and writes nothing (T-496).
        The scripts of the package end through it, each with the wrapper of its own ``main()``."""
        cut = tmp_path / "toy_a_latest.json"
        cut.write_bytes(CUT)
        before = _tree(tmp_path)
        calls = _serve(monkeypatch, _response(json.dumps(ITEMS_A)))

        with caplog.at_level(logging.WARNING, logger=common.logger.name), pytest.raises(ETLError) as caught:
            common.run_rankings((_toy("toy_a", URL_A), _toy("toy_b", URL_B)), source="example.test", now=SNAPSHOT, output_dir=tmp_path)

        reason = f"{HOW_IT_IS_READ}{_what_the_decoder_says(CUT.decode('utf-8'))}): {ENDS_HERE}"
        assert error_text(caught.value) == f"ETLError: {reason}"
        assert [(record.levelno, record.getMessage()) for record in caplog.records if record.name == common.logger.name] == [(logging.ERROR, reason)]
        assert calls == []
        assert _tree(tmp_path) == before

    def test_the_log_names_the_ranking_and_what_is_empty(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        _serve(monkeypatch, _response(json.dumps(ITEMS_A)))

        with caplog.at_level(logging.INFO, logger=common.logger.name):
            common.run_rankings((_toy("toy_a", URL_A),), source="example.test", now=SNAPSHOT, output_dir=tmp_path)

        assert "example.test toy a: 2 records. Filled per field: author 0/2, description 0/2, platform 0/2, installs 1/2" in caplog.text

    def test_the_report_of_a_run(self, caplog: pytest.LogCaptureFixture):
        with caplog.at_level(logging.INFO, logger=common.logger.name):
            common.report("example.test", {"toy_a": 2, "toy_b": 0})

        assert "example.test: 2 records written to toy_a_latest.json" in caplog.text
        assert "example.test: nothing usable for toy_b; the previous file is left as it was" in caplog.text


class TestTheEndOfTheRun:
    """The run loop keeps the previous file ranking by ranking; the end of the run tells a dead source from a quiet day."""

    def test_nothing_read_fails_the_run(self):
        with pytest.raises(RuntimeError) as failed:
            common.fail_if_nothing_read("example.test", {"toy_a": 0, "toy_b": 0})

        assert str(failed.value) == "example.test ETL read nothing: no record from toy_a, toy_b; nothing was saved and the previous file is kept"

    def test_one_ranking_read_ends_the_run_as_usual(self):
        common.fail_if_nothing_read("example.test", {"toy_a": 2, "toy_b": 0})  # a partial run: the previous file of toy_b stays


def test_where_the_files_go_by_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))

    assert common.data_dir() == tmp_path / "data" / "skills_mcp"
    assert common.latest_path(None, "toy_a") == tmp_path / "data" / "skills_mcp" / "toy_a_latest.json"
    assert common.latest_path(tmp_path / "elsewhere", "toy_a") == tmp_path / "elsewhere" / "toy_a_latest.json"
