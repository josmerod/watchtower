"""MIT Technology Review ETL: a run that reads nothing fails instead of ending with exit code 0.

A request that failed was logged and replaced by an empty list, and a feed without entries ended the run with exit code 0, so the cycle said ``SUCCESS`` while the previous file grew old. Both end the run with an error now, and the previous file is kept.

No test touches the network: ``requests.get`` is faked. None reads or writes the real ``data/``: the project root is a ``tmp_path``.
"""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
import requests
import tenacity

from src.etl.news import news_get_mit_techreview as etl

FOLDER = Path("data") / "news"
LATEST = "mit_techreview_latest.json"
PREVIOUS = b'[{"title": "the article of yesterday"}]\r\n'


def _feed(*items: str) -> bytes:
    """A well-formed RSS 2.0 feed holding ``items``; no item gives a feed without entries."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>A feed for the tests</title><link>https://example.com</link><description>Not read</description>'
        f"{''.join(items)}</channel></rss>"
    ).encode()


ONE_ITEM = "<item><title>One entry</title><link>https://example.com/one</link><guid>https://example.com/one</guid><pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate><dc:creator>Ada Lovelace</dc:creator><category>AI</category><description>A summary</description></item>"


class _Response:
    """The parts of a ``requests`` response the ETL reads."""

    def __init__(self, body: bytes) -> None:
        self.content = body

    def raise_for_status(self) -> None:
        return None


def _serve(monkeypatch: pytest.MonkeyPatch, answer: bytes | Exception) -> list[str]:
    """Make ``requests.get`` answer with ``answer``; returns the addresses asked."""
    calls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> _Response:
        calls.append(url)
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)

    monkeypatch.setattr(etl.requests, "get", fake_get)
    return calls


@pytest.fixture(autouse=True)
def isolated_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every path the script resolves lands under tmp_path, so nothing is read or written under the checkout."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def _previous(root: Path) -> Path:
    """The file of the last run that read something."""
    path = root / FOLDER / LATEST
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, requests.ConnectionError("Name or service not known"))
    monkeypatch.setattr(etl.fetch_mit_techreview.retry, "wait", tenacity.wait_none())  # the shared policy waits between attempts; not here

    with caplog.at_level(logging.ERROR, logger=etl.logger.name), pytest.raises(requests.ConnectionError):
        etl.main()

    assert len(calls) == 4  # 1 request + 3 retries, from src/utils/retry.py
    assert "Could not fetch the MIT Tech Review feed: Name or service not known" in caplog.text  # the cause stays in the log
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [LATEST]  # no dated copy of a failure


def test_a_feed_without_entries_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, _feed())

    with pytest.raises(RuntimeError, match="MIT Tech Review ETL read nothing"):
        etl.main()

    assert len(calls) == 1  # the feed answered: nothing to retry
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [LATEST]


def test_a_feed_with_one_entry_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    _serve(monkeypatch, _feed(ONE_ITEM))

    etl.main()

    folder = tmp_path / FOLDER
    (entry,) = json.loads((folder / LATEST).read_text(encoding="utf-8"))
    assert {key: value for key, value in entry.items() if key != "fetched_at"} == {
        "source": "mit_techreview",
        "source_category": "emerging_tech",
        "title": "One entry",
        "link": "https://example.com/one",
        "published": "2026-12-05T10:00:00+00:00",
        "summary": "A summary",
        "author": "Ada Lovelace",
        "categories": ["AI"],
        "guid": "https://example.com/one",
        "platform": "technologyreview",
        "content_type": "news_article",
        "language": "en",
        "region": "global",
    }
    dated = [path for path in folder.iterdir() if path.name != LATEST]
    assert len(dated) == 1 and dated[0].name.startswith("mit_techreview_2") and json.loads(dated[0].read_text(encoding="utf-8")) == [entry]  # the dated copy of the run


SHAPES = [  # (the pubDate on the wire, the "published" it gives today)
    ("Sat, 05 Dec 2026 10:00:00 +0000", "2026-12-05T10:00:00+00:00"),  # a numeric offset: kept
    ("Sat, 05 Dec 2026 10:00:00 GMT", "2026-12-05T10:00:00"),  # a named zone: parsed, without its offset
    ("Sat, 05 Dec 2026 10:00:00 UT", "Sat, 05 Dec 2026 10:00:00 UT"),  # a zone strptime does not know: the raw value
    ("2026-12-05T10:00:00Z", "2026-12-05T10:00:00+00:00"),  # ISO 8601
]


def test_the_date_shapes_give_the_stamps_of_today_while_the_zone_decision_is_open(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """The four shapes of ``pubDate`` and the ``published`` each gives today, pinned while the decision about the zone is open (T-381).

    A date with a numeric offset keeps it, ``GMT`` loses its zone (``%Z`` parses it into a datetime without offset) and ``UT`` stays raw
    (``strptime`` knows no such zone). Giving both their ``+00:00`` breaks nothing and would move four readers of this file:
    ``tech_radar_tab``, ``content_search``, ``api/public`` and the weekly digest call ``timestamp()`` on the parsed stamp, which takes one
    without offset as the local time of the process (``Europe/Madrid`` in the container), so those entries would sort one hour later (two
    in summer) and the ``published`` string of two API answers would change. The freshness watcher dates this file by its mtime alone.
    """
    _serve(monkeypatch, _feed(*[f"<item><title>Entry {index}</title><link>https://example.com/{index}</link><guid>https://example.com/{index}</guid><pubDate>{pubdate}</pubDate></item>" for index, (pubdate, _) in enumerate(SHAPES)]))

    etl.main()

    saved = json.loads((tmp_path / FOLDER / LATEST).read_text(encoding="utf-8"))
    assert {entry["title"]: entry["published"] for entry in saved} == {f"Entry {index}": stamp for index, (_, stamp) in enumerate(SHAPES)}
