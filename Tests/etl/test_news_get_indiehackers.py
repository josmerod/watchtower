"""Indie Hackers ETL (T-153): the site's newest list replaces a Reddit API that answered 403.

Until 2026-11-30 the script read no Indie Hackers post: it called ``reddit.com/r/<sub>/hot.json``, which
answered 403, so every cycle ended with exit code 0 and nothing written, and the tab showed the posts of
2026-05-11. These tests fix what the ETL reads from ``indiehackers.com/newest``, and that a run which
cannot read the list fails instead of going out quietly.

The page under ``Tests/etl/fixtures/`` is ``indiehackers.com/newest`` captured on 2026-11-30 and trimmed to
six of its 20 post cards plus one entry of the Build Board (a card of another kind, which the parser must
not read as a post): the markup and every kept value are the page's own, but for the ids at the end of the
post links (``post0000000000000001`` and so on): the parser does not read them, and the real ones, 20 mixed
letters and digits, are what detect-secrets takes for a key. Nothing here touches the network.

The site changed the design of the list on 2026-12-15, and the ETL, which knew one card, failed in every cycle
(T-514). ``indiehackers_newest_2026-12-15.html`` is the page as the script's own request got it that day: four
of its twenty posts, the Build Board widget that sits inside the container of the list between two posts, and the
Build Board of the side column. The markup and every kept value are the page's own, but for the ids of the post
links, replaced the same way; the addresses of the images, dropped; and the text of each post, which the new card
prints, replaced by one line of ours. The parser reads both designs: the site keeps its pages at the edge for
days after a deploy, so the old one can come back for a while.
"""

import json
import logging
import runpy
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
import requests
from bs4 import BeautifulSoup

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news import news_get_indiehackers as indiehackers
from src.utils import file_system

FIXTURE = Path(__file__).parent / "fixtures" / "indiehackers_newest.html"
SNAPSHOT = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
SNAPSHOT_TEXT = "2026-11-30T12:00:00+00:00"
SCRIPT = "src/etl/news/news_get_indiehackers.py"
NEWEST_URL = "https://www.indiehackers.com/newest"
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address

# The posts of the fixture, in page order (newest first): title, author, upvotes, comments, published at.
POSTS = [
    ('Show IH: QuitPayingFor, free alternatives to 134 paid apps (with live "is it still maintained?" data)', "QuitPaying", 1, 0, "2026-11-30T10:34:46+00:00"),
    ("I rewrote my error guide titles to match what developers paste into Google. Two weeks later, here's the scoreboard.", "notifysphere", 2, 1, "2026-11-30T09:44:50+00:00"),
    ("Bootstrapping MailBluster to $700K by fixing our own email bill", "channingallen", 9, 2, "2026-11-30T09:34:02+00:00"),
    ("42 new startups for sale on Startupzel (Nov 23 – Nov 29, 2026)", "ugurkilci", 2, 0, "2026-11-30T09:31:56+00:00"),
    ("What an AI money coach gets to see by default, and how that shaped the free tier", "smartspendr", 3, 3, "2026-11-30T09:20:00+00:00"),
    ("One agency, ten client brands: how we stop AI agents from mixing up brand voices", "iboson", 3, 4, "2026-11-30T07:36:42+00:00"),
]
TITLES = [title for title, _, _, _, _ in POSTS]

FIXTURE_2026_12_15 = Path(__file__).parent / "fixtures" / "indiehackers_newest_2026-12-15.html"
SNAPSHOT_2026_12_15 = datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc)
SNAPSHOT_2026_12_15_TEXT = "2026-12-15T16:00:00+00:00"
# The posts of the second fixture, in page order (newest first), as above; the third post has no product.
POSTS_2026_12_15 = [
    ("My Mac app, one week after posting here: more Download clicks from people without a Mac than with one, $0, and what your comments changed", "thankvn", 1, 1, "2026-12-15T15:30:26+00:00"),
    ("Why I built LectuLibre: what 347 Reddit threads taught me about reading English books", "Jacob_gong", 1, 0, "2026-12-15T14:56:32+00:00"),
    ("Same MCP server, two shelves: what changed when I gave it a price", "MikaAI", 1, 1, "2026-12-15T14:51:37+00:00"),
    ("Your browser is guessing how fast your device is, and getting it wrong 77.33% of the time.", "kirkbreton", 8, 7, "2026-12-15T13:47:02+00:00"),
]
TITLES_2026_12_15 = [title for title, _, _, _, _ in POSTS_2026_12_15]

# What indiehackers.com/new answers: the profile of a member called "new" (the route /[username] wins over
# the address), which holds no post. The list is /newest.
PROFILE_PAGE = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"/><title>@new on Indie Hackers</title>'
    '<meta name="ih-page-taxonomy" data-family="profile" data-role="detail" data-route-pattern="/[username]"/></head>'
    '<body><main><div class="user"><div class="user__content"><div class="user-profile"><section class="profile-block bio-block">'
    '<h1 class="bio-block__name">@new</h1></section></div></div></div></main></body></html>'
)
CHALLENGE_PAGE = "<html><head><title>Just a moment...</title></head><body>Verifying you are human</body></html>"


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
    """The markup of one post card of the fixture, as BeautifulSoup serialises it."""
    return str(BeautifulSoup(_page(), "html.parser").select(".feed-page__list .story")[index])


def _card_without(index: int, *selectors: str) -> str:
    """A card of the fixture without the nodes each selector matches."""
    soup = BeautifulSoup(_card(index), "html.parser")
    for selector in selectors:
        for node in soup.select(selector):
            node.decompose()
    return str(soup)


def _page_with(*cards: str) -> str:
    """A page whose list holds exactly ``cards``."""
    return f'<html><body><main><div class="feed-page__main"><div class="feed-page__list">{"".join(cards)}</div></div></main></body></html>'


def _page_new() -> str:
    return FIXTURE_2026_12_15.read_text(encoding="utf-8")


def _card_new(index: int) -> str:
    """The markup of one post article of the second fixture, as BeautifulSoup serialises it."""
    return str(BeautifulSoup(_page_new(), "html.parser").select(".sfp-feed > article.sfp-post")[index])


def _page_new_with(*cards: str) -> str:
    """A page of the second design whose list holds exactly ``cards``."""
    return f'<html><body><main><div class="feed-page__main"><div class="sfp-feed">{"".join(cards)}</div></div></main></body></html>'


# Both designs, as the fixtures hold them, for the tests that run a whole page: the page and what the run must write.
DESIGNS = [
    pytest.param(_page, POSTS, "Nov 23 – Nov 29, 2026", id="2026-11-30"),
    pytest.param(_page_new, POSTS_2026_12_15, "77.33% of the time.", id="2026-12-15"),
]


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
        raise AssertionError("The Indie Hackers tests never touch the network")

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


def test_posts_come_out_newest_first_with_title_url_date_author_and_counts():
    posts = indiehackers.parse_newest_page(_page())

    assert [(post["title"], post["author"], post["metadata"]["score"], post["metadata"]["num_comments"], post["published_at"]) for post in posts] == POSTS
    assert [post["published_at"] for post in posts] == sorted((post["published_at"] for post in posts), reverse=True)


def test_a_record_holds_what_the_news_tab_reads():
    (post,) = indiehackers.parse_newest_page(_page_with(_card(2)), now=SNAPSHOT)

    assert post == {
        "title": "Bootstrapping MailBluster to $700K by fixing our own email bill",
        "url": "https://www.indiehackers.com/post/case-studies/bootstrapping-mailbluster-to-700k-by-fixing-our-own-email-bill-post0000000000000003",
        "source": "Indie Hackers",
        "published_at": "2026-11-30T09:34:02+00:00",
        "description": "",  # a card carries its title only
        "author": "channingallen",
        "metadata": {"api_source": "indiehackers_site", "processed_at": SNAPSHOT_TEXT, "score": 9, "num_comments": 2},
    }


def test_a_post_link_is_absolute_and_keeps_its_sub_path():
    urls = [post["url"] for post in indiehackers.parse_newest_page(_page())]

    assert all(url.startswith("https://www.indiehackers.com/post/") for url in urls)
    assert "https://www.indiehackers.com/post/case-studies/bootstrapping-mailbluster-to-700k-by-fixing-our-own-email-bill-post0000000000000003" in urls


def test_titles_keep_their_entities_and_letters():
    titles = [post["title"] for post in indiehackers.parse_newest_page(_page())]

    assert titles[0] == 'Show IH: QuitPayingFor, free alternatives to 134 paid apps (with live "is it still maintained?" data)'  # the page writes &quot;
    assert titles[3] == "42 new startups for sale on Startupzel (Nov 23 – Nov 29, 2026)"  # the en dash is the page's


def test_a_title_with_markup_inside_loses_only_the_markup():
    # The home page writes an IH+ figure this way (seen on 2026-11-30)
    figure = '<span class="ih-plus-glyph-with-text">$40K/month<span class="ih-plus-glyph">+</span></span>'
    card = _card(0).replace("free alternatives to 134 paid apps", f"Vaultaire to {figure}")

    (post,) = indiehackers.parse_newest_page(_page_with(card))

    assert post["title"] == 'Show IH: QuitPayingFor, Vaultaire to $40K/month+ (with live "is it still maintained?" data)'


def test_the_build_board_is_not_read_as_posts():
    posts = indiehackers.parse_newest_page(_page())  # the fixture holds one entry of it

    assert [post["title"] for post in posts] == TITLES
    assert not [post for post in posts if "/product/" in post["url"]]


def test_processed_at_is_the_time_of_the_run():
    naive = datetime(2026, 11, 30, 12, 0)

    assert {post["metadata"]["processed_at"] for post in indiehackers.parse_newest_page(_page(), now=SNAPSHOT)} == {SNAPSHOT_TEXT}
    assert {post["metadata"]["processed_at"] for post in indiehackers.parse_newest_page(_page(), now=naive)} == {SNAPSHOT_TEXT}


def test_a_post_listed_twice_is_kept_once():
    posts = indiehackers.parse_newest_page(_page_with(_card(0), _card(1), _card(0)))

    assert [post["title"] for post in posts] == TITLES[:2]


# --- A card that carries less than expected ---


def test_a_card_without_title_or_link_is_left_out_and_counted(caplog: pytest.LogCaptureFixture):
    unlinked = BeautifulSoup(_card(1), "html.parser")
    unlinked.select_one("a.story__text-link").attrs.pop("href")

    with caplog.at_level("WARNING", logger=indiehackers.logger.name):
        posts = indiehackers.parse_newest_page(_page_with(_card_without(0, ".story__title"), _card(2), str(unlinked)))

    assert [post["title"] for post in posts] == [TITLES[2]]
    assert "Post cards without a title and a link, left out: 2" in caplog.text


def test_what_a_card_leaves_out_stays_empty(caplog: pytest.LogCaptureFixture):
    bare = BeautifulSoup(_card_without(0, ".story__byline", ".story__counts"), "html.parser")
    bare.select_one("a.story__time-ago").attrs.pop("data-t")

    with caplog.at_level("WARNING", logger=indiehackers.logger.name):
        posts = indiehackers.parse_newest_page(_page_with(_card(1), str(bare)))

    post = posts[1]
    assert post["title"] == TITLES[0]
    assert post["author"] == ""
    assert post["metadata"]["score"] is None and post["metadata"]["num_comments"] is None  # a 0 would claim nobody voted
    assert post["published_at"] == ""
    assert "Posts without a date: 1" in caplog.text


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-11-30T10:34:46.188Z", "2026-11-30T10:34:46+00:00"),
        ("2026-11-30T11:34:46+01:00", "2026-11-30T10:34:46+00:00"),
        ("2026-11-30T10:34:46", "2026-11-30T10:34:46+00:00"),  # no zone: taken as UTC
        ("yesterday", ""),
        ("", ""),
        (None, ""),
    ],
)
def test_a_date_that_is_not_an_instant_is_empty(value: str | None, expected: str):
    assert indiehackers._published_iso(value) == expected


@pytest.mark.parametrize(("printed", "expected"), [("12", 12), ("1,204", 1204), ("1.2k", None), ("", None)])
def test_a_count_that_is_not_a_whole_number_is_not_invented(printed: str, expected: int | None):
    number = BeautifulSoup(f'<span class="story__count-number">{printed}</span>', "html.parser").span

    assert indiehackers._count(number) == expected


# --- The structure changed: the run fails instead of writing nothing quietly ---


def test_the_page_that_new_answers_carries_no_list():
    with pytest.raises(indiehackers.IndieHackersUnavailable, match=r"carries no post list.*the page changed or is not the list"):
        indiehackers.parse_newest_page(PROFILE_PAGE)


def test_an_empty_page_carries_no_list():
    with pytest.raises(indiehackers.IndieHackersUnavailable, match="carries no post list"):
        indiehackers.parse_newest_page("<html><body><h1>Maintenance</h1></body></html>")


def test_a_list_without_cards_raises():
    with pytest.raises(indiehackers.IndieHackersUnavailable, match="carries no post list"):
        indiehackers.parse_newest_page(_page_with())


def test_a_list_under_another_name_raises():
    with pytest.raises(indiehackers.IndieHackersUnavailable, match="carries no post list"):
        indiehackers.parse_newest_page(_page().replace("feed-page__list", "feed-list"))


def test_cards_that_lost_their_title_raise():
    cards = [_card(index).replace('class="story__title"', 'class="story__headline"') for index in range(len(POSTS))]

    with pytest.raises(indiehackers.IndieHackersUnavailable, match=f"none of its {len(POSTS)} post cards carries a title and a link: the card changed"):
        indiehackers.parse_newest_page(_page_with(*cards))


def test_cards_that_lost_their_date_raise():
    # The date is what the freshness watch judges the source by: losing it on every card is not a run to save.
    cards = [_card(index).replace(' data-t="', ' data-time="') for index in range(len(POSTS))]

    with pytest.raises(indiehackers.IndieHackersUnavailable, match="no post card carries its date: the card changed"):
        indiehackers.parse_newest_page(_page_with(*cards))


# --- The card of 2026-12-15: the site changed the container of the list and the card, and the ETL failed every cycle ---


def test_the_card_of_2026_12_15_is_read_newest_first_with_the_same_fields():
    posts = indiehackers.parse_newest_page(_page_new())

    assert [(post["title"], post["author"], post["metadata"]["score"], post["metadata"]["num_comments"], post["published_at"]) for post in posts] == POSTS_2026_12_15
    assert [post["published_at"] for post in posts] == sorted((post["published_at"] for post in posts), reverse=True)


def test_a_record_of_the_card_of_2026_12_15_holds_what_the_news_tab_reads():
    (post,) = indiehackers.parse_newest_page(_page_new_with(_card_new(2)), now=SNAPSHOT_2026_12_15)

    assert post == {
        "title": "Same MCP server, two shelves: what changed when I gave it a price",
        "url": "https://www.indiehackers.com/post/same-mcp-server-two-shelves-what-changed-when-i-gave-it-a-price-post00000000000000000003",
        "source": "Indie Hackers",
        "published_at": "2026-12-15T14:51:37+00:00",
        "description": "",  # this card prints the text of the post; the script does not read it
        "author": "MikaAI",  # the card writes @MikaAI
        "metadata": {"api_source": "indiehackers_site", "processed_at": SNAPSHOT_2026_12_15_TEXT, "score": 1, "num_comments": 1},
    }


def test_the_build_board_inside_the_list_is_not_read_as_posts():
    # In this design the Build Board widget sits inside the container of the list, between two posts, and its cards
    # are div.story with a title link of their own: they are products, and carry no date.
    posts = indiehackers.parse_newest_page(_page_new())

    assert [post["title"] for post in posts] == TITLES_2026_12_15
    assert not [post for post in posts if "/product/" in post["url"]]


def test_a_new_card_without_its_title_link_is_left_out_and_counted(caplog: pytest.LogCaptureFixture):
    unlinked = BeautifulSoup(_card_new(1), "html.parser")
    unlinked.select_one("h3.sfp-title a").attrs.pop("href")

    with caplog.at_level("WARNING", logger=indiehackers.logger.name):
        posts = indiehackers.parse_newest_page(_page_new_with(str(unlinked), _card_new(2)))

    assert [post["title"] for post in posts] == [TITLES_2026_12_15[2]]
    assert "Post cards without a title and a link, left out: 1" in caplog.text


def test_what_a_new_card_leaves_out_stays_empty(caplog: pytest.LogCaptureFixture):
    bare = BeautifulSoup(_card_new(0), "html.parser")
    for selector in (".sfp-top time", "a.sfp-user", ".sfp-bottom"):
        for node in bare.select(selector):
            node.decompose()

    with caplog.at_level("WARNING", logger=indiehackers.logger.name):
        posts = indiehackers.parse_newest_page(_page_new_with(_card_new(1), str(bare)))

    post = posts[1]
    assert post["title"] == TITLES_2026_12_15[0]
    assert post["author"] == ""
    assert post["metadata"]["score"] is None and post["metadata"]["num_comments"] is None  # a 0 would claim nobody voted
    assert post["published_at"] == ""
    assert "Posts without a date: 1" in caplog.text


def test_a_new_list_under_another_name_raises():
    with pytest.raises(indiehackers.IndieHackersUnavailable, match="carries no post list"):
        indiehackers.parse_newest_page(_page_new().replace("sfp-post", "sfp-item"))


def test_new_cards_that_lost_their_title_raise():
    with pytest.raises(indiehackers.IndieHackersUnavailable, match=f"none of its {len(POSTS_2026_12_15)} post cards carries a title and a link: the card changed"):
        indiehackers.parse_newest_page(_page_new().replace('class="sfp-title"', 'class="sfp-headline"'))


def test_new_cards_that_lost_their_date_raise():
    with pytest.raises(indiehackers.IndieHackersUnavailable, match="no post card carries its date: the card changed"):
        indiehackers.parse_newest_page(_page_new().replace(' datetime="', ' data-when="'))


# --- The request ---


def test_fetch_asks_for_the_newest_page_once_with_a_browser_user_agent(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response(_page()))

    assert [post["title"] for post in indiehackers.fetch_newest_posts()] == TITLES
    assert calls == [{"url": NEWEST_URL, "headers": {"User-Agent": WATCHTOWER_USER_AGENT}, "timeout": 30}]
    assert no_waits == []


def test_a_cloudflare_challenge_is_refused_without_retry(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response(CHALLENGE_PAGE, status=403, headers={"cf-mitigated": "challenge"}))

    with pytest.raises(indiehackers.IndieHackersUnavailable, match=r"did not answer the newest list \(HTTP 403, Cloudflare challenge\)"):
        indiehackers.fetch_newest_posts()

    assert len(calls) == 1 and no_waits == []


def test_a_challenge_known_by_its_title_alone_is_refused(monkeypatch: pytest.MonkeyPatch):
    _serve(monkeypatch, _Response(CHALLENGE_PAGE, status=403))

    with pytest.raises(indiehackers.IndieHackersUnavailable, match="Cloudflare challenge"):
        indiehackers.fetch_newest_posts()


@pytest.mark.parametrize(("status", "reason"), [(429, "HTTP 429, rate limited"), (404, "HTTP 404"), (403, "HTTP 403")])
def test_a_refusal_is_not_retried(monkeypatch: pytest.MonkeyPatch, status: int, reason: str, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response("<html><body>No</body></html>", status=status))

    with pytest.raises(indiehackers.IndieHackersUnavailable, match=r"did not answer the newest list \(" + reason + r"\)"):
        indiehackers.fetch_newest_posts()

    assert len(calls) == 1 and no_waits == []


def test_a_server_error_is_retried_with_a_backoff_then_reported(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response("Internal Server Error", status=503))

    with pytest.raises(indiehackers.IndieHackersUnavailable, match="could not be fetched: 503"):
        indiehackers.fetch_newest_posts()

    assert len(calls) == 4  # 1 request + 3 retries, from src/utils/retry.py
    assert len(no_waits) == 3 and all(1 <= pause <= 4 for pause in no_waits)


def test_a_network_error_is_retried_then_reported(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, requests.ConnectionError("Name or service not known"))

    with pytest.raises(indiehackers.IndieHackersUnavailable, match=r"could not be fetched: .*Name or service not known"):
        indiehackers.fetch_newest_posts()

    assert len(calls) == 4 and len(no_waits) == 3


def test_a_page_that_is_not_the_list_fails_the_fetch_too(monkeypatch: pytest.MonkeyPatch):
    _serve(monkeypatch, _Response(PROFILE_PAGE))

    with pytest.raises(indiehackers.IndieHackersUnavailable, match="carries no post list"):
        indiehackers.fetch_newest_posts()


# --- A whole run ---


@pytest.mark.parametrize(("page", "posts", "kept_text"), DESIGNS)
def test_script_exits_with_0_and_writes_json_and_csv(monkeypatch: pytest.MonkeyPatch, no_waits: list[float], isolated_output: Path, page, posts, kept_text):
    _serve(monkeypatch, _Response(page()))

    assert _run_as_script(indiehackers) == 0
    assert no_waits == []

    folder = isolated_output / "data" / "indie_hackers"
    assert sorted(path.name for path in folder.iterdir()) == ["posts.csv", "posts.json"]
    written = json.loads((folder / "posts.json").read_text(encoding="utf-8"))
    assert [(post["title"], post["published_at"], post["author"]) for post in written] == [(title, published, author) for title, author, _, _, published in posts]
    csv_text = (folder / "posts.csv").read_text(encoding="utf-8")
    assert csv_text.startswith("title,url,source,published_at,description,author,metadata")
    assert kept_text in csv_text  # the letters of the page survive the CSV too


def test_script_exits_with_1_and_writes_nothing_when_the_page_is_not_the_list(monkeypatch: pytest.MonkeyPatch, no_waits: list[float], isolated_output: Path):
    _serve(monkeypatch, _Response(PROFILE_PAGE))

    assert _run_as_script(indiehackers) == 1
    assert no_waits == []
    assert not (isolated_output / "data" / "indie_hackers").exists()  # not even the folder


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param(_page().replace("feed-page__list", "feed-list"), id="2026-11-30"),
        pytest.param(_page_new().replace("sfp-post", "sfp-item"), id="2026-12-15"),
    ],
)
def test_a_page_that_changed_leaves_the_previous_file_as_it_was(monkeypatch: pytest.MonkeyPatch, isolated_output: Path, caplog: pytest.LogCaptureFixture, changed: str):
    folder = isolated_output / "data" / "indie_hackers"
    folder.mkdir(parents=True)
    previous = folder / "posts.json"
    previous.write_text('[{"title": "the post of yesterday"}]', encoding="utf-8")
    _serve(monkeypatch, _Response(changed))

    with caplog.at_level("ERROR", logger=indiehackers.logger.name):
        assert indiehackers.main() == 1

    assert "Indie Hackers ETL failed: IndieHackersUnavailable. posts.json is left as it was" in caplog.text  # the type of the error: its message quotes the address of the page (T-397)
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"title": "the post of yesterday"}]
    assert [path.name for path in folder.iterdir()] == ["posts.json"]


def test_the_error_line_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, isolated_output: Path, caplog: pytest.LogCaptureFixture):
    """The line interpolated the exception itself, whose message quotes the address of the page. It names the type alone (T-397)."""

    def changed() -> list[dict[str, Any]]:
        raise indiehackers.IndieHackersUnavailable(MARK)

    monkeypatch.setattr(indiehackers, "fetch_newest_posts", changed)
    caplog.set_level(logging.WARNING, logger=indiehackers.logger.name)

    assert indiehackers.main() == 1

    errors = [record.getMessage() for record in caplog.records if record.name == indiehackers.logger.name and record.levelname == "ERROR"]
    assert errors == ["Indie Hackers ETL failed: IndieHackersUnavailable. posts.json is left as it was"]
    assert not any(MARK in record.getMessage() for record in caplog.records)


def test_an_unexpected_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch, isolated_output: Path):
    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    _serve(monkeypatch, _Response(_page()))
    monkeypatch.setattr(file_system, "ensure_directories", boom)

    with pytest.raises(OSError, match="disk full"):
        _run_as_script(indiehackers)


# --- What production needs so the posts are read and do not go stale unseen ---


@pytest.mark.parametrize(("page", "dated"), [pytest.param(_page, "2026-11-30 10:34 UTC", id="2026-11-30"), pytest.param(_page_new, "2026-12-15 15:30 UTC", id="2026-12-15")])
def test_the_dashboard_reads_the_file_the_etl_writes(monkeypatch: pytest.MonkeyPatch, isolated_output: Path, page, dated: str):
    from src.services.data_loader import NEWS_SOURCES_CONFIG, format_article_date

    source = NEWS_SOURCES_CONFIG["indiehackers"]

    assert source["name"] == "Indie Hackers"
    assert Path(source["path"]).parts[-3:] == ("data", "indie_hackers", "posts.json")  # the same, relative to the project root
    _serve(monkeypatch, _Response(page()))
    assert _run_as_script(indiehackers) == 0
    assert (isolated_output / "data" / "indie_hackers" / "posts.json").is_file()
    # The tab dates and sorts a record by the first key of its date chain that is filled
    assert format_article_date(indiehackers.parse_newest_page(page())[0]) == dated


def test_the_orchestrator_runs_the_etl_once():
    import run_all_etl_orchestrator as orchestrator

    assert orchestrator.ETL_SCRIPTS.count(SCRIPT) == 1


@pytest.mark.parametrize(
    ("page", "newest"),
    [
        pytest.param(_page, datetime(2026, 11, 30, 10, 34, 46, tzinfo=timezone.utc).timestamp(), id="2026-11-30"),
        pytest.param(_page_new, datetime(2026, 12, 15, 15, 30, 26, tzinfo=timezone.utc).timestamp(), id="2026-12-15"),
    ],
)
def test_the_freshness_watcher_dates_the_file_by_its_posts(tmp_path: Path, page, newest: float):
    from src.watchers.data_freshness_watcher import SOURCE_FILES, newest_item_epoch

    (entry,) = [source for source in SOURCE_FILES if source["key"] == "indiehackers"]

    assert entry["path"] == "indie_hackers/posts.json"
    assert (entry["warn_hours"], entry["critical_hours"]) == (26, 168)
    assert entry["content_date"] == "published_at"
    # A stored file answers the question with the newest of its posts
    stored = tmp_path / entry["path"]
    stored.parent.mkdir(parents=True)
    stored.write_text(json.dumps(indiehackers.parse_newest_page(page())), encoding="utf-8")

    assert newest_item_epoch(stored, entry["content_date"]) == newest
