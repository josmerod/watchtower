"""Tests for the MakerWorld ETL (T-152).

All tests are fixture-based: nothing here touches the network (a real
``requests.get`` fails the test) nor launches a browser (``sync_playwright``
is replaced by a fake that hands over saved answers). The documents under
``Tests/etl/fixtures/`` are what makerworld.com gave on 2026-12-01: the
``__NEXT_DATA__`` of the ``hotScore`` and the ``newUploads`` listing pages,
read in headless Chromium and trimmed to six designs each, and the detail of
one of them, read by a plain client. Every kept field is the site's own.
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import requests
from playwright.sync_api import Error as PlaywrightError

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.previous_file import ENDS_HERE
from src.etl.stl import common
from src.etl.stl import makerworld_etl as etl
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError

FIXTURES_DIR = Path(__file__).parent / "fixtures"
LISTINGS = ("popular", "newest")
# The ``orderBy`` of the listing page each listing is read with.
ORDERINGS = {"popular": "hotScore", "newest": "newUploads"}
# The source key of each listing in ``KNOWLEDGE_SOURCES_CONFIG`` and ``SOURCE_FILES``.
SOURCE_KEYS = {"popular": "makerworld_popular", "newest": "makerworld_newest"}
SNAPSHOT = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
SNAPSHOT_TEXT = "2026-12-01T06:00:00Z"
LISTING_URL = "https://makerworld.com/en/3d-models"
DETAIL_URL = "https://makerworld.com/api/v1/design-service/design/3679911?handle=en"

# The designs of the fixtures: (rank, id) in the site's order.
DESIGNS = {
    "popular": [(1, 3679911), (2, 3680198), (3, 3689311), (4, 3683343), (5, 3681455), (6, 3682345)],
    "newest": [(1, 3721267), (2, 3721266), (3, 3721262), (4, 3721263), (5, 3721259), (6, 3721256)],
}
SKADIS = "https://makerworld.com/en/models/3679911-mini-rotatable-skadis-organizer"


def _payload(listing: str) -> dict[str, Any]:
    with open(FIXTURES_DIR / f"makerworld_{ORDERINGS[listing]}_next_data.json", encoding="utf-8") as f:
        return json.load(f)


def _designs(listing: str = "popular") -> list[dict[str, Any]]:
    return etl.parse_makerworld_listing(_payload(listing), ORDERINGS[listing]) or []


def _detail() -> dict[str, Any]:
    with open(FIXTURES_DIR / "makerworld_design_detail.json", encoding="utf-8") as f:
        return json.load(f)


SUMMARY = common.plain_summary(_detail()["summary"])


# --- Fakes of what the ETL drives: a headless browser and ``requests``. ---


class _FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status


class _FakePage:
    """One page of the site as headless Chromium hands it over: a navigation answer, a title and the Next.js document."""

    def __init__(self, status: int = 200, title: str = "3D Models - MakerWorld", next_data: str | None = None, error: Exception | None = None) -> None:
        self.status, self._title, self._next_data, self.error = status, title, next_data, error
        self.visited: list[dict[str, Any]] = []
        self.scripts: list[str] = []

    def goto(self, url: str, wait_until: str | None = None, timeout: int | None = None) -> _FakeResponse:
        self.visited.append({"url": url, "wait_until": wait_until, "timeout": timeout})
        if self.error:
            raise self.error
        return _FakeResponse(self.status)

    def title(self) -> str:
        return self._title

    def evaluate(self, script: str) -> str | None:
        self.scripts.append(script)
        return self._next_data


class _FakeContext:
    def __init__(self, page: _FakePage, **options: Any) -> None:
        self.page, self.options, self.closed = page, options, False

    def new_page(self) -> _FakePage:
        return self.page

    def close(self) -> None:
        self.closed = True


class _FakeBrowser:
    def __init__(self, *pages: _FakePage) -> None:
        self.pages, self.contexts, self.launch_options, self.closed = list(pages), [], None, False

    @property
    def chromium(self) -> "_FakeBrowser":
        return self

    def launch(self, **options: Any) -> "_FakeBrowser":
        self.launch_options = options
        return self

    def new_context(self, **options: Any) -> _FakeContext:
        context = _FakeContext(self.pages[min(len(self.contexts), len(self.pages) - 1)], **options)
        self.contexts.append(context)
        return context

    def close(self) -> None:
        self.closed = True


class _FakePlaywright:
    """``sync_playwright()`` as the ETL uses it."""

    def __init__(self, browser: _FakeBrowser) -> None:
        self.browser, self.exited = browser, False

    def __enter__(self) -> "_FakePlaywright":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.exited = True

    @property
    def chromium(self) -> _FakeBrowser:
        return self.browser


def _listing_page(listing: str, **overrides: Any) -> _FakePage:
    return _FakePage(next_data=json.dumps(_payload(listing), ensure_ascii=False), **overrides)


def _fake_browser(monkeypatch: pytest.MonkeyPatch, *pages: _FakePage) -> _FakeBrowser:
    browser = _FakeBrowser(*pages)
    monkeypatch.setattr(etl, "sync_playwright", lambda: _FakePlaywright(browser))
    return browser


def _response(body: Any = "", status: int = 200, headers: dict[str, str] | None = None) -> Mock:
    """A fake ``requests.Response`` carrying a JSON document (or whatever ``body`` is)."""
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    response = Mock()
    response.status_code = status
    response.content = text.encode("utf-8")
    response.text = text
    response.headers = headers or {}
    response.json.side_effect = lambda: json.loads(text)
    if status >= 500:
        response.raise_for_status.side_effect = requests.HTTPError(f"{status} Server Error")
    else:
        response.raise_for_status.return_value = None
    return response


def _serve(monkeypatch: pytest.MonkeyPatch, *answers: Mock | Exception) -> list[dict[str, Any]]:
    """Make ``requests.get`` answer with ``answers`` in order (the last one repeats); returns the calls."""

    def fake_get(url: str, **kwargs: Any) -> Mock:
        calls.append({"url": url, **kwargs})
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(requests, "get", fake_get)
    return calls


def _serve_details(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Answer every detail request with the detail fixture."""
    return _serve(monkeypatch, _response(_detail()))


def _latest(tmp_path: Path, listing: str) -> Path:
    return tmp_path / f"makerworld_{listing}_latest.json"


READ_NOTHING = "MakerWorld ETL read nothing: "
CUT = b'[{"url": "https://makerworld.com/en/models/1-kept", "first_seen": "2026-11-3'  # cut where a run died while writing: not JSON
HOW_IT_IS_READ = "The file of the run before (makerworld_newest_latest.json) could not be read whole (JSONDecodeError: "  # the line of the day, without what the decoder says
OLD_FILE = '[{"url": "https://makerworld.com/en/models/0-kept", "first_seen": "2026-11-30T06:00:00Z"}]'  # what a previous ``_latest`` file holds: records, as the ETL writes them


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, with its bytes."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def _previous_listings(folder: Path) -> None:
    """A previous ``_latest`` file per listing, as a run that read nothing must leave them: records, as the ETL writes them."""
    folder.mkdir(parents=True, exist_ok=True)
    for listing in LISTINGS:
        _latest(folder, listing).write_text(OLD_FILE, encoding="utf-8")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The MakerWorld ETL tests never touch the network")

    monkeypatch.setattr(requests, "get", refused)
    monkeypatch.setattr(requests, "post", refused)


@pytest.fixture(autouse=True)
def _retry_without_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(etl._get.retry, "sleep", lambda seconds: None)


@pytest.fixture(autouse=True)
def _no_polite_wait(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the pauses between two requests instead of waiting them out."""
    sleeps: list[float] = []
    monkeypatch.setattr(etl.time, "sleep", sleeps.append)
    return sleeps


@pytest.fixture(autouse=True)
def _no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused() -> None:
        raise AssertionError("The MakerWorld ETL tests never launch a browser")

    monkeypatch.setattr(etl, "sync_playwright", refused)


class TestParseListing:
    """The ``__NEXT_DATA__`` of a listing page: its designs, in the site's order."""

    @pytest.mark.parametrize("listing", LISTINGS)
    def test_reads_the_designs_in_the_order_of_the_site(self, listing: str):
        assert [(rank, design["id"]) for rank, design in enumerate(_designs(listing), 1)] == DESIGNS[listing]

    def test_a_design_is_the_page_s_own(self):
        first = _designs("popular")[0]

        assert first["title"] == "Mini Rotatable Skadis Organizer"
        assert (first["likeCount"], first["downloadCount"], first["printCount"], first["collectionCount"]) == (782, 1048, 343, 2843)
        assert first["createTime"] == "2026-11-25T03:17:21Z"
        assert first["license"] == "Standard Digital File License" and first["nsfw"] is False
        assert (first["designCreator"]["name"], first["designCreator"]["handle"]) == ("Kong 3D", "kongkoka")

    def test_a_design_twice_on_a_page_is_kept_once(self):
        designs = _designs("popular")
        payload = _payload("popular")
        payload["props"]["pageProps"]["designs"] = designs + designs[:2]

        assert [design["id"] for design in etl.parse_makerworld_listing(payload, "hotScore") or []] == [design["id"] for design in designs]

    def test_a_design_without_an_id_or_a_title_is_left_out(self, caplog: pytest.LogCaptureFixture):
        designs = _designs("popular")
        designs[1]["id"] = 0
        designs[2]["title"] = "  "
        designs.append({"id": 42})
        payload = _payload("popular")
        payload["props"]["pageProps"]["designs"] = designs

        with caplog.at_level(logging.WARNING):
            kept = etl.parse_makerworld_listing(payload, "hotScore")

        assert [design["id"] for design in kept or []] == [3679911, 3683343, 3681455, 3682345]
        assert any("3" in record.message and "without a usable" in record.message for record in caplog.records)

    @pytest.mark.parametrize("payload", [{}, {"props": {}}, {"props": {"pageProps": {"designs": []}}}, {"props": {"pageProps": {"designs": None}}}, "not a document", None])
    def test_a_document_that_is_not_a_listing_gives_nothing(self, payload: Any):
        assert etl.parse_makerworld_listing(payload, "hotScore") is None

    def test_a_page_of_another_listing_gives_nothing(self):
        """The site dropped the ordering and served its default listing: not what was asked for."""
        assert etl.parse_makerworld_listing(_payload("popular"), "newUploads") is None

    def test_a_page_that_does_not_say_which_listing_it_is_still_parses(self):
        payload = _payload("popular")
        del payload["query"]

        assert len(etl.parse_makerworld_listing(payload, "hotScore") or []) == 6


class TestNormalize:
    """A design of the page, with what its detail gave, as the shared module stores it."""

    def test_the_first_design_of_the_popular_listing(self):
        (item,) = etl.normalize_designs(_designs("popular")[:1], {"3679911": SUMMARY})

        assert item == {
            "rank": 1,
            "title": "Mini Rotatable Skadis Organizer",
            "url": SKADIS,
            "summary": SUMMARY,
            "author": "Kong 3D",
            "author_handle": "kongkoka",
            "likes_count": 782,
            "downloads_count": 1048,
            "makes_count": 343,
            "collections_count": 2843,
            "license": "Standard Digital File License",
            "tags": item["tags"],
            "model_published_at": datetime(2026, 11, 25, 3, 17, 21, tzinfo=timezone.utc),
            "model_id": "3679911",
            "nsfw": False,
        }
        assert "remixes_count" not in item  # MakerWorld counts no remixes: the record carries none
        assert len(item["tags"]) == 18 and item["tags"][:3] == ["SKADIS", "IKEA SKADIS", "ikea skadis board"]  # 25 on the page: seven are a second spelling of a tag before them
        assert len({tag.casefold() for tag in item["tags"]}) == 18

    def test_the_ranks_are_the_positions_on_the_listing(self):
        assert [item["rank"] for item in etl.normalize_designs(_designs("newest"), {})] == [1, 2, 3, 4, 5, 6]

    def test_a_design_whose_detail_was_not_read_has_no_summary(self):
        (item,) = etl.normalize_designs(_designs("popular")[:1], {})

        assert item["summary"] == "" and item["title"] == "Mini Rotatable Skadis Organizer"

    def test_the_detail_summary_is_plain_text_and_a_few_lines(self):
        assert SUMMARY.startswith("Mini Rotatable Skadis Organizer Same spin, less desk space.")
        assert "<" not in SUMMARY and "&nbsp;" not in SUMMARY
        assert len(SUMMARY) <= common.SUMMARY_MAX_CHARS

    def test_what_the_page_leaves_out_stays_empty(self):
        design = _designs("popular")[4]  # the one whose tags are null on the page
        for key in ("likeCount", "downloadCount", "printCount", "collectionCount", "createTime", "license", "designCreator", "nsfw"):
            design.pop(key)

        (item,) = etl.normalize_designs([design], {})

        assert (item["tags"], item["likes_count"], item["makes_count"], item["license"], item["author"], item["author_handle"], item["model_published_at"], item["nsfw"]) == ([], None, None, "", "", "", None, None)

    def test_the_site_flag_is_read_as_it_is(self):
        designs = _designs("popular")
        designs[0]["nsfw"] = True

        assert [item["nsfw"] for item in etl.normalize_designs(designs[:2], {})] == [True, False]


class TestDetail:
    """The detail of one design, read by a plain client."""

    def test_the_summary_of_the_detail(self):
        assert etl.detail_summary(_detail()) == SUMMARY

    @pytest.mark.parametrize("payload", [{}, {"summary": None}, {"summary": ""}, [], "not a detail", None])
    def test_a_detail_without_a_summary_gives_an_empty_one(self, payload: Any):
        assert etl.detail_summary(payload) == ""

    def test_the_request(self, monkeypatch: pytest.MonkeyPatch):
        calls = _serve_details(monkeypatch)

        assert etl.fetch_design_summary(3679911) == SUMMARY

        (call,) = calls
        assert call["url"] == DETAIL_URL
        assert call["headers"] == {"User-Agent": SCRAPER_BRANDED_USER_AGENT, "Accept": "application/json"}
        assert call["timeout"] == common.REQUEST_TIMEOUT_SECONDS
        assert not {"cookies", "auth", "params"} & set(call)

    @pytest.mark.parametrize("answer", [_response("", 403, {"cf-mitigated": "challenge"}), _response("", 429), _response("", 404), _response("<html><head><title>Just a moment...</title></head></html>", 403)])
    def test_a_refusal_raises_and_is_not_retried(self, monkeypatch: pytest.MonkeyPatch, answer: Mock):
        calls = _serve(monkeypatch, answer)

        with pytest.raises(etl.DetailRefused):
            etl.fetch_design_summary(3679911)
        assert len(calls) == 1

    def test_a_server_error_is_retried_then_raises(self, monkeypatch: pytest.MonkeyPatch):
        calls = _serve(monkeypatch, _response("", 502))

        with pytest.raises(requests.RequestException):
            etl.fetch_design_summary(3679911)
        assert len(calls) == 4

    def test_an_answer_that_is_not_json_gives_an_empty_summary(self, monkeypatch: pytest.MonkeyPatch):
        _serve(monkeypatch, _response("<html>not the API</html>"))

        assert etl.fetch_design_summary(3679911) == ""


class TestReadListingPage:
    """One page load in a browser page."""

    def test_opens_the_listing_and_reads_its_document(self):
        page = _listing_page("newest")

        designs = etl.read_listing_page(page, "newUploads")

        assert [(rank, design["id"]) for rank, design in enumerate(designs or [], 1)] == DESIGNS["newest"]
        (visit,) = page.visited
        assert visit == {"url": f"{LISTING_URL}?orderBy=newUploads", "wait_until": "domcontentloaded", "timeout": etl.PAGE_TIMEOUT_MS}
        assert page.scripts == [etl.NEXT_DATA_SCRIPT]

    @pytest.mark.parametrize("page", [_FakePage(status=403), _FakePage(status=429), _FakePage(status=200, title="Just a moment..."), _FakePage(status=403, title="Attention Required! | Cloudflare"), _FakePage(status=200, next_data=None), _FakePage(status=200, next_data="not json"), _FakePage(status=200, next_data="{}")])
    def test_a_refused_or_changed_page_gives_nothing(self, page: _FakePage, caplog: pytest.LogCaptureFixture):
        with caplog.at_level(logging.WARNING):
            assert etl.read_listing_page(page, "hotScore") is None
        assert caplog.records

    def test_a_navigation_that_fails_gives_nothing(self, caplog: pytest.LogCaptureFixture):
        page = _listing_page("popular", error=PlaywrightError("net::ERR_NAME_NOT_RESOLVED"))

        with caplog.at_level(logging.WARNING):
            assert etl.read_listing_page(page, "hotScore") is None


class TestFetchListings:
    """One browser for the run, a fresh context per listing."""

    def test_both_listings(self, monkeypatch: pytest.MonkeyPatch, _no_polite_wait: list[float]):
        browser = _fake_browser(monkeypatch, _listing_page("popular"), _listing_page("newest"))

        listings = etl.fetch_makerworld_listings(("popular", "newest"))

        assert [(rank, design["id"]) for rank, design in enumerate(listings["popular"] or [], 1)] == DESIGNS["popular"]
        assert [(rank, design["id"]) for rank, design in enumerate(listings["newest"] or [], 1)] == DESIGNS["newest"]
        assert browser.launch_options == {"headless": True}
        assert all(context.options == {"user_agent": SCRAPER_BRANDED_USER_AGENT, "locale": "en-US"} for context in browser.contexts) and len(browser.contexts) == 2
        assert [context.page.visited[0]["url"] for context in browser.contexts] == [f"{LISTING_URL}?orderBy=hotScore", f"{LISTING_URL}?orderBy=newUploads"]
        assert all(context.closed for context in browser.contexts) and browser.closed
        assert _no_polite_wait == [common.REQUEST_DELAY_SECONDS]

    def test_a_refused_listing_gives_nothing_and_the_other_is_still_read(self, monkeypatch: pytest.MonkeyPatch):
        browser = _fake_browser(monkeypatch, _FakePage(status=403, title="Just a moment..."), _listing_page("newest"))

        listings = etl.fetch_makerworld_listings(("popular", "newest"))

        assert listings["popular"] is None and len(listings["newest"] or []) == 6
        assert browser.closed and all(context.closed for context in browser.contexts)

    def test_a_navigation_that_fails_gives_nothing_for_that_listing_and_closes_the_browser(self, monkeypatch: pytest.MonkeyPatch):
        browser = _fake_browser(monkeypatch, _listing_page("popular"), _listing_page("newest", error=PlaywrightError("Timeout 45000ms exceeded.")))

        listings = etl.fetch_makerworld_listings(("popular", "newest"))

        assert len(listings["popular"] or []) == 6 and listings["newest"] is None
        assert browser.closed


class TestSummaries:
    """The detail pass: one request per design, the pause between two, and it stops at the first refusal."""

    def test_asks_each_design_once_in_the_order_of_the_listings(self, monkeypatch: pytest.MonkeyPatch, _no_polite_wait: list[float]):
        designs = {"popular": _designs("popular") + _designs("popular")[:1], "newest": _designs("newest")}
        calls = _serve_details(monkeypatch)

        summaries = etl.fetch_summaries(designs)

        assert [call["url"] for call in calls] == [f"https://makerworld.com/api/v1/design-service/design/{design_id}?handle=en" for design_id in [3679911, 3680198, 3689311, 3683343, 3681455, 3682345, 3721267, 3721266, 3721262, 3721263, 3721259, 3721256]]
        assert summaries == {str(design_id): SUMMARY for design_id in [3679911, 3680198, 3689311, 3683343, 3681455, 3682345, 3721267, 3721266, 3721262, 3721263, 3721259, 3721256]}
        assert _no_polite_wait == [common.REQUEST_DELAY_SECONDS] * 11  # a pause between two requests, none before the first of a pass

    def test_a_refusal_stops_the_pass_and_the_rest_go_without_a_summary(self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
        calls = _serve(monkeypatch, _response(_detail()), _response("", 429), _response(_detail()))

        with caplog.at_level(logging.WARNING):
            summaries = etl.fetch_summaries({"popular": _designs("popular"), "newest": _designs("newest")})

        assert len(calls) == 2
        assert summaries["3679911"] == SUMMARY and summaries["3680198"] == "" and summaries["3721256"] == ""
        assert any("HTTP 429" in record.message and "without a summary" in record.message for record in caplog.records)

    def test_a_network_error_after_the_retries_stops_the_pass_too(self, monkeypatch: pytest.MonkeyPatch):
        calls = _serve(monkeypatch, requests.ConnectionError("name not resolved"))

        summaries = etl.fetch_summaries({"popular": _designs("popular")})

        assert len(calls) == 4 and set(summaries.values()) == {""}

    def test_nothing_to_ask(self, monkeypatch: pytest.MonkeyPatch, _no_polite_wait: list[float]):
        calls = _serve_details(monkeypatch)

        assert etl.fetch_summaries({"popular": None, "newest": []}) == {}
        assert calls == [] and _no_polite_wait == []


class TestBuildRecords:
    def test_the_records_name_the_site_and_the_listing_and_are_dated_as_detected_now(self):
        records = etl.build_records(_designs("newest"), "newest", snapshot_at=SNAPSHOT)

        assert [(record["rank"], record["model_id"]) for record in records] == [(rank, str(design_id)) for rank, design_id in DESIGNS["newest"]]
        assert {(record["source"], record["site"], record["listing"], record["snapshot_at"], record["first_seen"]) for record in records} == {("MakerWorld", "makerworld", "newest", SNAPSHOT_TEXT, SNAPSHOT_TEXT)}
        assert records[0]["url"] == "https://makerworld.com/en/models/3721267-fortnite-save-the-world-husk"
        assert {record["remixes_count"] for record in records} == {None}


class TestRun:
    def test_a_previous_file_that_cannot_be_read_ends_the_run_before_any_page_is_opened(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
        """The first sightings are nowhere else once the files are written again: a run that cannot read one of them ends there, through the wrapper of
        ``main()``, opens no page, asks no detail and writes nothing (T-496)."""
        browser = _fake_browser(monkeypatch, _listing_page("popular"), _listing_page("newest"))
        calls = _serve_details(monkeypatch)
        monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
        cut = tmp_path / "data" / "stl" / "makerworld_newest_latest.json"
        cut.parent.mkdir(parents=True)
        cut.write_bytes(CUT)
        before = _tree(tmp_path)

        with caplog.at_level(logging.WARNING, logger=common.logger.name), pytest.raises(ETLError) as caught:
            etl.main()

        reason = f"{HOW_IT_IS_READ}{_what_the_decoder_says(CUT.decode('utf-8'))}): {ENDS_HERE}"
        assert error_text(caught.value) == f"ETLError: {reason}"
        loud = [(record.levelno, record.name, record.getMessage()) for record in caplog.records if record.levelno >= logging.WARNING]
        assert loud == [(logging.ERROR, common.logger.name, reason), (logging.ERROR, etl.logger.name, f"MakerWorld ETL failed: ETLError: {reason}")]
        assert browser.contexts == [] and calls == []
        assert _tree(tmp_path) == before

    def test_reads_both_listings_and_their_details_and_saves_the_files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _no_polite_wait: list[float]):
        _fake_browser(monkeypatch, _listing_page("popular"), _listing_page("newest"))
        calls = _serve_details(monkeypatch)

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"popular": 6, "newest": 6}
        assert len(calls) == 12
        assert _no_polite_wait == [common.REQUEST_DELAY_SECONDS] * 13  # two page loads and twelve details, a pause before each but the first
        for listing in LISTINGS:
            records = json.loads(_latest(tmp_path, listing).read_text(encoding="utf-8"))
            assert [(record["rank"], record["model_id"]) for record in records] == [(rank, str(design_id)) for rank, design_id in DESIGNS[listing]]
            assert {record["first_seen"] for record in records} == {SNAPSHOT_TEXT}
            assert {record["summary"] for record in records} == {SUMMARY}
            assert (tmp_path / f"makerworld_{listing}_20261201_060000.json").exists()

    def test_the_default_folder_is_data_stl_of_the_project(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _fake_browser(monkeypatch, _listing_page("popular"), _listing_page("newest"))
        _serve_details(monkeypatch)
        monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))

        etl.run(now=SNAPSHOT)

        assert _latest(tmp_path / "data" / "stl", "popular").exists() and _latest(tmp_path / "data" / "stl", "newest").exists()

    def test_first_seen_is_kept_from_the_previous_files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _fake_browser(monkeypatch, _listing_page("popular"), _listing_page("newest"))
        _serve_details(monkeypatch)
        _latest(tmp_path, "newest").write_text(json.dumps([{"url": SKADIS, "first_seen": "2026-11-30T06:00:00Z"}]), encoding="utf-8")

        etl.run(now=SNAPSHOT, output_dir=tmp_path)

        records = json.loads(_latest(tmp_path, "popular").read_text(encoding="utf-8"))
        assert [record["first_seen"] for record in records] == ["2026-11-30T06:00:00Z"] + [SNAPSHOT_TEXT] * 5

    def test_a_refused_listing_leaves_its_file_as_it_was(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _fake_browser(monkeypatch, _listing_page("popular"), _FakePage(status=403, title="Attention Required! | Cloudflare"))
        _serve_details(monkeypatch)
        _latest(tmp_path, "newest").write_text(OLD_FILE, encoding="utf-8")

        written = etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert written == {"popular": 6, "newest": 0}
        assert _latest(tmp_path, "newest").read_text(encoding="utf-8") == OLD_FILE
        assert sorted(path.name for path in tmp_path.iterdir()) == ["makerworld_newest_latest.json", "makerworld_popular_20261201_060000.json", "makerworld_popular_latest.json"]

    def test_a_refused_detail_pass_still_stores_the_listings_without_summaries(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _fake_browser(monkeypatch, _listing_page("popular"), _listing_page("newest"))
        _serve(monkeypatch, _response("", 403, {"cf-mitigated": "challenge"}))

        assert etl.run(now=SNAPSHOT, output_dir=tmp_path) == {"popular": 6, "newest": 6}
        records = json.loads(_latest(tmp_path, "popular").read_text(encoding="utf-8"))
        assert {record["summary"] for record in records} == {""}

    def test_a_listing_with_nothing_left_after_the_blocklist_keeps_its_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        payload = _payload("popular")
        for design in payload["props"]["pageProps"]["designs"]:
            design["nsfw"] = True
        _fake_browser(monkeypatch, _FakePage(next_data=json.dumps(payload)), _listing_page("newest"))
        _serve_details(monkeypatch)
        _latest(tmp_path, "popular").write_text(OLD_FILE, encoding="utf-8")

        assert etl.run(now=SNAPSHOT, output_dir=tmp_path) == {"popular": 0, "newest": 6}
        assert _latest(tmp_path, "popular").read_text(encoding="utf-8") == OLD_FILE

    def test_a_refused_page_on_every_listing_fails_the_run_and_keeps_the_previous_files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
        """Every listing refused: nothing is written, no detail is asked, and the run ends with an error, not with exit 0."""
        browser = _fake_browser(monkeypatch, _FakePage(status=403, title="Attention Required! | Cloudflare"))
        calls = _serve_details(monkeypatch)
        _previous_listings(tmp_path)
        before = _tree(tmp_path)

        with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(RuntimeError, match=READ_NOTHING) as failed:
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert str(failed.value) == "MakerWorld ETL read nothing: none of the 2 listings asked (most popular, newest) gave a design; nothing was saved and the previous file is kept"
        assert len(browser.contexts) == 2 and browser.closed and all(context.closed for context in browser.contexts)
        assert calls == []  # no design was read: no detail is asked
        assert "MakerWorld did not serve the hotScore listing (HTTP 403, 'Attention Required! | Cloudflare'); not retrying this run" in caplog.text
        assert _tree(tmp_path) == before

    def test_a_navigation_that_fails_on_every_listing_fails_the_run_without_writing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        browser = _fake_browser(monkeypatch, _listing_page("popular", error=PlaywrightError("net::ERR_NAME_NOT_RESOLVED")))
        _previous_listings(tmp_path)
        before = _tree(tmp_path)

        with pytest.raises(RuntimeError, match=READ_NOTHING):
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert len(browser.contexts) == 2 and browser.closed and all(context.closed for context in browser.contexts)
        assert _tree(tmp_path) == before

    def test_a_listing_page_without_designs_on_every_listing_fails_the_run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
        """The site served both listings, and neither held a design: nothing was read, and the run says so."""
        browser = _fake_browser(monkeypatch, _FakePage(next_data=json.dumps({"props": {"pageProps": {"designs": []}}})))
        _previous_listings(tmp_path)
        before = _tree(tmp_path)

        with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(RuntimeError, match=READ_NOTHING):
            etl.run(now=SNAPSHOT, output_dir=tmp_path)

        assert len(browser.contexts) == 2 and browser.closed
        assert "The MakerWorld hotScore listing page carries no list of designs: the page changed or is blocked" in caplog.text
        assert _tree(tmp_path) == before

    def test_listings_that_only_hold_excluded_designs_were_read_and_end_the_run_as_usual(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """The site served both listings: the blocklist, not a dead source, left nothing to store."""
        pages = []
        for listing in LISTINGS:
            payload = _payload(listing)
            for design in payload["props"]["pageProps"]["designs"]:
                design["nsfw"] = True
            pages.append(_FakePage(next_data=json.dumps(payload)))
        _fake_browser(monkeypatch, *pages)
        _serve_details(monkeypatch)

        assert etl.run(now=SNAPSHOT, output_dir=tmp_path) == {"popular": 0, "newest": 0}
        assert list(tmp_path.iterdir()) == []

    def test_the_latest_path_of_a_listing(self, tmp_path: Path):
        assert etl.latest_path(tmp_path, "newest") == tmp_path / "makerworld_newest_latest.json"

    def test_main_runs_the_etl(self, monkeypatch: pytest.MonkeyPatch):
        runs = []
        monkeypatch.setattr(etl, "run", lambda **kwargs: runs.append(kwargs))

        etl.main()

        assert runs == [{}]

    def test_main_does_not_swallow_an_unexpected_error(self, monkeypatch: pytest.MonkeyPatch):
        def broken(**kwargs: Any) -> None:
            raise RuntimeError("disk full")

        monkeypatch.setattr(etl, "run", broken)
        with pytest.raises(RuntimeError, match="disk full"):
            etl.main()

    def test_main_fails_when_nothing_was_read_and_keeps_the_previous_files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
        _fake_browser(monkeypatch, _FakePage(status=429))
        _previous_listings(tmp_path / "data" / "stl")
        before = _tree(tmp_path)

        with pytest.raises(RuntimeError, match=READ_NOTHING):
            etl.main()

        assert _tree(tmp_path) == before


class TestWiring:
    """What production needs so the listings run, are read and do not go stale unseen."""

    def test_the_orchestrator_runs_the_etl_once(self):
        import run_all_etl_orchestrator as orchestrator

        assert orchestrator.ETL_SCRIPTS.count("src/etl/stl/makerworld_etl.py") == 1

    def test_the_dashboard_reads_the_files_the_etl_writes(self):
        from src.services.data_loader import KNOWLEDGE_SOURCES_CONFIG

        assert etl.FETCH_LISTINGS == LISTINGS
        for listing, key in SOURCE_KEYS.items():
            source = KNOWLEDGE_SOURCES_CONFIG[key]
            assert source["name"].startswith("MakerWorld")
            assert etl.latest_path(Path(source["path"]).parent, listing) == Path(source["path"])

    def test_the_freshness_watcher_dates_each_file_by_its_snapshot(self, tmp_path: Path):
        from src.watchers.data_freshness_watcher import SOURCE_FILES, newest_item_epoch

        entries = {source["key"]: source for source in SOURCE_FILES if source["key"].startswith("makerworld_")}

        assert set(entries) == set(SOURCE_KEYS.values())
        for listing, key in SOURCE_KEYS.items():
            entry = entries[key]
            assert entry["path"] == f"stl/makerworld_{listing}_latest.json"
            # The daily rule: the ETL rewrites each file on a cycle, so a day without a snapshot is news.
            assert (entry["warn_hours"], entry["critical_hours"]) == (26, 168)
            assert entry["content_date"] == "snapshot_at"
            stored = tmp_path / entry["path"]
            stored.parent.mkdir(parents=True, exist_ok=True)
            stored.write_text(json.dumps(etl.build_records(_designs(listing), listing, snapshot_at=SNAPSHOT)), encoding="utf-8")

            assert newest_item_epoch(stored, entry["content_date"]) == SNAPSHOT.timestamp()

    def test_the_api_lists_the_sources(self):
        from fastapi.testclient import TestClient

        from src.api.main import app

        response = TestClient(app).get("/api/v1/sources")

        assert response.status_code == 200
        garden = response.json()["knowledge_garden"]
        assert (garden["makerworld_popular"], garden["makerworld_newest"]) == ("MakerWorld (populares)", "MakerWorld (nuevos)")
