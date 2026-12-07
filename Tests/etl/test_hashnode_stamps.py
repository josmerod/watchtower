"""Hashnode: the dates of a post are the source's, or nothing; the clock of the run is in ``scraped_at`` and names its zone.

No request leaves the test: the session of the ETL is doubled, and every request gets one page of the GraphQL API. The
posts, their authors and their addresses are made up: no site is asked.
"""

import json
import re
from datetime import datetime

import pytest

import src.models.base as the_base
from src.etl.expanded import hashnode_etl as module

FROZEN = datetime(2026, 12, 6, 17, 5)  # the clock, pinned where the base's validator reads it: 18:05 in Madrid in December
THE_ADDRESS = "https://example.invalid/graphql"  # made up: the session is doubled, and nothing leaves
PUBLISHED = "2026-11-20T09:30:00Z"  # a publication date as Hashnode writes it (made up)
UPDATED = "2026-12-01T18:45:10Z"  # an update date as Hashnode writes it (made up)
A_STAMP_WITHOUT_A_ZONE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?$")


class _Answer:
    """What a request gets back: a payload."""

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _Session:
    """The session of the ETL, doubled: every request gets the page of the case."""

    def __init__(self, answer: _Answer) -> None:
        self.answer, self.asked = answer, []

    def post(self, url: str, **kwargs) -> _Answer:
        self.asked.append(url)
        return self.answer

    def close(self) -> None:
        return None


def _page(posts: list[dict]) -> _Answer:
    """One page of the API, the last one."""
    return _Answer({"data": {"tagPosts": {"nodes": posts, "pageInfo": {"hasNextPage": False, "nextPage": None}}}})


def _post(name: str, update: object = UPDATED, dated: bool = True) -> dict:
    """A post as the API answers it, called ``name``; its ``updatedAt`` is ``update``, or absent when ``dated`` is false.

    The names are unrelated on purpose: the ETL drops as duplicates the posts whose titles are alike.
    """
    post = {
        "id": f"made-up-{name}",
        "title": name.capitalize(),
        "slug": name,
        "brief": "A post made up for the test",
        "content": {"markdown": "# Made up"},
        "coverImage": None,
        "publishedAt": PUBLISHED,
        "updatedAt": update,
        "readTimeInMinutes": 3,
        "views": 10,
        "reactionCount": 2,
        "replyCount": 1,
        "author": {"id": "a1", "name": "Someone", "username": "someone", "bio": None, "profilePicture": None},
        "publication": {"id": "p1", "title": "Made up", "username": "made-up", "domain": "example.invalid", "isTeam": False},  # a made-up host: the address of the post is built from it
        "tags": [{"name": "made-up"}],
    }
    if not dated:
        del post["updatedAt"]
    return post


@pytest.fixture(autouse=True)
def _the_clock_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """The clock of the base's validator: the run's own stamps (``scraped_at``, the name of the dated copy) keep the real one."""
    monkeypatch.setattr(the_base, "utc_now", lambda: FROZEN)


def _run(posts: list[dict]) -> tuple[list[dict], list[dict], list[str]]:
    """A run of the ETL on one page of ``posts``: what the latest file holds, what the dated copy holds, and the addresses asked."""
    etl = module.HashnodeETL(tags=["made-up"], max_posts_per_tag=10, max_retries=0)
    etl.graphql_url = THE_ADDRESS
    session = _Session(_page(posts))
    etl._http_session = session

    etl.run()

    latest = etl.output_dir / "hashnode_latest.json"
    (dated,) = [path for path in etl.output_dir.glob("hashnode_2*.json")]
    return json.loads(latest.read_text(encoding="utf-8")), json.loads(dated.read_text(encoding="utf-8")), session.asked


def _stamps_without_a_zone(records: list[dict]) -> list[tuple[str, str, str]]:
    """Every stamp at the top of a record that names no zone: our clock, were it still to land in a date of the source."""
    return [(record["post_id"], name, value) for record in records for name, value in record.items() if isinstance(value, str) and A_STAMP_WITHOUT_A_ZONE.fullmatch(value)]


@pytest.mark.parametrize(("dated", "update"), [(False, None), (True, None), (True, ""), (True, "yesterday")], ids=["the key absent", "the key null", "the key empty", "a text that names no date"])
def test_a_post_whose_answer_dates_no_update_keeps_none(dated: bool, update: object) -> None:
    """The API dates a post twice, ``publishedAt`` and ``updatedAt``. The ETL hands the model nothing for the update date when the
    answer carries none, or one it cannot read, and the model took the clock of the run in the field. It keeps ``None``: the clock
    is in ``scraped_at``, and it names its zone."""
    post = _post("lantern", update, dated)

    records, dated_copy, asked = _run([post])

    assert asked == [THE_ADDRESS]  # one tag, one page: the double answered once
    (record,) = records
    assert record["updated_at"] is None
    assert record["published_at"] == PUBLISHED
    assert record["scraped_at"].endswith("+00:00")
    assert record["metadata"] == post  # the answer as it came
    assert dated_copy == records


def test_a_post_keeps_the_dates_of_the_source_as_they_came() -> None:
    """The two dates of the answer come with a Z: they stay aware in memory and keep their zone in the file."""
    records, _, _ = _run([_post("lantern")])

    (record,) = records
    assert (record["published_at"], record["updated_at"]) == (PUBLISHED, UPDATED)


def test_the_run_leaves_no_clock_of_ours_without_its_zone_in_any_post() -> None:
    """Three posts in one page, one with both dates and two without an update date: every stamp of the records names its zone."""
    records, dated_copy, asked = _run([_post("lantern"), _post("harbor", dated=False), _post("meadow", update="yesterday")])

    assert len(asked) == 1
    assert len(records) == 3
    assert [record["updated_at"] for record in records] == [UPDATED, None, None]
    assert dated_copy == records
    assert _stamps_without_a_zone(records) == []
