"""Unified Reddit ETL Module.

Centralized ETL for fetching posts from multiple relevant subreddits.
With the user's Reddit app (``REDDIT_CLIENT_ID`` and ``REDDIT_CLIENT_SECRET``, T-260) every group is read
through the JSON API first and through its RSS feed when the API refuses; without the app, through RSS only.
A run where no feed gave a post ends with an error and saves nothing; one that
read some feeds saves theirs.
"""

import json
import os
import re
import time
from datetime import UTC, datetime
from typing import Any, TypedDict

import feedparser
import requests

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.news.reddit_oauth import RedditOAuthClient, RedditOAuthError, client_from_env
from src.utils.file_system import ensure_directories, get_project_root, write_json_whole
from src.utils.logging import get_logger
from src.utils.text import html_to_text

logger = get_logger("src.etl.news.reddit_unified_etl")
STATE_FILE = os.path.join(get_project_root(), "data/reddit_unified/etl_state.json")
# A run gives up on the remaining feeds after this many empty ones in a row.
# When Reddit refuses an address every feed answers the same way (a 429, then
# a 404 with an empty feed), and a minute of back-off after each of the 39
# cost 38 minutes per cycle for no posts (server, 2026-11-17 to 2026-11-27).
EMPTY_FEEDS_BEFORE_STOPPING = 3
# Pages of 100 at most from the JSON API for the groups that page through their history (T-260).
JSON_MAX_PAGES = 3


# Only the subreddits something reads (T-154): until 2026-11-30 there were 39,
# about 38 minutes per run when Reddit answers. Each one ends in a file a
# consumer opens by exact path: Knowledge Garden reads the category file of the
# groups below (reddit_<category>_latest.json) and the Tech Radar and the
# public API read SelfHosted_latest.json and homelab_latest.json. Add a group
# together with its reader, or it is only wait time.
# All RSS since 2026-08-27: reddit's non-OAuth JSON API (hot.json) started
# returning 403 from both the home and Unraid server IPs; the RSS feeds worked
# from both until 2026-11-17, when they started being refused from the server
# too. Since T-260 the JSON API is read through the user's OAuth "script" app
# (src/etl/news/reddit_oauth.py) when REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET
# are set, group by group, and a group the API refuses goes through its RSS
# feed as before. The keyless ``hot.json`` fetcher went on 2026-12-02 (T-309):
# Reddit refuses it from every address, and no group chose it.
class _SubredditConfig(TypedDict, total=False):
    """Per-subreddit wiring: the dashboard category, and whether it pages.

    ``pagination`` is only present on the groups that page through their
    history (the HypeURLs account posts in bursts): with the app the JSON API
    follows its cursor up to ``JSON_MAX_PAGES`` pages and stops at the
    checkpoint of the last run.
    """

    category: str
    pagination: bool


SUBREDDITS_CONFIG: dict[str, _SubredditConfig] = {
    # Tech/Business: Knowledge Garden, "Reddit Tech" subtab (reddit_tech_latest.json)
    "technology": {"category": "tech"},
    "tech": {"category": "tech"},
    "startups": {"category": "tech"},
    "entrepreneur": {"category": "tech"},
    "SideProject": {"category": "tech"},
    "Futurology": {"category": "tech"},
    # DevOps/Infrastructure: the Tech Radar's community pulse reads homelab_latest.json
    "homelab": {"category": "devops"},
    # Self-Hosting (spec 13: community pulse for the Tech Radar tab).
    # RSS type: reddit's JSON API 403-blocks some client IPs; the RSS feed
    # works from the same networks.
    "SelfHosted": {"category": "selfhosting"},
    # News Aggregators: Knowledge Garden, "HypeURLs" subtab (reddit_news_latest.json)
    "hypeurls": {"category": "news", "pagination": True},
    # Open Source (Mapped to Knowledge Garden Open Source Tab)
    "coolgithubprojects": {"category": "opensource"},
    "opensource": {"category": "opensource"},
    "github": {"category": "opensource"},
    # XTeink readers: Knowledge Garden, "XTeink" subtab, with the firmware releases (T-133)
    "xteinkereader": {"category": "xteink"},
    "XTEINK": {"category": "xteink"},
    "xteinkHax": {"category": "xteink"},
}


def load_state() -> dict:
    """Load the ETL state (last processed IDs)."""
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE) as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError, ValueError) as e:
            # The type of the error alone: its message may quote an address (T-397).
            logger.error(f"Error loading state file: {type(e).__name__}")
    return {}


def save_state(state: dict) -> None:
    """Save the ETL state, whole or not at all: a write that fails leaves the checkpoint of the last good run in place (T-391).

    The state is not an output: nothing reads it but the next run, which on a file it cannot read starts from an empty checkpoint. A
    failed save is logged, never raised.
    """
    try:
        ensure_directories([os.path.dirname(STATE_FILE)])
        write_json_whole(STATE_FILE, state)
    except (OSError, TypeError, ValueError) as e:
        # The type of the error alone: its message may quote an address (T-397).
        logger.error(f"Error saving state file: {type(e).__name__}")


def fetch_subreddit_rss(subreddit: str, stats: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Fetch posts from subreddit RSS feed.

    Args:
        subreddit: Subreddit name without the r/ prefix.
        stats: Optional mutable dict; sets ``stats["rate_limited"]`` when the
            fetch hits a 429 so the caller can slow down its feed pacing.
    """
    rss_url = f"https://www.reddit.com/r/{subreddit}/.rss"
    headers = {"User-Agent": SCRAPER_DEFAULT_USER_AGENT}

    try:
        try:
            response = requests.get(rss_url, headers=headers, timeout=10)
            response.raise_for_status()
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 429:
                # Reddit RSS rate-limits bursts; back off once and retry
                if stats is not None:
                    stats["rate_limited"] = True
                logger.warning(f"r/{subreddit} RSS rate-limited (429) — backing off 60s")
                time.sleep(60)
                response = requests.get(rss_url, headers=headers, timeout=10)
                response.raise_for_status()
            else:
                raise
        feed = feedparser.parse(response.content)

        posts = []
        for entry in feed.entries:
            post = {
                "subreddit": subreddit,
                "title": html_to_text(entry.get("title", "No title")) or "No title",
                "url": entry.get("link", ""),
                "published": entry.get("published", "") or entry.get("updated", ""),
                "summary": html_to_text(entry.get("summary", "")),  # Reddit wraps it in "<!-- SC_OFF --><div class='md'>"
                "author": entry.get("author", "Anonymous"),
                "fetch_method": "rss",
            }

            # Parse RSS/atom date (atom feeds expose <updated> instead of <published>)
            parsed_date = getattr(entry, "published_parsed", None) or getattr(entry, "updated_parsed", None)
            if post["published"] and isinstance(parsed_date, time.struct_time):
                try:
                    post["published"] = datetime(*parsed_date[:6], tzinfo=UTC).isoformat()
                except (TypeError, IndexError, ValueError, AttributeError):
                    post["published"] = ""

            posts.append(post)

        logger.info(f"Fetched {len(posts)} posts from r/{subreddit} via RSS")
        return posts

    except Exception as e:  # broad by design: whole per-subreddit fetch wrapper incl. network
        # A warning, and the type of the error alone: its message may quote an address (T-397). The line of error is the
        # verdict of a run that fails, one per run: this feed is a loss the others may make up for.
        logger.warning(f"Error fetching r/{subreddit} via RSS: {type(e).__name__}")
        return []


# The markdown of a self post, as plain text: the marks the feed would not show either. Each pattern is
# applied in turn by ``_markdown_to_text``; the order is its own (a strong mark before a bullet, an
# emphasis last, so "*one*" at the start of a line is a word and "* one" a bullet).
_MARKDOWN_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MARKDOWN_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MARKDOWN_CODE = re.compile(r"`([^`\n]*)`")
_MARKDOWN_STRONG = re.compile(r"\*\*|(?<!\w)__|__(?!\w)")
_MARKDOWN_LINE_MARK = re.compile(r"^[ \t]{0,3}(?:#{1,6}[ \t]|>[ \t]?|[-*+][ \t])", re.MULTILINE)
_MARKDOWN_EMPHASIS = re.compile(r"(?<!\w)[_*](?=\S)(.*?)(?<=\S)[_*](?!\w)", re.DOTALL)


def _markdown_to_text(value: Any) -> str:
    """A ``selftext``, which is markdown, as the plain text the RSS path gets from the feed's rendering of it."""
    text = value if isinstance(value, str) else ""
    text = text.replace("```", "")  # a fenced block keeps its lines, not its fence
    text = _MARKDOWN_IMAGE.sub(r"\1", text)  # an image shows what it says of itself
    text = _MARKDOWN_LINK.sub(r"\1", text)  # a link keeps its label
    text = _MARKDOWN_CODE.sub(r"\1", text)
    text = _MARKDOWN_STRONG.sub("", text)
    text = _MARKDOWN_LINE_MARK.sub("", text)  # the mark of a heading, a quote or a bullet at the start of a line
    text = _MARKDOWN_EMPHASIS.sub(r"\1", text)
    return html_to_text(text)  # the entities and the whitespace, as for the feed


def map_json_post(data: dict[str, Any], subreddit: str) -> dict[str, Any]:
    """One link of a listing (its ``data``) as the record the RSS path writes for the same post.

    The keys of the RSS record come first, in its order, so a reader finds them
    where it did; then what only the API tells.

    - ``url`` is the post's own page, the link of the feed's entry: never the
      outbound link, which the API puts in its own ``url``. The saved stars and
      the dedupe hang on it.
    - ``published`` is ``created_utc`` as the feed dates it: ISO, UTC, to the
      second.
    - ``summary`` is the text of a self post as plain text; a link post has
      none (the feed keeps its "submitted by ... [link] [comments]" table
      there).
    - ``author`` is ``/u/<name>`` as the feed names it, or "Anonymous" when the
      account is gone; a deleted account keeps the API's ``[deleted]``.
    - ``id``, ``score``, ``upvote_ratio`` and ``num_comments`` are what the
      Tech Radar's community pulse reads.
    """
    created = data.get("created_utc")
    published = datetime.fromtimestamp(created, tz=UTC).isoformat() if isinstance(created, (int, float)) and not isinstance(created, bool) else ""
    author = str(data.get("author") or "").strip()
    permalink = str(data.get("permalink") or "")
    return {
        "subreddit": subreddit,
        "title": html_to_text(str(data.get("title") or "")) or "No title",
        "url": f"https://www.reddit.com{permalink}" if permalink else "",
        "published": published,
        "summary": _markdown_to_text(data.get("selftext")),
        "author": f"/u/{author}" if author else "Anonymous",
        "fetch_method": "json",
        "id": str(data.get("name") or ""),
        "score": data.get("score", 0),
        "upvote_ratio": data.get("upvote_ratio"),
        "num_comments": data.get("num_comments", 0),
    }


def fetch_subreddit_oauth(client: RedditOAuthClient, subreddit: str, *, max_pages: int = 1, stop_at: str | None = None) -> list[dict[str, Any]]:
    """The newest posts of r/<subreddit> through the user's app, shaped like the records of the RSS path.

    Args:
        client: The app's client; one token per run (see ``reddit_oauth``).
        max_pages: Pages of 100 at most, for the groups that page through their history.
        stop_at: The fullname of the newest post the last run knew: the page that holds it is the last.

    Raises:
        RedditOAuthError: The API could not be read for the group. The caller
            falls back to RSS; the message names no credential.
    """
    children = client.fetch_new(subreddit, max_pages=max_pages, stop_at=stop_at)
    posts = [map_json_post(child, subreddit) for child in children]
    logger.info(f"Fetched {len(posts)} posts from r/{subreddit} via the JSON API (up to {max_pages} page(s))")
    return posts


def fetch_all_subreddits() -> dict[str, list[dict[str, Any]]]:
    """Fetch posts from all configured subreddits.

    With the user's Reddit app every group is read through the JSON API first,
    and through its RSS feed when the API cannot be read for it (a refused
    token, a 403, a network failure); without the app, through RSS only, as
    before.

    A run stops early when ``EMPTY_FEEDS_BEFORE_STOPPING`` groups in a row give
    nothing, whichever path was tried: the rest would only wait on Reddit for
    the same answer. A run that read nothing ends with an error there, and the
    previous files stay (see ``save_reddit_data``).
    """
    all_posts = {}
    state = load_state()
    # None without the app's credentials: the run is the RSS run.
    oauth = client_from_env()
    # (group, why) for every group the API could not be read for: one warning at the end of the run.
    fell_back: list[tuple[str, str]] = []
    # Adaptive pacing state shared with fetch_subreddit_rss via the stats dict
    feed_delay = 3.0
    feed_stats: dict[str, Any] = {"rate_limited": False}
    empty_in_a_row = 0

    for subreddit, config in SUBREDDITS_CONFIG.items():
        try:
            if oauth is not None:
                pages = JSON_MAX_PAGES if config.get("pagination") else 1
                try:
                    posts = fetch_subreddit_oauth(oauth, subreddit, max_pages=pages, stop_at=state.get(subreddit) if pages > 1 else None)
                except RedditOAuthError as exc:
                    fell_back.append((subreddit, str(exc).removeprefix(f"r/{subreddit}: ")))
                    posts = fetch_subreddit_rss(subreddit, stats=feed_stats)
                else:
                    # Checkpoint the newest post of a group that pages: the next run stops at it
                    if pages > 1 and posts and posts[0].get("id"):
                        state[subreddit] = posts[0]["id"]
            else:
                posts = fetch_subreddit_rss(subreddit, stats=feed_stats)

            # Add category info to each post
            for post in posts:
                post["category"] = config["category"]

            all_posts[subreddit] = posts

            empty_in_a_row = empty_in_a_row + 1 if not posts else 0
            if empty_in_a_row >= EMPTY_FEEDS_BEFORE_STOPPING:
                remaining = len(SUBREDDITS_CONFIG) - len(all_posts)
                logger.warning(f"{empty_in_a_row} feeds in a row gave nothing: Reddit is refusing this address, the other {remaining} are not tried in this run")
                break

            # Rate limiting — adaptive pacing: reddit RSS 429s sustained bursts;
            # slow down permanently after every rate-limit hit (3s -> 8s cap)
            time.sleep(feed_delay)
            if feed_stats.get("rate_limited"):
                feed_delay = min(8.0, feed_delay + 1)
                feed_stats["rate_limited"] = False

        except Exception as e:  # broad by design: per-subreddit processing incl. network fetch
            # A warning, and the type of the error alone: its message may quote an address (T-397). The line of error is
            # the verdict of a run that fails, one per run.
            logger.warning(f"Error processing r/{subreddit}: {type(e).__name__}")
            all_posts[subreddit] = []

    if fell_back:
        # One warning for the run: the groups that went to RSS, grouped by why (the message names no credential)
        by_reason: dict[str, list[str]] = {}
        for name, reason in fell_back:
            by_reason.setdefault(reason, []).append(f"r/{name}")
        detail = "; ".join(f"{reason} ({', '.join(names)})" for reason, names in by_reason.items())
        logger.warning(f"The JSON API could not be read for {len(fell_back)} group(s), fetched through RSS instead: {detail}")
    save_state(state)
    return all_posts


def save_reddit_data(all_posts: dict[str, list[dict[str, Any]]]) -> None:
    """Save Reddit data to organized JSON files.

    Raises:
        RuntimeError: no feed gave a post: nothing is saved, and the previous files stay.
    """
    if not any(all_posts.values()):
        raise RuntimeError(f"Reddit unified ETL read nothing: none of the {len(SUBREDDITS_CONFIG)} feeds gave a post ({len(all_posts)} tried); nothing was saved and the previous file is kept")
    project_root = get_project_root()
    output_dir = os.path.join(project_root, "data/reddit_unified")
    ensure_directories(["data/reddit_unified"])

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # Save individual subreddit files (timestamped + latest so per-subreddit
    # consumers like the Tech Radar pulse column have a stable path). Each is written whole (T-391): until then the JSON was
    # dumped onto the previous file and the latest copy was copied over the previous one.
    for subreddit, posts in all_posts.items():
        if posts:
            subreddit_file = os.path.join(output_dir, f"{subreddit}_{timestamp}.json")
            write_json_whole(subreddit_file, posts)
            subreddit_latest = os.path.join(output_dir, f"{subreddit}_latest.json")
            write_json_whole(subreddit_latest, posts)

    # Save combined file — but never let a partial run (heavy rate-limiting)
    # replace a fuller previous snapshot: keep the last-good latest instead
    populated = sum(1 for posts in all_posts.values() if posts)
    if populated < len(SUBREDDITS_CONFIG) // 2:
        logger.warning(f"Partial run ({populated}/{len(SUBREDDITS_CONFIG)} feeds) — keeping previous combined/category latest files")
        return

    combined_posts = []
    for posts in all_posts.values():
        combined_posts.extend(posts)

    combined_file = os.path.join(output_dir, f"reddit_unified_{timestamp}.json")
    write_json_whole(combined_file, combined_posts)

    latest_combined = os.path.join(output_dir, "reddit_unified_latest.json")
    write_json_whole(latest_combined, combined_posts)

    # Save by category
    categories: dict[str, list[dict[str, Any]]] = {}
    for posts in all_posts.values():
        for post in posts:
            category = post.get("category", "uncategorized")
            if category not in categories:
                categories[category] = []
            categories[category].append(post)

    for category, posts in categories.items():
        category_file = os.path.join(output_dir, f"reddit_{category}_{timestamp}.json")
        write_json_whole(category_file, posts)

        latest_category = os.path.join(output_dir, f"reddit_{category}_latest.json")
        write_json_whole(latest_category, posts)

    total_posts = len(combined_posts)
    logger.info(f"Saved {total_posts} total posts across {len(all_posts)} subreddits")
    logger.info(f"Categories: {list(categories.keys())}")


def main():
    """Main ETL execution."""
    logger.info("Starting unified Reddit ETL process")

    try:
        all_posts = fetch_all_subreddits()
        save_reddit_data(all_posts)
    except Exception as e:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        # The type of the error alone: its message may quote an address (T-397). It is raised: the log of the script keeps its traceback
        logger.error(f"Fatal error in Reddit Unified ETL: {type(e).__name__}")
        raise

    logger.info("Unified Reddit ETL process completed")


if __name__ == "__main__":
    main()
