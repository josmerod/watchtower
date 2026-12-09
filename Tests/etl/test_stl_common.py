"""Tests for what the two STL ETLs share (T-152): the record, the adult blocklist, the first-seen dates and the files.

Nothing here touches the network or the checkout's ``data/``: the files go to ``tmp_path``.
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from src.etl.previous_file import ENDS_HERE
from src.etl.stl import common
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from src.models.stl import StlModel

SNAPSHOT = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
SNAPSHOT_TEXT = "2026-12-01T06:00:00Z"
PUBLISHED = datetime(2023, 8, 12, 17, 12, 11, tzinfo=timezone.utc)


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


def _item(**overrides: Any) -> dict[str, Any]:
    """A normalized model, as the site modules hand them to this module."""
    item: dict[str, Any] = {
        "rank": 1,
        "title": "Honeycomb storage wall",
        "url": "https://www.printables.com/model/152592-honeycomb-storage-wall",
        "summary": "Wall for attaching hooks.",
        "author": "RostaP",
        "author_handle": "RostaP",
        "likes_count": 62892,
        "downloads_count": 287667,
        "makes_count": 2548,
        "remixes_count": 3174,
        "collections_count": 31068,
        "license": "Creative Commons — Attribution",
        "tags": ["organizer", "wall"],
        "model_published_at": PUBLISHED,
        "model_id": "152592",
        "nsfw": False,
    }
    item.update(overrides)
    return item


def _response(body: bytes = b"", status: int = 200, headers: dict[str, str] | None = None) -> Mock:
    response = Mock()
    response.status_code = status
    response.content = body
    response.headers = headers or {}
    return response


class TestPaths:
    def test_one_file_per_site_and_listing(self, tmp_path: Path):
        assert common.latest_path(tmp_path, "printables", "popular") == tmp_path / "printables_popular_latest.json"
        assert common.latest_path(str(tmp_path), "makerworld", "newest") == tmp_path / "makerworld_newest_latest.json"


class TestBuildRecords:
    def test_a_record_is_what_the_model_serializes(self):
        (record,) = common.build_records([_item()], "printables", "popular", snapshot_at=SNAPSHOT)

        assert record == StlModel(source="Printables", site="printables", listing="popular", title="Honeycomb storage wall", url="https://www.printables.com/model/152592-honeycomb-storage-wall", summary="Wall for attaching hooks.", author="RostaP", author_handle="RostaP", likes_count=62892, downloads_count=287667, makes_count=2548, remixes_count=3174, collections_count=31068, rank=1, license="Creative Commons — Attribution", tags=["organizer", "wall"], model_published_at=PUBLISHED, model_id="152592", snapshot_at=SNAPSHOT, first_seen=SNAPSHOT).model_dump(mode="json")
        assert record["snapshot_at"] == SNAPSHOT_TEXT and record["first_seen"] == SNAPSHOT_TEXT
        assert record["content_type"] == "stl_model"

    def test_every_record_names_the_site_it_came_from(self):
        (record,) = common.build_records([_item()], "makerworld", "newest", snapshot_at=SNAPSHOT)

        assert (record["source"], record["site"], record["listing"]) == ("MakerWorld", "makerworld", "newest")

    def test_the_ranks_are_the_positions_on_the_listing(self):
        records = common.build_records([_item(rank=1), _item(rank=4), _item(rank=9)], "printables", "popular", snapshot_at=SNAPSHOT)

        assert [record["rank"] for record in records] == [1, 4, 9]  # an excluded model leaves its position empty

    def test_the_publication_date_stays_out_of_the_dashboard_date_chains(self):
        (record,) = common.build_records([_item()], "printables", "popular", snapshot_at=SNAPSHOT)

        assert record["model_published_at"] == "2023-08-12T17:12:11Z"
        assert not {"published_at", "published", "created_at", "updated_at", "date"} & set(record)

    def test_first_seen_comes_from_the_previous_files_and_defaults_to_the_snapshot(self):
        older = datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)
        records = common.build_records([_item(), _item(rank=2, url="https://makerworld.com/en/models/1-other")], "printables", "popular", snapshot_at=SNAPSHOT, first_seen={_item()["url"]: older})

        assert [record["first_seen"] for record in records] == ["2026-11-30T18:00:00Z", SNAPSHOT_TEXT]

    def test_a_naive_snapshot_is_taken_as_utc(self):
        (record,) = common.build_records([_item()], "printables", "popular", snapshot_at=datetime(2026, 12, 1, 6, 0))

        assert record["snapshot_at"] == SNAPSHOT_TEXT

    def test_what_the_source_leaves_out_stays_empty(self):
        item = _item(summary="", author="", author_handle="", likes_count=None, downloads_count=None, makes_count=None, remixes_count=None, collections_count=None, license="", tags=[], model_published_at=None, model_id="")
        (record,) = common.build_records([item], "makerworld", "newest", snapshot_at=SNAPSHOT)

        assert (record["summary"], record["author"], record["likes_count"], record["remixes_count"], record["license"], record["tags"], record["model_published_at"], record["model_id"]) == ("", "", None, None, "", [], None, "")
        # MakerWorld publishes no remix count: its records carry none.

    def test_empty_field_counts_count_missing_values_per_field(self):
        records = common.build_records([_item(), _item(rank=2, url="https://makerworld.com/en/models/1-other", likes_count=None, tags=[])], "printables", "popular", snapshot_at=SNAPSHOT)

        counts = common.empty_field_counts(records)

        assert counts["likes_count"] == 1 and counts["tags"] == 1 and counts["downloads_count"] == 0 and counts["remixes_count"] == 0
        assert set(counts) == set(StlModel.model_fields) - {"source", "site", "listing", "title", "url", "model_id", "snapshot_at", "first_seen", "content_type"}


class TestLoadFirstSeen:
    def test_a_model_on_several_files_keeps_its_oldest_sighting(self, tmp_path: Path):
        older, newer = "2026-11-29T06:00:00Z", "2026-11-30T06:00:00Z"
        popular, newest = tmp_path / "printables_popular_latest.json", tmp_path / "printables_newest_latest.json"
        popular.write_text(json.dumps([{"url": "https://a", "first_seen": newer}, {"url": "https://b", "first_seen": newer}]), encoding="utf-8")
        newest.write_text(json.dumps([{"url": "https://a", "first_seen": older}, {"url": "https://c", "first_seen": newer}]), encoding="utf-8")

        stamps = common.load_first_seen([popular, newest])

        assert {url: stamp.isoformat() for url, stamp in stamps.items()} == {"https://a": "2026-11-29T06:00:00+00:00", "https://b": "2026-11-30T06:00:00+00:00", "https://c": "2026-11-30T06:00:00+00:00"}

    def test_a_missing_file_contributes_nothing(self, tmp_path: Path):
        assert common.load_first_seen([tmp_path / "never_written.json"]) == {}

    def test_a_file_that_cannot_be_read_ends_the_reading_and_names_it(self, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        """The table of ``test_unreadable_previous_file.py`` proves the reading way by way: here that the line names the file, which is one among the listings'."""
        broken = tmp_path / "printables_popular_latest.json"
        broken.write_text("{not json", encoding="utf-8")

        with caplog.at_level(logging.WARNING, logger=common.logger.name), pytest.raises(ETLError) as caught:
            common.load_first_seen([broken])

        reason = f"The file of the run before (printables_popular_latest.json) could not be read whole (JSONDecodeError: {_what_the_decoder_says('{not json')}): {ENDS_HERE}"
        assert error_text(caught.value) == f"ETLError: {reason}"
        assert [record.getMessage() for record in caplog.records] == [reason]

    def test_a_record_without_a_url_or_a_date_is_skipped(self, tmp_path: Path):
        path = tmp_path / "printables_popular_latest.json"
        path.write_text(json.dumps([{"url": "", "first_seen": SNAPSHOT_TEXT}, {"url": "https://a", "first_seen": "yesterday"}, {"url": "https://b", "first_seen": SNAPSHOT_TEXT}]), encoding="utf-8")

        assert list(common.load_first_seen([path])) == ["https://b"]


class TestRefusals:
    @pytest.mark.parametrize(
        ("response", "reason"),
        [
            (_response(b"<html></html>", 403, {"cf-mitigated": "challenge"}), "HTTP 403, Cloudflare challenge"),
            (_response(b"<html><head><title>Just a moment...</title></head></html>", 200), "HTTP 200, Cloudflare challenge"),
            (_response(b"<html><head><title>Attention Required! | Cloudflare</title></head>", 403), "HTTP 403, Cloudflare challenge"),
            (_response(b"", 429), "HTTP 429, rate limited"),
            (_response(b"", 404), "HTTP 404"),
            (_response(b"", 400), "HTTP 400"),
        ],
    )
    def test_a_refused_answer_is_named(self, response: Mock, reason: str):
        assert common.blocked_reason(response) == reason

    def test_an_answer_that_may_be_the_one_asked_for(self):
        assert common.blocked_reason(_response(b'{"data": {}}', 200)) is None

    def test_the_titles_cloudflare_answers_a_refused_client_with(self):
        assert common.refused_title("Just a moment...")
        assert common.refused_title("Attention Required! | Cloudflare")
        assert not common.refused_title("Mini Rotatable Skadis Organizer - MakerWorld")


class TestAdultFilter:
    def test_the_sites_own_flag_excludes_a_model(self):
        assert common.adult_reason("A name", ["tag"], True) == "the site flags it as NSFW"
        assert common.adult_reason("A name", ["tag"], False) is None
        assert common.adult_reason("A name", ["tag"], None) is None

    def test_a_marker_in_the_name_or_in_a_tag_excludes_a_model(self):
        assert common.adult_reason("Rule34 figure", [], False) == "its name carries 'rule34'"
        assert common.adult_reason("Sexy robot", [], False) == "its name carries 'sexy'"
        assert common.adult_reason("A desk organizer", ["NSFW", "organizer"], False) == "its tag 'NSFW' carries 'nsfw'"

    def test_a_word_has_to_stand_alone(self):
        assert common.adult_reason("Sussex scale model", [], False) is None  # "sex" inside "Sussex" is not the word
        assert common.adult_reason("AI Sex Chat", [], False) == "its name carries 'sex'"

    def test_the_blocklist_reads_no_case(self):
        assert common.adult_reason("HONEYCOMB STORAGE WALL", ["OrgAnizer"], False) is None
        assert common.adult_reason("A figure", ["Rule34"], False) == "its tag 'Rule34' carries 'rule34'"

    def test_exclude_adult_keeps_the_order_and_logs_how_many_went(self, caplog: pytest.LogCaptureFixture):
        items = [_item(rank=1), _item(rank=2, title="Sexy robot"), _item(rank=3, nsfw=True), _item(rank=4)]

        with caplog.at_level(logging.DEBUG):
            kept = common.exclude_adult(items, "printables", "popular")

        assert [item["rank"] for item in kept] == [1, 4]
        assert sum(1 for record in caplog.records if "Excluded 2 adult" in record.message) == 1
        assert sum(1 for record in caplog.records if record.levelno == logging.DEBUG and "Sexy robot" in record.message) == 1


class TestSaveRecords:
    def test_writes_the_latest_file_and_a_timestamped_snapshot(self, tmp_path: Path):
        records = common.build_records([_item()], "printables", "popular", snapshot_at=SNAPSHOT)

        latest = common.save_records(records, "printables", "popular", tmp_path, now=SNAPSHOT)

        assert latest == tmp_path / "printables_popular_latest.json"
        assert sorted(path.name for path in tmp_path.iterdir()) == ["printables_popular_20261201_060000.json", "printables_popular_latest.json"]
        assert json.loads(latest.read_text(encoding="utf-8")) == records
        assert not list(tmp_path.glob("*.tmp"))  # written whole, through a sibling temporary file

    def test_the_project_root_is_the_default_folder(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))

        latest = common.save_records([], "makerworld", "newest", now=SNAPSHOT)

        assert latest == tmp_path / "data" / "stl" / "makerworld_newest_latest.json"
        assert latest.exists()


class TestStoreList:
    def test_stores_the_models_that_are_not_adult_content(self, tmp_path: Path):
        items = [_item(rank=1), _item(rank=2, title="Sexy robot"), _item(rank=3)]

        written = common.store_list(items, "printables", "popular", snapshot_at=SNAPSHOT, stamps={}, folder=tmp_path)

        assert written == 2
        stored = json.loads((tmp_path / "printables_popular_latest.json").read_text(encoding="utf-8"))
        assert [record["rank"] for record in stored] == [1, 3]

    def test_nothing_to_store_leaves_the_previous_file_as_it_was(self, tmp_path: Path):
        latest = tmp_path / "printables_popular_latest.json"
        latest.write_text("[previous]", encoding="utf-8")

        assert common.store_list([], "printables", "popular", snapshot_at=SNAPSHOT, stamps={}, folder=tmp_path) == 0
        assert common.store_list([_item(nsfw=True)], "printables", "popular", snapshot_at=SNAPSHOT, stamps={}, folder=tmp_path) == 0
        assert latest.read_text(encoding="utf-8") == "[previous]"
        assert len(list(tmp_path.iterdir())) == 1
