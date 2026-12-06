"""FutureTools ETL (T-129): the site's news list replaces an RSS feed that stopped in 2024.

Until 2026-11-30 the script read ``news.futuretools.io/feed/``, whose last entry is from 2024-05-01, so
every cycle wrote the same old entries under a new file time. These tests fix what the ETL reads from
``futuretools.io/news``, and that a run which cannot read the list fails instead of going out quietly.

The page under ``Tests/etl/fixtures/`` is ``futuretools.io/news`` captured on 2026-11-30 and trimmed to its
list: three date groups with six of the page's 12 cards, and the pagination: the markup and every kept
value are the page's own. Nothing here touches the network.
"""

import csv
import json
import logging
import re
import runpy
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pytest
import requests
from bs4 import BeautifulSoup

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.news import news_get_futuretools as futuretools
from src.utils import file_system

FIXTURE = Path(__file__).parent / "fixtures" / "futuretools_news.html"
SNAPSHOT = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
SNAPSHOT_TEXT = "2026-11-30T12:00:00+00:00"
SCRIPT = "src/etl/news/news_get_futuretools.py"
NEWS_URL = "https://www.futuretools.io/news"
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address

# The entries of the fixture, in page order: title, publisher, published, paywalled.
ENTRIES = [
    ("Nvidia Halts Server Shipments to Malaysia, Singapore, Thailand & Indonesia", "wsj.com", "2026-11-26T00:00:00+00:00", True),
    ("Sand.ai's MAGI-2 400B Open-Weight Video Model Launches on Higgsfield, Ranks #2 in Arena", "higgsfield.ai", "2026-11-25T00:00:00+00:00", False),
    ("Anthropic Veteran Thariq Joins OpenAI to Help Build AI Products for Over a Billion Users", "Thariq on X", "2026-11-25T00:00:00+00:00", False),
    ('FCC Approves SpaceX\'s "Starmind" Plan to Launch 1 Million AI Satellites by 2040', "theverge.com", "2026-11-25T00:00:00+00:00", False),
    ("Nvidia's Jensen Huang Apologizes to Staff, Enters Therapy After Reinstatement as CEO", "techcrunch.com", "2026-11-24T00:00:00+00:00", False),
    ("GPT-6 Designs Proteins That Bind Targets in Lab Tests, Rivaling Specialized Models", "openai.com", "2026-11-24T00:00:00+00:00", False),
]
TITLES = [title for title, _, _, _ in ENTRIES]
THARIQ_SUMMARY = (
    "Thariq, a veteran of Anthropic, has announced he is joining OpenAI to help build AI products for over a billion users. "
    "In a post on X, he expressed pride in his time at Anthropic while noting both companies have important roles to play in AI's future. "
    "He cited his belief that he could personally contribute most at OpenAI, and highlighted the Silicon Valley tradition of idea and talent flow. "
    "He will work alongside colleagues including Cat Wu and Sharif Shameem."
)

# What a refusal looks like: Cloudflare's interstitial, by its header or by its title alone.
CHALLENGE_PAGE = "<html><head><title>Just a moment...</title></head><body>Verifying you are human</body></html>"
# A page of the site that is not the list: no date heading.
HOME_PAGE = "<html><body><main><h1>Future Tools</h1><div>Tools, news, newsletter</div></main></body></html>"

CARDS = "div.space-y-10 > div > div.space-y-2 > div"


class _Response:
    """The parts of a ``requests`` response the ETL reads."""

    def __init__(self, body: str = "", status: int = 200, headers: dict[str, str] | None = None):
        self.status_code = status
        self.content = body.encode("utf-8")
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} for the page")


def _page() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def _card(index: int) -> str:
    """The markup of one card of the fixture, as BeautifulSoup serialises it."""
    return str(BeautifulSoup(_page(), "html.parser").select(CARDS)[index])


def _card_without(index: int, *selectors: str) -> str:
    """A card of the fixture without the nodes each selector matches."""
    soup = BeautifulSoup(_card(index), "html.parser")
    for selector in selectors:
        for node in soup.select(selector):
            node.decompose()
    return str(soup)


def _card_with_link_paragraphs(index: int, *paragraphs: str) -> str:
    """A card of the fixture whose link holds exactly ``paragraphs`` instead of its title and its publisher's line."""
    soup = BeautifulSoup(_card(index), "html.parser")
    link = soup.select_one("a")
    holder = link.find_all("p")[0].parent
    for node in link.find_all("p"):
        node.decompose()
    for paragraph in paragraphs:
        holder.append(BeautifulSoup(paragraph, "html.parser").p)
    return str(soup)


def _group(heading: str, *cards: str) -> str:
    """A date group as the page builds it: the heading in a block of its own, the cards in the next block."""
    return f'<div><div class="mb-4"><h2>{heading}</h2></div><div class="space-y-2">{"".join(cards)}</div></div>'


def _page_with(*cards: str, heading: str = "Tuesday, November 24, 2026") -> str:
    """A news page whose list holds one date group with exactly ``cards``."""
    return f'<html><body><main><div class="space-y-10">{_group(heading, *cards)}</div></main></body></html>'


def _page_two() -> str:
    """A second page with one entry the first page does not hold."""
    return _page_with(_card(0).replace("nvidia-tells-partners", "nvidia-tells-partners-again"), heading="Monday, November 23, 2026")


def _serve(monkeypatch: pytest.MonkeyPatch, *answers: _Response | Exception) -> list[dict[str, Any]]:
    """Make ``requests.get`` answer with ``answers`` in order (the last one repeats); returns the calls."""
    calls: list[dict[str, Any]] = []

    def fake_get(url: str, **kwargs: Any) -> _Response:
        calls.append({"url": url, **kwargs})
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(requests, "get", fake_get)
    return calls


def _run_as_script(module: Any) -> int:
    """Run a script the way the orchestrator does (``python <file>``) and return its exit code."""
    with pytest.raises(SystemExit) as excinfo:
        runpy.run_path(str(module.__file__), run_name="__main__")
    return int(excinfo.value.code)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The FutureTools tests never touch the network")

    monkeypatch.setattr(requests, "get", refused)


@pytest.fixture(autouse=True)
def isolated_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every path the script resolves lands under tmp_path, so nothing is read or written under the checkout."""
    monkeypatch.setattr(file_system, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(file_system.get_file_system_manager(), "project_root", tmp_path)
    return tmp_path


@pytest.fixture()
def no_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect every pause instead of waiting; returns the list of seconds asked."""
    pauses: list[float] = []
    monkeypatch.setattr(time, "sleep", pauses.append)
    return pauses


# --- The page ---


def test_entries_come_out_in_page_order_with_title_link_date_publisher_and_summary():
    entries = futuretools.parse_news_page(_page())

    assert [(entry["title"], entry["metadata"]["publisher"], entry["published"], entry["metadata"]["paywalled"]) for entry in entries] == ENTRIES
    assert all(entry["summary"] for entry in entries)
    assert [entry["published"] for entry in entries] == sorted((entry["published"] for entry in entries), reverse=True)
    assert not [entry for entry in entries if entry["title"] in ("News date", "Date added")]  # the sort control beside the first heading is not a card


def test_a_record_holds_what_the_news_tab_reads():
    (entry,) = futuretools.parse_news_page(_page_with(_card(2)), now=SNAPSHOT)

    assert entry == {
        "source": "futuretools",
        "source_category": "ai_tools",
        "title": "Anthropic Veteran Thariq Joins OpenAI to Help Build AI Products for Over a Billion Users",
        "link": "https://x.com/trq212/status/2125675533761671405",
        "published": "2026-11-25T00:00:00+00:00",
        "summary": THARIQ_SUMMARY,
        "author": "",  # the site names a publisher, not an author
        "categories": [],  # the old feed had tags; the site has none
        "guid": "https://x.com/trq212/status/2125675533761671405",
        "fetched_at": SNAPSHOT_TEXT,
        "platform": "futuretools",
        "content_type": "news_article",
        "language": "en",
        "region": "global",
        "metadata": {"api_source": "futuretools_site", "publisher": "Thariq on X", "paywalled": False, "matt_pick": False},
    }


def test_the_links_lose_the_site_utm_parameters_and_keep_the_rest():
    links = [entry["link"] for entry in futuretools.parse_news_page(_page())]

    assert links[0] == "https://www.wsj.com/tech/nvidia-tells-partners-to-pause-shipments-to-southeast-asia-5b791cb0"  # the page adds ?utm_source=…&utm_medium=newspage
    assert links[4] == "https://techcrunch.com/2026/11/24/in-all-hands-meeting-jensen-huang-thanks-white-house-and-says-hes-in-therapy/"  # the path keeps its last slash
    assert not any("utm_" in link for link in links)
    assert futuretools._article_link("https://www.youtube.com/watch?v=wqNIzUmNt9M&utm_source=futuretools.io&pp=0gcCR") == "https://www.youtube.com/watch?v=wqNIzUmNt9M&pp=0gcCR"


def test_titles_keep_their_entities_and_quotes():
    titles = [entry["title"] for entry in futuretools.parse_news_page(_page())]

    assert titles[0] == "Nvidia Halts Server Shipments to Malaysia, Singapore, Thailand & Indonesia"  # the page writes &amp;
    assert titles[3] == 'FCC Approves SpaceX\'s "Starmind" Plan to Launch 1 Million AI Satellites by 2040'


def test_published_is_the_date_at_midnight_utc_with_its_zone_written():
    (entry,) = futuretools.parse_news_page(_page_with(_card_without(0, "[id]"), heading="Sunday, November 1, 2026"))

    assert entry["published"] == "2026-11-01T00:00:00+00:00"  # a bare date would be read as local midnight, a day early or late


def test_the_paywalled_marker_is_read():
    entries = futuretools.parse_news_page(_page())

    assert [entry["metadata"]["paywalled"] for entry in entries] == [True, False, False, False, False, False]


def test_matts_pick_is_read_from_the_highlight_dot():
    # The page prints no word for a pick: its dot turns bg-highlight (seen on page 2 on 2026-11-30)
    picked = BeautifulSoup(_card(0), "html.parser")
    picked.select_one("span.rounded-full")["class"] = ["inline-block", "h-2", "w-2", "rounded-full", "bg-highlight"]
    marked = [marker for marker in picked.select("span") if marker.get_text(strip=True) == "Paywalled"]
    marked[0].decompose()

    (entry,) = futuretools.parse_news_page(_page_with(str(picked)))

    assert entry["metadata"]["matt_pick"] is True and entry["metadata"]["paywalled"] is False
    assert entry["metadata"]["publisher"] == "wsj.com"


def test_the_publisher_line_skips_the_comments_the_page_leaves_in_it():
    (entry,) = futuretools.parse_news_page(_page_with(_card(0)))  # "wsj.com<!-- --> <span>Paywalled</span>"

    assert entry["metadata"]["publisher"] == "wsj.com" and entry["metadata"]["paywalled"] is True


def test_fetched_at_is_the_time_of_the_run():
    naive = datetime(2026, 11, 30, 12, 0)

    assert {entry["fetched_at"] for entry in futuretools.parse_news_page(_page(), now=SNAPSHOT)} == {SNAPSHOT_TEXT}
    assert {entry["fetched_at"] for entry in futuretools.parse_news_page(_page(), now=naive)} == {SNAPSHOT_TEXT}


def test_an_entry_listed_twice_is_kept_once():
    entries = futuretools.parse_news_page(_page_with(_card(0), _card(1), _card(0)))

    assert [entry["title"] for entry in entries] == TITLES[:2]


# --- A card that carries less than expected ---


def test_a_card_without_link_or_title_is_left_out_and_counted(caplog: pytest.LogCaptureFixture):
    unlinked = BeautifulSoup(_card(1), "html.parser")
    unlinked.select_one("a").attrs.pop("href")

    with caplog.at_level("WARNING", logger=futuretools.logger.name):
        entries = futuretools.parse_news_page(_page_with(_card_with_link_paragraphs(0, "<p>wsj.com</p>"), _card(2), str(unlinked)))

    assert [entry["title"] for entry in entries] == [TITLES[2]]
    assert "Cards left out, not built as the list builds them: 2" in caplog.text


def test_a_link_whose_title_went_is_not_read_under_the_publishers_name(caplog: pytest.LogCaptureFixture):
    # The publisher's line is the link's second paragraph: alone, it must not pass for the title.
    with caplog.at_level("WARNING", logger=futuretools.logger.name):
        entries = futuretools.parse_news_page(_page_with(_card_with_link_paragraphs(0, "<p>wsj.com</p>"), _card(1)))

    assert [entry["title"] for entry in entries] == [TITLES[1]]
    assert "Cards left out, not built as the list builds them: 1" in caplog.text


def test_a_link_with_a_third_paragraph_is_left_out(caplog: pytest.LogCaptureFixture):
    with caplog.at_level("WARNING", logger=futuretools.logger.name):
        entries = futuretools.parse_news_page(_page_with(_card_with_link_paragraphs(1, "<p>A subtitle</p>", "<p>higgsfield.ai</p>", "<p>higgsfield.ai</p>"), _card(2)))

    assert [entry["title"] for entry in entries] == [TITLES[2]]
    assert "Cards left out, not built as the list builds them: 1" in caplog.text


def test_a_card_without_its_summary_is_kept_with_an_empty_one(caplog: pytest.LogCaptureFixture):
    with caplog.at_level("WARNING", logger=futuretools.logger.name):
        entries = futuretools.parse_news_page(_page_with(_card(1), _card_without(0, "[id]")))

    assert [entry["title"] for entry in entries] == TITLES[1::-1]
    assert entries[1]["summary"] == ""
    assert entries[1]["published"] == "2026-11-24T00:00:00+00:00"  # its group's date stands in for the one its summary box printed
    assert entries[1]["metadata"]["paywalled"] is True  # the marker is in the row, not in the box
    assert "Entries without a summary: 1" in caplog.text


def test_a_summary_box_that_lost_its_date_line_is_not_read(caplog: pytest.LogCaptureFixture):
    # The box opens on the date; without it, the paragraph is not known to be the summary.
    with caplog.at_level("WARNING", logger=futuretools.logger.name):
        entries = futuretools.parse_news_page(_page_with(_card(1).replace("Wed, Nov 25, 2026", "3 days ago")))

    assert entries[0]["summary"] == ""
    assert entries[0]["published"] == "2026-11-24T00:00:00+00:00"
    assert "Entries without a summary: 1" in caplog.text


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("Thu, Nov 26, 2026", date(2026, 11, 26)),  # the card's line
        ("Thursday, November 26, 2026", date(2026, 11, 26)),  # the group heading
        ("Sunday, November 1, 2026", date(2026, 11, 1)),
        ("jue, 26 nov 2026", None),  # a machine in Spanish must not make the English page unreadable, nor be needed to read it
        ("Fri, Feb 30, 2026", None),
        ("Today", None),
        ("", None),
    ],
)
def test_a_line_that_is_not_a_date_is_not_one(printed: str, expected: date | None):
    assert futuretools._day(printed) == expected


# --- The structure changed: the run fails instead of writing nothing quietly ---


def test_a_page_without_a_date_heading_raises():
    with pytest.raises(futuretools.FutureToolsUnavailable, match=r"has no date heading.*the page changed or is not the news list"):
        futuretools.parse_news_page(HOME_PAGE)


def test_the_cloudflare_page_raises_too():
    with pytest.raises(futuretools.FutureToolsUnavailable, match="has no date heading"):
        futuretools.parse_news_page(CHALLENGE_PAGE)


def test_an_empty_page_raises():
    with pytest.raises(futuretools.FutureToolsUnavailable, match="has no date heading"):
        futuretools.parse_news_page("")


def test_a_date_heading_without_cards_raises():
    with pytest.raises(futuretools.FutureToolsUnavailable, match=r"no card under its 1 date headings: the list changed"):
        futuretools.parse_news_page(_page_with())


def test_date_headings_whose_cards_moved_raise():
    # The cards are the block next to the heading's; a page that keeps the headings and moves the cards is not the list.
    moved = _page_with(_card(0)).replace('<div class="space-y-2">', "<section>")

    with pytest.raises(futuretools.FutureToolsUnavailable, match=r"no card under its 1 date headings: the list changed"):
        futuretools.parse_news_page(moved)


def test_cards_that_lost_their_link_raise():
    cards = [_card_without(index, "a") for index in range(len(ENTRIES))]

    with pytest.raises(futuretools.FutureToolsUnavailable, match=f"none of its {len(ENTRIES)} cards carries a link with a title and a publisher's line: the card changed"):
        futuretools.parse_news_page(_page_with(*cards))


def test_cards_that_lost_their_title_raise():
    cards = [_card_with_link_paragraphs(index, "<p>openai.com</p>") for index in range(len(ENTRIES))]

    with pytest.raises(futuretools.FutureToolsUnavailable, match="carries a link with a title and a publisher's line: the card changed"):
        futuretools.parse_news_page(_page_with(*cards))


# --- The request ---


def test_the_pages_are_requested_in_turn_with_a_browser_user_agent(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response(_page()), _Response(_page_two()))

    assert [entry["title"] for entry in futuretools.fetch_news_pages()] == TITLES + [TITLES[0]]
    assert calls == [
        {"url": NEWS_URL, "headers": {"User-Agent": SCRAPER_DEFAULT_USER_AGENT}, "timeout": 30},
        {"url": f"{NEWS_URL}?page=2", "headers": {"User-Agent": SCRAPER_DEFAULT_USER_AGENT}, "timeout": 30},
    ]
    assert no_waits == [1.0]  # one second between two pages, and none before the first


def test_an_entry_listed_on_both_pages_is_kept_once(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    _serve(monkeypatch, _Response(_page()), _Response(_page()))

    assert [entry["title"] for entry in futuretools.fetch_news_pages()] == TITLES


def test_a_cloudflare_challenge_is_refused_without_retry(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response(CHALLENGE_PAGE, status=403, headers={"cf-mitigated": "challenge"}))

    with pytest.raises(futuretools.FutureToolsUnavailable, match=r"did not answer the news list \(HTTP 403, Cloudflare challenge\)"):
        futuretools.fetch_news_pages()

    assert len(calls) == 1 and no_waits == []


def test_a_challenge_known_by_its_title_alone_is_refused(monkeypatch: pytest.MonkeyPatch):
    _serve(monkeypatch, _Response(CHALLENGE_PAGE, status=403))

    with pytest.raises(futuretools.FutureToolsUnavailable, match="Cloudflare challenge"):
        futuretools.fetch_news_pages()


@pytest.mark.parametrize(("status", "reason"), [(429, "HTTP 429, rate limited"), (404, "HTTP 404"), (403, "HTTP 403")])
def test_a_refusal_is_not_retried(monkeypatch: pytest.MonkeyPatch, status: int, reason: str, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response("<html><body>No</body></html>", status=status))

    with pytest.raises(futuretools.FutureToolsUnavailable, match=r"did not answer the news list \(" + reason + r"\)"):
        futuretools.fetch_news_pages()

    assert len(calls) == 1 and no_waits == []


def test_a_server_error_is_retried_with_a_backoff_then_reported(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response("Internal Server Error", status=503))

    with pytest.raises(futuretools.FutureToolsUnavailable, match="could not be fetched: 503"):
        futuretools.fetch_news_pages()

    assert len(calls) == 4  # 1 request + 3 retries, from src/utils/retry.py
    assert len(no_waits) == 3 and all(1 <= pause <= 4 for pause in no_waits)


def test_a_network_error_is_retried_then_reported(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, requests.ConnectionError("Name or service not known"))

    with pytest.raises(futuretools.FutureToolsUnavailable, match=r"could not be fetched: .*Name or service not known"):
        futuretools.fetch_news_pages()

    assert len(calls) == 4 and len(no_waits) == 3


def test_a_page_that_is_not_the_list_fails_the_fetch_too(monkeypatch: pytest.MonkeyPatch):
    _serve(monkeypatch, _Response(HOME_PAGE))

    with pytest.raises(futuretools.FutureToolsUnavailable, match="has no date heading"):
        futuretools.fetch_news_pages()


def test_a_second_page_that_fails_fails_the_whole_fetch(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    _serve(monkeypatch, _Response(_page()), _Response("<html><body>No</body></html>", status=404))

    with pytest.raises(futuretools.FutureToolsUnavailable, match=re.escape(f"{NEWS_URL}?page=2") + r" did not answer the news list \(HTTP 404\)"):
        futuretools.fetch_news_pages()


def test_a_second_page_that_is_not_the_list_fails_the_whole_fetch(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    _serve(monkeypatch, _Response(_page()), _Response(HOME_PAGE))

    with pytest.raises(futuretools.FutureToolsUnavailable, match="has no date heading"):
        futuretools.fetch_news_pages()


# --- A whole run ---


def test_script_exits_with_0_and_writes_json_and_csv(monkeypatch: pytest.MonkeyPatch, no_waits: list[float], isolated_output: Path):
    _serve(monkeypatch, _Response(_page()), _Response(_page_two()))

    assert _run_as_script(futuretools) == 0
    assert no_waits == [1.0]

    folder = isolated_output / "data" / "futuretools"
    names = sorted(path.name for path in folder.iterdir())
    stamped = [name for name in names if name.startswith("futuretoolsnews_")]
    assert "futuretoolsnews.json" in names
    # One JSON file and one CSV file, both named after the time of the run
    assert len(stamped) == 2 and {Path(name).suffix for name in stamped} == {".json", ".csv"}
    stem = Path(stamped[0]).stem
    assert Path(stamped[1]).stem == stem
    entries = json.loads((folder / "futuretoolsnews.json").read_text(encoding="utf-8"))
    assert [(entry["title"], entry["metadata"]["publisher"], entry["published"]) for entry in entries] == [(title, publisher, published) for title, publisher, published, _ in ENTRIES] + [
        (TITLES[0], "wsj.com", ENTRIES[0][2])
    ]
    assert json.loads((folder / f"{stem}.json").read_text(encoding="utf-8")) == entries  # the dated copy holds the same as the latest one
    with (folder / f"{stem}.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0]) == [
        "source",
        "source_category",
        "title",
        "link",
        "published",
        "summary",
        "author",
        "categories",
        "guid",
        "fetched_at",
        "platform",
        "content_type",
        "language",
        "region",
        "api_source",
        "publisher",
        "paywalled",
        "matt_pick",
    ]
    assert (rows[0]["publisher"], rows[0]["paywalled"], rows[0]["matt_pick"], rows[0]["categories"]) == ("wsj.com", "True", "False", "")


def test_script_exits_with_1_and_writes_nothing_when_the_page_is_not_the_list(monkeypatch: pytest.MonkeyPatch, no_waits: list[float], isolated_output: Path):
    _serve(monkeypatch, _Response(HOME_PAGE))

    assert _run_as_script(futuretools) == 1
    assert no_waits == []
    assert not (isolated_output / "data" / "futuretools").exists()  # not even the folder


def test_a_page_that_changed_leaves_the_previous_file_as_it_was(monkeypatch: pytest.MonkeyPatch, isolated_output: Path, caplog: pytest.LogCaptureFixture):
    folder = isolated_output / "data" / "futuretools"
    folder.mkdir(parents=True)
    previous = folder / "futuretoolsnews.json"
    previous.write_text('[{"title": "the news of yesterday"}]', encoding="utf-8")
    _serve(monkeypatch, _Response(_page().replace("<h2 ", "<h3 ").replace("</h2>", "</h3>")))

    with caplog.at_level("ERROR", logger=futuretools.logger.name):
        assert futuretools.main() == 1

    assert "FutureTools ETL failed: FutureToolsUnavailable. futuretoolsnews.json is left as it was" in caplog.text  # the type of the error: its message quotes the address of the page (T-397)
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"title": "the news of yesterday"}]
    assert [path.name for path in folder.iterdir()] == ["futuretoolsnews.json"]


def test_the_error_line_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, isolated_output: Path, caplog: pytest.LogCaptureFixture):
    """The line interpolated the exception itself, whose message quotes the address of the page. It names the type alone (T-397)."""

    def changed(*_: Any, **__: Any) -> list[dict[str, Any]]:
        raise futuretools.FutureToolsUnavailable(MARK)

    monkeypatch.setattr(futuretools, "fetch_news_pages", changed)
    caplog.set_level(logging.WARNING, logger=futuretools.logger.name)

    assert futuretools.main() == 1

    errors = [record.getMessage() for record in caplog.records if record.name == futuretools.logger.name and record.levelname == "ERROR"]
    assert errors == ["FutureTools ETL failed: FutureToolsUnavailable. futuretoolsnews.json is left as it was"]
    assert not any(MARK in record.getMessage() for record in caplog.records)


def test_an_unexpected_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch, isolated_output: Path):
    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    _serve(monkeypatch, _Response(_page()), _Response(_page_two()))
    monkeypatch.setattr(file_system, "ensure_directories", boom)

    with pytest.raises(OSError, match="disk full"):
        _run_as_script(futuretools)


# --- What production needs so the entries are read and do not go stale unseen ---


def test_the_dashboard_reads_the_file_the_etl_writes(monkeypatch: pytest.MonkeyPatch, isolated_output: Path):
    from src.services.data_loader import NEWS_SOURCES_CONFIG, deduplicate_items, format_article_date

    source = NEWS_SOURCES_CONFIG["futuretools"]

    assert source["name"] == "FutureTools"
    assert Path(source["path"]).parts[-3:] == ("data", "futuretools", "futuretoolsnews.json")  # the same, relative to the project root
    _serve(monkeypatch, _Response(_page()), _Response(_page_two()))
    assert _run_as_script(futuretools) == 0
    assert (isolated_output / "data" / "futuretools" / "futuretoolsnews.json").is_file()
    # The tab dates a record by the first key of its date chain that is filled
    assert format_article_date(futuretools.parse_news_page(_page())[0]) == "2026-11-26 00:00 UTC"
    # The tab's dedup tells an article by its address, with or without tracking parameters
    (entry,) = deduplicate_items([{"title": "a", "link": "https://www.wsj.com/tech/x-5b791cb0"}, {"title": "b", "link": "https://wsj.com/tech/x-5b791cb0?utm_source=other"}])
    assert entry["title"] == "a"


def test_the_orchestrator_runs_the_etl_once():
    import run_all_etl_orchestrator as orchestrator

    assert orchestrator.ETL_SCRIPTS.count(SCRIPT) == 1


def test_the_freshness_watcher_dates_the_file_by_its_entries(tmp_path: Path):
    from src.watchers.data_freshness_watcher import SOURCE_FILES, newest_item_epoch

    (entry,) = [source for source in SOURCE_FILES if source["key"] == "futuretools"]

    assert entry["path"] == "futuretools/futuretoolsnews.json"
    assert (entry["warn_hours"], entry["critical_hours"]) == (26, 168)
    assert entry["content_date"] == "published"
    # A stored file answers the question with the newest of its entries
    stored = tmp_path / entry["path"]
    stored.parent.mkdir(parents=True)
    stored.write_text(json.dumps(futuretools.parse_news_page(_page())), encoding="utf-8")

    assert newest_item_epoch(stored, entry["content_date"]) == datetime(2026, 11, 26, tzinfo=timezone.utc).timestamp()
