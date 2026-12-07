"""Medium, general tags (T-131): a new source built like the Medium GenAI one.

Medium publishes an RSS feed per tag with its ten latest stories. These tests fix what the ETL reads from
the feeds of the ``technology`` and ``programming`` tags, that a story in both feeds is kept once, that the
records have the shape of the Medium GenAI records, and that a run which cannot read a feed fails instead
of going out quietly.

The feeds under ``Tests/etl/fixtures/`` (``medium_technology.xml``, ``medium_programming.xml``) are the two
feeds captured on 2026-11-30 and trimmed to their first three stories: the markup and every kept value are
the feed's own. Nothing here touches the network.

The last group checks the wiring of the source in files this change does not own; each test skips, saying
so, until the entry it checks is there.
"""

import json
import logging
import re
import runpy
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import feedparser
import pandas as pd
import pytest
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.news import news_get_medium as medium
from src.utils import file_system

FIXTURES = Path(__file__).parent / "fixtures"
TECHNOLOGY_FIXTURE = FIXTURES / "medium_technology.xml"
PROGRAMMING_FIXTURE = FIXTURES / "medium_programming.xml"
TECHNOLOGY_FEED = "https://medium.com/feed/tag/technology"
PROGRAMMING_FEED = "https://medium.com/feed/tag/programming"
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address
SCRIPT = "src/etl/news/news_get_medium.py"
SNAPSHOT = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
SNAPSHOT_TEXT = "2026-11-30T12:00:00+00:00"

# The stories of the two fixtures, newest first once both are read: title, author, published at, feed.
STORIES = [
    ("Angra Desktop: Bringing Advanced Scientific and Engineering Workflows to Local AI", "Bardiya Shokri", "2026-11-30T11:21:28+00:00", PROGRAMMING_FEED),
    ("Claude Broke Encryption? 2,048 GPUs, 10 Days, and RSA-2048 Is Still Standing!", "aklus", "2026-11-30T11:20:41+00:00", PROGRAMMING_FEED),
    ("Your Password Isn’t the Only Key to Your Account", "Alvinkatabarwa", "2026-11-30T11:20:08+00:00", TECHNOLOGY_FEED),
    ("How I Built TaskFlow: A Full-Stack Task Management Application Using PostgreSQL", "Yashwanthvadlakonda", "2026-11-30T11:19:16+00:00", PROGRAMMING_FEED),
    ("When AI Becomes a Hacker: The New Wave of Cyberattacks", "Pen & Page", "2026-11-30T11:18:30+00:00", TECHNOLOGY_FEED),
    ("Balance Explainability, Auditability and Human Oversight as Autonomous AI Models Challenge…", "marcus evans online events", "2026-11-30T11:17:16+00:00", TECHNOLOGY_FEED),
]
TITLES = [title for title, _, _, _ in STORIES]

FIRST_STORY_SUMMARY = "Passwords, API tokens, and login sessions can all provide access to your digital accounts. Understanding how they differ is essential to…"  # the feed writes &#x2026;

# What a refusal looks like: Cloudflare's interstitial, by its header or by its title alone.
CHALLENGE_PAGE = "<html><head><title>Just a moment...</title></head><body>Verifying you are human</body></html>"
# A page of Medium that is not a feed.
PROFILE_PAGE = "<!DOCTYPE html><html><head><title>Medium</title></head><body><div>Hello</div></body></html>"

FEED_HEAD = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<rss xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:atom="http://www.w3.org/2005/Atom" version="2.0">'
    "<channel><title>{title}</title><description><![CDATA[Latest stories]]></description>"
    "<link>https://medium.com/tag/{tag}/latest</link><generator>Medium</generator>"
    '<atom:link href="https://medium.com/feed/tag/{tag}" rel="self" type="application/rss+xml"/>'
)


class _Response:
    """The parts of a ``requests`` response the ETL reads."""

    def __init__(self, body: str | bytes = "", status: int = 200, headers: dict[str, str] | None = None):
        self.status_code = status
        self.content = body.encode("utf-8") if isinstance(body, str) else body
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} for the feed")


def _technology() -> str:
    return TECHNOLOGY_FIXTURE.read_text(encoding="utf-8")


def _programming() -> str:
    return PROGRAMMING_FIXTURE.read_text(encoding="utf-8")


def _item(title: str, link: str, *, published: str = "Mon, 30 Nov 2026 11:20:08 GMT", author: str = "Someone", tags: tuple[str, ...] = ("technology",), body: str = "A snippet.") -> str:
    """One story as the feed writes it."""
    categories = "".join(f"<category><![CDATA[{tag}]]></category>" for tag in tags)
    return (
        f"<item><title><![CDATA[{title}]]></title>"
        f'<description><![CDATA[<div class="medium-feed-item"><p class="medium-feed-snippet">{body}</p><p class="medium-feed-link"><a href="{link}">Continue reading on Medium »</a></p></div>]]></description>'
        f'<link>{link}</link><guid isPermaLink="false">https://medium.com/p/abc123def456</guid>{categories}'
        f"<dc:creator><![CDATA[{author}]]></dc:creator><pubDate>{published}</pubDate><atom:updated>2026-11-30T11:20:08.516Z</atom:updated></item>"
    )


def _feed(*items: str, title: str = "Technology on Medium", tag: str = "technology") -> str:
    return FEED_HEAD.format(title=title, tag=tag) + "".join(items) + "</channel></rss>"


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


def _require_wiring(container: Any, key: str, what: str) -> Any:
    """Skip, saying why, while the source is not wired in ``container`` (the integrator's part of the change)."""
    if isinstance(container, dict):
        if key not in container:
            pytest.skip(f"{what} has no '{key}' entry yet: the integrator wires the source")
        return container[key]
    for entry in container:
        if key in str(entry):
            return entry
    pytest.skip(f"{what} has no '{key}' entry yet: the integrator wires the source")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The Medium tests never touch the network")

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


# --- The feeds ---


def test_articles_come_out_newest_first_from_both_feeds():
    feeds = [medium.parse_tag_feed(TECHNOLOGY_FIXTURE.read_bytes(), TECHNOLOGY_FEED), medium.parse_tag_feed(PROGRAMMING_FIXTURE.read_bytes(), PROGRAMMING_FEED)]

    articles = medium.merge_tag_feeds(feeds)

    assert [(article["title"], article["author"], article["published_at"], article["feed_source"]) for article in articles] == STORIES


def test_a_record_holds_the_shape_of_the_medium_sources():
    first = medium.parse_tag_feed(TECHNOLOGY_FIXTURE.read_bytes(), TECHNOLOGY_FEED)[:1]

    (article,) = medium.process_medium_articles(first, now=SNAPSHOT)

    assert article == {
        "title": "Your Password Isn’t the Only Key to Your Account",
        "url": "https://medium.com/@alvinkatabarwa/your-password-isnt-the-only-key-to-your-account-c7fb2f7bd103",
        "source": "medium.com",
        "published_at": "2026-11-30T11:20:08+00:00",
        "summary": FIRST_STORY_SUMMARY,
        "metadata": {
            "api_source": "medium_rss",
            "processed_at": SNAPSHOT_TEXT,
            "medium_id": "https://medium.com/p/c7fb2f7bd103",
            "author": "Alvinkatabarwa",
            "tags": ["information-security", "technology", "cybersecurity", "online-security", "digital-privacy"],
            "summary": FIRST_STORY_SUMMARY,
            "feed_source": TECHNOLOGY_FEED,
        },
    }


def test_the_record_has_the_keys_of_the_genai_medium_records():
    from src.etl.news import news_get_genai_medium

    raw = medium.parse_tag_feed(TECHNOLOGY_FIXTURE.read_bytes(), TECHNOLOGY_FEED)[0]
    (mine,) = medium.process_medium_articles([raw], now=SNAPSHOT)
    (theirs,) = news_get_genai_medium.process_medium_articles([raw])

    assert list(mine) == list(theirs)  # the tab, the search and the API read a Medium record the same way
    assert list(mine["metadata"]) == list(theirs["metadata"])


def test_published_is_iso_in_utc_whatever_the_feed_wrote():
    articles = medium.parse_tag_feed(TECHNOLOGY_FIXTURE.read_bytes(), TECHNOLOGY_FEED)

    assert [article["published_at"] for article in articles] == ["2026-11-30T11:20:08+00:00", "2026-11-30T11:18:30+00:00", "2026-11-30T11:17:16+00:00"]  # "Mon, 30 Nov 2026 11:20:08 GMT" in the feed


def test_the_address_loses_the_feed_source_parameter_and_keeps_the_rest():
    articles = medium.parse_tag_feed(TECHNOLOGY_FIXTURE.read_bytes(), TECHNOLOGY_FEED)

    assert not any("source=" in article["url"] for article in articles)  # the feed writes ?source=rss------technology-5
    assert medium._story_link("https://medium.com/@someone/a-story-abc123?source=rss------technology-5&friend=1") == "https://medium.com/@someone/a-story-abc123?friend=1"


def test_the_source_is_the_domain_of_the_story():
    sources = [article["source"] for article in medium.parse_tag_feed(TECHNOLOGY_FIXTURE.read_bytes(), TECHNOLOGY_FEED)]

    assert sources == ["medium.com", "medium.com", "marcusevans-onlineevents.medium.com"]


def test_the_summary_is_the_snippet_alone():
    articles = medium.process_medium_articles(medium.parse_tag_feed(PROGRAMMING_FIXTURE.read_bytes(), PROGRAMMING_FEED))

    assert articles[2]["summary"] == "by Yashwanthvadlakonda Jayant Acharya & Renati Harshitha"  # the feed writes &amp;
    assert not any("Continue reading" in article["summary"] for article in articles)  # the feed's own link is not the story's text


def test_titles_keep_their_entities_and_letters():
    articles = medium.parse_tag_feed(TECHNOLOGY_FIXTURE.read_bytes(), TECHNOLOGY_FEED)

    assert articles[0]["title"] == "Your Password Isn’t the Only Key to Your Account"  # the curly apostrophe is the author's
    assert articles[1]["author"] == "Pen & Page"


def test_processed_at_is_the_time_of_the_run():
    naive = datetime(2026, 11, 30, 12, 0)

    assert {article["metadata"]["processed_at"] for article in medium.process_medium_articles(medium.parse_tag_feed(_technology().encode(), TECHNOLOGY_FEED), now=SNAPSHOT)} == {SNAPSHOT_TEXT}
    assert {article["metadata"]["processed_at"] for article in medium.process_medium_articles(medium.parse_tag_feed(_technology().encode(), TECHNOLOGY_FEED), now=naive)} == {SNAPSHOT_TEXT}


# --- A story in both feeds ---


def test_a_story_in_both_feeds_is_kept_once_with_the_tags_of_both():
    # The same story, as each feed writes it: the address differs by the feed's own parameter
    in_technology = _feed(_item("One story", "https://medium.com/@someone/one-story-abc123?source=rss------technology-5", tags=("technology", "ai")), tag="technology")
    in_programming = _feed(
        _item("One story", "https://medium.com/@someone/one-story-abc123?source=rss------programming-5", tags=("programming", "ai")),
        _item("Another story", "https://medium.com/@someone/another-story-def456?source=rss------programming-5", published="Mon, 30 Nov 2026 11:30:08 GMT", tags=("programming",)),
        title="Programming on Medium",
        tag="programming",
    )

    articles = medium.merge_tag_feeds([medium.parse_tag_feed(in_technology.encode(), TECHNOLOGY_FEED), medium.parse_tag_feed(in_programming.encode(), PROGRAMMING_FEED)])

    assert [(article["title"], article["tags"]) for article in articles] == [("Another story", ["programming"]), ("One story", ["technology", "ai", "programming"])]
    assert [article["feed_source"] for article in articles] == [PROGRAMMING_FEED, TECHNOLOGY_FEED]  # the first feed that listed it


def test_an_entry_without_title_or_link_is_left_out_and_counted(caplog: pytest.LogCaptureFixture):
    feed = _feed(_item("Kept", "https://medium.com/@someone/kept-abc123"), "<item><title><![CDATA[No link]]></title></item>", "<item><link>https://medium.com/@someone/no-title-abc123</link></item>")

    with caplog.at_level("WARNING", logger=medium.logger.name):
        articles = medium.parse_tag_feed(feed.encode(), TECHNOLOGY_FEED)

    assert [article["title"] for article in articles] == ["Kept"]
    assert "Entries without a title and a link, left out: 2" in caplog.text


def test_an_entry_without_a_pubdate_takes_its_update_time():
    undated = _feed(_item("Undated", "https://medium.com/@someone/undated-abc123", published=""))

    (article,) = medium.parse_tag_feed(undated.encode(), TECHNOLOGY_FEED)

    assert article["published_at"] == "2026-11-30T11:20:08+00:00"  # the feed's <atom:updated> stands in
    assert medium._published_iso({}) == ""


# --- The structure changed: the run fails instead of writing nothing quietly ---


def test_an_answer_that_is_not_a_feed_raises():
    with pytest.raises(medium.MediumFeedsUnavailable, match="holds no story"):
        medium.parse_tag_feed(PROFILE_PAGE.encode(), TECHNOLOGY_FEED)


def test_an_empty_feed_raises():
    with pytest.raises(medium.MediumFeedsUnavailable, match=r"holds no story \(0 characters read, 0 entries without a title and a link\): the feed changed or is empty"):
        medium.parse_tag_feed(b"", TECHNOLOGY_FEED)

    with pytest.raises(medium.MediumFeedsUnavailable, match="the feed changed or is empty"):
        medium.parse_tag_feed(_feed().encode(), TECHNOLOGY_FEED)


def test_a_feed_with_entries_none_of_which_is_a_story_raises():
    with pytest.raises(medium.MediumFeedsUnavailable, match=r"holds no story .* 1 entries without a title and a link"):
        medium.parse_tag_feed(_feed("<item><title><![CDATA[No link]]></title></item>").encode(), TECHNOLOGY_FEED)


# --- The request ---


def test_the_feeds_are_requested_in_turn_with_a_browser_user_agent_and_a_pause(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response(_technology()), _Response(_programming()))

    assert [article["title"] for article in medium.get_medium_articles()] == TITLES
    assert calls == [
        {"url": TECHNOLOGY_FEED, "headers": {"User-Agent": WATCHTOWER_USER_AGENT}, "timeout": 30},
        {"url": PROGRAMMING_FEED, "headers": {"User-Agent": WATCHTOWER_USER_AGENT}, "timeout": 30},
    ]
    assert no_waits == [1.0]  # one second between two feeds, and none before the first


def test_a_cloudflare_challenge_is_refused_without_retry(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response(CHALLENGE_PAGE, status=403, headers={"cf-mitigated": "challenge"}))

    with pytest.raises(medium.MediumFeedsUnavailable, match=re.escape(f"{TECHNOLOGY_FEED} did not answer the feed (HTTP 403, Cloudflare challenge)")):
        medium.get_medium_articles()

    assert len(calls) == 1 and no_waits == []


def test_a_challenge_known_by_its_title_alone_is_refused(monkeypatch: pytest.MonkeyPatch):
    _serve(monkeypatch, _Response(CHALLENGE_PAGE, status=403))

    with pytest.raises(medium.MediumFeedsUnavailable, match="Cloudflare challenge"):
        medium.get_medium_articles()


@pytest.mark.parametrize(("status", "reason"), [(429, "HTTP 429, rate limited"), (404, "HTTP 404"), (403, "HTTP 403")])
def test_a_refusal_is_not_retried(monkeypatch: pytest.MonkeyPatch, status: int, reason: str, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response("<html><body>No</body></html>", status=status))

    with pytest.raises(medium.MediumFeedsUnavailable, match=re.escape("did not answer the feed (" + reason + ")")):
        medium.get_medium_articles()

    assert len(calls) == 1 and no_waits == []


def test_a_server_error_is_retried_with_a_backoff_then_reported(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, _Response("Internal Server Error", status=503))

    with pytest.raises(medium.MediumFeedsUnavailable, match="could not be fetched: 503"):
        medium.get_medium_articles()

    assert len(calls) == 4  # 1 request + 3 retries, from src/utils/retry.py
    assert len(no_waits) == 3 and all(1 <= pause <= 4 for pause in no_waits)


def test_a_network_error_is_retried_then_reported(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    calls = _serve(monkeypatch, requests.ConnectionError("Name or service not known"))

    with pytest.raises(medium.MediumFeedsUnavailable, match=r"could not be fetched: .*Name or service not known"):
        medium.get_medium_articles()

    assert len(calls) == 4 and len(no_waits) == 3


def test_a_second_feed_that_fails_fails_the_whole_fetch(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    _serve(monkeypatch, _Response(_technology()), _Response(PROFILE_PAGE))

    with pytest.raises(medium.MediumFeedsUnavailable, match=re.escape(f"{PROGRAMMING_FEED} holds no story")):
        medium.get_medium_articles()


def test_a_second_feed_that_is_refused_fails_the_whole_fetch(monkeypatch: pytest.MonkeyPatch, no_waits: list[float]):
    _serve(monkeypatch, _Response(_technology()), _Response("Gone", status=410))

    with pytest.raises(medium.MediumFeedsUnavailable, match=re.escape(f"{PROGRAMMING_FEED} did not answer the feed (HTTP 410)")):
        medium.get_medium_articles()


# --- A whole run ---


def test_script_exits_with_0_and_writes_json_and_csv(monkeypatch: pytest.MonkeyPatch, no_waits: list[float], isolated_output: Path):
    _serve(monkeypatch, _Response(_technology()), _Response(_programming()))

    assert _run_as_script(medium) == 0
    assert no_waits == [1.0]

    folder = isolated_output / "data" / "medium_general"
    assert sorted(path.name for path in folder.iterdir()) == ["medium_general.csv", "medium_general.json"]
    articles = json.loads((folder / "medium_general.json").read_text(encoding="utf-8"))
    assert [(article["title"], article["metadata"]["author"], article["published_at"], article["metadata"]["feed_source"]) for article in articles] == STORIES
    frame = pd.read_csv(folder / "medium_general.csv", encoding="utf-8")
    assert list(frame.columns) == ["title", "url", "source", "published_at", "summary", "metadata"]
    assert frame["title"].tolist() == TITLES  # the curly apostrophe survives the CSV


def test_script_exits_with_1_and_writes_nothing_when_a_feed_is_not_a_feed(monkeypatch: pytest.MonkeyPatch, no_waits: list[float], isolated_output: Path):
    _serve(monkeypatch, _Response(PROFILE_PAGE))

    assert _run_as_script(medium) == 1
    assert no_waits == []
    assert not (isolated_output / "data" / "medium_general").exists()  # not even the folder


def test_a_feed_that_changed_leaves_the_previous_file_as_it_was(monkeypatch: pytest.MonkeyPatch, isolated_output: Path, caplog: pytest.LogCaptureFixture):
    folder = isolated_output / "data" / "medium_general"
    folder.mkdir(parents=True)
    previous = folder / "medium_general.json"
    previous.write_text('[{"title": "the story of yesterday"}]', encoding="utf-8")
    _serve(monkeypatch, _Response(PROFILE_PAGE))

    with caplog.at_level("ERROR", logger=medium.logger.name):
        assert medium.main() == 1

    assert "Medium ETL failed: MediumFeedsUnavailable. medium_general.json is left as it was" in caplog.text  # the type of the error: its message quotes the address of the feed (T-397)
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"title": "the story of yesterday"}]
    assert [path.name for path in folder.iterdir()] == ["medium_general.json"]


def test_the_error_line_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, isolated_output: Path, caplog: pytest.LogCaptureFixture):
    """The line interpolated the exception itself, whose message quotes the address of a feed. It names the type alone (T-397)."""

    def changed() -> list[dict[str, Any]]:
        raise medium.MediumFeedsUnavailable(MARK)

    monkeypatch.setattr(medium, "get_medium_articles", changed)
    caplog.set_level(logging.WARNING, logger=medium.logger.name)

    assert medium.main() == 1

    errors = [record.getMessage() for record in caplog.records if record.name == medium.logger.name and record.levelname == "ERROR"]
    assert errors == ["Medium ETL failed: MediumFeedsUnavailable. medium_general.json is left as it was"]
    assert not any(MARK in record.getMessage() for record in caplog.records)


def test_an_unexpected_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch, isolated_output: Path):
    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    _serve(monkeypatch, _Response(_technology()), _Response(_programming()))
    monkeypatch.setattr(file_system, "ensure_directories", boom)

    with pytest.raises(OSError, match="disk full"):
        _run_as_script(medium)


# --- A feed is named by its name, never by its address (T-446) ---

MADE_UP = "https://example.invalid/feed/tag/technology"  # made up: the address the feed is given under below; no site answers it
TRUNCATED = TECHNOLOGY_FIXTURE.read_bytes().partition(b"<item>")[0]  # a channel that is never closed: the strict parser stops on it


def _a_feed_that_did_not_parse(lost: Exception) -> feedparser.FeedParserDict:
    """A parsed feed as feedparser hands it back when its strict parser stopped: one story all the same, and the error."""
    parsed = feedparser.FeedParserDict(bozo=1, entries=[{"title": "A story", "link": "https://example.invalid/@someone/a-story-abc123"}])  # the link is made up too
    parsed["bozo_exception"] = lost
    return parsed


def test_the_line_of_a_feed_that_did_not_parse_names_the_feed_by_its_tag_and_the_class_of_an_error_whose_message_quotes_the_address(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    """T-446: the line interpolated the address of the feed and the exception of the parser as text. It names the feed by its tag, and says the error the
    way T-410 says a local one: its class, and its message only when it quotes no address."""
    monkeypatch.setattr(medium.feedparser, "parse", lambda body: _a_feed_that_did_not_parse(ValueError(f"could not parse {MADE_UP}")))
    caplog.set_level(logging.WARNING, logger=medium.logger.name)

    assert [article["title"] for article in medium.parse_tag_feed(b"<rss", MADE_UP)] == ["A story"]  # the stories are returned, as before

    assert [record.getMessage() for record in caplog.records if record.name == medium.logger.name] == ["Feed parse warning for the Medium feed of tag technology: ValueError"]
    assert "example.invalid" not in caplog.text


def test_the_line_of_a_feed_that_is_not_well_formed_keeps_what_the_parser_said_of_it(caplog: pytest.LogCaptureFixture):
    """The error of the parser itself quotes no address: its class and where it stopped are said."""
    caplog.set_level(logging.WARNING, logger=medium.logger.name)

    with pytest.raises(medium.MediumFeedsUnavailable):  # no story in it: the run fails, as before
        medium.parse_tag_feed(TRUNCATED, MADE_UP)

    (line, *_) = [record.getMessage() for record in caplog.records if record.name == medium.logger.name and record.levelno == logging.WARNING]
    assert line.startswith("Feed parse warning for the Medium feed of tag technology: SAXParseException: ")
    assert "example.invalid" not in caplog.text


# --- What production needs so the stories are read and do not go stale unseen (the integrator's wiring) ---


def test_the_dashboard_reads_the_file_the_etl_writes(monkeypatch: pytest.MonkeyPatch, isolated_output: Path):
    from src.services.data_loader import NEWS_SOURCES_CONFIG, format_article_date

    source = _require_wiring(NEWS_SOURCES_CONFIG, "medium_general", "NEWS_SOURCES_CONFIG")

    assert source["name"] == "Medium"
    assert Path(source["path"]).parts[-3:] == ("data", "medium_general", "medium_general.json")  # the same, relative to the project root
    _serve(monkeypatch, _Response(_technology()), _Response(_programming()))
    assert _run_as_script(medium) == 0
    assert (isolated_output / "data" / "medium_general" / "medium_general.json").is_file()
    # The tab dates and sorts a record by the first key of its date chain that is filled
    assert format_article_date(medium.process_medium_articles(medium.parse_tag_feed(_technology().encode(), TECHNOLOGY_FEED))[0]) == "2026-11-30 11:20 UTC"


def test_the_feeds_tab_lists_the_source_and_news_does_not():
    from src.web.dashboard.components import feeds_tab, news_tab

    definition = _require_wiring(feeds_tab.FEEDS_TAB_DEFINITIONS, "medium_general", "FEEDS_TAB_DEFINITIONS")

    assert definition["label"] == "Medium" and definition["keys"] == "medium_general"
    assert not [other for other in feeds_tab.FEEDS_TAB_DEFINITIONS if other is not definition and "medium_general" in str(other.get("keys"))]  # one subtab reads the file
    assert "medium_general" not in str([tab_def["keys"] for tab_def in news_tab.NEWS_TAB_DEFINITIONS])  # the user reads Medium in Feeds, not twice


def test_the_orchestrator_runs_the_etl_once():
    import run_all_etl_orchestrator as orchestrator

    _require_wiring(orchestrator.ETL_SCRIPTS, SCRIPT, "ETL_SCRIPTS")

    assert orchestrator.ETL_SCRIPTS.count(SCRIPT) == 1


def test_the_freshness_watcher_dates_the_file_by_its_articles(tmp_path: Path):
    from src.watchers.data_freshness_watcher import SOURCE_FILES, newest_item_epoch

    entry = _require_wiring(SOURCE_FILES, "medium_general", "SOURCE_FILES")

    assert entry["path"] == "medium_general/medium_general.json"
    assert (entry["warn_hours"], entry["critical_hours"]) == (26, 168)
    assert entry["content_date"] == "published_at"
    # A stored file answers the question with the newest of its articles
    stored = tmp_path / entry["path"]
    stored.parent.mkdir(parents=True)
    stored.write_text(
        json.dumps(medium.process_medium_articles(medium.merge_tag_feeds([medium.parse_tag_feed(_technology().encode(), TECHNOLOGY_FEED), medium.parse_tag_feed(_programming().encode(), PROGRAMMING_FEED)]))),
        encoding="utf-8",
    )

    assert newest_item_epoch(stored, entry["content_date"]) == datetime(2026, 11, 30, 11, 21, 28, tzinfo=timezone.utc).timestamp()
