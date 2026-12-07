"""The Reddit ETL fetches only what is read, and gives up on a run Reddit is refusing (T-174, T-154).

The server got an empty feed from every one of the 39 subreddits between
2026-11-17 and 2026-11-27, each after a minute of back-off: 38 minutes per
cycle for no posts. No network here: the feed fetcher is replaced.

Since 2026-11-30 (T-154) the list holds only the subreddits a consumer reads.

A run that reads nothing ends with an error and saves nothing (T-362 / T-363);
one that read some feeds saves theirs.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from src.etl.news import reddit_oauth
from src.etl.news import reddit_unified_etl as reddit
from src.services.data_loader import KNOWLEDGE_SOURCES_CONFIG, get_item_dedupe_key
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
    assert "reddit_xteink_latest.json" in GARDEN_FILES


def test_a_group_has_a_category_and_at_most_a_pagination_flag() -> None:
    """T-309: the keyless ``hot.json`` fetcher is gone, and with it the ``type`` that chose it."""
    assert not hasattr(reddit, "fetch_subreddit_json")
    assert all(set(config) <= {"category", "pagination"} for config in reddit.SUBREDDITS_CONFIG.values())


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


def test_a_run_that_read_nothing_fails_and_leaves_the_previous_files_alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Until T-362 / T-363 a run that read nothing (three empty feeds, the early stop) returned from the save and the cycle said
    SUCCESS. It ends with an error, and what the consumers read stays what the last good run wrote."""
    (tmp_path / "data" / "reddit_unified").mkdir(parents=True)
    previous = tmp_path / "data" / "reddit_unified" / "reddit_news_latest.json"
    previous.write_text(json.dumps([{"title": "from the last good run"}]), encoding="utf-8")
    monkeypatch.setattr(reddit, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(reddit, "ensure_directories", lambda folders: None)

    with pytest.raises(RuntimeError, match="read nothing"):
        reddit.save_reddit_data({name: [] for name in FEEDS[:3]})

    assert json.loads(previous.read_text(encoding="utf-8")) == [{"title": "from the last good run"}]
    assert sorted(path.name for path in previous.parent.iterdir()) == ["reddit_news_latest.json"]


# --- The run (T-362 / T-363): a run that reads nothing ends it ---

# A feed of Reddit as the RSS path reads it (Atom), with one post, and the same without any.
ONE_POST_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>/r/technology</title>
  <link rel="self" href="https://www.reddit.com/r/technology/.rss"/>
  <link rel="alternate" href="https://www.reddit.com/r/technology/"/>
  <entry>
    <author>
      <name>/u/Example</name>
    </author>
    <title>Example &amp; post</title>
    <link href="https://www.reddit.com/r/technology/comments/example/"/>
    <published>2026-12-04T10:00:00+00:00</published>
    <updated>2026-12-04T10:00:00+00:00</updated>
    <content type="html">&lt;!-- SC_OFF --&gt;&lt;div class="md"&gt;&lt;p&gt;A self post.&lt;/p&gt;&lt;/div&gt;&lt;!-- SC_ON --&gt;</content>
  </entry>
</feed>"""
EMPTY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>/r/technology</title>
  <link rel="self" href="https://www.reddit.com/r/technology/.rss"/>
  <link rel="alternate" href="https://www.reddit.com/r/technology/"/>
  <updated>2026-12-04T10:00:00+00:00</updated>
</feed>"""
# The checkpoint of the JSON API path, as an earlier run of it leaves it: a run that reads nothing must not move it.
CHECKPOINT = {"hypeurls": "t3_last_good"}


def _http_answer(status: int, body: bytes) -> requests.Response:
    """A Reddit answer as far as the RSS path reads it: a status and a body."""
    response = requests.Response()
    response.status_code = status
    response._content = body
    return response


def _rss_answers(monkeypatch: pytest.MonkeyPatch, answer: Callable[[str, int], requests.Response | Exception]) -> list[tuple[str, int]]:
    """Replace the RSS request: ``answer(subreddit, attempt)`` is what that feed answers or raises. Returns every attempt."""
    attempts: list[tuple[str, int]] = []

    def fake_get(url: str, headers: Any = None, timeout: Any = None) -> requests.Response:
        subreddit = url.split("/r/", 1)[1].split("/", 1)[0]
        attempt = 1 + sum(name == subreddit for name, _ in attempts)
        attempts.append((subreddit, attempt))
        result = answer(subreddit, attempt)
        if isinstance(result, Exception):
            raise result
        result.url = url
        return result

    monkeypatch.setattr(reddit.requests, "get", fake_get)
    return attempts


def _files(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir()}


@pytest.fixture()
def run_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A run of ``main()`` whose files go under ``tmp_path``, where ``data/reddit_unified`` already exists, as in production.

    ``STATE_FILE`` is resolved when the module is imported, so the checkpoint is moved here too, and read and written for real.
    """
    folder = tmp_path / "data" / "reddit_unified"
    folder.mkdir(parents=True)
    (folder / "etl_state.json").write_text(json.dumps(CHECKPOINT, indent=2), encoding="utf-8")
    monkeypatch.setattr(reddit, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(reddit, "ensure_directories", lambda folders: None)
    monkeypatch.setattr(reddit, "STATE_FILE", str(folder / "etl_state.json"))
    return tmp_path


def _last_good_run(monkeypatch: pytest.MonkeyPatch, root: Path) -> dict[str, bytes]:
    """A good run first, so the folder holds what the ETL itself writes. Returns the folder as bytes, to compare with after."""
    _rss_answers(monkeypatch, lambda subreddit, attempt: _http_answer(200, ONE_POST_FEED))
    reddit.main()
    return _files(root / "data" / "reddit_unified")


def test_a_failed_request_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, waits: list[float], credentials: None, run_root: Path) -> None:
    """Reddit cannot be reached at all: three feeds are asked once each, the run stops there and ends with an error instead of exiting 0.

    The files are those of a good run of the ETL itself; after the failed one the folder is byte for byte as it was, the checkpoint included.
    """
    before = _last_good_run(monkeypatch, run_root)
    attempts = _rss_answers(monkeypatch, lambda subreddit, attempt: requests.ConnectionError("refused"))

    with pytest.raises(RuntimeError, match="read nothing") as caught:
        reddit.main()

    assert attempts == [(name, 1) for name in FEEDS[:3]]  # one attempt per feed: a connection error is not retried
    assert waits[len(FEEDS) :] == [3.0, 3.0]  # after the good run's pacing: the pacing between the three feeds tried
    assert "nothing was saved and the previous file is kept" in str(caught.value)
    assert _files(run_root / "data" / "reddit_unified") == before


def test_a_run_refused_with_a_429_and_then_a_404_fails_the_run(monkeypatch: pytest.MonkeyPatch, waits: list[float], credentials: None, run_root: Path) -> None:
    """What Reddit has answered this address since 2026-11-17: each feed backs off a minute after its 429, is asked again, and gets a 404."""
    before = _last_good_run(monkeypatch, run_root)
    attempts = _rss_answers(monkeypatch, lambda subreddit, attempt: _http_answer(429 if attempt == 1 else 404, b""))

    with pytest.raises(RuntimeError, match="read nothing"):
        reddit.main()

    assert attempts == [(name, attempt) for name in FEEDS[:3] for attempt in (1, 2)]  # two attempts per feed: the 429 is retried once
    assert waits[len(FEEDS) :] == [60, 3.0, 60, 4.0, 60]  # a minute after each 429; the pacing between the feeds, slower after each rate limit
    assert _files(run_root / "data" / "reddit_unified") == before


def test_a_feed_without_posts_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, waits: list[float], credentials: None, run_root: Path) -> None:
    """Every feed answers 200 with a well-formed feed that holds no post: nothing is read, so nothing is saved."""
    before = _last_good_run(monkeypatch, run_root)
    attempts = _rss_answers(monkeypatch, lambda subreddit, attempt: _http_answer(200, EMPTY_FEED))

    with pytest.raises(RuntimeError, match="read nothing"):
        reddit.main()

    assert attempts == [(name, 1) for name in FEEDS[:3]]
    assert _files(run_root / "data" / "reddit_unified") == before


def test_a_run_that_reads_the_feeds_saves_the_files_the_readers_open(monkeypatch: pytest.MonkeyPatch, waits: list[float], credentials: None, run_root: Path) -> None:
    """A good run through ``main()`` writes what it wrote before: one file per feed, one per category and the combined one."""
    attempts = _rss_answers(monkeypatch, lambda subreddit, attempt: _http_answer(200, ONE_POST_FEED))

    reddit.main()

    assert attempts == [(name, 1) for name in FEEDS]
    assert waits == [3.0] * len(FEEDS)
    folder = run_root / "data" / "reddit_unified"
    combined = json.loads((folder / "reddit_unified_latest.json").read_text(encoding="utf-8"))
    assert [post["subreddit"] for post in combined] == FEEDS and all(post["title"] == "Example & post" for post in combined)
    tech = json.loads((folder / "reddit_tech_latest.json").read_text(encoding="utf-8"))
    assert [post["subreddit"] for post in tech] == [name for name, config in reddit.SUBREDDITS_CONFIG.items() if config["category"] == "tech"]
    self_hosted = json.loads((folder / "SelfHosted_latest.json").read_text(encoding="utf-8"))
    assert [(post["subreddit"], post["category"]) for post in self_hosted] == [("SelfHosted", "selfhosting")]
    assert json.loads((folder / "etl_state.json").read_text(encoding="utf-8")) == CHECKPOINT  # the RSS run leaves the checkpoint where it was


MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


def test_one_feed_failing_is_logged_and_the_others_are_saved(monkeypatch: pytest.MonkeyPatch, waits: list[float], credentials: None, run_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The clause of an aggregator: a feed that cannot be read is said in a warning and the run saves the others without an
    error line: the line of error is the verdict of a run that fails, one per run (T-397, T-423)."""
    attempts = _rss_answers(monkeypatch, lambda subreddit, attempt: requests.ConnectionError(MARK) if subreddit == FEEDS[0] else _http_answer(200, ONE_POST_FEED))
    caplog.set_level(logging.WARNING, logger="RedditUnifiedETL")

    reddit.main()

    assert attempts == [(name, 1) for name in FEEDS]
    assert f"Error fetching r/{FEEDS[0]} via RSS: ConnectionError" in _warnings(caplog)  # the type of the error alone (T-397): its message quotes an address
    assert _errors(caplog) == []
    assert MARK not in caplog.text
    folder = run_root / "data" / "reddit_unified"
    assert [post["subreddit"] for post in json.loads((folder / "reddit_unified_latest.json").read_text(encoding="utf-8"))] == FEEDS[1:]
    assert not (folder / f"{FEEDS[0]}_latest.json").exists()  # no file of a feed that gave nothing, as before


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


# --- T-260: with the user's app, the JSON API first and RSS as the fallback ---

# A page of /r/hypeurls/new as the JSON API serves it, trimmed to what the ETL reads. The first three
# posts are the three entries of HYPEURLS_FEED (same links, same seconds); then a self post whose text
# is markdown, with no author, and a stickied post of a deleted account.
OAUTH_LISTING = json.loads((Path(__file__).parent / "fixtures" / "reddit_oauth_new_listing.json").read_text(encoding="utf-8"))
OAUTH_POSTS = OAUTH_LISTING["data"]["children"]
# Made-up values for the doubles: no Reddit app exists yet, and no test reads the real environment.
_APP_ID, _APP_PW, _TOKEN = "made-up-client-id", "made-up-not-a-real-one", "made-up-bearer-token-two"
RSS_RECORD_KEYS = ["subreddit", "title", "url", "published", "summary", "author", "fetch_method"]


@pytest.fixture()
def credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """No Reddit app in the environment: the test sets one itself, or wants none."""
    for name in ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_USER_AGENT"):
        monkeypatch.delenv(name, raising=False)


def _with_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REDDIT_CLIENT_ID", _APP_ID)
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", _APP_PW)


class _Reply:
    """What the token endpoint and a listing answer, as far as the client reads them."""

    def __init__(self, status_code: int, payload: Any = None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("no body")
        return self._payload


def _listing_for(subreddit: str, after: str | None) -> dict[str, Any]:
    """The fixture page as r/<subreddit> serves it: every permalink under that group."""
    page = json.loads(json.dumps(OAUTH_LISTING))
    for child in page["data"]["children"]:
        data = child["data"]
        data["permalink"] = f"/r/{subreddit}/comments/" + data["permalink"].split("/comments/", 1)[1]
    page["data"]["after"] = after
    return page


def _group_of(url: str) -> str:
    """The group a listing URL asks."""
    return url.split("/r/", 1)[1].split("/", 1)[0]


def _reddit(monkeypatch: pytest.MonkeyPatch, *, token_status: int = 200, refused: frozenset[str] | set[str] = frozenset(), after: str | None = None) -> dict[str, Any]:
    """Reddit behind the JSON API: a token endpoint answering ``token_status`` (200 gives a token), listings of the
    fixture that answer 403 for the groups in ``refused`` and name ``after`` as their cursor. Returns the calls."""
    calls: dict[str, Any] = {"posts": 0, "gets": [], "params": []}

    def fake_post(url: str, **kwargs: Any) -> _Reply:
        calls["posts"] += 1
        if token_status == 200:
            return _Reply(200, {"access_token": _TOKEN, "token_type": "bearer", "expires_in": 3600})
        return _Reply(token_status)

    def fake_get(url: str, **kwargs: Any) -> _Reply:
        calls["gets"].append(url)
        calls["params"].append(kwargs.get("params"))
        subreddit = _group_of(url)
        return _Reply(403) if subreddit in refused else _Reply(200, _listing_for(subreddit, after))

    monkeypatch.setattr(reddit_oauth.requests, "post", fake_post)
    monkeypatch.setattr(reddit_oauth.requests, "get", fake_get)
    return calls


def _no_token_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reddit is asked for no token and through no JSON endpoint: the run stays on RSS."""

    def must_not_be_called(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Reddit was asked for a token or through the JSON endpoint")

    monkeypatch.setattr(reddit_oauth.requests, "post", must_not_be_called)
    monkeypatch.setattr(reddit_oauth.requests, "get", must_not_be_called)


def _fallback_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if "fetched through RSS instead" in record.getMessage()]


def test_without_credentials_a_good_run_is_the_rss_run_and_no_token_is_asked(monkeypatch: pytest.MonkeyPatch, waits: list[float], no_state: None, credentials: None) -> None:
    _no_token_endpoint(monkeypatch)
    asked = answer_with(monkeypatch, empty=set())

    posts = reddit.fetch_all_subreddits()

    assert asked == FEEDS  # every group through the RSS fetcher, in the order of the list
    assert posts == {name: [{"title": f"from r/{name}", "url": f"https://www.reddit.com/r/{name}/1", "category": reddit.SUBREDDITS_CONFIG[name]["category"]}] for name in FEEDS}
    assert waits == [3.0] * len(FEEDS)  # the pacing of before, nothing added


@pytest.mark.parametrize("app_id, app_pw", [("", _APP_PW), (_APP_ID, ""), ("   ", _APP_PW), (_APP_ID, " ")])
def test_a_blank_credential_is_no_credential(monkeypatch: pytest.MonkeyPatch, waits: list[float], no_state: None, credentials: None, app_id: str, app_pw: str) -> None:
    monkeypatch.setenv("REDDIT_CLIENT_ID", app_id)
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", app_pw)
    _no_token_endpoint(monkeypatch)
    asked = answer_with(monkeypatch, empty=set(FEEDS))

    posts = reddit.fetch_all_subreddits()

    assert asked == FEEDS[:3] and posts == {name: [] for name in FEEDS[:3]}  # the run Reddit refuses, as before
    assert waits == [3.0, 4.0]


def test_with_credentials_the_json_api_comes_first_for_every_group(monkeypatch: pytest.MonkeyPatch, waits: list[float], no_state: None, credentials: None) -> None:
    _with_credentials(monkeypatch)
    calls = _reddit(monkeypatch)
    saved: list[dict] = []
    monkeypatch.setattr(reddit, "save_state", saved.append)
    monkeypatch.setattr(reddit, "fetch_subreddit_rss", lambda *args, **kwargs: pytest.fail("RSS is the fallback, not the first choice"))

    posts = reddit.fetch_all_subreddits()

    assert list(posts) == FEEDS  # every group read, in the order of the list
    assert [_group_of(url) for url in calls["gets"]] == FEEDS  # one page per group...
    assert calls["posts"] == 1  # ...under one token for the run
    assert all([post["subreddit"] for post in group] == [name] * len(OAUTH_POSTS) for name, group in posts.items())
    assert all(post["fetch_method"] == "json" and post["category"] == reddit.SUBREDDITS_CONFIG[name]["category"] for name, group in posts.items() for post in group)
    assert waits == [3.0] * len(FEEDS)  # the pacing between the groups is the one of the RSS run
    assert saved == [{"hypeurls": "t3_1xk0isc"}]  # the group that pages checkpoints its newest post; nothing else is kept


def test_the_group_that_pages_reads_up_to_three_pages_and_stops_at_its_checkpoint(monkeypatch: pytest.MonkeyPatch, waits: list[float], credentials: None) -> None:
    _with_credentials(monkeypatch)
    calls = _reddit(monkeypatch, after="t3_older")  # every page names a next one
    state: dict[str, str] = {}
    monkeypatch.setattr(reddit, "load_state", lambda: dict(state))
    monkeypatch.setattr(reddit, "save_state", state.update)

    def pages_asked() -> list[dict[str, Any] | None]:
        return [params for url, params in zip(calls["gets"], calls["params"], strict=True) if _group_of(url) == "hypeurls"]

    reddit.fetch_all_subreddits()

    assert pages_asked() == [{"limit": 100}, {"limit": 100, "after": "t3_older"}, {"limit": 100, "after": "t3_older"}]  # no checkpoint yet: the cap
    assert pages_asked()[-1] is not None and len(pages_asked()) == reddit.JSON_MAX_PAGES == 3
    assert [wait for wait in waits if wait != 3.0] == [1.0, 1.0]  # a pause between the pages; the pacing of the groups is the RSS run's
    assert state == {"hypeurls": "t3_1xk0isc"}  # the newest post of the first page is the new checkpoint

    asked_before = len(calls["gets"])
    second = reddit.fetch_all_subreddits()

    assert len(calls["gets"]) - asked_before == len(FEEDS)  # one listing per group, again
    assert second["hypeurls"][0]["id"] == "t3_1xk0isc" and state == {"hypeurls": "t3_1xk0isc"}  # the checkpoint is in the first page: no second one


def test_a_record_of_the_json_api_is_shaped_like_one_of_the_feed(monkeypatch: pytest.MonkeyPatch, credentials: None) -> None:
    """The same three posts of r/hypeurls, as the feed serves them and as the API does: the readers see one record."""
    from src.web.dashboard.components.saved_items import item_hash

    monkeypatch.setattr(reddit.requests, "get", lambda *args, **kwargs: SimpleNamespace(content=HYPEURLS_FEED, raise_for_status=lambda: None))

    from_feed = reddit.fetch_subreddit_rss("hypeurls")
    from_api = [reddit.map_json_post(child["data"], "hypeurls") for child in OAUTH_POSTS[:3]]

    assert list(from_feed[0]) == RSS_RECORD_KEYS
    assert all(list(post)[:7] == RSS_RECORD_KEYS for post in from_api)  # the same keys in the same order, then what only the API tells
    assert all(list(post)[7:] == ["id", "score", "upvote_ratio", "num_comments"] for post in from_api)
    shared = ("subreddit", "title", "url", "published", "author")
    for mine, theirs in zip(from_api, from_feed, strict=True):
        assert {key: mine[key] for key in shared} == {key: theirs[key] for key in shared}
        assert (mine["fetch_method"], theirs["fetch_method"]) == ("json", "rss")
        assert item_hash(mine["url"], mine["title"]) == item_hash(theirs["url"], theirs["title"])  # a post saved yesterday is saved today
        assert get_item_dedupe_key(mine) == get_item_dedupe_key(theirs)  # and the API dedupes it the same way
    assert [post["published"] for post in from_api] == HYPEURLS_DATES  # the same instants, to the second
    assert from_api[2]["title"] == "Google’s satellite AI server transmits its first response to Earth"


def test_the_mapping_reads_what_the_listing_says() -> None:
    link, other_link, third_link, self_post, gone = (reddit.map_json_post(child["data"], "homelab") for child in OAUTH_POSTS)

    # A link post points at its own page, as the feed does, not at the link it carries: the saved stars and the dedupe hang on it
    assert link["url"] == "https://www.reddit.com/r/hypeurls/comments/1xk0isc/flock_camera_searches_fell_95_after_a/"
    assert link["summary"] == ""  # a link post has no text (the feed keeps its "submitted by ... [link] [comments]" table here)
    assert (link["id"], link["score"], link["upvote_ratio"], link["num_comments"]) == ("t3_1xk0isc", 42, 0.97, 3)
    assert (other_link["id"], third_link["id"]) == ("t3_1xk0is6", "t3_1xjzoce")
    # A self post: its markdown as plain text, and no author is "Anonymous", as in the feed
    assert self_post["summary"] == "What I run, in one box: a readme.md, the stack notes and a script called file_name.sh. The list a > b, and a < b Proxmox & TrueNAS one UPS"
    assert (self_post["author"], self_post["subreddit"], self_post["title"]) == ("Anonymous", "homelab", "What I run on my homelab, and why")
    assert self_post["url"] == "https://www.reddit.com/r/homelab/comments/1xk0self/what_i_run_on_my_homelab_and_why/"
    assert self_post["published"] == "2026-10-31T05:00:00+00:00"
    # A deleted account is named as the API names it, a stickied post is a post
    assert gone["author"] == "/u/[deleted]" and gone["title"] == "Rules of r/hypeurls: links & context, no edits after 10 min"
    assert gone["published"] == "2026-10-31T05:30:00+00:00"


def test_a_refused_token_sends_the_whole_run_to_rss_with_one_warning(monkeypatch: pytest.MonkeyPatch, waits: list[float], no_state: None, credentials: None, caplog: pytest.LogCaptureFixture) -> None:
    _with_credentials(monkeypatch)
    calls = _reddit(monkeypatch, token_status=401)
    asked = answer_with(monkeypatch, empty=set(FEEDS))

    with caplog.at_level(logging.WARNING, logger="RedditUnifiedETL"):
        posts = reddit.fetch_all_subreddits()

    assert asked == FEEDS[:3] and posts == {name: [] for name in FEEDS[:3]}  # today's run, early stop included
    assert calls["posts"] == 1 and calls["gets"] == []  # the token asked once, for the whole run
    assert waits == [3.0, 4.0]
    warnings = _fallback_warnings(caplog)
    assert len(warnings) == 1 and "HTTP 401" in warnings[0]  # one warning for the run, naming why
    assert _APP_ID not in caplog.text and _APP_PW not in caplog.text


def test_a_group_the_api_refuses_is_fetched_through_rss_and_only_that_one(monkeypatch: pytest.MonkeyPatch, waits: list[float], no_state: None, credentials: None, caplog: pytest.LogCaptureFixture) -> None:
    _with_credentials(monkeypatch)
    calls = _reddit(monkeypatch, refused={"hypeurls", "XTEINK"})
    asked = answer_with(monkeypatch, empty=set())

    with caplog.at_level(logging.WARNING, logger="RedditUnifiedETL"):
        posts = reddit.fetch_all_subreddits()

    assert asked == ["hypeurls", "XTEINK"]  # only the two refused groups, each once
    assert [_group_of(url) for url in calls["gets"]] == FEEDS  # one listing per group: a 403 is not retried
    assert {name: posts[name] for name in asked} == {name: [{"title": f"from r/{name}", "url": f"https://www.reddit.com/r/{name}/1", "category": reddit.SUBREDDITS_CONFIG[name]["category"]}] for name in asked}
    assert all(posts[name][0]["fetch_method"] == "json" for name in FEEDS if name not in asked)
    assert waits == [3.0] * len(FEEDS)
    warnings = _fallback_warnings(caplog)
    assert len(warnings) == 1 and "HTTP 403" in warnings[0] and "r/hypeurls" in warnings[0] and "r/XTEINK" in warnings[0]


def test_the_files_of_a_json_run_feed_the_garden_the_radar_and_the_api(monkeypatch: pytest.MonkeyPatch, waits: list[float], no_state: None, credentials: None, tmp_path: Path) -> None:
    """The records change shape (the API's), the files do not: every reader opens the names it opened before."""
    from src.api.routers import _load_and_process_items
    from src.web.dashboard.components.knowledge_garden_tab import KnowledgeGardenRepository

    _with_credentials(monkeypatch)
    _reddit(monkeypatch)
    (tmp_path / "data" / "reddit_unified").mkdir(parents=True)
    monkeypatch.setattr(reddit, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(reddit, "ensure_directories", lambda folders: None)

    reddit.save_reddit_data(reddit.fetch_all_subreddits())

    folder = tmp_path / "data" / "reddit_unified"
    written = {path.name for path in folder.iterdir() if path.name.endswith("_latest.json")}
    assert written >= GARDEN_FILES | RADAR_FILES  # every file the garden and the radar open, the XTeink one included

    # The garden's «XTeink» subtab opens this exact file
    items = KnowledgeGardenRepository(str(folder / "reddit_xteink_latest.json"), "Reddit XTeink").get()
    assert {item["subreddit"] for item in items} == {name for name, config in reddit.SUBREDDITS_CONFIG.items() if config["category"] == "xteink"}
    assert all(item["source_display_name"] == "Reddit XTeink" and item["_kg_sort"].year == 2026 for item in items)

    # The public API
    api_items = _load_and_process_items({"reddit_tech": {"path": str(folder / "reddit_tech_latest.json"), "name": "Reddit Tech"}})
    assert len(api_items) == 6 * len(OAUTH_POSTS) and all(item.source == "Reddit Tech" for item in api_items)
    assert all(item.published_at and item.published_at.startswith("2026-10-31") for item in api_items)

    # The radar's community pulse: its line out of the score and the comments, as the dead JSON fetcher's records gave it
    homelab = json.loads((folder / "homelab_latest.json").read_text(encoding="utf-8"))
    assert tech_radar_tab._normalize_article(dict(homelab[0]))["summary"] == "⬆ 42 · 💬 3 · r/homelab"


# --- The lines of the module name the type of an error, never its message (T-397) ---


def _errors(caplog: pytest.LogCaptureFixture) -> list[tuple[str, bool]]:
    """The error lines of the module, each with whether a traceback follows it."""
    return [(record.getMessage(), record.exc_info is not None) for record in caplog.records if record.name == "RedditUnifiedETL" and record.levelno == logging.ERROR]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The warning lines of the module."""
    return [record.getMessage() for record in caplog.records if record.name == "RedditUnifiedETL" and record.levelno == logging.WARNING]


def test_the_lines_of_a_checkpoint_that_cannot_be_read_or_written_name_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, run_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Both are swallowed, as before: a run on a checkpoint it cannot read starts from an empty one, and one it cannot write is logged.
    The lines interpolated the error."""
    caplog.set_level(logging.ERROR, logger="RedditUnifiedETL")

    def refusing_open(*args: Any, **kwargs: Any) -> Any:
        raise OSError(f"[Errno 13] Permission denied: {MARK}")

    monkeypatch.setattr(reddit, "open", refusing_open, raising=False)
    assert reddit.load_state() == {}

    def lost(*args: Any, **kwargs: Any) -> None:
        raise OSError(f"[Errno 28] No space left on device: {MARK}")

    monkeypatch.setattr(reddit, "write_json_whole", lost)
    reddit.save_state({"a": "b"})
    assert json.loads(Path(reddit.STATE_FILE).read_text(encoding="utf-8")) == CHECKPOINT  # the checkpoint of the last good run stays

    assert _errors(caplog) == [("Error loading state file: OSError", False), ("Error saving state file: OSError", False)]
    assert MARK not in caplog.text


def test_the_line_of_a_group_that_cannot_be_processed_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, waits: list[float], no_state: None, credentials: None, caplog: pytest.LogCaptureFixture) -> None:
    """The wrapper of a group says it in a warning and goes on with the others: the group is saved as empty, the run does not
    fail, and no line of error is left behind."""
    def fake(subreddit: str, stats: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        if subreddit == FEEDS[0]:
            raise RuntimeError(MARK)
        return [{"title": f"from r/{subreddit}"}]

    monkeypatch.setattr(reddit, "fetch_subreddit_rss", fake)
    caplog.set_level(logging.WARNING, logger="RedditUnifiedETL")

    posts = reddit.fetch_all_subreddits()

    assert [name for name, group in posts.items() if group] == FEEDS[1:] and posts[FEEDS[0]] == []
    assert f"Error processing r/{FEEDS[0]}: RuntimeError" in _warnings(caplog)
    assert _errors(caplog) == []
    assert MARK not in caplog.text


def test_a_run_that_no_feed_answers_leaves_one_error_line_and_names_each_feed_that_raised_in_a_warning(monkeypatch: pytest.MonkeyPatch, waits: list[float], credentials: None, run_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """What the log of a cycle showed on 2026-12-07, with Reddit refusing every feed: three lines of error, one per feed that
    raised, and the fatal one. A feed that raises is said in a warning; the line of error is the verdict of the run."""
    _rss_answers(monkeypatch, lambda subreddit, attempt: requests.HTTPError(f"429 Client Error for url: {MARK}"))
    caplog.set_level(logging.WARNING, logger="RedditUnifiedETL")

    with pytest.raises(RuntimeError, match="read nothing"):
        reddit.main()

    refused = [line for line in _warnings(caplog) if line.startswith("Error fetching r/")]
    assert refused == [f"Error fetching r/{name} via RSS: HTTPError" for name in FEEDS[: reddit.EMPTY_FEEDS_BEFORE_STOPPING]]
    assert _errors(caplog) == [("Fatal error in Reddit Unified ETL: RuntimeError", False)]
    assert MARK not in caplog.text


def test_the_line_of_a_run_that_fails_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The run still ends with the error, uncaught: the log of the script in the orchestrator keeps its traceback. The line of the module printed one too."""
    def lost() -> dict[str, list[dict[str, Any]]]:
        raise RuntimeError(MARK)

    monkeypatch.setattr(reddit, "fetch_all_subreddits", lost)
    caplog.set_level(logging.ERROR, logger="RedditUnifiedETL")

    with pytest.raises(RuntimeError):
        reddit.main()

    assert _errors(caplog) == [("Fatal error in Reddit Unified ETL: RuntimeError", False)]
