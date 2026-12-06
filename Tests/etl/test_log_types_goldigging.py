"""What the modules of ``src/etl/goldigging`` say of a failed request (T-410): the type of the error, never its message nor an address.

The message of a failed request repeats the whole address that was asked for, with its query string, and an address can
carry a credential. A line that quoted the exception printed all of it, and a traceback printed it again. Here the request is
doubled: ``requests.get``, the browser or the scraper raises an error whose message holds a made-up address with a made-up
key. The log is read then: no line at WARNING or above, nor anything captured, holds the address or the key; each line names
the class of the error; and the run ends as it ended before (the same exception, the same exit code). The line of a wrapper
that exits without raising the error again carries the frames of the error, where its traceback used to be printed.

Every address is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request leaves this file,
and every file a module writes goes to tmp_path, never data/.
"""

import logging
from typing import TypeVar
from urllib.parse import urlsplit

import pytest
import requests

from Tests.etl import etl_log_types_support as s
from src.etl.goldigging import humble_books_etl as books_etl
from src.utils.logging import StructuredFormatter, get_logger

HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"  # made up, as the address is
ADDRESS = f"https://{HOST}/list?key={KEY}"  # an address that carries the key in its query string

_Mistake = TypeVar("_Mistake", bound=BaseException)


def raised(error: _Mistake) -> _Mistake:
    """``error``, raised here and caught at once: it carries a frame, as the error of a request does when it reaches a handler."""
    with pytest.raises(type(error)) as caught:
        raise error
    return caught.value


def no_answer(address: str = ADDRESS) -> requests.exceptions.ConnectionError:
    """The error of a request nobody answered, as ``requests`` writes it: its message names the path that was asked for, the key included."""
    text = f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: {urlsplit(address).path}?key={KEY} (Caused by NameResolutionError('<urllib3.connection.HTTPSConnection object>: Failed to resolve '{HOST}' ([Errno 11001] getaddrinfo failed)'))"
    return raised(requests.exceptions.ConnectionError(text))


def refused(address: str = ADDRESS, status: int = 503) -> requests.exceptions.HTTPError:
    """The error ``raise_for_status`` leaves for a ``status``: its message repeats the whole address that was asked for."""
    answer = requests.Response()
    answer.status_code = status
    answer.reason = "Service Unavailable"
    answer.url = address
    with pytest.raises(requests.exceptions.HTTPError) as caught:
        answer.raise_for_status()
    return caught.value


def says_nothing_of_it(*texts: str) -> None:
    """``texts`` hold neither the address, nor its host, nor the key."""
    for text in texts:
        assert HOST not in text and KEY not in text and "example" not in text, text


def functions_in(frames: str) -> list[str]:
    """The function of each frame of ``frames``, the most recent call first."""
    return [line.rstrip().rsplit(" ", 1)[-1] for line in frames.splitlines() if line.startswith('  File "')]


def as_logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every record captured, as the rotating file of the project writes it."""
    return [StructuredFormatter().format(record) for record in caplog.records]


# --- Humble books: a bundle whose page cannot be read costs that bundle alone ---#

BOOKS_LOGGER = "ETL.humble_books"  # the name the base class gives the logger of the ETL


def _two_bundles(_html: str) -> list[books_etl.HumbleBundle]:
    """Two active bundles whose pages live at made-up addresses that carry the key, in place of what the parser of the index reads."""
    return [
        books_etl.HumbleBundle(title="Tech Bundle A", url=ADDRESS, humble_url="", formats=["ebook"], starts_at=None, ends_at=None),
        books_etl.HumbleBundle(title="Book Bundle B", url=f"{ADDRESS}&page=2", humble_url="", formats=["ebook"], starts_at=None, ends_at=None),
    ]


def _etl() -> books_etl.HumbleBooksETL:
    """The ETL with the two attributes its stages read; no folder is made for it."""
    etl = books_etl.HumbleBooksETL.__new__(books_etl.HumbleBooksETL)
    etl.logger = get_logger(BOOKS_LOGGER)
    etl.headers = {}
    return etl


def test_a_bundle_page_that_cannot_be_loaded_is_logged_by_its_title_and_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line of ``extract`` named the bundle by its address, the key included, and quoted the error of the request. The other bundle is still read."""
    asked: list[str] = []

    def answering(url: str, headers: dict[str, str] | None = None, timeout: int | None = None) -> requests.Response:
        asked.append(url)
        if url == ADDRESS:
            raise no_answer()
        answer = requests.Response()
        answer.status_code = 200
        answer._content = b"<h2>Active Bundles</h2>"
        return answer

    monkeypatch.setattr(books_etl.requests, "get", answering)
    monkeypatch.setattr(books_etl, "parse_active_bundles", _two_bundles)
    monkeypatch.setattr(books_etl.time, "sleep", lambda seconds: None)

    with caplog.at_level(logging.WARNING, logger=BOOKS_LOGGER):
        pages = _etl().extract()

    assert asked == [books_etl.INDEX_URL, ADDRESS, f"{ADDRESS}&page=2"]  # the request that failed was the page of the first bundle
    assert [page.bundle.title for page in pages] == ["Book Bundle B"]  # the run goes on: the failed bundle costs that bundle alone
    assert [line.message for line in s.loud(caplog, BOOKS_LOGGER)] == ["Failed to fetch bundle Tech Bundle A: ConnectionError"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_a_bundle_page_that_cannot_be_parsed_is_logged_by_its_title_and_never_by_its_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line of ``transform`` quotes a local error of the parser, which stays as it is; it named the bundle by its address."""
    first, second = _two_bundles("")
    real_parse = books_etl.parse_bundle_page

    def parsing(page: books_etl.HumbleBundlePage) -> tuple[books_etl.HumbleBundle, list[books_etl.HumbleBook]]:
        if page.bundle is first:
            raise ValueError("unrecognised page")
        return real_parse(page)

    monkeypatch.setattr(books_etl, "parse_bundle_page", parsing)
    pages = [books_etl.HumbleBundlePage(bundle=first, html="<html></html>"), books_etl.HumbleBundlePage(bundle=second, html="<html></html>")]

    with caplog.at_level(logging.WARNING, logger=BOOKS_LOGGER):
        books = _etl().transform(pages)

    assert books == []  # the page that was read holds no book: the run goes on as before
    assert [line.message for line in s.loud(caplog, BOOKS_LOGGER)] == ["Failed to read bundle Tech Bundle A: unrecognised page"]  # a local error keeps its message
    says_nothing_of_it(caplog.text, *as_logged(caplog))
