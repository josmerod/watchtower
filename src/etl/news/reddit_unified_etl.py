"""Unified Reddit ETL Module.

Centralized ETL for fetching posts from multiple relevant subreddits.
With the user's Reddit app (``REDDIT_CLIENT_ID`` and ``REDDIT_CLIENT_SECRET``, T-260) every group is read
through the JSON API first and through its RSS feed when the API refuses; without the app, through RSS only.
"""

import json
import os
import re
import shutil
import time
from datetime import datetime, timezone
from typing import Any, TypedDict

import feedparser
import requests

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.news.reddit_oauth import RedditOAuthClient, RedditOAuthError, client_from_env
from src.utils.file_system import ensure_directories, get_project_root
from src.utils.logging import get_logger
from src.utils.text import html_to_text

logger = get_logger("RedditUnifiedETL")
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
# feed as before. ``type`` stays: "rss" is the path without the app and the
# fallback, "json" the keyless fetcher Reddit refuses, which no group uses.
class _SubredditConfig(TypedDict, total=False):
    """Per-subreddit feed wiring (rss vs json + dashboard category).

    ``pagination`` is only present on the groups that page through their
    history (the HypeURLs account posts in bursts): with the app the JSON API
    follows its cursor up to ``JSON_MAX_PAGES`` pages and stops at the
    checkpoint of the last run. ``type`` and ``category`` are always set on
    every entry in practice.
    """

    type: str
    category: str
    pagination: bool


SUBREDDITS_CONFIG: dict[str, _SubredditConfig] = {
    # Tech/Business: Knowledge Garden, "Reddit Tech" subtab (reddit_tech_latest.json)
    "technology": {"type": "rss", "category": "tech"},
    "tech": {"type": "rss", "category": "tech"},
    "startups": {"type": "rss", "category": "tech"},
    "entrepreneur": {"type": "rss", "category": "tech"},
    "SideProject": {"type": "rss", "category": "tech"},
    "Futurology": {"type": "rss", "category": "tech"},
    # DevOps/Infrastructure: the Tech Radar's community pulse reads homelab_latest.json
    "homelab": {"type": "rss", "category": "devops"},
    # Self-Hosting (spec 13: community pulse for the Tech Radar tab).
    # RSS type: reddit's JSON API 403-blocks some client IPs; the RSS feed
    # works from the same networks.
    "SelfHosted": {"type": "rss", "category": "selfhosting"},
    # News Aggregators: Knowledge Garden, "HypeURLs" subtab (reddit_news_latest.json)
    "hypeurls": {"type": "rss", "category": "news", "pagination": True},
    # Open Source (Mapped to Knowledge Garden Open Source Tab)
    "coolgithubprojects": {"type": "rss", "category": "opensource"},
    "opensource": {"type": "rss", "category": "opensource"},
    "github": {"type": "rss", "category": "opensource"},
    # XTeink readers: Knowledge Garden, "XTeink" subtab, with the firmware releases (T-133)
    "xteinkereader": {"type": "rss", "category": "xteink"},
    "XTEINK": {"type": "rss", "category": "xteink"},
    "xteinkHax": {"type": "rss", "category": "xteink"},
}


def load_state() -> dict:
    """Load the ETL state (last processed IDs)."""
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE) as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError, ValueError) as e:
            logger.error(f"Error loading state file: {e}")
    return {}


def save_state(state: dict) -> None:
    """Save the ETL state."""
    try:
        ensure_directories([os.path.dirname(STATE_FILE)])
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)
    except (OSError, TypeError, ValueError) as e:
        logger.error(f"Error saving state file: {e}")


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
                    post["published"] = datetime(*parsed_date[:6], tzinfo=timezone.utc).isoformat()
                except (TypeError, IndexError, ValueError, AttributeError):
                    post["published"] = ""

            posts.append(post)

        logger.info(f"Fetched {len(posts)} posts from r/{subreddit} via RSS")
        return posts

    except Exception as e:  # broad by design: whole per-subreddit fetch wrapper incl. network
        logger.error(f"Error fetching r/{subreddit} via RSS: {e}")
        return []


def fetch_subreddit_json(subreddit: str, limit: int = 25, use_pagination: bool = False, last_known_id: str | None = None) -> list[dict[str, Any]]:
    """Fetch posts from subreddit JSON endpoint, optionally with pagination."""
    headers = {"User-Agent": "web:watchtower.etl:v0.1 (by /u/watchtower)"}
    base_url = f"https://www.reddit.com/r/{subreddit}/hot.json"

    posts = []
    after = None
    fetched_count = 0
    max_fetch_limit = 100 if use_pagination else limit  # Safety cap for pagination

    while True:
        try:
            params = {"limit": limit}
            if after:
                params["after"] = after

            response = requests.get(base_url, headers=headers, params=params, timeout=10)
            response.raise_for_status()
            data = response.json()

            children = data.get("data", {}).get("children", [])
            if not children:
                break

            batch_posts = []
            stop_fetching = False

            for child in children:
                post_data = child.get("data", {})
                post_id = post_data.get("name")  # format: t3_xxxxx

                # Incremental stop condition
                if use_pagination and last_known_id and post_id == last_known_id:
                    logger.info(f"Reached last known ID {last_known_id} for r/{subreddit}. Stopping incremental fetch.")
                    stop_fetching = True
                    break

                # Quality Filtering
                score = post_data.get("score", 0)
                upvote_ratio = post_data.get("upvote_ratio", 1.0)
                is_stickied = post_data.get("stickied", False)

                # Skip low quality or pinned posts (except for hypeurls which is an aggregator)
                min_score = 0 if subreddit == "hypeurls" else 10
                if score < min_score or is_stickied:
                    continue

                post = {
                    "id": post_id,
                    "subreddit": subreddit,
                    "title": post_data.get("title", "No title"),
                    "url": post_data.get("url", ""),
                    "published": datetime.fromtimestamp(post_data.get("created_utc", 0), tz=timezone.utc).isoformat(),
                    "score": score,
                    "upvote_ratio": upvote_ratio,
                    "num_comments": post_data.get("num_comments", 0),
                    "author": post_data.get("author", "Anonymous"),
                    "selftext": post_data.get("selftext", ""),
                    "fetch_method": "json",
                }
                batch_posts.append(post)

            posts.extend(batch_posts)
            fetched_count += len(children)  # Count raw items fetched

            if stop_fetching or not use_pagination or fetched_count >= max_fetch_limit:
                break

            after = data.get("data", {}).get("after")
            if not after:
                break

            time.sleep(1)  # Polite pagination delay

        except Exception as e:  # broad by design: JSON API pagination page loop (network)
            logger.error(f"Error fetching r/{subreddit} via JSON (page loop): {e}")
            break

    logger.info(f"Fetched {len(posts)} posts from r/{subreddit} via JSON (Paginated: {use_pagination})")
    return posts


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
    published = datetime.fromtimestamp(created, tz=timezone.utc).isoformat() if isinstance(created, (int, float)) and not isinstance(created, bool) else ""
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
    the same answer. The caller keeps the previous files either way (see
    ``save_reddit_data``).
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
                    # Checkpoint the newest post of a group that pages, as the keyless fetcher did
                    if pages > 1 and posts and posts[0].get("id"):
                        state[subreddit] = posts[0]["id"]
            elif config["type"] == "rss":
                posts = fetch_subreddit_rss(subreddit, stats=feed_stats)
            else:  # json
                use_pagination = config.get("pagination", False)
                last_id = state.get(subreddit) if use_pagination else None

                # If paginating, fetch more initially
                limit = 100 if use_pagination else 25

                posts = fetch_subreddit_json(subreddit, limit=limit, use_pagination=use_pagination, last_known_id=last_id)

                # Update state with newest post ID if available
                if use_pagination and posts:
                    # Assuming posts are returned newest first (standard Reddit Hot/New)
                    # We might want to sort to be sure, but usually 'hot' is roughly temporal or we just take the top one
                    # from the first batch as the new marker.
                    # Ideally we store the ID of the very first item we encountered (even if filtered out? No, filtered items are fine to skip).
                    # Actually, we should probably grab the ID from the raw response if possible, but here we only have filtered posts.
                    # Let's use the first post in our filtered list as the new checkpoint.
                    state[subreddit] = posts[0].get("id")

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
            logger.error(f"Error processing r/{subreddit}: {e}")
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
    """Save Reddit data to organized JSON files."""
    project_root = get_project_root()
    output_dir = os.path.join(project_root, "data/reddit_unified")
    ensure_directories(["data/reddit_unified"])

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # Save individual subreddit files (timestamped + latest so per-subreddit
    # consumers like the Tech Radar pulse column have a stable path)
    for subreddit, posts in all_posts.items():
        if posts:
            subreddit_file = os.path.join(output_dir, f"{subreddit}_{timestamp}.json")
            with open(subreddit_file, "w", encoding="utf-8") as f:
                json.dump(posts, f, indent=2)
            subreddit_latest = os.path.join(output_dir, f"{subreddit}_latest.json")
            shutil.copy2(subreddit_file, subreddit_latest)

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
    with open(combined_file, "w", encoding="utf-8") as f:
        json.dump(combined_posts, f, indent=2)

    # Create latest copy (Windows compatible)
    latest_combined = os.path.join(output_dir, "reddit_unified_latest.json")
    shutil.copy2(combined_file, latest_combined)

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
        with open(category_file, "w", encoding="utf-8") as f:
            json.dump(posts, f, indent=2)

        # Create latest copy for category (Windows compatible)
        latest_category = os.path.join(output_dir, f"reddit_{category}_latest.json")
        shutil.copy2(category_file, latest_category)

    total_posts = len(combined_posts)
    logger.info(f"Saved {total_posts} total posts across {len(all_posts)} subreddits")
    logger.info(f"Categories: {list(categories.keys())}")


def main():
    """Main ETL execution."""
    logger.info("Starting unified Reddit ETL process")

    try:
        all_posts = fetch_all_subreddits()
        save_reddit_data(all_posts)
    except Exception:  # broad by design: whole-pipeline wrapper (network fetch + parse + save)
        logger.exception("Fatal error in Reddit Unified ETL")

    logger.info("Unified Reddit ETL process completed")


if __name__ == "__main__":
    main()
