"""The ABTorrents ETL over an invented feed (T-135): the skip, the failures, the parsing, and the passkey kept out of everything.

The feed address carries the account's passkey. ``Tests/etl/fixtures/abtorrents_feed.xml`` is written for these
tests: made-up titles, a reserved domain and a row of zeros as the passkey. No request leaves the machine: ``requests.get``
is replaced by a stand-in, and the one test that goes through the real HTTP stack talks to a server of its own on
loopback. Files go under tmp_path.
"""

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests

import src.etl.goldigging.abtorrents_etl as etl

FIXTURE = Path(__file__).parent / "fixtures" / "abtorrents_feed.xml"
PASSKEY = "0" * 32
KEY = "1a2b3c4d5e6f"  # pragma: allowlist secret - an invented passkey, mixed like a real one, for the cases a row of zeros cannot tell apart
USER_INFO = f"member:{KEY}"  # the same key in the user info of an address
HOST = "abtorrents.example"
FEED_URL = f"https://{HOST}/rss.php?cat=14&passkey={PASSKEY}"
OUTPUT = Path("data") / "goldigging_scavenging" / "output" / "abtorrents_rss_entries.json"
DOWNLOAD = f"https://{HOST}/torrents.php?action=download&id={{}}&passkey=<passkey>"  # what a download link of the feed becomes
LOGIN_PAGE = b"<!DOCTYPE html><html><head><title>Login</title></head><body><h1>Please log in.</h1></body></html>"
RECORD_KEYS = ["title", "link", "published", "summary", "category", "source", "size", "size_bytes", "torrent_type", "tags", "author", "guid", "comments"]


class _Response:
    def __init__(self, status: int, body: bytes = b"", content_type: str | None = "application/rss+xml; charset=UTF-8") -> None:
        self.status_code = status
        self.content = body
        self.headers = {} if content_type is None else {"Content-Type": content_type}


class _Get:
    """Stand-in for ``requests.get``: answers in order with what it was given, or raises it, and records every call."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _feed() -> _Response:
    return _Response(200, FIXTURE.read_bytes())


def _previous(root: Path) -> bytes:
    """A file a good run wrote before, with a title of its own."""
    path = root / OUTPUT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'[\n  {"title": "From an earlier run", "link": "https://example.com/old"}\n]\n')
    return path.read_bytes()


def _exit_code() -> int | None:
    """Run the ETL; the exit code, or None when the run ended well."""
    try:
        etl.main()
    except SystemExit as stopped:
        return stopped.code
    return None


def _run(monkeypatch, get: _Get) -> int | None:
    """Run the ETL with ``requests.get`` replaced by ``get``."""
    monkeypatch.setattr(etl.requests, "get", get)
    return _exit_code()


def _records(root: Path) -> list[dict]:
    return json.loads((root / OUTPUT).read_text(encoding="utf-8"))


def _lines(caplog, at_least=logging.INFO) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name.startswith("src.etl.goldigging.abtorrents_etl") and record.levelno >= at_least]


def _feed_of(body: str) -> _Response:
    return _Response(200, body.encode("utf-8"))


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setenv(etl.ENV_KEY, FEED_URL)
    return tmp_path


@pytest.fixture(autouse=True)
def _every_log_line(caplog):
    caplog.set_level(logging.DEBUG)
    return caplog


# ---------------------------------------------------------------------------
# Without the variable: a skip
# ---------------------------------------------------------------------------


def test_without_the_variable_the_run_skips_with_one_line_and_writes_nothing(root, monkeypatch, caplog):
    monkeypatch.delenv(etl.ENV_KEY)
    before = _previous(root)
    get = _Get(_feed())

    assert _run(monkeypatch, get) is None

    assert get.calls == []  # not one request
    assert (root / OUTPUT).read_bytes() == before  # the previous file stays, byte for byte
    assert not (root / OUTPUT).with_name(OUTPUT.name + ".partial").exists()
    assert _lines(caplog) == ["ABTorrents ETL skipped: ABTORRENTS_RSS_URL is not set"]
    assert caplog.records[-1].levelno == logging.INFO


def test_a_blank_variable_is_no_variable(root, monkeypatch, caplog):
    monkeypatch.setenv(etl.ENV_KEY, "   ")

    assert _run(monkeypatch, _Get(_feed())) is None

    assert not (root / OUTPUT).exists() and _lines(caplog) == ["ABTorrents ETL skipped: ABTORRENTS_RSS_URL is not set"]


# ---------------------------------------------------------------------------
# With the variable: a refusal, no answer, something else
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403, 404, 429])
def test_a_refused_feed_is_a_failed_run_that_neither_retries_nor_touches_the_file(root, monkeypatch, caplog, status):
    before = _previous(root)
    get = _Get(_Response(status, b"<html>denied</html>", "text/html"))

    assert _run(monkeypatch, get) == 1

    assert len(get.calls) == 1  # a refusal is not asked again
    assert (root / OUTPUT).read_bytes() == before
    assert [path.name for path in (root / OUTPUT).parent.iterdir()] == [OUTPUT.name]  # nothing new, no partial
    assert _lines(caplog, logging.ERROR) == [f"ABTorrents ETL failed: ABTorrentsError: {HOST}: HTTP {status}"]  # the class of the error, then the host without its scheme and the status (T-410)


def test_an_unreachable_feed_is_a_failed_run_and_the_address_stays_out_of_the_log(root, monkeypatch, caplog):
    before = _previous(root)
    # requests quotes the address in its own exceptions: that message must not travel.
    denied = requests.exceptions.ConnectionError(f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: /rss.php?cat=14&passkey={PASSKEY}")
    get = _Get(denied, denied)

    assert _run(monkeypatch, get) == 1

    assert len(get.calls) == 1
    assert (root / OUTPUT).read_bytes() == before
    assert [path.name for path in (root / OUTPUT).parent.iterdir()] == [OUTPUT.name]  # nothing new, no partial
    assert _lines(caplog, logging.ERROR) == [f"ABTorrents ETL failed: ABTorrentsError: {HOST}: no answer (ConnectionError)"]
    assert PASSKEY not in caplog.text and FEED_URL not in caplog.text
    assert not any(record.exc_info for record in caplog.records)  # no traceback: one would quote the library's exception


def test_the_library_exception_is_left_out_of_the_chain_of_ours(monkeypatch):
    denied = requests.exceptions.ConnectionError(f"Max retries exceeded with url: /rss.php?passkey={PASSKEY}")
    monkeypatch.setattr(etl.requests, "get", _Get(denied))

    with pytest.raises(etl.ABTorrentsError) as raised:
        etl.fetch_feed(FEED_URL)

    assert str(raised.value) == f"{HOST}: no answer (ConnectionError)"
    assert raised.value.__cause__ is None and raised.value.__context__ is None  # cut out, not only hidden: `from None` would keep it


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (_Response(200, LOGIN_PAGE, "text/html; charset=utf-8"), "the answer is not a feed"),
        (_Response(200, b"", None), "the answer is not a feed"),
        (_Response(200, b'{"error": "bad passkey"}', "application/json"), "the answer is not a feed"),
        (_Response(500, b"", "text/plain"), "HTTP 500"),
        (_Response(503, b"<rss></rss>", "application/rss+xml"), "HTTP 503"),
    ],
    ids=["login page", "empty body", "json error", "server error", "unavailable"],
)
def test_anything_but_a_feed_is_a_failed_run(root, monkeypatch, caplog, answer, reason):
    before = _previous(root)
    get = _Get(answer)

    assert _run(monkeypatch, get) == 1

    assert len(get.calls) == 1  # no retry either: the next cycle asks again
    assert (root / OUTPUT).read_bytes() == before
    assert [path.name for path in (root / OUTPUT).parent.iterdir()] == [OUTPUT.name]  # nothing new, no partial
    assert _lines(caplog, logging.ERROR) == [f"ABTorrents ETL failed: ABTorrentsError: {HOST}: {reason}"]


def test_an_address_that_is_not_http_fails_before_any_request(root, monkeypatch, caplog):
    monkeypatch.setenv(etl.ENV_KEY, PASSKEY)
    get = _Get(_feed())

    assert _run(monkeypatch, get) == 1

    assert get.calls == []
    assert _lines(caplog, logging.ERROR) == [f"ABTorrents ETL failed: ABTorrentsError: {etl.ENV_KEY} is not an http(s) address"] and PASSKEY not in caplog.text


def test_a_failed_write_leaves_the_previous_file_whole_and_no_partial(root, monkeypatch, caplog):
    before = _previous(root)

    def replace(*_):
        raise OSError("disk full")

    monkeypatch.setattr(etl.os, "replace", replace)
    assert _run(monkeypatch, _Get(_feed())) == 1

    assert (root / OUTPUT).read_bytes() == before
    assert [path.name for path in (root / OUTPUT).parent.iterdir()] == [OUTPUT.name]  # the partial file went with the failure
    assert _lines(caplog, logging.ERROR) == [f"ABTorrents ETL failed: cannot write {root / OUTPUT} (OSError)"]


# ---------------------------------------------------------------------------
# With the variable: the feed
# ---------------------------------------------------------------------------


def test_the_fixture_carries_the_fake_passkey_the_tests_look_for():
    """The fixture and PASSKEY must agree, or the tests that look for the key in a file look for nothing."""
    import re

    assert set(re.findall(r"passkey=(0+)", FIXTURE.read_text(encoding="utf-8"))) == {PASSKEY}
    assert f"passkey={PASSKEY}" in FEED_URL


def test_one_request_a_run_with_the_name_of_the_tool_and_nothing_else(root, monkeypatch):
    get = _Get(_feed())

    assert _run(monkeypatch, get) is None

    assert len(get.calls) == 1
    url, kwargs = get.calls[0]
    assert url == FEED_URL
    assert kwargs["headers"] == etl.HEADERS and "Watchtower" in etl.HEADERS["User-Agent"]  # the headers are the module's: nothing of the environment rides along
    assert 0 < kwargs["timeout"] <= 60


def test_the_feed_is_written_as_one_record_per_torrent_in_the_shape_of_the_tab(root, monkeypatch):
    assert _run(monkeypatch, _Get(_feed())) is None

    records = _records(root)
    assert [record["title"] for record in records] == [
        "Author One - Novel One (2019) [MP3 - 64 kbps] - Narrator A",
        "Joseph Conrad - El corazón de las tinieblas (1899) [M4B - 128 kbps]",
        "Author Three - Collection Three (2021) [FLAC]",
        "Author Four - Book Four (2020) [MP3 - 128 kbps]",
    ]  # as the feed lists them; the entry without a title is left out
    assert sorted(records[0]) == sorted(RECORD_KEYS)

    first = records[0]
    assert first["link"] == DOWNLOAD.format(4101) and first["guid"] == DOWNLOAD.format(4101)
    assert first["published"] == "2026-11-30T09:12:00+00:00"
    assert first["summary"] == 'Tamaño: 412,4 MB · Format: MP3 Bitrate: 64 kbps A novel of the sea, read in "sixteen hours".'
    assert (first["category"], first["source"]) == ("abtorrents", "abtorrents")
    assert (first["size"], first["size_bytes"], first["torrent_type"]) == ("412,4 MB", 432432432, "application/x-bittorrent")
    assert (first["tags"], first["author"], first["comments"]) == (["Audiobooks"], "", "")


def test_what_the_feed_says_of_a_torrent_is_kept(root, monkeypatch):
    assert _run(monkeypatch, _Get(_feed())) is None

    second, third, fourth = _records(root)[1:]
    assert second["author"] == "Joseph Conrad" and second["tags"] == ["Audiobooks", "Spanish"]
    assert second["comments"] == f"https://{HOST}/torrents.php?id=4102"  # the details page carries no passkey: kept as it is
    assert second["summary"] == "Tamaño: 7,0 GB · Unabridged, read in Spanish. Details"  # the HTML of the description became text
    assert second["published"] == "2026-11-29T23:05:00+00:00"  # "GMT"
    assert third["published"] == "2026-11-29T02:40:00+00:00"  # "21:40 -0500", the day after in UTC
    assert (third["size"], third["guid"]) == ("20,0 GB", "torrent-4103")  # a guid that is not a link is kept as it is
    assert fourth["summary"] == "Tamaño: 1,0 MB"  # no description: the size alone


def test_the_passkey_is_in_no_record_and_in_no_log_line(root, monkeypatch, caplog):
    assert _run(monkeypatch, _Get(_feed())) is None

    written = (root / OUTPUT).read_text(encoding="utf-8")
    assert PASSKEY not in written and FEED_URL not in written and "cat=14" not in written
    assert written.count("<passkey>") == 6  # link and guid of the first two torrents, link of the other two
    assert _lines(caplog) == ["Starting ABTorrents ETL", f"Saved 4 ABTorrents entries to {root / OUTPUT}"]  # the host would be fine; the address never


def test_a_relative_link_in_the_feed_is_completed_with_the_host_of_the_feed(root, monkeypatch):
    answer = _feed_of(f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title><link>https://{HOST}/</link><item><title>Relative</title><link>/torrents.php?id=9</link><pubDate>Mon, 30 Nov 2026 09:12:00 +0000</pubDate></item></channel></rss>')

    assert _run(monkeypatch, _Get(answer)) is None

    assert _records(root)[0]["link"] == f"https://{HOST}/torrents.php?id=9"


def test_a_credential_is_taken_out_of_the_links_by_name_and_by_value(root, monkeypatch):
    """By name: a parameter called like a credential loses its value, however short. By value: a key the feed address carries is replaced under any name."""
    answer = _feed_of(
        f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>One</title><link>https://{HOST}/a.php?auth_key=abc12345&amp;id=7</link><pubDate>Mon, 30 Nov 2026 09:12:00 +0000</pubDate></item>
<item><title>Two</title><link>https://{HOST}/b.php?u=424242&amp;tp={KEY}&amp;id=8</link><pubDate>Mon, 30 Nov 2026 09:12:00 +0000</pubDate></item>
<item><title>Three</title><link>https://{HOST}/c.php?ref={KEY}&amp;id=9</link><pubDate>Mon, 30 Nov 2026 09:12:00 +0000</pubDate></item>
</channel></rss>"""
    )
    monkeypatch.setenv(etl.ENV_KEY, f"https://{HOST}/rss.php?u=424242&tp={KEY}")

    assert _run(monkeypatch, _Get(answer)) is None

    one, two, three = _records(root)
    assert one["link"] == f"https://{HOST}/a.php?auth_key=<passkey>&id=7"  # eight characters, and still taken out: the name says credential
    assert two["link"] == f"https://{HOST}/b.php?u=<passkey>&tp=<passkey>&id=8"  # the names IPTorrents uses
    assert three["link"] == f"https://{HOST}/c.php?ref=<passkey>&id=9"  # a value of the feed address under an innocent name
    written = (root / OUTPUT).read_text(encoding="utf-8")
    assert KEY not in written and "auth_key=abc12345" not in written


def test_a_plain_word_of_the_feed_address_is_not_taken_for_a_key(root, monkeypatch):
    """A category named in the address is not a passkey: a title that says the same word stays whole."""
    monkeypatch.setenv(etl.ENV_KEY, f"https://{HOST}/rss.php?cat=audiobooks&passkey={PASSKEY}")
    answer = _feed_of(f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title><item><title>Learn Spanish with audiobooks</title><link>https://{HOST}/torrents.php?id=7</link><pubDate>Mon, 30 Nov 2026 09:12:00 +0000</pubDate></item></channel></rss>')

    assert _run(monkeypatch, _Get(answer)) is None

    assert _records(root)[0]["title"] == "Learn Spanish with audiobooks"


def test_the_feed_address_repeated_in_a_description_is_taken_out(root, monkeypatch):
    answer = _feed_of(
        f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>One</title><link>https://{HOST}/torrents.php?id=7</link><pubDate>Mon, 30 Nov 2026 09:12:00 +0000</pubDate>
<description>Your feed: {FEED_URL} - key {PASSKEY}</description></item>
</channel></rss>"""
    )

    assert _run(monkeypatch, _Get(answer)) is None

    written = (root / OUTPUT).read_text(encoding="utf-8")
    assert PASSKEY not in written and "cat=14" not in written and "Your feed: <passkey> - key <passkey>" in written


def test_a_key_in_the_path_of_the_address_is_taken_out_too(root, monkeypatch):
    key = "9f" * 16
    monkeypatch.setenv(etl.ENV_KEY, f"https://{HOST}/rss/loadRSS.php/{key}")
    answer = _feed_of(
        f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>One</title><link>https://{HOST}/rss/loadRSS.php/{key}/42</link><pubDate>Mon, 30 Nov 2026 09:12:00 +0000</pubDate></item>
</channel></rss>"""
    )

    assert _run(monkeypatch, _Get(answer)) is None

    # The link starts with the feed address and goes on: the address is not replaced whole, its key is.
    assert _records(root)[0]["link"] == f"https://{HOST}/rss/loadRSS.php/<passkey>/42"


def test_a_credential_in_the_user_info_of_the_address_is_taken_out_too(root, monkeypatch):
    monkeypatch.setenv(etl.ENV_KEY, f"https://{USER_INFO}@{HOST}/rss.php")
    answer = _feed_of(
        f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>One</title><link>https://{HOST}/torrents.php?id=7</link><pubDate>Mon, 30 Nov 2026 09:12:00 +0000</pubDate>
<description>Fetch it from https://{USER_INFO}@{HOST}/torrents.php?id=7</description></item>
</channel></rss>"""
    )

    assert _run(monkeypatch, _Get(answer)) is None

    assert _records(root)[0]["summary"] == f"Fetch it from https://<passkey>@{HOST}/torrents.php?id=7"  # another address of the same tracker: the user info alone goes


def test_a_feed_with_no_entry_writes_an_empty_list_and_says_so(root, monkeypatch, caplog):
    """A feed that is read and lists nothing is an answer: nothing new in the window, not a failed read."""
    _previous(root)
    answer = _feed_of('<?xml version="1.0"?><rss version="2.0"><channel><title>ABTorrents</title><link>https://abtorrents.example/</link><description>empty</description></channel></rss>')

    assert _run(monkeypatch, _Get(answer)) is None

    assert _records(root) == []
    assert _lines(caplog) == ["Starting ABTorrents ETL", f"ABTorrents: the feed lists no entry; an empty list is written to {root / OUTPUT}", f"Saved 0 ABTorrents entries to {root / OUTPUT}"]


def test_a_feed_whose_entries_have_no_title_writes_an_empty_list_too(root, monkeypatch):
    """What is shown is the records: entries without a title give none, and none is an empty answer as well."""
    answer = _feed_of(f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title><item><link>https://{HOST}/torrents.php?id=7</link></item></channel></rss>')

    assert _run(monkeypatch, _Get(answer)) is None

    assert _records(root) == []


def test_a_feed_that_stops_before_its_first_entry_is_a_failed_run(root, monkeypatch, caplog):
    """Its header names a feed and then the body ends: nothing was read. Not the empty answer of a feed that lists nothing."""
    before = _previous(root)
    answer = _feed_of('<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>')
    get = _Get(answer)
    message = f"ABTorrents ETL failed: ABTorrentsError: {HOST}: the feed is not well formed and no entry could be read"

    assert _run(monkeypatch, get) == 1

    assert len(get.calls) == 1  # no retry either: the next cycle asks again
    assert (root / OUTPUT).read_bytes() == before  # the previous file stays, byte for byte
    assert [path.name for path in (root / OUTPUT).parent.iterdir()] == [OUTPUT.name]  # nothing new, no partial
    assert _lines(caplog, logging.ERROR) == [message]
    assert PASSKEY not in caplog.text and FEED_URL not in caplog.text


def test_a_feed_that_is_not_well_formed_is_read_as_far_as_it_goes_with_a_warning(root, monkeypatch, caplog):
    answer = _feed_of(
        f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Good one</title><link>https://{HOST}/torrents.php?id=7</link><pubDate>Mon, 30 Nov 2026 09:12:00 +0000</pubDate></item>
<item><title>Broken & raw ampersand</title><link>https://{HOST}/torrents.php?id=8</link><pubDate>Mon, 30 Nov 2026 09:12:00 +0000</pubDate></item>
</channel></rss>"""
    )

    assert _run(monkeypatch, _Get(answer)) is None

    assert [record["title"] for record in _records(root)] == ["Good one", "Broken & raw ampersand"]  # feedparser reads on past it
    assert f"ABTorrents: {HOST}: the feed is not well formed; 2 of its entries could be read" in _lines(caplog, logging.WARNING) and PASSKEY not in caplog.text


def test_the_accents_of_a_feed_survive_without_a_charset_in_the_answer(root, monkeypatch):
    assert _run(monkeypatch, _Get(_Response(200, FIXTURE.read_bytes(), "application/xml"))) is None

    assert _records(root)[1]["title"] == "Joseph Conrad - El corazón de las tinieblas (1899) [M4B - 128 kbps]"


# ---------------------------------------------------------------------------
# Through the real HTTP stack, against a server of the test on loopback
# ---------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    body = FIXTURE.read_bytes()

    def do_GET(self):  # noqa: N802 - the name is the base class's
        self.send_response(200)
        self.send_header("Content-Type", "application/rss+xml; charset=UTF-8")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)
        self.server.paths.append(self.path)
        self.server.agents.append(self.headers.get("User-Agent"))

    def log_message(self, *_):
        return ""


def test_the_passkey_stays_out_of_the_debug_log_of_the_http_stack(root, monkeypatch, caplog):
    """urllib3 writes the request line, query string included, at DEBUG: the ETL keeps that logger at INFO for its run."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.paths, server.agents = [], []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        key = "f" * 32
        monkeypatch.setenv(etl.ENV_KEY, f"http://127.0.0.1:{server.server_address[1]}/rss.php?cat=14&passkey={key}")
        caplog.set_level(logging.DEBUG, logger="urllib3")  # what a DEBUG run of the cycle would do

        assert _exit_code() is None  # the real requests.get

        assert server.paths == [f"/rss.php?cat=14&passkey={key}"] and server.agents == [etl.HEADERS["User-Agent"]]
        assert len(_records(root)) == 4
        assert key not in caplog.text and "/rss.php" not in caplog.text  # and urllib3 stayed at INFO:
        assert logging.getLogger("urllib3").level == logging.INFO
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
