"""What the entry point of the six ETLs of ``skills_mcp`` and of the two of ``stl`` says of a failed request (T-410).

The message of a failed request repeats the whole address that was asked for, with its query string, and an address can
carry a credential. The wrapper of each entry point quoted the exception, and one line of the MakerWorld ETL quoted the error
of its browser, whose message names the page it was navigating to. Here the error reaches the handler as the error of a request
does, carrying a frame. The log is read then: no line at WARNING or above, nor anything captured, holds the address or the key;
each line names the class of the error; and the run ends as it ended before (the same exception raised again).

Every address is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request leaves this file.
"""

import logging
from types import ModuleType

import pytest
import requests
from playwright.sync_api import Error as PlaywrightError

from src.etl.skills_mcp import artifacta_etl, github_mcp_etl, linkly_etl, mcpso_etl, skills_sh_etl, smithery_etl
from src.etl.stl import makerworld_etl, printables_etl
from src.utils.logging import StructuredFormatter
from Tests.etl import etl_log_types_support as s

HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"  # made up, as the address is
ADDRESS = f"https://{HOST}/list?key={KEY}"  # an address that carries the key in its query string


def raised(error: BaseException) -> BaseException:
    """``error``, raised here and caught at once: it carries a frame, as the error of a request does when it reaches a handler."""
    with pytest.raises(type(error)) as caught:
        raise error
    return caught.value


def no_answer() -> requests.exceptions.ConnectionError:
    """The error of a request nobody answered, as ``requests`` writes it: its message names the path that was asked for, the key included."""
    return raised(requests.exceptions.ConnectionError(f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: /list?key={KEY}"))


def says_nothing_of_it(*texts: str) -> None:
    """``texts`` hold neither the address, nor its host, nor the key."""
    for text in texts:
        assert HOST not in text and KEY not in text and "example" not in text, text


def as_logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every record captured, as the rotating file of the project writes it."""
    return [StructuredFormatter().format(record) for record in caplog.records]


def failing() -> None:
    """What a run looks like when its request is not answered: it raises."""
    raise no_answer()


@pytest.mark.parametrize(
    ("module", "words"),
    [
        (artifacta_etl, "artifacta ETL failed"),
        (github_mcp_etl, "GitHub MCP Registry ETL failed"),
        (linkly_etl, "Linkly ETL failed"),
        (mcpso_etl, "mcp.so ETL failed"),
        (skills_sh_etl, "skills.sh ETL failed"),
        (smithery_etl, "Smithery ETL failed"),
        (makerworld_etl, "MakerWorld ETL failed"),
        (printables_etl, "Printables ETL failed"),
    ],
    ids=["artifacta", "github-mcp", "linkly", "mcpso", "skills-sh", "smithery", "makerworld", "printables"],
)
def test_the_wrapper_of_the_entry_point_names_the_class_of_the_error_and_raises_it_again(module: ModuleType, words: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Each wrapper logged the message of the exception, the address and the key included. It keeps raising the same error, so the trace is still printed."""
    monkeypatch.setattr(module, "run", failing)
    logger = module.logger.name

    with caplog.at_level(logging.WARNING, logger=logger), pytest.raises(requests.exceptions.ConnectionError):
        module.main()

    assert s.loud(caplog, logger) == [s.Said("ERROR", f"{words}: ConnectionError", False)]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_a_detail_that_cannot_be_read_is_logged_by_the_class_of_the_error(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line quoted the error of the request. The pass stops at the first failure and the models not asked keep no summary, as before."""
    monkeypatch.setattr(makerworld_etl, "fetch_design_summary", lambda design_id: failing())
    logger = makerworld_etl.logger.name

    with caplog.at_level(logging.WARNING, logger=logger):
        summaries = makerworld_etl.fetch_summaries({"popular": [{"id": 3679911}, {"id": 3679912}]})

    assert summaries == {"3679911": "", "3679912": ""}
    assert s.loud(caplog, logger) == [
        s.Said("WARNING", "MakerWorld did not answer the detail of design 3679911 (ConnectionError); the rest of the pass is skipped and 1 models are stored without a summary", False)
    ]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_a_listing_that_cannot_be_fetched_is_logged_by_the_class_of_the_error(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The line quoted the error of the request. The listing counts as not read and the caller keeps the last good file, as before."""
    monkeypatch.setattr(printables_etl, "_post", lambda url, payload: failing())
    logger = printables_etl.logger.name

    with caplog.at_level(logging.WARNING, logger=logger):
        assert printables_etl.fetch_printables_listing("popular") is None

    assert s.loud(caplog, logger) == [s.Said("WARNING", "Could not fetch the Printables most popular listing (ConnectionError)", False)]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


class _Page:
    """A browser page whose navigation fails."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def goto(self, url: str, **options: object) -> None:
        raise self.error


def test_a_listing_page_that_cannot_be_opened_is_logged_by_the_class_of_the_error(caplog: pytest.LogCaptureFixture) -> None:
    """The line quoted the error of the browser, whose message names the page it was navigating to. The listing counts as not read, as before."""
    error = raised(PlaywrightError(f'Page.goto: net::ERR_NAME_NOT_RESOLVED at {ADDRESS}\nCall log: navigating to "{ADDRESS}", waiting until "domcontentloaded"'))
    logger = makerworld_etl.logger.name

    with caplog.at_level(logging.WARNING, logger=logger):
        assert makerworld_etl.read_listing_page(_Page(error), "hotScore") is None

    assert s.loud(caplog, logger) == [s.Said("WARNING", "Could not read the MakerWorld hotScore listing (Error); not retrying this run", False)]
    says_nothing_of_it(caplog.text, *as_logged(caplog))
