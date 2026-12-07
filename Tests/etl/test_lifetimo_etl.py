"""Unit tests for the Lifetimo deals ETL: a page that could not be read fails the run, and what is said of the error (T-410).

The handler of the request used to answer an empty list, which the base class counts as an empty run: the orchestrator printed
``SUCCESS``, and only the third run in a row failed. The error comes out of ``extract()`` now (``AGENTS.md``, "Fail loudly"):
the base class asks the page again, ends the run with it, and the file of the run before stays.

No test reaches the site: ``requests.get`` is faked and every BaseETL write goes to a temporary project root, never
to the real data/.
"""

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
import requests

import src.etl.base as etl_base
from src.config.settings import get_settings
from src.etl.deals import lifetimo_etl as etl
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError
from Tests.etl import etl_log_types_support as s
from Tests.etl.clocks import madrid_clock, utc_clock

KEYED_PAGE = "https://example.invalid/dealbox?key=NOT-A-REAL-KEY"  # a made-up address and key: no site is asked


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """Send every BaseETL write (data, checkpoints, circuit breaker, run summaries) to tmp_path instead of the real data/."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    yield


def _no_answer(url, **kwargs):
    raise s.http_error(url, kind=requests.ConnectionError)


def _refuses(url, **kwargs):
    raise s.http_error(url, status=503)


class _PageThatCannotBeParsed:
    """A 200 whose body cannot be read: an error of this machine, not of a request."""

    def raise_for_status(self):
        return None

    @property
    def content(self):
        raise TypeError("changed input")


# How the page fails: what ``requests.get`` does, the class of the error that comes out of ``extract()``, and what ``error_text`` says of it.
PAGE_READINGS = [
    pytest.param(_no_answer, requests.ConnectionError, "ConnectionError", id="no answer"),
    pytest.param(_refuses, requests.HTTPError, "HTTPError 503", id="an error status"),
    pytest.param(lambda url, **kwargs: _PageThatCannotBeParsed(), TypeError, "TypeError: changed input", id="a page that cannot be read"),  # a local error keeps its class and its message
]
PREVIOUS = b'[{"title": "Kept"}]'  # what the run before left in the deals file


def _says_nothing_of_the_page(*texts: str) -> None:
    """``texts`` hold neither the address of the page nor its key: the message of a request error repeats both."""
    for text in texts:
        assert "example.invalid" not in text and "NOT-A-REAL-KEY" not in text, text


@pytest.mark.parametrize(("get", "comes_out", "said"), PAGE_READINGS)
def test_a_page_that_could_not_be_read_is_logged_by_what_error_text_says_and_its_error_comes_out_of_extract(monkeypatch, caplog, get, comes_out, said):
    """The handler catches every error and used to answer an empty list. Its line says what ``error_text`` says (a request error by its class alone, never the address), and the error is raised again."""
    etl_instance = etl.LifetimoETL()
    etl_instance.base_url = KEYED_PAGE
    monkeypatch.setattr(etl.requests, "get", get)

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        with pytest.raises(comes_out) as raised:
            etl_instance.extract()

    assert error_text(raised.value) == said
    assert s.loud(caplog, etl_instance.logger.name) == [s.Said("ERROR", f"Failed to fetch Lifetimo page: {said}", False)]
    _says_nothing_of_the_page(caplog.text)


@pytest.mark.parametrize(("get", "comes_out", "said"), PAGE_READINGS)
def test_through_a_run_a_page_that_could_not_be_read_fails_the_run_and_the_previous_file_stays(monkeypatch, tmp_path, caplog, get, comes_out, said):
    """The base class asks the page again and then ends the run with the error: its summary says ``failed`` and names the error, no deal and no checkpoint is written, and the deals file of the run before stays byte for byte."""
    asked = []

    def asking(url, **kwargs):
        asked.append(url)
        return get(url, **kwargs)

    monkeypatch.setattr(etl.requests, "get", asking)
    monkeypatch.setattr(etl_base.time, "sleep", lambda seconds: None)  # the base class waits between two attempts: not here
    etl_instance = etl.LifetimoETL()
    etl_instance.base_url = KEYED_PAGE
    deals_file = tmp_path / "data" / "deals" / "lifetimo_deals.json"
    deals_file.parent.mkdir(parents=True)
    deals_file.write_bytes(PREVIOUS)

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        with pytest.raises(ETLError):
            etl_instance.run()

    assert len(asked) == etl_instance.max_retries + 1  # asked once and again as many times as the base class retries a stage
    assert etl_instance.metrics.is_successful is False and etl_instance.metrics.records_loaded == 0
    summary = json.loads((Path(etl_instance.output_dir) / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert (summary["status"], summary["success"], summary["records_loaded"], summary["error_count"]) == ("failed", False, 0, 1)
    assert [(entry["type"], entry["message"]) for entry in summary["errors_detail"]] == [(comes_out.__name__, said)]  # the class of the error, and what error_text says
    assert [path.name for path in Path(etl_instance.output_dir).iterdir() if not path.name.startswith("run_summary_")] == []  # under output/: the summaries alone
    assert not (etl_instance.checkpoint_dir / "latest.json").exists()  # a failed run leaves no checkpoint behind
    assert [path.name for path in deals_file.parent.iterdir()] == ["lifetimo_deals.json"] and deals_file.read_bytes() == PREVIOUS  # no deal is written
    _says_nothing_of_the_page(caplog.text, json.dumps(summary))


# The stamp of a deal names its zone (T-409). ``LifetimeDeal.last_checked_at`` is typed ``Stamp``: ``model_dump()`` holds a STRING there, already with
# its zone, and the line that called ``.isoformat()`` on that string raised inside a handler that only warns, so every deal was dropped.

FROZEN = datetime(2026, 12, 6, 17, 5, tzinfo=UTC)  # 18:05 in Madrid in December
ONE_RAW_DEAL = {"deal_id": "one", "title": "One deal", "url": "https://example.invalid/deals/one", "description": "What the deal is about", "date_str": "05/12/2026", "categories": ["ai", "productivity"]}  # a made-up address: no site is asked
ONE_DEAL_PAGE = b"""
<article class="elementor-post platform-ai platform-productivity">
  <h3 class="elementor-post__title"><a href="https://example.invalid/deals/one">One deal</a></h3>
  <div class="elementor-post__excerpt">What the deal is about</div>
  <span class="elementor-post-date">05/12/2026</span>
</article>
"""


def _one_deal_page(url, **kwargs):
    """A 200 whose page lists one deal."""

    class _Page:
        content = ONE_DEAL_PAGE

        def raise_for_status(self):
            return None

    return _Page()


def test_one_deal_goes_in_and_one_comes_out_with_its_stamp_naming_its_zone(monkeypatch):
    """One raw deal, one record: ``last_checked_at`` says UTC and names the instant of the clock, and the source's date stays as it came."""
    etl_instance = etl.LifetimoETL()
    monkeypatch.setattr(etl, "datetime", madrid_clock(FROZEN))

    rows = etl_instance.transform([ONE_RAW_DEAL])

    assert [(row["title"], row["last_checked_at"]) for row in rows] == [("One deal", "2026-12-06T17:05:00+00:00")]
    assert rows[0]["published_at"] == "2026-12-05T00:00:00+00:00"  # the day the page states: the source's date


@pytest.mark.parametrize("clock", [madrid_clock, utc_clock], ids=["under Madrid's clock", "under UTC's clock"])
def test_the_file_names_the_zone_and_the_instant_whatever_the_clock_of_the_machine(tmp_path, monkeypatch, clock):
    """The run writes ``data/deals/lifetimo_deals.json`` under the temporary root; the file is read back with the real ``datetime``."""
    monkeypatch.setattr(etl, "datetime", clock(FROZEN))
    monkeypatch.setattr(etl.requests, "get", _one_deal_page)
    etl_instance = etl.LifetimoETL()
    etl_instance.max_retries = 0

    metrics = etl_instance.run()

    assert metrics.records_loaded == 1
    saved = json.loads((tmp_path / "data" / "deals" / "lifetimo_deals.json").read_text(encoding="utf-8"))
    assert [deal["last_checked_at"] for deal in saved] == ["2026-12-06T17:05:00+00:00"]  # the same text under both clocks
    assert datetime.fromisoformat(saved[0]["last_checked_at"]) == FROZEN


# An article without its title element used to be skipped with no line at all (T-440). A change in the page that emptied the
# titles left the run at exit 0, with the file of the run before and nothing said. The articles skipped are counted now: one
# WARNING line per run says how many of how many were read, and a page whose every article is skipped fails the run.


def _deal(number: int, *, titled: bool = True, date: str = "05/12/2026") -> str:
    """One article of a doubled page: with the title Lifetimo gives a deal, or without it, as a page whose markup changed gives it; and with the ``date`` its page states."""
    title = f'<h3 class="elementor-post__title"><a href="https://example.invalid/deals/{number}">Deal {number}</a></h3>' if titled else ""  # a made-up address: no site is asked
    return f'<article class="elementor-post platform-ai">{title}<div class="elementor-post__excerpt">What deal {number} is about</div><span class="elementor-post-date">{date}</span></article>'


def _page(*articles: str):
    """A 200 whose page lists ``articles``, and none when it lists no deal."""
    body = "".join(articles).encode()

    class _Page:
        content = body

        def raise_for_status(self):
            return None

    return lambda url, **kwargs: _Page()


def _skipped_lines(caplog) -> list[str]:
    """What was said of skipped articles, from any logger: the line of the module and nothing else."""
    return [line.message for line in s.loud(caplog) if "Skipped" in line.message]


@pytest.mark.parametrize("titles", [(True, False, True), (False, True, True, True, False)], ids=["one of three", "two of five"])
def test_the_articles_without_a_title_are_counted_in_one_warning_line_and_the_run_ends_well(monkeypatch, caplog, titles):
    """Every article with its title goes in. One WARNING line, and one alone, says how many articles were skipped of how many were read; it names no address, and the run ends well."""
    monkeypatch.setattr(etl.requests, "get", _page(*[_deal(number, titled=titled) for number, titled in enumerate(titles, 1)]))
    etl_instance = etl.LifetimoETL()
    etl_instance.max_retries = 0

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        metrics = etl_instance.run()

    skipped, total = titles.count(False), len(titles)
    said = f"Skipped {skipped} of {total} articles: no title element"
    assert metrics.records_loaded == total - skipped and metrics.is_successful
    assert s.loud(caplog, etl_instance.logger.name) == [s.Said("WARNING", said, False)]
    assert _skipped_lines(caplog) == [said]
    assert "example.invalid" not in said


def test_a_page_whose_every_article_is_skipped_fails_the_run_and_the_previous_file_stays(monkeypatch, tmp_path, caplog):
    """Articles were found and every one was skipped: ``extract()`` raises its own error, the base class ends the run with it, no deal and no checkpoint is written, and the deals file of the run before stays byte for byte."""
    monkeypatch.setattr(etl.requests, "get", _page(*[_deal(number, titled=False) for number in (1, 2, 3)]))
    etl_instance = etl.LifetimoETL()
    etl_instance.max_retries = 0
    deals_file = tmp_path / "data" / "deals" / "lifetimo_deals.json"
    deals_file.parent.mkdir(parents=True)
    deals_file.write_bytes(PREVIOUS)

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        with pytest.raises(ETLError):
            etl_instance.run()

    said = "ETLError: All 3 articles of the page were skipped, none with a title element: the page's markup changed"
    assert etl_instance.metrics.is_successful is False and etl_instance.metrics.records_loaded == 0
    summary = json.loads((Path(etl_instance.output_dir) / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert (summary["status"], summary["success"], summary["records_loaded"], summary["error_count"]) == ("failed", False, 0, 1)
    assert [(entry["type"], entry["message"]) for entry in summary["errors_detail"]] == [("ETLError", said)]  # the class of the error and what error_text says: its message, a local error's
    assert [path.name for path in Path(etl_instance.output_dir).iterdir() if not path.name.startswith("run_summary_")] == []  # under output/: the summaries alone
    assert not (etl_instance.checkpoint_dir / "latest.json").exists()  # a failed run leaves no checkpoint behind
    assert [path.name for path in deals_file.parent.iterdir()] == ["lifetimo_deals.json"] and deals_file.read_bytes() == PREVIOUS  # no deal is written
    assert _skipped_lines(caplog) == ["Skipped 3 of 3 articles: no title element"]  # the count is said before the run fails
    _says_nothing_of_the_page(caplog.text, json.dumps(summary))


def test_a_page_whose_every_article_has_its_title_says_nothing_of_skipped_articles(monkeypatch, caplog):
    """No article is skipped: no line says that any was, and no line at WARNING or above comes out of the run."""
    monkeypatch.setattr(etl.requests, "get", _page(*[_deal(number) for number in (1, 2, 3)]))
    etl_instance = etl.LifetimoETL()
    etl_instance.max_retries = 0

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        metrics = etl_instance.run()

    assert metrics.records_loaded == 3 and metrics.is_successful
    assert s.loud(caplog, etl_instance.logger.name) == [] and _skipped_lines(caplog) == []


def test_a_page_with_no_article_at_all_is_an_empty_run_as_before(monkeypatch, tmp_path, caplog):
    """The page lists no deal: no article was found, so none was skipped and the run does not fail here. It ends without records as it always did, under the streak rule of the base class (T-214), and the file of the run before stays."""
    monkeypatch.setattr(etl.requests, "get", _page())
    etl_instance = etl.LifetimoETL()
    etl_instance.max_retries = 0
    deals_file = tmp_path / "data" / "deals" / "lifetimo_deals.json"
    deals_file.parent.mkdir(parents=True)
    deals_file.write_bytes(PREVIOUS)

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        metrics = etl_instance.run()  # the first of three empty runs in a row: it does not raise

    summary = json.loads((Path(etl_instance.output_dir) / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert metrics.records_loaded == 0 and (summary["status"], summary["empty_streak"], summary["error_count"]) == ("empty", 1, 0)
    assert _skipped_lines(caplog) == [] and deals_file.read_bytes() == PREVIOUS


# Two handlers printed the exception as it was (the class of T-447): the one around the reading of one article, in ``extract()``,
# and the one around the building of one deal, in ``transform()``. Both catch everything, so each is given an error in three
# ways here. Each line says now what ``error_text`` keeps of the error: the class, and the message of a local error alone. The
# level, the logger and the rest of the wording stay, the article is still skipped and the deal still dropped.


def _raised(error: BaseException) -> BaseException:
    """``error``, raised here and caught at once: it carries a frame, as the error of a request does when it reaches a handler."""
    with pytest.raises(type(error)) as caught:
        raise error
    return caught.value


def _over_a_request_error(kind: type[Exception]) -> BaseException:
    """An error of ``kind`` raised while the error of a request was being handled: the chain holds the two."""
    try:
        raise s.http_error(KEYED_PAGE, kind=requests.ConnectionError)
    except requests.exceptions.ConnectionError as request_error:
        with pytest.raises(kind) as caught:
            raise kind("the deal holds no price") from request_error
        return caught.value


THE_WAYS = [  # what makes the error the handler is given, what ``error_text`` keeps of it, and the name of the way
    pytest.param(lambda: _raised(ValueError("the deal holds no price")), "ValueError: the deal holds no price", id="a local error"),
    pytest.param(lambda: _raised(ValueError(f"the deal of {KEYED_PAGE} holds no price")), "ValueError", id="a local error that names the address of the page"),
    pytest.param(lambda: _over_a_request_error(KeyError), "KeyError", id="an error raised over that of a request"),
]


def _a_stage_that(fails: BaseException):
    """A stage that raises ``fails``, whatever it is given."""

    def stage(*args, **kwargs):
        raise fails

    return stage


@pytest.mark.parametrize(("failing", "said"), THE_WAYS)
def test_an_article_whose_deal_id_cannot_be_made_is_skipped_and_its_line_says_what_error_text_keeps(monkeypatch, caplog, failing, said):
    """The line of an article that cannot be read printed the exception as it was. It says what ``error_text`` keeps of the error now; the article is skipped, as before, and nothing else is said at WARNING or above."""
    monkeypatch.setattr(etl.requests, "get", _page(_deal(1)))
    monkeypatch.setattr(etl.hashlib, "md5", _a_stage_that(failing()))  # the last step of the reading of an article: the id of its deal
    etl_instance = etl.LifetimoETL()

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        deals = etl_instance.extract()

    assert deals == []  # the article gives no deal, as before
    assert s.loud(caplog, etl_instance.logger.name) == [s.Said("WARNING", f"Error parsing deal article: {said}", False)]
    _says_nothing_of_the_page(caplog.text)


@pytest.mark.parametrize(("failing", "said"), THE_WAYS)
def test_a_deal_that_cannot_be_built_is_dropped_and_its_line_says_what_error_text_keeps(monkeypatch, caplog, failing, said):
    """The line of a deal that cannot be built printed the exception as it was. It says what ``error_text`` keeps of the error now; the deal is dropped, as before, and nothing else is said at WARNING or above."""
    monkeypatch.setattr(etl, "LifetimeDeal", _a_stage_that(failing()))  # the model of a deal cannot be built
    etl_instance = etl.LifetimoETL()

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        deals = etl_instance.transform([ONE_RAW_DEAL])

    assert deals == []  # the deal is dropped, as before
    assert s.loud(caplog, etl_instance.logger.name) == [s.Said("WARNING", f"Transformation error for deal One deal: {said}", False)]
    _says_nothing_of_the_page(caplog.text)


# The date of a deal that the reading cannot make used to be dropped in silence, by a bare ``except: pass`` (the class of T-440). The
# deal goes in without its date, as before; the deals left so are counted now: one WARNING line per run says how many of how many were
# read, and no line comes when there is none. The handler catches by class what the reading can raise, and nothing else.

UNREADABLE_DATES = [  # what the page states for a date that cannot be read, and the error the reading raises for it
    pytest.param("5 December 2026", id="no slashes: ValueError"),
    pytest.param("05/12/2026/extra", id="four parts: ValueError"),
    pytest.param("31/04/2026", id="a day the month lacks: ValueError"),
    pytest.param("05/thirteen/2026", id="a part that is no number: ValueError"),
    pytest.param(b"05/12/2026", id="bytes: TypeError"),
    pytest.param(["05", "12", "2026"], id="a list: AttributeError"),
]
READABLE = "05/12/2026"
THE_LINE = "Left {left} of {total} deals without a date: theirs could not be read"


def _lines_that_say_left(caplog) -> list[str]:
    """What was said of deals left without a date, from any logger."""
    return [line.message for line in s.loud(caplog) if "without a date" in line.message]


@pytest.mark.parametrize("date_str", UNREADABLE_DATES)
def test_a_deal_whose_date_cannot_be_read_goes_in_without_its_date_and_is_counted_in_one_warning_line(caplog, date_str):
    """The date the page states cannot be read: the deal goes in without its date, as before, and one WARNING line says how many deals of how many were left so. It names no address."""
    etl_instance = etl.LifetimoETL()

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        rows = etl_instance.transform([{**ONE_RAW_DEAL, "date_str": date_str}])

    said = THE_LINE.format(left=1, total=1)
    assert len(rows) == 1 and rows[0]["published_at"] is None  # the deal goes in, without its date, as before
    assert s.loud(caplog, etl_instance.logger.name) == [s.Said("WARNING", said, False)]
    assert _lines_that_say_left(caplog) == [said]
    _says_nothing_of_the_page(caplog.text)


@pytest.mark.parametrize("dates", [("05/12/2026", "31/04/2026", "05/12/2026", "05/12/2026", "5 December 2026")], ids=["two of five"])
def test_the_deals_whose_date_cannot_be_read_are_counted_in_one_warning_line_and_the_run_ends_well(monkeypatch, caplog, dates):
    """Every deal goes in, with its date or without it. One WARNING line, and one alone, says how many deals were left without a date of how many were read; the run ends well, as before."""
    monkeypatch.setattr(etl.requests, "get", _page(*[_deal(number, date=date) for number, date in enumerate(dates, 1)]))
    etl_instance = etl.LifetimoETL()
    etl_instance.max_retries = 0

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        metrics = etl_instance.run()

    said = THE_LINE.format(left=sum(date != READABLE for date in dates), total=len(dates))
    assert metrics.records_loaded == len(dates) and metrics.is_successful
    assert s.loud(caplog, etl_instance.logger.name) == [s.Said("WARNING", said, False)]
    assert _lines_that_say_left(caplog) == [said]
    _says_nothing_of_the_page(caplog.text)


def test_a_deal_whose_page_states_no_date_goes_in_without_it_and_nothing_is_said(caplog):
    """No date is stated for a deal: nothing was there to read, so nothing was dropped. The deal goes in without its date, as before, and no line at WARNING or above comes out of the transform."""
    etl_instance = etl.LifetimoETL()

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        rows = etl_instance.transform([{**ONE_RAW_DEAL, "date_str": ""}])

    assert len(rows) == 1 and rows[0]["published_at"] is None
    assert s.loud(caplog, etl_instance.logger.name) == []


class _ADateReaderThatRaisesAnotherError:
    """The ``datetime`` of the module when the reading of a date raises an error the reading is not known to raise."""

    now = staticmethod(datetime.now)  # the clock of the stamp of a deal goes on

    def __call__(self, *args, **kwargs):
        raise RuntimeError("changed input")


def test_an_error_the_reading_of_a_date_is_not_known_to_raise_is_not_swallowed(monkeypatch, caplog):
    """The handler of the date was bare: it swallowed whatever the reading raised. It catches by class now: an error of another class comes out of it, the handler around the deal drops the deal, and its line says the error."""
    monkeypatch.setattr(etl, "datetime", _ADateReaderThatRaisesAnotherError())
    etl_instance = etl.LifetimoETL()

    with caplog.at_level(logging.WARNING, logger=etl_instance.logger.name):
        rows = etl_instance.transform([ONE_RAW_DEAL])

    assert rows == []  # the deal is dropped: the error was not swallowed
    assert s.loud(caplog, etl_instance.logger.name) == [s.Said("WARNING", "Transformation error for deal One deal: RuntimeError: changed input", False)]
