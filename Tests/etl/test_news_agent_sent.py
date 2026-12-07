"""What each reader of ``news`` sends as its User-Agent, read from the request itself.

``Tests/unit/test_news_user_agents.py`` reads which constant each module imports. This one runs the reader: its request is
doubled by one that notes the headers and refuses, and nothing else happens (no feed is parsed, no file is written, no site
is asked). The tests of the modules double the request in a dozen ways and most of them never looked at the headers; before
T-406 twelve readers sent a browser's agent and no test would have noticed a change.

One request is enough: the reader asks for its first feed and the doubled request refuses with ``_Asked``, which the shared
retry policy does not retry (it retries the errors of a request alone). A reader that catches everything goes on to its next
feed and asks under the same agent: every request it made is read.
"""

import contextlib
import importlib
import time

import pytest
import requests

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT, WATCHTOWER_USER_AGENT

# A made-up address: nothing is asked, the doubled request refuses first.
ADDRESS = "https://example.invalid/feed"

# Each reader and the shortest call that asks for its first feed.
READERS = [
    ("news_get_azure_blog", lambda module: module.fetch_azure_blog()),
    ("news_get_bensbites", lambda module: module.fetch_feed(ADDRESS, max_retries=1, retry_delay=0)),
    ("news_get_futuretools", lambda module: module._get(ADDRESS)),
    ("news_get_hn_frontpage", lambda module: module.fetch_hn_frontpage()),
    ("news_get_indiehackers", lambda module: module._get(ADDRESS)),
    ("news_get_lemmy", lambda module: module.fetch_lemmy()),
    ("news_get_lobsters", lambda module: module.fetch_lobsters()),
    ("news_get_medium", lambda module: module._get(ADDRESS)),
    ("news_get_phoronix", lambda module: module.fetch_phoronix()),
    ("news_get_podcasts", lambda module: module.get_podcast_episodes(max_retries=1, retry_delay=0)),
    ("news_get_producthunt_radar", lambda module: module.fetch_producthunt()),
    ("news_get_spanish_tech", lambda module: module.fetch_feeds()),
    ("news_get_sth", lambda module: module.fetch_servethehome()),
    ("news_get_unraid_forums", lambda module: module._fetch_feed(ADDRESS, "announcements")),
    ("news_get_valencia_local", lambda module: module.fetch_feeds()),
    ("news_get_venturebeat", lambda module: module.fetch_venturebeat_feed("a_feed", ADDRESS)),
    ("news_get_xataka", lambda module: module.fetch_xataka()),
    ("xteink_firmware_etl", lambda module: module._fetch(ADDRESS)),
]

# The one that keeps a browser's agent: the project's own got 429 on every feed (T-406).
KEEPS = {"news_get_venturebeat": SCRAPER_DEFAULT_USER_AGENT}


class _Asked(Exception):
    """The doubled request refuses: the reader is not to go on."""


@pytest.mark.parametrize("name, ask", READERS, ids=[name for name, _ in READERS])
def test_the_reader_asks_under_its_agent(name, ask, monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent of every request the reader made is the one decided for it; and it made at least one."""
    headers_of: list[dict[str, str] | None] = []

    def refusing(address, *args, **kwargs):
        headers_of.append(kwargs.get("headers"))
        raise _Asked

    monkeypatch.setattr(requests, "get", refusing)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    module = importlib.import_module(f"src.etl.news.{name}")

    with contextlib.suppress(_Asked):
        ask(module)

    assert headers_of, f"{name} asked for nothing: the call no longer reaches its request"
    assert {str(headers) for headers in headers_of} == {str({"User-Agent": KEEPS.get(name, WATCHTOWER_USER_AGENT)})}
