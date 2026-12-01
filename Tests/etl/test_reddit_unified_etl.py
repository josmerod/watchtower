"""The Reddit ETL fetches only what is read, and gives up on a run Reddit is refusing (T-174, T-154).

The server got an empty feed from every one of the 39 subreddits between
2026-11-17 and 2026-11-27, each after a minute of back-off: 38 minutes per
cycle for no posts. No network here: the feed fetcher is replaced.

Since 2026-11-30 (T-154) the list holds only the subreddits a consumer reads.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.etl.news import reddit_unified_etl as reddit
from src.services.data_loader import KNOWLEDGE_SOURCES_CONFIG
from src.web.dashboard.components import tech_radar_tab

FEEDS = list(reddit.SUBREDDITS_CONFIG)

# Gone with T-154, on the user's decision: nothing read their files. Back only together with a reader.
REMOVED_SUBREDDITS = (
    "MachineLearning",
    "artificial",
    "deeplearning",
    "MLQuestions",
    "datascience",
    "statistics",
    "LearnMachineLearning",
    "LocalLLaMA",
    "ChatGPT",
    "OpenAI",
    "programming",
    "coding",
    "webdev",
    "Python",
    "javascript",
    "reactjs",
    "node",
    "golang",
    "rust",
    "cpp",
    "java",
    "learnpython",
    "devops",
    "docker",
    "kubernetes",
    "aws",
    "sysadmin",
)

# What reads the ETL's files, by name under data/reddit_unified/. A radar source reads one "file" or several "files".
GARDEN_FILES = {Path(cfg["path"]).name for cfg in KNOWLEDGE_SOURCES_CONFIG.values() if "reddit_unified" in Path(cfg["path"]).parts}
RADAR_FILES = {Path(name).name for source in tech_radar_tab.RADAR_SOURCES for name in ([source["file"]] if "file" in source else source["files"]) if name.startswith("reddit_unified/")}


@pytest.fixture()
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Collect the sleeps (pacing and back-off) instead of waiting."""
    taken: list[float] = []
    monkeypatch.setattr(reddit.time, "sleep", taken.append)
    return taken


@pytest.fixture()
def no_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither read nor write the checkpoint state."""
    monkeypatch.setattr(reddit, "load_state", lambda: {})
    monkeypatch.setattr(reddit, "save_state", lambda state: None)


def answer_with(monkeypatch: pytest.MonkeyPatch, empty: set[str]) -> list[str]:
    """One post per feed, none for those in ``empty`` (which answer 429); returns the feeds asked, in order."""
    asked: list[str] = []

    def fake(subreddit: str, stats: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        asked.append(subreddit)
        if subreddit in empty:
            if stats is not None:
                stats["rate_limited"] = True
            return []
        return [{"title": f"from r/{subreddit}", "url": f"https://www.reddit.com/r/{subreddit}/1"}]

    monkeypatch.setattr(reddit, "fetch_subreddit_rss", fake)
    return asked


def test_a_run_reddit_refuses_ends_after_three_empty_feeds(monkeypatch: pytest.MonkeyPatch, waits: list[float], no_state: None, caplog: pytest.LogCaptureFixture) -> None:
    asked = answer_with(monkeypatch, empty=set(FEEDS))

    with caplog.at_level(logging.WARNING, logger="RedditUnifiedETL"):
        posts = reddit.fetch_all_subreddits()

    assert asked == FEEDS[: reddit.EMPTY_FEEDS_BEFORE_STOPPING] == FEEDS[:3]
    assert posts == {name: [] for name in asked}
    assert f"the other {len(FEEDS) - 3} are not tried" in caplog.text
    assert waits == [3.0, 4.0]  # pacing between the three feeds tried, none after the last


def test_isolated_empty_feeds_do_not_stop_the_run(monkeypatch: pytest.MonkeyPatch, waits: list[float], no_state: None) -> None:
    asked = answer_with(monkeypatch, empty={FEEDS[1], FEEDS[len(FEEDS) // 2], FEEDS[-1]})  # an early, a middle and the last feed

    posts = reddit.fetch_all_subreddits()

    assert asked == FEEDS
    assert sum(1 for feed in posts.values() if feed) == len(FEEDS) - 3
    assert len(waits) == len(FEEDS)


def test_the_removed_subreddits_stay_out() -> None:
    assert set(FEEDS).isdisjoint(REMOVED_SUBREDDITS)
    assert len(FEEDS) == 15  # six of "Reddit Tech", HypeURLs, three of "Open Source", SelfHosted, homelab and the three of "XTeink"


def test_the_xteink_readers_post_into_their_own_category_file() -> None:
    """T-133: r/xteinkereader, r/XTEINK and r/xteinkHax share the «XTeink» subtab of the garden with the firmware releases."""
    group = {name for name, config in reddit.SUBREDDITS_CONFIG.items() if config["category"] == "xteink"}

    assert group == {"xteinkereader", "XTEINK", "xteinkHax"}
    assert all(reddit.SUBREDDITS_CONFIG[name]["type"] == "rss" for name in group)
    assert "reddit_xteink_latest.json" in GARDEN_FILES


def test_every_subreddit_ends_in_a_file_someone_reads() -> None:
    """A group nobody reads is only wait time (T-154): each feed lands in its category file for the garden, or in its own file for the radar."""
    for name, config in reddit.SUBREDDITS_CONFIG.items():
        written = {f"reddit_{config['category']}_latest.json", f"{name}_latest.json"}
        assert written & (GARDEN_FILES | RADAR_FILES), f"r/{name} ends in a file nothing reads: {sorted(written)}"


def test_every_reddit_file_of_the_garden_and_the_radar_is_still_written() -> None:
    """The other way round: trimming the list may not leave a reader without its feeds."""
    written = {f"reddit_{config['category']}_latest.json" for config in reddit.SUBREDDITS_CONFIG.values()} | {f"{name}_latest.json" for name in FEEDS}

    assert GARDEN_FILES | RADAR_FILES <= written
    assert GARDEN_FILES == {"reddit_tech_latest.json", "reddit_opensource_latest.json", "reddit_news_latest.json", "reddit_xteink_latest.json"}
    assert RADAR_FILES == {"SelfHosted_latest.json", "homelab_latest.json"}


def test_a_good_run_writes_the_files_the_garden_and_the_radar_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """One file per subreddit, one per category and the combined one — and no category file of a group that is gone."""
    (tmp_path / "data" / "reddit_unified").mkdir(parents=True)
    monkeypatch.setattr(reddit, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(reddit, "ensure_directories", lambda folders: None)
    posts = {name: [{"title": f"from r/{name}", "category": reddit.SUBREDDITS_CONFIG[name]["category"]}] for name in FEEDS}

    reddit.save_reddit_data(posts)

    written = sorted(path.name for path in (tmp_path / "data" / "reddit_unified").iterdir())
    latest = {name for name in written if name.endswith("_latest.json")}
    categories = {config["category"] for config in reddit.SUBREDDITS_CONFIG.values()}
    assert latest == {f"{name}_latest.json" for name in FEEDS} | {f"reddit_{category}_latest.json" for category in categories} | {"reddit_unified_latest.json"}
    assert len(written) == 2 * len(latest)  # each one with its timestamped copy
    for name in FEEDS:
        assert json.loads((tmp_path / "data" / "reddit_unified" / f"{name}_latest.json").read_text(encoding="utf-8")) == posts[name]


def test_a_stopped_run_leaves_the_previous_files_alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """What the consumers read stays what the last good run wrote."""
    (tmp_path / "data" / "reddit_unified").mkdir(parents=True)
    previous = tmp_path / "data" / "reddit_unified" / "reddit_news_latest.json"
    previous.write_text(json.dumps([{"title": "from the last good run"}]), encoding="utf-8")
    monkeypatch.setattr(reddit, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(reddit, "ensure_directories", lambda folders: None)

    reddit.save_reddit_data({name: [] for name in FEEDS[:3]})

    assert json.loads(previous.read_text(encoding="utf-8")) == [{"title": "from the last good run"}]
    assert sorted(path.name for path in previous.parent.iterdir()) == ["reddit_news_latest.json"]


# --- The date of a record is the date of its entry ---

# r/hypeurls as Reddit served it on 2026-10-31 (Atom): the moderator's account
# posts its links in bursts, and the feed ends with the newest burst. Three
# entries of the production file, with their links and their seconds.
HYPEURLS_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>/r/hypeurls</title>
  <link rel="self" href="https://www.reddit.com/r/hypeurls/.rss"/>
  <link rel="alternate" href="https://www.reddit.com/r/hypeurls/"/>
  <entry>
    <author>
      <name>/u/TheStartupChime</name>
      <uri>https://www.reddit.com/user/TheStartupChime</uri>
    </author>
    <category term="hypeurls" label="r/hypeurls"/>
    <content type="html">&lt;!-- SC_OFF --&gt;&lt;div class="md"&gt;&lt;table&gt;&lt;tr&gt;&lt;td&gt;&lt;a href="https://www.reddit.com/r/hypeurls/comments/1xk0isc/flock_camera_searches_fell_95_after_a/"&gt;&lt;img alt="Flock camera searches fell 95%" src="https://external-preview.redd.it/example.png"/&gt;&lt;/a&gt;&lt;/td&gt;&lt;td&gt; &amp;#32; submitted by &amp;#32; &lt;a href="https://www.reddit.com/user/TheStartupChime"&gt; /u/TheStartupChime &lt;/a&gt; &lt;br /&gt; &lt;span&gt;&lt;a href="https://www.theverge.com/news/example-flock"&gt;[link]&lt;/a&gt;&lt;/span&gt; &amp;#32; &lt;span&gt;&lt;a href="https://www.reddit.com/r/hypeurls/comments/1xk0isc/flock_camera_searches_fell_95_after_a/"&gt;[comments]&lt;/a&gt;&lt;/span&gt; &lt;/td&gt;&lt;/tr&gt;&lt;/table&gt;&lt;/div&gt;&lt;!-- SC_ON --&gt;</content>
    <id>t3_1xk0isc</id>
    <link href="https://www.reddit.com/r/hypeurls/comments/1xk0isc/flock_camera_searches_fell_95_after_a/"/>
    <published>2026-10-31T04:06:45+00:00</published>
    <title>Flock camera searches fell 95% after a dispatcher's misconduct was caught on video</title>
    <updated>2026-10-31T04:06:45+00:00</updated>
  </entry>
  <entry>
    <author>
      <name>/u/TheStartupChime</name>
      <uri>https://www.reddit.com/user/TheStartupChime</uri>
    </author>
    <category term="hypeurls" label="r/hypeurls"/>
    <content type="html">&lt;!-- SC_OFF --&gt;&lt;div class="md"&gt;&lt;table&gt;&lt;tr&gt;&lt;td&gt;&lt;a href="https://www.reddit.com/r/hypeurls/comments/1xk0is6/linode_security_incident/"&gt;&lt;img alt="Linode Security Incident" src="https://external-preview.redd.it/example.png"/&gt;&lt;/a&gt;&lt;/td&gt;&lt;td&gt; &amp;#32; submitted by &amp;#32; &lt;a href="https://www.reddit.com/user/TheStartupChime"&gt; /u/TheStartupChime &lt;/a&gt; &lt;br /&gt; &lt;span&gt;&lt;a href="https://status.linode.com/incidents/nt58zhx3pmgm"&gt;[link]&lt;/a&gt;&lt;/span&gt; &amp;#32; &lt;span&gt;&lt;a href="https://www.reddit.com/r/hypeurls/comments/1xk0is6/linode_security_incident/"&gt;[comments]&lt;/a&gt;&lt;/span&gt; &lt;/td&gt;&lt;/tr&gt;&lt;/table&gt;&lt;/div&gt;&lt;!-- SC_ON --&gt;</content>
    <id>t3_1xk0is6</id>
    <link href="https://www.reddit.com/r/hypeurls/comments/1xk0is6/linode_security_incident/"/>
    <published>2026-10-31T04:06:44+00:00</published>
    <title>Linode Security Incident</title>
    <updated>2026-10-31T04:06:44+00:00</updated>
  </entry>
  <entry>
    <author>
      <name>/u/TheStartupChime</name>
      <uri>https://www.reddit.com/user/TheStartupChime</uri>
    </author>
    <category term="hypeurls" label="r/hypeurls"/>
    <content type="html">&lt;!-- SC_OFF --&gt;&lt;div class="md"&gt;&lt;table&gt;&lt;tr&gt;&lt;td&gt;&lt;a href="https://www.reddit.com/r/hypeurls/comments/1xjzoce/googles_satellite_ai_server_transmits_its_first/"&gt;&lt;img alt="Google's satellite AI server" src="https://external-preview.redd.it/example.png"/&gt;&lt;/a&gt;&lt;/td&gt;&lt;td&gt; &amp;#32; submitted by &amp;#32; &lt;a href="https://www.reddit.com/user/TheStartupChime"&gt; /u/TheStartupChime &lt;/a&gt; &lt;br /&gt; &lt;span&gt;&lt;a href="https://www.theverge.com/tech/1023528/google-project-suncatcher-ai-satellite-transmission"&gt;[link]&lt;/a&gt;&lt;/span&gt; &amp;#32; &lt;span&gt;&lt;a href="https://www.reddit.com/r/hypeurls/comments/1xjzoce/googles_satellite_ai_server_transmits_its_first/"&gt;[comments]&lt;/a&gt;&lt;/span&gt; &lt;/td&gt;&lt;/tr&gt;&lt;/table&gt;&lt;/div&gt;&lt;!-- SC_ON --&gt;</content>
    <id>t3_1xjzoce</id>
    <link href="https://www.reddit.com/r/hypeurls/comments/1xjzoce/googles_satellite_ai_server_transmits_its_first/"/>
    <published>2026-10-31T03:22:24+00:00</published>
    <title>Google&#8217;s satellite AI server transmits its first response to Earth</title>
    <updated>2026-10-31T03:22:24+00:00</updated>
  </entry>
</feed>"""

HYPEURLS_DATES = ["2026-10-31T04:06:45+00:00", "2026-10-31T04:06:44+00:00", "2026-10-31T03:22:24+00:00"]


def test_each_record_keeps_the_date_of_its_own_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """A record is dated by its entry, never by the time of the fetch.

    The 25 records of reddit_news_latest.json carry dates of 2026-10-31 only,
    and the freshness watch is about to call the source critical. Those are the
    dates of r/hypeurls: one account posts its links in bursts, and the last
    burst was that day. Nothing in the ETL stamps a record with "now"; this
    pins it, so a change to the fetcher cannot bring the clock in.
    """
    monkeypatch.setattr(reddit.requests, "get", lambda *args, **kwargs: SimpleNamespace(content=HYPEURLS_FEED, raise_for_status=lambda: None))

    posts = reddit.fetch_subreddit_rss("hypeurls")

    assert [post["published"] for post in posts] == HYPEURLS_DATES  # one date per entry, seconds apart, in the order of the feed
    newest = max(datetime.fromisoformat(post["published"]) for post in posts)
    assert newest < datetime.now(timezone.utc) - timedelta(days=1)
    assert all(post["author"] == "/u/TheStartupChime" and post["subreddit"] == "hypeurls" for post in posts)
    assert posts[1]["url"] == "https://www.reddit.com/r/hypeurls/comments/1xk0is6/linode_security_incident/"
