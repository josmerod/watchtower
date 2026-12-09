"""The scavenging RSS ETL reads its feeds like the rest of the family, and fails when a keyed run reads nothing (T-362 / T-363 / T-392).

The feeds are opt-in: ``scavenging.json`` expands ``${IPT_USER_ID}`` and ``${IPT_PASSKEY}`` into the address of its two
listings, so without both nothing is asked and the run ends well, as it always did. With them, a run that read nothing
exited 0 until T-362: a tracker that answered with an HTTP error, or refused the connection, never reached the ``except``
of the fetch, because feedparser keeps those two failures in the feed it returns.

Until T-392 the module was the one of the family that still let ``feedparser.parse`` make the request: no timeout on the
socket, no retry, and the status of the first hop of a redirect. It reads through ``src/utils/feed_fetch.py`` now, like
Substack and RSS Feeds: ``requests`` asks (30 s on the socket), a connection error, a timeout, a 429 and a 5xx are asked
three times with a pause between two, any other 4xx and a challenge once, and a feed that cannot be read raises
``FeedUnavailable`` after ONE ERROR line. ``requests`` follows a redirect itself, so a listing behind one is read from
where its document came. A challenge is a 4xx or a 5xx that carries Cloudflare's header, never a title: a listing whose
first torrent is called «Just a moment» is a listing. (What the library raises over bytes is covered in
``Tests/unit/test_audit_quick_wins.py``.)

No network and no real credential here. ``requests.get`` is replaced with what a tracker answers for each kind of answer
(shapes taken from feedparser on 2026-12-05, against a local server), and the two variables hold made-up values.
"""

from __future__ import annotations

import json
import logging
import socket
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import requests

from src.exceptions.etl import ETLError

import src.etl.goldigging.goldigging_scavenging_etl as scavenging_etl

OUTPUT = Path("data") / "goldigging_scavenging" / "output"
CATEGORIES = ("audiobooks", "courses")
# The two listings of the configuration, by the category id in their address.
AUDIOBOOKS, COURSES = ";64;", ";95;"

# A listing of a tracker as RSS 2.0, with one torrent, and the same channel without any.
ONE_ENTRY = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>tracker.example</title>
    <link>https://tracker.example/</link>
    <description>listings</description>
    <item>
      <title>Course one</title>
      <link>https://tracker.example/t/1</link>
      <pubDate>Fri, 04 Dec 2026 10:00:00 +0000</pubDate>
      <description>s</description>
    </item>
  </channel>
</rss>
"""
# The same torrent behind a link relative to its feed, in a channel that declares no address of its own (feedparser would
# take the channel's link as the base otherwise): only where the document came from completes it.
RELATIVE_LINK_ENTRY = ONE_ENTRY.replace(b"    <link>https://tracker.example/</link>\n", b"").replace(b"<link>https://tracker.example/t/1</link>", b"<link>t/1</link>")
NO_ENTRY = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>tracker.example</title>
    <link>https://tracker.example/</link>
    <description>listings</description>
  </channel>
</rss>
"""
# What a tracker answers to an address it does not serve: a page, not a feed.
PAGE = b"<!doctype html><html><body>Just a moment...</body></html>"
# A listing nobody would refuse: its first torrent is called the way Cloudflare calls its challenge page.
JUST_A_MOMENT_ENTRY = ONE_ENTRY.replace(b"<title>Course one</title>", b"<title>Just a moment, please</title>")
# A feed address as the configuration expands it: the query is the account, so neither the log nor an error may carry it.
FEED_URL = "https://tracker.example/t.rss?u=not-a-real-user;tp=not-a-real-key"
PUBLIC_URL = "https://tracker.example/t.rss"
# How the ETL shows the address of its two listings once expanded: host and path, the query left out.
TRACKER = "https://iptorrents.com/t.rss"
ACCOUNT = ("not-a-real-user", "not-a-real-key")
RSS_HEADERS = {"Content-Type": "application/rss+xml; charset=utf-8"}
HTML_HEADERS = {"Content-Type": "text/html"}
# The descriptive User-Agent of T-336, on every request since T-396 (feedparser's until then, as long as feedparser made the request).
USER_AGENT = "Watchtower/1.0 (https://github.com/josmerod/watchtower)"


class _Answer:
    """What ``requests.get`` hands back: the status of the final answer, the document decoded, and the headers of that answer.

    ``url`` is where the document came from: the address asked, or the one a redirect led to.
    """

    def __init__(self, content: bytes = b"", status: int = 200, headers: dict[str, str] | None = None, url: str = "") -> None:
        self.status_code = status
        self.content = content
        self.headers = dict(headers) if headers is not None else dict(RSS_HEADERS)
        self.url = url


def _serve(monkeypatch: pytest.MonkeyPatch, answer: Callable[[str, int], _Answer | Exception]) -> list[dict[str, Any]]:
    """Replace ``requests.get``: ``answer(url, attempt)`` is what the listing at ``url`` returns on its ``attempt``-th request.

    An exception is raised. Returns the requests, in order: a listing asked again appears once per attempt.
    """
    calls: list[dict[str, Any]] = []

    def get(url: str, **kwargs: Any) -> _Answer:
        calls.append({"url": url, **kwargs})
        result = answer(url, sum(call["url"] == url for call in calls))
        if isinstance(result, Exception):
            raise result
        result.url = result.url or url  # where the document came from: the address asked, unless a redirect led elsewhere
        return result

    monkeypatch.setattr(requests, "get", get)
    return calls


def _with_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both tokens set, to values no tracker ever issued."""
    monkeypatch.setenv("IPT_USER_ID", "not-a-real-user")
    monkeypatch.setenv("IPT_PASSKEY", "not-a-real-key")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the scavenging tests never touch the network: requests.get is faked in the test")

    monkeypatch.setattr(requests, "get", refused)
    monkeypatch.setattr(socket, "create_connection", refused)


@pytest.fixture(autouse=True)
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect every pause instead of waiting. The helper sleeps 5 s between two attempts of a request; nothing else sleeps here."""
    waited: list[float] = []
    monkeypatch.setattr(time, "sleep", waited.append)
    return waited


@pytest.fixture()
def run_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A run of ``main()`` under ``tmp_path``, with neither token in the environment unless a test sets its own made-up ones."""
    for name in ("IPT_USER_ID", "IPT_PASSKEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(scavenging_etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def _files(root: Path) -> dict[str, bytes]:
    """Every file under ``root``, by path, as bytes."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _previous_outputs(root: Path) -> dict[str, bytes]:
    """Write the files of the last good run of both categories and return what ``root`` holds, to compare with after a run."""
    output = root / OUTPUT
    output.mkdir(parents=True)
    for category in CATEGORIES:
        (output / f"{category}_rss_entries.json").write_bytes(f'[{{"title": "from the last good run of {category}"}}]'.encode())
        (output / f"{category}_rss_entries.csv").write_bytes(b"title\r\nfrom the last good run\r\n")
    return _files(root)


def _nothing_new_was_written(root: Path, before: dict[str, bytes]) -> bool:
    return _files(root) == before


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every line the ETL's logger wrote, as messages, whatever their level: the logger is read off the module (T-491)."""
    return [record.getMessage() for record in caplog.records if record.name == scavenging_etl.logger.name]


def _levels(caplog: pytest.LogCaptureFixture) -> list[int]:
    return [record.levelno for record in caplog.records if record.name == scavenging_etl.logger.name]


def _assert_no_account(caplog: pytest.LogCaptureFixture, *errors: BaseException) -> None:
    """No line of any level and no error names the account: neither of its two values, nor the query that carries them."""
    text = caplog.text + "".join(str(error) for error in errors)
    assert all(value not in text for value in ACCOUNT) and "?u=" not in text, text


SKIP_LINE = "Skipping source ipt in category {0}: missing env vars ['IPT_USER_ID', 'IPT_PASSKEY'] (set them in .env, e.g. IPT_USER_ID / IPT_PASSKEY)"
NONE_LINE = "No entries fetched for category '{0}'"
START, DONE = "Starting Scavenging RSS ETL", "Scavenging RSS ETL completed"


def test_without_the_tokens_no_feed_is_asked_and_the_run_ends_well(monkeypatch: pytest.MonkeyPatch, run_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The opt-in, exactly as it always was: a source without its tokens is skipped with its warning, nothing is asked or written, and no error."""
    calls = _serve(monkeypatch, lambda url, attempt: pytest.fail("a feed was asked without its tokens"))
    caplog.set_level(logging.INFO, logger=scavenging_etl.logger.name)

    scavenging_etl.main()

    assert calls == []
    assert _files(run_root) == {} and (run_root / OUTPUT).is_dir()  # the output folder is made, as before; no file in it
    assert _lines(caplog) == [START] + [line for category in CATEGORIES for line in (SKIP_LINE.format(category), NONE_LINE.format(category))] + [DONE]
    assert _levels(caplog) == [logging.INFO] + [logging.WARNING] * (2 * len(CATEGORIES)) + [logging.INFO]  # warnings only: nothing failed, no error
    _assert_no_account(caplog)


def test_a_keyed_run_that_reads_the_listings_saves_their_entries(monkeypatch: pytest.MonkeyPatch, run_root: Path) -> None:
    """A good keyed run writes what it wrote before: per listing and per category, in JSON and CSV."""
    _with_tokens(monkeypatch)
    calls = _serve(monkeypatch, lambda url, attempt: _Answer(ONE_ENTRY))

    scavenging_etl.main()

    assert len(calls) == 2 and all(
        call["url"].startswith("https://iptorrents.com/t.rss?u=not-a-real-user;tp=not-a-real-key;") for call in calls
    )  # one request per listing: a listing that answered is not asked again
    assert [call["timeout"] for call in calls] == [30, 30]  # the request no longer holds the socket for as long as the tracker likes
    assert [call["headers"]["User-Agent"] for call in calls] == [USER_AGENT] * 2  # the request names the tool, not a library (T-396)
    output = run_root / OUTPUT
    for category in CATEGORIES:
        records = json.loads((output / f"{category}_rss_entries.json").read_text(encoding="utf-8"))
        assert [(record["title"], record["link"], record["category"], record["source"]) for record in records] == [("Course one", "https://tracker.example/t/1", category, "ipt")]
        assert (output / f"{category}_rss_entries.csv").is_file() and (output / category / "ipt_entries.json").is_file()


def test_a_listing_whose_first_entry_is_called_just_a_moment_is_read(monkeypatch: pytest.MonkeyPatch, run_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The rule of the titles, which the family had until T-392, took this listing for Cloudflare's page and refused it. A challenge is an answer
    with its header, never a title: the torrent is saved as in any good run, with neither a warning nor an error."""
    _with_tokens(monkeypatch)
    caplog.set_level(logging.WARNING, logger=scavenging_etl.logger.name)
    calls = _serve(monkeypatch, lambda url, attempt: _Answer(JUST_A_MOMENT_ENTRY))

    scavenging_etl.main()

    assert len(calls) == 2  # one request per listing: a listing that answered is not asked again
    output = run_root / OUTPUT
    for category in CATEGORIES:
        records = json.loads((output / f"{category}_rss_entries.json").read_text(encoding="utf-8"))
        assert [(record["title"], record["link"]) for record in records] == [("Just a moment, please", "https://tracker.example/t/1")]
    assert _lines(caplog) == []


# What a listing answers when it cannot be read, and what the ETL makes of it: the cause it names, and how many attempts that cause is worth.
FAILED_LISTINGS = [
    (lambda url, attempt: _Answer(PAGE, 403, HTML_HEADERS), "HTTP 403", 1),
    (lambda url, attempt: _Answer(PAGE, 404, HTML_HEADERS), "HTTP 404", 1),
    (lambda url, attempt: _Answer(b"", 429), "HTTP 429, rate limited", 3),
    (lambda url, attempt: _Answer(b"", 503), "HTTP 503", 3),
    (lambda url, attempt: requests.exceptions.ReadTimeout("no answer in time"), "ReadTimeout", 3),
]
FAILED_IDS = ["forbidden", "not found", "rate-limited", "server error", "no answer"]


def _failed_listing_lines(shown: str, why: str, attempts: int) -> list[str]:
    """The lines of one listing whose every attempt fails with ``why``: a warning before each attempt worth another, then its error.

    ``shown`` is how the ETL names the listing: ``TRACKER`` in a run, ``PUBLIC_URL`` in a request of its own.
    """
    return [f"  → Attempt {attempt}/3 for '{shown}' failed: {why}; trying again in 5 seconds" for attempt in range(1, attempts)] + [f"Failed fetching {shown}: {why}"]


def _lines_of_a_failed_run(why: str, attempts: int) -> list[str]:
    """Every line of a run whose two listings both fail with ``why`` on every attempt."""
    return [START] + [line for category in CATEGORIES for line in (f"Fetching {category}/ipt -> {TRACKER}", *_failed_listing_lines(TRACKER, why, attempts), NONE_LINE.format(category))]


@pytest.mark.parametrize(("answer", "why", "attempts"), FAILED_LISTINGS, ids=FAILED_IDS)
def test_a_failed_request_fails_the_run_and_keeps_the_previous_files(
    monkeypatch: pytest.MonkeyPatch, run_root: Path, caplog: pytest.LogCaptureFixture, pauses: list[float], answer: Callable[..., _Answer | Exception], why: str, attempts: int
) -> None:
    """Neither listing can be read. Until T-362 the run logged two feeds it called malformed, wrote nothing and exited 0; until T-392
    a connection never answered was not asked again. Now the run fails, each request says why once, and the previous files stay."""
    _with_tokens(monkeypatch)
    before = _previous_outputs(run_root)
    calls = _serve(monkeypatch, answer)
    caplog.set_level(logging.INFO, logger=scavenging_etl.logger.name)

    with pytest.raises(RuntimeError, match="read nothing") as caught:
        scavenging_etl.main()

    assert len(calls) == len(CATEGORIES) * attempts  # one request per attempt and per listing
    assert _lines(caplog) == _lines_of_a_failed_run(why, attempts)  # each request's own lines, then the warning of its category
    assert _levels(caplog) == [logging.INFO] + [logging.INFO, *[logging.WARNING] * (attempts - 1), logging.ERROR, logging.WARNING] * len(CATEGORIES)
    assert pauses == [5] * (len(CATEGORIES) * (attempts - 1))  # the helper's: one per attempt worth another
    assert "nothing was saved and the previous file is kept" in str(caught.value) and f"({len(CATEGORIES)} of their requests failed)" in str(caught.value)
    _assert_no_account(caplog, caught.value)
    assert _nothing_new_was_written(run_root, before)


@pytest.mark.parametrize(("body", "headers"), [(NO_ENTRY, RSS_HEADERS), (PAGE, HTML_HEADERS)], ids=["no entries", "not a feed"])
def test_a_listing_without_entries_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, run_root: Path, body: bytes, headers: dict[str, str]) -> None:
    """Both listings answer 200: a well-formed feed with no entry, or a page that is not a feed. Nothing is read, so nothing is saved."""
    _with_tokens(monkeypatch)
    before = _previous_outputs(run_root)
    calls = _serve(monkeypatch, lambda url, attempt: _Answer(body, 200, headers))

    with pytest.raises(RuntimeError, match="read nothing"):
        scavenging_etl.main()

    assert len(calls) == 2 and _nothing_new_was_written(run_root, before)


def test_one_listing_failing_costs_its_own_files_and_the_other_is_saved(monkeypatch: pytest.MonkeyPatch, run_root: Path) -> None:
    """The clause of a run of several listings: one that cannot be read costs its own files only, and the run saves the other and ends well."""
    _with_tokens(monkeypatch)
    before = _previous_outputs(run_root)
    calls = _serve(monkeypatch, lambda url, attempt: _Answer(PAGE, 403, HTML_HEADERS) if AUDIOBOOKS in url else _Answer(ONE_ENTRY))

    scavenging_etl.main()

    assert len(calls) == 2  # a 403 is asked once; the other listing answered
    output = run_root / OUTPUT
    assert json.loads((output / "courses_rss_entries.json").read_text(encoding="utf-8"))[0]["title"] == "Course one"
    assert (output / "courses" / "ipt_entries.json").is_file()
    assert {path.relative_to(run_root).as_posix(): path.read_bytes() for path in output.iterdir() if path.is_file() and "audiobooks" in path.name} == {
        name: content for name, content in before.items() if "audiobooks" in name
    }  # its files as the last good run left them
    assert not (output / "audiobooks").exists()


def test_a_category_file_that_cannot_be_written_fails_the_run_and_keeps_the_previous_files(
    monkeypatch: pytest.MonkeyPatch, run_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The JSON file of a category cannot be written (a full disk): the run fails with ``ETLError`` and the files of the last good
    run stay as they were (T-506). Until then the run said the error, wrote its CSV and ended well with the previous file in place."""
    _with_tokens(monkeypatch)
    before = _previous_outputs(run_root)
    _serve(monkeypatch, lambda url, attempt: _Answer(ONE_ENTRY))
    real_write = scavenging_etl.write_json_whole

    def fails_for_a_category_file(path: Any, data: Any, **kwargs: Any) -> None:
        if str(path).endswith("rss_entries.json"):  # the aggregated file of a category, not the per-listing one beside it
            raise OSError("disk full")
        real_write(path, data, **kwargs)

    monkeypatch.setattr(scavenging_etl, "write_json_whole", fails_for_a_category_file)
    caplog.set_level(logging.INFO, logger=scavenging_etl.logger.name)

    with pytest.raises(ETLError, match="disk full") as caught:
        scavenging_etl.main()

    assert isinstance(caught.value.__cause__, OSError)
    _assert_no_account(caplog, caught.value)
    assert {name: content for name, content in _files(run_root).items() if name in before} == before
    output = run_root / OUTPUT
    assert json.loads((output / "audiobooks_rss_entries.json").read_text(encoding="utf-8")) == [{"title": "from the last good run of audiobooks"}]  # the file of the run before stays


def test_a_listing_whose_document_came_from_another_address_is_read_from_there(monkeypatch: pytest.MonkeyPatch, run_root: Path) -> None:
    """``requests`` follows a redirect itself: the listing is read from where its document came, a relative link completed from there.

    feedparser kept the status of the first hop, whatever the target answered, so the feed itself had to say whether one came back.
    """
    _with_tokens(monkeypatch)
    calls = _serve(monkeypatch, lambda url, attempt: _Answer(RELATIVE_LINK_ENTRY, 200, RSS_HEADERS, url="https://tracker.example/moved/t.rss") if AUDIOBOOKS in url else _Answer(ONE_ENTRY))

    scavenging_etl.main()

    assert len(calls) == 2  # one request per listing: following the redirect is not the module's doing
    output = run_root / OUTPUT
    assert [(record["title"], record["link"]) for record in json.loads((output / "audiobooks_rss_entries.json").read_text(encoding="utf-8"))] == [("Course one", "https://tracker.example/moved/t/1")]
    assert (output / "courses_rss_entries.json").is_file()


def test_a_redirect_that_led_nowhere_is_a_failed_request_asked_once(monkeypatch: pytest.MonkeyPatch, run_root: Path, caplog: pytest.LogCaptureFixture, pauses: list[float]) -> None:
    """A 3xx that is still the final answer led nowhere: a failed request like a 4xx, never tried again."""
    _with_tokens(monkeypatch)
    before = _previous_outputs(run_root)
    caplog.set_level(logging.INFO, logger=scavenging_etl.logger.name)
    calls = _serve(monkeypatch, lambda url, attempt: _Answer(b"", 301))

    with pytest.raises(RuntimeError, match="read nothing"):
        scavenging_etl.main()

    assert len(calls) == 2 and pauses == []  # one request per listing
    assert _lines(caplog) == _lines_of_a_failed_run("HTTP 301", 1)
    assert _nothing_new_was_written(run_root, before)
    _assert_no_account(caplog)


# --- The request ---


@pytest.mark.parametrize(("answer", "why", "attempts"), FAILED_LISTINGS, ids=FAILED_IDS)
def test_a_failed_request_is_named_and_raises_without_the_address(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, pauses: list[float], answer: Callable[..., _Answer | Exception], why: str, attempts: int
) -> None:
    """A failed request raises after ONE ERROR line: the status, or the class of the error when none came. The address is the account, so
    neither the lines nor the error carry it. The error is checked by name so that a missing one fails on the behaviour."""
    caplog.set_level(logging.INFO, logger=scavenging_etl.logger.name)
    calls = _serve(monkeypatch, answer)

    with pytest.raises(Exception) as caught:
        scavenging_etl.fetch_rss_entries(FEED_URL)

    assert type(caught.value).__name__ == "FeedUnavailable" and str(caught.value) == why
    assert caught.value.attempts == attempts and caught.value.__cause__ is None and caught.value.__context__ is None  # chained to nothing: the library's error quotes the address
    assert len(calls) == attempts and pauses == [5] * (attempts - 1)
    assert _lines(caplog) == _failed_listing_lines(PUBLIC_URL, why, attempts)
    assert _levels(caplog) == [logging.WARNING] * (attempts - 1) + [logging.ERROR]
    _assert_no_account(caplog, caught.value)


def test_a_page_answered_as_the_feed_is_not_a_failed_request_and_holds_no_entry(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A 200 that is not a feed: the request succeeded, so nothing raises here; the feed gives nothing, and its warning stays."""
    caplog.set_level(logging.WARNING, logger=scavenging_etl.logger.name)
    calls = _serve(monkeypatch, lambda url, attempt: _Answer(PAGE, 200, HTML_HEADERS))

    assert scavenging_etl.fetch_rss_entries(FEED_URL) == []

    assert len(calls) == 1
    (line,) = _lines(caplog)
    assert line.startswith(f"Malformed feed at {PUBLIC_URL}: ")
    _assert_no_account(caplog)
