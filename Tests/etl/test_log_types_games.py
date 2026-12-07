"""What the modules of ``src/etl/games`` say of a failed request (T-410): the type of the error, never its message nor an address.

The message of a failed request repeats the whole address that was asked for, with its query string, and an address can
carry a credential. A line that quoted the exception printed all of it, and a traceback printed it again. Here the request is
doubled: ``requests.get``, the browser or the loop runner raises an error whose message holds a made-up address with a
made-up key. The log is read then: no line at WARNING or above, nor anything captured, holds the address or the key; each line
names the class of the error; and the run ends as it ended before (the same exception, the same exit code). The line of a
wrapper that exits without raising the error again carries the frames of the error, where its traceback used to be printed.

Every address is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request leaves this file,
and every file a module writes goes to tmp_path, never data/.
"""

import asyncio
import json
import logging
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, TypeVar
from urllib.parse import urlsplit

import pytest
import requests
from playwright.async_api import Error as PlaywrightError

from Tests.conftest import run_coroutine
from Tests.etl import etl_log_types_support as s
from src.etl.games import exchange_rates as rates
from src.etl.games import games_get_eshop_jp as eshop
from src.etl.games import games_get_ggdeals_bundles as gg
from src.etl.games import games_get_gift_cards as cards
from src.etl.games import games_get_humblebundles as humble
from src.etl.games import games_get_isthereanydeal_api as itad
from src.etl.games import games_get_itchio_trending as itchio
from src.etl.games import games_get_key_shops as keys
from src.etl.games import games_tracker_common as common
from src.exceptions.base import error_text
from src.utils.logging import StructuredFormatter

HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"  # made up, as the address is
ADDRESS = f"https://{HOST}/list?key={KEY}"  # an address that carries the key in its query string

_Mistake = TypeVar("_Mistake", bound=BaseException)


def raised(error: _Mistake) -> _Mistake:
    """``error``, raised here and caught at once: it carries a frame, as the error of a request does when it reaches a handler."""
    with pytest.raises(type(error)) as caught:
        raise error
    return caught.value


def says_nothing_of_it(*texts: str) -> None:
    """``texts`` hold neither the address, nor its host, nor the key."""
    for text in texts:
        assert HOST not in text and KEY not in text and "example" not in text, text


def functions_in(frames: str) -> list[str]:
    """The function of each frame of ``frames``, the outermost call first and the most recent call last, as a traceback prints them."""
    return [line.rstrip().rsplit(" ", 1)[-1] for line in frames.splitlines() if line.startswith('  File "')]


def as_logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every record captured, as the rotating file of the project writes it."""
    return [StructuredFormatter().format(record) for record in caplog.records]


# --- Humble Bundle: the browser ---#

HUMBLE = humble.logger.name  # the name the module gives its logger


def navigation_that_times_out() -> PlaywrightError:
    """What the browser raises when a page does not load, as Playwright writes it: its call log names the address, the key included."""
    return raised(PlaywrightError(f'Page.goto: Timeout 60000ms exceeded.\nCall log:\n  - navigating to "{ADDRESS}", waiting until "load"'))


class _PageThatCannotOpen:
    """A page of the browser whose every navigation fails with one error."""

    def __init__(self, error: BaseException) -> None:
        self.error = error

    async def goto(self, url: str, timeout: int | None = None) -> None:
        raise self.error


class _BrowserThatCannotStart:
    """``async_playwright()`` when the browser cannot be launched: every launch fails with one error."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.chromium = self

    async def __aenter__(self) -> "_BrowserThatCannotStart":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def launch(self, **options: Any) -> None:
        raise self.error


@pytest.fixture()
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path`` for the modules of the package: no file and no folder lands under data/ of the checkout."""
    monkeypatch.setattr(humble, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(humble, "ensure_directories", lambda directories: None)
    return tmp_path


def test_a_listing_that_cannot_be_opened_is_logged_by_its_type_and_never_by_its_address(root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line of a listing that could not be scraped named the listing by its address and quoted the error of the browser."""
    error = navigation_that_times_out()

    with caplog.at_level(logging.WARNING, logger=HUMBLE):
        run_coroutine(humble.HumbleBundleScraper()._process_single_bundle_url(_PageThatCannotOpen(error), ADDRESS, "games", []))

    assert [line.message for line in s.loud(caplog, HUMBLE)] == ["Error scraping games bundles: Error"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_a_run_whose_browser_cannot_start_keeps_the_frames_of_the_error_and_fails(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line of the main try-block printed a traceback, with the message of the error in it. It carries the frames now; nothing was read, so the run fails as before."""
    error = navigation_that_times_out()
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: _BrowserThatCannotStart(error))

    with caplog.at_level(logging.WARNING, logger=HUMBLE):
        with pytest.raises(RuntimeError, match="read nothing"):
            run_coroutine(humble.get_humblebundle_data_async())

    said = s.loud(caplog, HUMBLE)
    assert [line.message.split("\n", 1)[0] for line in said] == ["Error in scrape_bundles main try-block: Error", "All scraping methods failed"]
    assert said[0].traceback is False  # no traceback object on the record either: it quotes every message of the chain
    frames = said[0].message
    assert frames.startswith("Error in scrape_bundles main try-block: Error\nTraceback (most recent call last):\n")
    assert functions_in(frames) == ["scrape_bundles", "_setup_playwright", "launch", "raised"]  # where the error was raised, and through what it came
    assert frames.rstrip("\n").endswith("playwright._impl._errors.Error: Error")  # the class, then what error_text says
    says_nothing_of_it(frames, caplog.text, *as_logged(caplog))


def test_the_sync_entry_logs_the_type_and_raises_the_same_error(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """``get_humblebundle_data`` re-raises: the run fails as before, and its line says the class of the error."""
    error = navigation_that_times_out()

    async def failing() -> list[dict[str, Any]]:
        raise error

    monkeypatch.setattr(humble, "get_humblebundle_data_async", failing)
    monkeypatch.setattr(asyncio, "run", run_coroutine)

    with caplog.at_level(logging.WARNING, logger=HUMBLE):
        with pytest.raises(PlaywrightError) as failed:
            humble.get_humblebundle_data()

    assert failed.value is error
    assert [line.message for line in s.loud(caplog, HUMBLE)] == ["Error in get_humblebundle_data: Error"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_a_failed_run_of_the_async_entry_is_logged_by_its_type_and_exits_one(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """``main_async`` ends with ``sys.exit(1)``: as before, and its line says the class of the error."""
    error = navigation_that_times_out()

    async def failing() -> list[dict[str, Any]]:
        raise error

    monkeypatch.setattr(humble, "get_humblebundle_data_async", failing)

    with caplog.at_level(logging.WARNING, logger=HUMBLE):
        with pytest.raises(SystemExit) as stopped:
            run_coroutine(humble.main_async())

    assert stopped.value.code == 1
    assert [line.message for line in s.loud(caplog, HUMBLE)] == ["Error during Humble Bundle ETL process: Error"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_the_wrapper_of_the_script_keeps_the_frames_and_exits_one(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """``main`` ends with ``sys.exit(1)`` without raising the error again, and its line printed the message: when the message goes, the frames must stay."""
    error = navigation_that_times_out()

    def refusing(coroutine: Any) -> None:
        """What escapes the loop reaches the handler of ``main``: the loop runner stands in for it here and raises the error."""
        coroutine.close()  # nothing runs: no coroutine is left awaiting
        raise error

    monkeypatch.setattr(asyncio, "run", refusing)

    with caplog.at_level(logging.WARNING, logger=HUMBLE):
        with pytest.raises(SystemExit) as stopped:
            humble.main()

    assert stopped.value.code == 1
    said = s.loud(caplog, HUMBLE)
    assert [line.message.split("\n", 1)[0] for line in said] == ["Unhandled exception: Error"]
    assert said[0].traceback is False
    frames = said[0].message
    assert frames.startswith("Unhandled exception: Error\nTraceback (most recent call last):\n")
    assert functions_in(frames) == ["main", "refusing", "raised"]  # through main, from the loop runner, where the error was raised
    assert frames.rstrip("\n").endswith("playwright._impl._errors.Error: Error")
    says_nothing_of_it(frames, caplog.text, *as_logged(caplog))


# --- The trackers of games_tracker_common: a source that cannot be read ends the run ---#

TRACKERS = common.logger.name  # the trackers of the package log under the name of their shared helpers


def no_answer() -> requests.exceptions.ConnectionError:
    """The error of a request nobody answered, as ``requests`` writes it: its message names the path that was asked for, the key included."""
    text = f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: {urlsplit(ADDRESS).path}?key={KEY} (Caused by NameResolutionError('<urllib3.connection.HTTPSConnection object>: Failed to resolve '{HOST}' ([Errno 11001] getaddrinfo failed)'))"
    return raised(requests.exceptions.ConnectionError(text))


def site_that(monkeypatch: pytest.MonkeyPatch, client: ModuleType, answer: BaseException | int) -> list[str]:
    """Make ``client.get`` (the module ``requests`` a tracker asks through) raise ``answer``, or answer with it as the status; returns what was asked."""
    asked: list[str] = []

    def asking(url: str, **options: object) -> requests.Response:
        asked.append(url)
        if isinstance(answer, BaseException):
            raise answer
        response = requests.Response()
        response.status_code = answer
        return response

    monkeypatch.setattr(client, "get", asking)
    monkeypatch.setattr(common.time, "sleep", lambda seconds: None)  # the pause before a request is not waited for here
    return asked


def fails_with(mistake: BaseException) -> Callable[..., list[dict[str, Any]]]:
    """A ``collect`` for a tracker that raises ``mistake``: what reaches the last handler of a run when a stage fails in another way than a source."""

    def collect(previous: object, now_iso: str, *rest: object, **options: object) -> list[dict[str, Any]]:
        raise mistake

    return collect


def a_local_error() -> ValueError:
    """An error of the parser, whose message names no address."""
    return raised(ValueError("the answer holds no price"))


def an_error_naming_the_address() -> ValueError:
    """A local error whose message quotes the address that was asked for, the key included."""
    return raised(ValueError(f"the answer of {ADDRESS} is not a list"))


def over_a_request_error() -> KeyError:
    """A local error raised while the error of a request was being handled: the chain holds the two."""
    try:
        raise no_answer()
    except requests.exceptions.ConnectionError as request_error:
        with pytest.raises(KeyError) as caught:
            raise KeyError("prices") from request_error
        return caught.value


@pytest.fixture()
def tracker_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path`` for the shared helpers of the trackers: the previous file is looked for there, and nothing lands under data/ of the checkout."""
    monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(common, "ensure_directories", lambda directories: None)
    (tmp_path / "data" / "games").mkdir(parents=True)  # where a tracker looks for its previous file
    return tmp_path


def wrapped(etl: ModuleType, words: str, text: str, caplog: pytest.LogCaptureFixture) -> tuple[int, str]:
    """Run ``etl`` whose stage raises, and give the exit code and the one line the run ends with: ``words``, then ``text``, then the frames of the error."""
    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        with pytest.raises(SystemExit) as stopped:
            etl.main()

    assert stopped.value.code == 1
    said = s.loud(caplog, TRACKERS)
    assert [line.message.split("\n", 1)[0] for line in said] == [f"{words}: {text}"]
    assert said[0].traceback is False  # no traceback object on the record either: it quotes every message of the chain
    frames = said[0].message
    assert frames.startswith(f"{words}: {text}\nTraceback (most recent call last):\n")
    assert functions_in(frames)[-3:-1] == ["main", "collect"]  # the error that ends the run came through the entry point, from the stage that raised
    says_nothing_of_it(frames, caplog.text, *as_logged(caplog))
    return stopped.value.code, frames


# --- eShop JP sales ---#

ESHOP = "eShop JP sales ETL failed"


def test_a_source_that_does_not_answer_raises_its_error_without_the_request_error_beneath_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """The error of the request used to be chained under the error of the source. Chained, it made ``error_text`` give the class alone, and a traceback printed its message, which names the address."""
    site_that(monkeypatch, common.requests, no_answer())

    with pytest.raises(common.SourceError, match=r"no answer \(ConnectionError\)") as failed:
        common.fetch_page(ADDRESS)

    assert failed.value.__cause__ is None and failed.value.__suppress_context__
    assert error_text(failed.value) == "SourceError: no answer (ConnectionError)"  # the address cut, the class of the request error kept


@pytest.mark.parametrize(("answer", "said"), [(no_answer, "SourceError: no answer (ConnectionError)"), (lambda: 403, "SourceRefused: HTTP 403")], ids=["no-answer", "refused"])
def test_eshop_a_store_that_cannot_be_read_ends_the_run_and_its_line_names_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, answer: Callable[[], BaseException | int], said: str) -> None:
    """The last line of the run named the store by its address, the key included. The run exits 1, as before, and the line says the class of the source error and what it says once its address is cut."""
    monkeypatch.setattr(eshop, "LISTING_URL", ADDRESS)
    asked = site_that(monkeypatch, common.requests, answer())

    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        with pytest.raises(SystemExit) as stopped:
            eshop.main()

    assert stopped.value.code == 1
    assert asked == [f"{ADDRESS}?{eshop.LISTING_PARAMS}&page=1"]  # it stops at the first page: no retry, no price call, no rate either
    assert [line.message for line in s.loud(caplog, TRACKERS)] == [f"{ESHOP}: {said}"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@pytest.mark.parametrize(("failing", "text"), [(a_local_error, "ValueError: the answer holds no price"), (an_error_naming_the_address, "ValueError"), (over_a_request_error, "KeyError")], ids=["local-error", "naming-the-address", "over-a-request-error"])
def test_eshop_what_else_fails_the_run_keeps_the_frames_of_the_error_and_exits_one(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, failing: Callable[[], BaseException], text: str) -> None:
    """The last handler of the run ends with ``sys.exit(1)`` without raising the error again, and its line printed the message, with a traceback next to it. The frames stay; a local error keeps its message, one that names an address or has a request error beneath it gives its class alone."""
    monkeypatch.setattr(eshop, "collect", fails_with(failing()))

    _, frames = wrapped(eshop, ESHOP, text, caplog)

    if text == "KeyError":
        assert functions_in(frames) == ["over_a_request_error", "raised", "main", "collect", "over_a_request_error"]  # the error of the request first, then the error raised over it
        assert frames.count("\nTraceback (most recent call last):\n") == 2 and "requests.exceptions.ConnectionError: ConnectionError" in frames  # the class of the request error, never its message
    else:
        assert functions_in(frames) == ["main", "collect", "raised"]
    assert frames.rstrip("\n").endswith(f": {text}")  # the class, then what error_text says


# --- Gift cards: a shelf that cannot be read costs that shelf ---#

CARDS = "Gift card deals ETL failed"
_Answer = str | int | BaseException  # a page, a status, or an error the request raises


class Shop:
    """The two shops: each address is answered as the test mapped it, and what was asked is remembered."""

    def __init__(self, answers: dict[str, _Answer]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def get(self, url: str, **options: object) -> requests.Response:
        self.asked.append(url)
        answer = self.answers[url]
        if isinstance(answer, BaseException):
            raise answer
        response = requests.Response()
        response.status_code = answer if isinstance(answer, int) else 200
        response._content = answer.encode("utf-8") if isinstance(answer, str) else b""
        return response


def shop_that(monkeypatch: pytest.MonkeyPatch, **answers: _Answer) -> Shop:
    """The two shops answer through ``requests.get`` as mapped; the pause before a request is not waited for here."""
    shop = Shop(answers)
    monkeypatch.setattr(common.requests, "get", shop.get)
    monkeypatch.setattr(common.time, "sleep", lambda seconds: None)
    return shop


ENEBA_PSN = "Eneba shelf psn-gift-cards"
ENEBA_NINTENDO = "Eneba shelf nintendo-gift-cards"
IG_NINTENDO = "Instant Gaming shelf nintendo"
SHELVES = (ENEBA_PSN, ENEBA_NINTENDO, IG_NINTENDO)
# The three shelves, at addresses that carry the key in their query string (the module adds the path to the base of each shop)
ENEBA_PSN_ADDRESS = f"https://{HOST}?key={KEY}/es/store/psn-gift-cards"
ENEBA_NINTENDO_ADDRESS = f"https://{HOST}?key={KEY}/es/store/nintendo-gift-cards"
IG_NINTENDO_ADDRESS = f"https://{HOST}?key={KEY}/es/nintendo/tarjetas-regalo/"
SHELF_ADDRESSES = (ENEBA_PSN_ADDRESS, ENEBA_NINTENDO_ADDRESS, IG_NINTENDO_ADDRESS)


def three_shelves(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tracker reads two shelves of Eneba and one of Instant Gaming, at the addresses above; their names stay the real ones."""
    monkeypatch.setattr(cards, "ENEBA_BASE", f"https://{HOST}?key={KEY}")
    monkeypatch.setattr(cards, "ENEBA_CATEGORIES", ("psn-gift-cards", "nintendo-gift-cards"))
    monkeypatch.setattr(cards, "IG_BASE", f"https://{HOST}?key={KEY}")
    monkeypatch.setattr(cards, "IG_CATEGORIES", (("nintendo", "Nintendo eShop"),))
    monkeypatch.setattr(cards, "utc_now_iso", lambda: "2026-11-28T06:00:00+00:00")


def an_empty_eneba_shelf() -> str:
    """A Eneba page whose embedded state holds a search without products: a shelf without a card, which is an answer."""
    return '<!DOCTYPE html><html><head><script id="__APOLLO_STATE__" type="application/json">{"ROOT_QUERY": {"search(x)": {"results": {"edges": []}}}}</script></head></html>'


def an_empty_ig_shelf() -> str:
    """A listing of Instant Gaming without a tile: a shelf without a card, which is an answer."""
    return '<!DOCTYPE html><html><body><div class="listing-items search"></div></body></html>'


def an_ig_shelf_holding(card: str, title: str) -> str:
    """A listing of Instant Gaming with one tile: the card at ``card``, its face value in its name, with a price."""
    return f'<html><body><div class="listing-items search"><article class="item"><a class="cover " href="{card}" title="comprar {title}"></a><div class="title" title="{title}"></div><div class="discount"> -7% </div><div class=" price "> 13.95&nbsp;€ </div></article></div></body></html>'


def test_cards_a_shelf_that_is_refused_is_logged_by_its_name_and_the_type_of_the_error_and_costs_that_shelf(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line of a shelf that could not be read named the shelf by its address, the key included. The other shelves are read, nothing is stored of the error, and the run ends 0, as before."""
    three_shelves(monkeypatch)
    shop = shop_that(monkeypatch, **{ENEBA_PSN_ADDRESS: 403, ENEBA_NINTENDO_ADDRESS: an_empty_eneba_shelf(), IG_NINTENDO_ADDRESS: an_empty_ig_shelf()})
    previous = tracker_root / "data" / "games" / f"{cards.OUTPUT_NAME}.json"
    previous.write_text('[{"card_id": "eneba:kept", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        cards.main()  # exit 0: two shelves of three were read

    assert shop.asked == list(SHELF_ADDRESSES)  # every shelf is asked for, the refused one once
    assert [line.message for line in s.loud(caplog, TRACKERS)] == [
        f"Could not read the {ENEBA_PSN}: SourceRefused: HTTP 403",
        "1 of 3 shelves could not be read; the cards of the others are saved",
        "No gift cards under their face value to record: the previous gift_card_deals.json stays as it was",
    ]
    assert sorted(path.name for path in previous.parent.iterdir()) == [previous.name]  # nothing new is written: no error is kept in a record
    assert previous.read_text(encoding="utf-8") == '[{"card_id": "eneba:kept", "title": "the previous file"}]'  # and the previous file stays as it was
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@pytest.mark.parametrize(("answer", "said"), [(lambda: 403, "SourceRefused: HTTP 403"), (no_answer, "SourceError: no answer (ConnectionError)")], ids=["refused", "no-answer"])
def test_cards_when_not_one_shelf_can_be_read_the_run_fails_and_no_line_names_an_address(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, answer: Callable[[], _Answer], said: str) -> None:
    """Each shelf is logged and the run ends with the first failure: every line named the address of its shelf, and the last one said it again."""
    three_shelves(monkeypatch)
    shop = shop_that(monkeypatch, **{address: answer() for address in SHELF_ADDRESSES})
    previous = tracker_root / "data" / "games" / f"{cards.OUTPUT_NAME}.json"
    previous.write_text('[{"card_id": "eneba:kept", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        with pytest.raises(SystemExit) as stopped:
            cards.main()

    assert stopped.value.code == 1  # the scheduler counts a run that read nothing as failed, as before
    assert shop.asked == list(SHELF_ADDRESSES)  # every shelf once: nothing retries
    assert [line.message for line in s.loud(caplog, TRACKERS)] == [f"Could not read the {shelf}: {said}" for shelf in SHELVES] + [f"{CARDS}: {said}"]  # the first failure ends the run
    assert sorted(path.name for path in previous.parent.iterdir()) == [previous.name]  # the previous file stays, and nothing new is written
    assert previous.read_text(encoding="utf-8") == '[{"card_id": "eneba:kept", "title": "the previous file"}]'
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@pytest.mark.parametrize(("failing", "text"), [(a_local_error, "ValueError: the answer holds no price"), (an_error_naming_the_address, "ValueError"), (over_a_request_error, "KeyError")], ids=["local-error", "naming-the-address", "over-a-request-error"])
def test_cards_what_else_fails_the_run_keeps_the_frames_of_the_error_and_exits_one(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, failing: Callable[[], BaseException], text: str) -> None:
    """The last handler of the run ends with ``sys.exit(1)`` without raising the error again, and its line printed the message, with a traceback next to it. The frames stay; a local error keeps its message, one that names an address or has a request error beneath it gives its class alone."""
    monkeypatch.setattr(cards, "collect", fails_with(failing()))

    _, frames = wrapped(cards, CARDS, text, caplog)

    assert functions_in(frames) == (["over_a_request_error", "raised", "main", "collect", "over_a_request_error"] if text == "KeyError" else ["main", "collect", "raised"])
    assert frames.rstrip("\n").endswith(f": {text}")  # the class, then what error_text says


CARD_PAGE = f"https://{HOST}/es/{KEY}-comprar-tarjeta-nintendo-eshop-15eur-switch/"  # the page of a card: the key in its path
CARD_TITLE = "Tarjeta Nintendo eShop 15€"


def test_cards_a_card_page_that_states_no_product_is_named_by_its_title_and_never_by_its_address(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The shelf is the only one, and the page of its card is not a product page: a failed run, as before. Both lines named the card by the address of its page."""
    three_shelves(monkeypatch)
    monkeypatch.setattr(cards, "ENEBA_CATEGORIES", ())
    shop = shop_that(monkeypatch, **{IG_NINTENDO_ADDRESS: an_ig_shelf_holding(CARD_PAGE, CARD_TITLE), CARD_PAGE: "<html><body>a page that states no product</body></html>"})

    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        with pytest.raises(SystemExit) as stopped:
            cards.main()

    assert stopped.value.code == 1
    assert shop.asked == [IG_NINTENDO_ADDRESS, CARD_PAGE]
    said = f"SourceError: Instant Gaming: {CARD_TITLE} has no product model"
    assert [line.message for line in s.loud(caplog, TRACKERS)] == [f"Could not read the {IG_NINTENDO}: {said}", f"{CARDS}: {said}"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_cards_a_card_that_comes_without_a_title_is_named_by_a_fixed_word_and_never_by_its_address(monkeypatch: pytest.MonkeyPatch, tracker_root: Path) -> None:
    """No tile reaches the line without a title today: one whose name states no value stays out before. The day one does, its line must not fall back on the address."""
    three_shelves(monkeypatch)
    shop_that(monkeypatch, **{IG_NINTENDO_ADDRESS: an_empty_ig_shelf(), CARD_PAGE: "<html><body>a page that states no product</body></html>"})
    monkeypatch.setattr(cards, "parse_ig_tiles", lambda page: [{"url": CARD_PAGE, "title": "", "price": 13.95}])
    monkeypatch.setattr(cards, "face_value_eur", lambda name: 15.0)  # the tile passes for a card, whatever its name

    with pytest.raises(common.SourceError) as failed:
        cards.read_ig_shelf("nintendo", "Nintendo eShop")

    assert error_text(failed.value) == "SourceError: Instant Gaming: an unknown card has no product model"
    says_nothing_of_it(str(failed.value))


# --- Key shops: the daily selection of Instant Gaming ---#

KEYS = "Key shop deals ETL failed"
STORES = [(no_answer, "SourceError: no answer (ConnectionError)"), (lambda: 403, "SourceRefused: HTTP 403")]


@pytest.mark.parametrize(("answer", "said"), STORES, ids=["no-answer", "refused"])
def test_keys_a_shop_that_cannot_be_read_ends_the_run_and_its_line_names_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, answer: Callable[[], BaseException | int], said: str) -> None:
    """The last line of the run named the selection by its address, the key included. The run exits 1, as before, and the line says the class of the source error and what it says once its address is cut."""
    monkeypatch.setattr(keys, "DAILY_DEALS_URL", ADDRESS)
    asked = site_that(monkeypatch, common.requests, answer())

    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        with pytest.raises(SystemExit) as stopped:
            keys.main()

    assert stopped.value.code == 1
    assert asked == [ADDRESS]  # it stops at the selection: no retry, no page of a game
    assert [line.message for line in s.loud(caplog, TRACKERS)] == [f"{KEYS}: {said}"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@pytest.mark.parametrize(("failing", "text"), [(a_local_error, "ValueError: the answer holds no price"), (an_error_naming_the_address, "ValueError"), (over_a_request_error, "KeyError")], ids=["local-error", "naming-the-address", "over-a-request-error"])
def test_keys_what_else_fails_the_run_keeps_the_frames_of_the_error_and_exits_one(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, failing: Callable[[], BaseException], text: str) -> None:
    """The last handler of the run ends with ``sys.exit(1)`` without raising the error again, and its line printed the message, with a traceback next to it. The frames stay; a local error keeps its message, one that names an address or has a request error beneath it gives its class alone."""
    monkeypatch.setattr(keys, "collect", fails_with(failing()))

    _, frames = wrapped(keys, KEYS, text, caplog)

    assert functions_in(frames) == (["over_a_request_error", "raised", "main", "collect", "over_a_request_error"] if text == "KeyError" else ["main", "collect", "raised"])
    assert frames.rstrip("\n").endswith(f": {text}")  # the class, then what error_text says


GAME_PAGE = f"https://{HOST}/es/{KEY}-comprar-little-nightmares-iii-deluxe-edition-pc-steam/"  # the page of a game: the key in its path
GAME_TITLE = "Little Nightmares III Deluxe Edition - PC (Steam)"
NOT_A_PRODUCT_PAGE = "<html><body>a page that states no product</body></html>"


def test_keys_a_game_page_that_states_no_product_is_named_by_its_title_and_never_by_its_address(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The selection holds one game, and the page of the game is not a product page: a failed run, as before. The line named the game by the address of its page."""
    monkeypatch.setattr(keys, "DAILY_DEALS_URL", ADDRESS)
    shop = shop_that(monkeypatch, **{ADDRESS: an_ig_shelf_holding(GAME_PAGE, GAME_TITLE), GAME_PAGE: NOT_A_PRODUCT_PAGE})

    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        with pytest.raises(SystemExit) as stopped:
            keys.main()

    assert stopped.value.code == 1
    assert shop.asked == [ADDRESS, GAME_PAGE]
    assert [line.message for line in s.loud(caplog, TRACKERS)] == [f"{KEYS}: SourceError: Instant Gaming: {GAME_TITLE} has no product model"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_keys_a_game_that_comes_without_a_title_is_named_by_a_fixed_word_and_never_by_its_address(monkeypatch: pytest.MonkeyPatch, tracker_root: Path) -> None:
    """No tile reaches the line without a title today. The day one does, its line must not fall back on the address."""
    monkeypatch.setattr(keys, "DAILY_DEALS_URL", ADDRESS)
    shop_that(monkeypatch, **{ADDRESS: an_empty_ig_shelf(), GAME_PAGE: NOT_A_PRODUCT_PAGE})
    monkeypatch.setattr(keys, "parse_ig_tiles", lambda page: [{"url": GAME_PAGE, "title": "", "discount_label": 50, "price": 9.99}])

    with pytest.raises(common.SourceError) as failed:
        keys.collect([], "2026-11-28T06:00:00+00:00")

    assert error_text(failed.value) == "SourceError: Instant Gaming: an unknown game has no product model"
    says_nothing_of_it(str(failed.value))


# --- IsThereAnyDeal: the deals of its list, behind a key the user opts into ---#

ITAD = "IsThereAnyDeal ETL failed"
APIS = [(no_answer, "SourceError: no answer (ConnectionError)"), (lambda: 403, "SourceError: HTTP 403, the key was not accepted"), (lambda: 429, "SourceError: HTTP 429, the API is limiting this key"), (lambda: 500, "SourceError: HTTP 500")]


@pytest.mark.parametrize(("answer", "said"), APIS, ids=["no-answer", "key-not-accepted", "limiting", "server-error"])
def test_itad_an_api_that_cannot_be_read_ends_the_run_and_its_line_names_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, answer: Callable[[], BaseException | int], said: str) -> None:
    """The last line of the run named the API by its address. The run exits 1, as before, and the line says the class of the source error and what it says once its address is cut: a key the API does not take is still told from a limit."""
    monkeypatch.setenv(itad.ENV_KEY, KEY)  # made up as well: the key of the API travels in a header, and no line may hold it either
    monkeypatch.setattr(itad, "API_URL", ADDRESS)
    asked = site_that(monkeypatch, itad.requests, answer())

    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        with pytest.raises(SystemExit) as stopped:
            itad.main()

    assert stopped.value.code == 1
    assert len(asked) == 1  # no retry
    assert [line.message for line in s.loud(caplog, TRACKERS)] == [f"{ITAD}: {said}"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_itad_a_request_error_that_quotes_the_key_is_named_by_its_class_alone(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """``requests`` refuses a header it cannot take by an error whose message can quote the value: the key. The module keeps the class of that error, and chains none of it under the error of the source."""
    monkeypatch.setenv(itad.ENV_KEY, KEY)
    monkeypatch.setattr(itad, "API_URL", ADDRESS)
    site_that(monkeypatch, itad.requests, raised(requests.exceptions.InvalidHeader(f"Invalid leading whitespace in header value: 'ITAD-API-Key': {KEY}, asked for {ADDRESS}")))

    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        with pytest.raises(SystemExit) as stopped:
            itad.main()

    assert stopped.value.code == 1
    assert [line.message for line in s.loud(caplog, TRACKERS)] == [f"{ITAD}: SourceError: no answer (InvalidHeader)"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


@pytest.mark.parametrize(("failing", "text"), [(a_local_error, "ValueError: the answer holds no price"), (an_error_naming_the_address, "ValueError"), (over_a_request_error, "KeyError")], ids=["local-error", "naming-the-address", "over-a-request-error"])
def test_itad_what_else_fails_the_run_keeps_the_frames_of_the_error_and_exits_one(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, failing: Callable[[], BaseException], text: str) -> None:
    """The last handler of the run ends with ``sys.exit(1)`` without raising the error again, and its line printed the message, with a traceback next to it. The frames stay; a local error keeps its message, one that names an address or has a request error beneath it gives its class alone."""
    monkeypatch.setenv(itad.ENV_KEY, KEY)
    monkeypatch.setattr(itad, "collect", fails_with(failing()))

    _, frames = wrapped(itad, ITAD, text, caplog)

    assert functions_in(frames) == (["over_a_request_error", "raised", "main", "collect", "over_a_request_error"] if text == "KeyError" else ["main", "collect", "raised"])
    assert frames.rstrip("\n").endswith(f": {text}")  # the class, then what error_text says


# --- The exchange rate of the eShop JP prices: a rate that could not be read is a warning, never a failed run ---#

NOW_RATE = "2026-12-06T10:00:00+00:00"
KEPT = {"base": "JPY", "quote": "EUR", "rate": 0.0057205, "date": "2026-11-27", "source": "ecb", "fetched_at": "2026-12-05T10:00:00+00:00"}  # the rate a run before kept on disk
RATE_READINGS = [
    pytest.param(lambda: 403, "SourceRefused: HTTP 403", id="refused"),
    pytest.param(no_answer, "SourceError: no answer (ConnectionError)", id="no-answer"),
    pytest.param(lambda: b"<html>a page in place of the rate</html>", "unexpected answer (JSONDecodeError)", id="not-json"),  # a local error of the parser, which stays as it was
]


def rate_api_that(monkeypatch: pytest.MonkeyPatch, answer: BaseException | int | bytes) -> list[str]:
    """Make the rate API refuse with the status ``answer``, raise it, or answer 200 with it as the body; returns what was asked."""
    asked: list[str] = []

    def asking(url: str, **options: object) -> requests.Response:
        asked.append(url)
        if isinstance(answer, BaseException):
            raise answer
        response = requests.Response()
        response.status_code = 200 if isinstance(answer, bytes) else answer
        response._content = answer if isinstance(answer, bytes) else b""
        return response

    monkeypatch.setattr(common.requests, "get", asking)
    monkeypatch.setattr(common.time, "sleep", lambda seconds: None)
    return asked


@pytest.mark.parametrize("kept", [True, False], ids=["a-rate-kept", "no-rate-kept"])
@pytest.mark.parametrize(("answer", "said"), RATE_READINGS)
def test_rates_a_rate_that_cannot_be_read_is_logged_by_what_the_api_did_and_never_by_its_address(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, answer: Callable[[], BaseException | int | bytes], said: str, kept: bool) -> None:
    """A rate that could not be read is one warning, by whether a rate was kept on disk or none was, and each of the two quoted the message of the error of the source, which was built with the address of the rate API. The line says now what ``error_text`` keeps of it; the run converts with the rate kept on disk, or leaves the prices in yen, as before."""
    path = tracker_root / "data" / "games" / f"{rates.RATE_NAME}.json"
    if kept:
        path.write_text(json.dumps(KEPT), encoding="utf-8")
    monkeypatch.setattr(rates, "RATE_URL", ADDRESS)  # the address the module asks, made up as the rest: the key in its query string
    asked = rate_api_that(monkeypatch, answer())

    with caplog.at_level(logging.WARNING, logger=TRACKERS):
        rate = rates.current_rate(NOW_RATE)

    assert asked == [ADDRESS]  # asked once: nothing is retried
    expected = f"exchange rate: {said}; converting with the {rates.SOURCE} rate of 2026-11-27 kept on disk" if kept else f"exchange rate: {said}, and no rate kept on disk: prices stay in yen"
    assert [line.message for line in s.loud(caplog, TRACKERS)] == [expected]
    if kept:
        assert rate is not None and (rate.rate, rate.date) == (0.0057205, "2026-11-27")  # the run converts with the rate it kept
        assert path.read_text(encoding="utf-8") == json.dumps(KEPT)  # and the file on disk is as it was
    else:
        assert rate is None and not path.exists()  # the prices stay in yen
    says_nothing_of_it(caplog.text, *as_logged(caplog))


# --- GG.deals bundles: the active bundles, behind a key the user opts into ---#

GGDEALS = gg.logger.name  # the script names its logger itself: the orchestrator runs it by its path
GGDEALS_FAILED = "GG.deals bundles ETL failed"
GG_APIS = [(no_answer, "SourceError: no answer (ConnectionError)"), (lambda: 403, "SourceError: HTTP 403, the key was not accepted"), (lambda: 429, "SourceError: HTTP 429, the API is limiting this key"), (lambda: 500, "SourceError: HTTP 500")]


@pytest.mark.parametrize(("answer", "said"), GG_APIS, ids=["no-answer", "key-not-accepted", "limiting", "server-error"])
def test_ggdeals_an_api_that_cannot_be_read_ends_the_run_and_its_line_names_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, tracker_root: Path, caplog: pytest.LogCaptureFixture, answer: Callable[[], BaseException | int], said: str) -> None:
    """The last line of the run named the API by its address before the message. The run exits 1, as before, and the line says the class of the source error and what it says once its address is cut."""
    monkeypatch.setenv(gg.ENV_KEY, KEY)
    monkeypatch.setattr(gg, "API_URL", f"{ADDRESS}/bundles/")  # the address the errors of the module are built with: made up, the key in its query string
    asked = site_that(monkeypatch, gg.requests, answer())

    with caplog.at_level(logging.WARNING, logger=GGDEALS):
        with pytest.raises(SystemExit) as stopped:
            gg.main()

    assert stopped.value.code == 1
    assert asked == [f"{ADDRESS}/bundles/"]  # asked once: no retry
    assert [line.message for line in s.loud(caplog, GGDEALS)] == [f"{GGDEALS_FAILED}: {said}"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


# --- itch.io trending: the top sellers of one page ---#

ITCHIO = itchio.logger.name
ITCHIO_FAILED = "Itch.io trending ETL failed"
ITCHIO_ANSWERS = [(no_answer, "SourceError: did not answer (ConnectionError)"), (lambda: 403, "SourceError: answered HTTP 403"), (lambda: 500, "SourceError: answered HTTP 500")]
NOT_A_LISTING = b"<html><body>Just a moment...</body></html>"


@pytest.mark.parametrize(("answer", "said"), ITCHIO_ANSWERS, ids=["no-answer", "refused", "server-error"])
def test_itchio_a_page_that_cannot_be_read_ends_the_run_and_its_line_names_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, answer: Callable[[], BaseException | int], said: str) -> None:
    """The line that ends a failed run quoted the message of the error of the source, with the name of the site in front. It says now the class of that error and what happened; the line names the site already."""
    monkeypatch.setattr(itchio, "ITC_URL", ADDRESS)
    asked = site_that(monkeypatch, itchio.requests, answer())

    with caplog.at_level(logging.WARNING, logger=ITCHIO):
        with pytest.raises(SystemExit) as stopped:
            itchio.main()

    assert stopped.value.code == 1
    assert asked == [ADDRESS]  # asked once: nothing is retried
    assert [line.message for line in s.loud(caplog, ITCHIO)] == [f"{ITCHIO_FAILED}: {said}"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_itchio_a_page_that_lists_no_game_ends_the_run_and_its_line_keeps_the_reason(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The message of this error began with the name of the site too, and the reason came after: nothing was read, and why. The line says the class of the error now and keeps the reason."""

    def answering(url: str, **options: object) -> requests.Response:
        response = requests.Response()
        response.status_code = 200
        response._content = NOT_A_LISTING
        return response

    monkeypatch.setattr(itchio.requests, "get", answering)

    with caplog.at_level(logging.WARNING, logger=ITCHIO):
        with pytest.raises(SystemExit) as stopped:
            itchio.main()

    assert stopped.value.code == 1
    assert [line.message for line in s.loud(caplog, ITCHIO)] == [f"{ITCHIO_FAILED}: SourceError: read nothing: the page lists no game; nothing was saved and the previous files are kept"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


# --- The raises of the trackers that name their cause: each cause is the module's own, so its words stay ---#

# A tracker raises its own error over what the standard library raised on text the module already holds, its decoder or a lookup
# in what it decoded. The cause is never an error of a request there, so error_text keeps the words of the error: with an error
# of a request beneath (``from`` an error the HTTP library raised), it would give the class alone.
THE_OWN_CAUSES = [
    pytest.param(eshop.parse_listing_page, '<script id="mobify-data" type="application/json">{not json</script>', "SourceError: sale listing: unexpected embedded state (JSONDecodeError)", id="eshop-jp-listing-that-is-not-json"),
    pytest.param(eshop.parse_listing_page, '<script id="mobify-data" type="application/json">{"a": 1}</script>', "SourceError: sale listing: unexpected embedded state (KeyError)", id="eshop-jp-listing-without-a-state"),
    pytest.param(eshop.parse_price_answer, "{not json", "SourceError: price API: the answer is not JSON (JSONDecodeError)", id="eshop-jp-prices-that-are-not-json"),
    pytest.param(cards.parse_eneba_page, '<script id="__APOLLO_STATE__" type="application/json">{not json</script>', "SourceError: Eneba: embedded state is not JSON (JSONDecodeError)", id="eneba-state-that-is-not-json"),
    pytest.param(common.parse_ig_product, "<script>window.productModel = {not json};</script>", "SourceError: Instant Gaming: product model is not JSON (JSONDecodeError)", id="instant-gaming-model-that-is-not-json"),
]


@pytest.mark.parametrize(("reading", "text", "said"), THE_OWN_CAUSES)
def test_an_error_a_tracker_raises_over_its_own_decoder_keeps_its_words(reading: Callable[[str], Any], text: str, said: str) -> None:
    """The raise names its cause (``from exc``), and what error_text says of the error depends on what that cause is: an error of the standard library here, never one of a request. The words of the module stay."""
    with pytest.raises(common.SourceError) as caught:
        reading(text)

    assert error_text(caught.value) == said  # the class, then the words of the module
    cause = caught.value.__cause__
    assert isinstance(cause, (ValueError, KeyError, TypeError)) and not isinstance(cause, requests.RequestException)  # why they stay: the cause is the decoder of the module, never a request
