"""Data Freshness Watcher — flags sources whose latest data went stale.

After every orchestrator run this watcher checks the mtime of each source's
``*_latest.json`` and records an event when a source crosses a staleness
threshold (fresh → stale → critical). The summary lands in
``data/watchers/data_freshness/freshness_latest.json`` and is rendered as the
"Source Freshness" card in the Metrics tab — at a glance, which feeds are
dead (this is the check that would have caught the 2026-08-27 deploy gap and
the silent reddit 403s without anyone looking manually).

Stale/critical sources are also mirrored into the shared alert-rule store
(``data/alerts/rules.json``, severity: critical→high, stale→medium) so they
surface in the Notifications tab; recovery to fresh resolves the rule. See
:mod:`src.alerts.rules_store`.

The age of a file only says whether its ETL ran. A news ETL rewrites its file
every cycle even when its source stopped publishing (FutureTools: a file written
every 2 h whose newest item is from 2024-05), so the sources registered with
``content_date`` are also judged by the age of their newest item: a week without
anything new is stale, a month is critical.

A file that merges several feeds is judged by its WORST feed (T-439): an
entry with ``content_feed`` names the key that says which feed an entry came
from, and ``content_feeds`` the feeds the file is expected to hold. The newest
entry of each feed is taken and the oldest of those dates is the one compared
with the thresholds, so a feed that stopped publishing shows next to the
others. A feed that is missing from the file, or whose entries carry no
readable date, is not a date: the watcher names it in a line, and the feeds
that are dated decide. A file no entry of which carries a readable date is
judged by its own age, as an entry without ``content_date`` is, and the
watcher says so. A feed that publishes a few times a year can be named in
``content_age_exempt`` (T-490): it is never judged by its age, only kept to its
presence and a readable date, and the watcher names it when its entries were
last fetched long before the run that wrote the file — the ETL keeps the
entries of a feed that gives nothing, so that is how one that stopped
answering shows.

An entry with ``requires`` names a file under ``data/`` that decides whether the
source exists at all (the price watch and the user's products list): while that
file is absent the entry is left out of the assessment. A source that writes
nothing without a key the user may not have set names its own file.

Usage:
    uv run python -m src.watchers.data_freshness_watcher
"""

import json
import re
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from src.alerts.rules_store import sync_freshness_rules
from src.utils.datetime_utils import read_stamp
from src.utils.file_system import get_project_root
from src.utils.logging import get_logger
from src.watchers.base_watcher import BaseWatcher

# The logger of the module, named by its path as a script with an entry point does: run by its own file, ``__name__`` is "__main__".
logger = get_logger("src.watchers.data_freshness_watcher")

# Registry of the platform's key data files. Thresholds: most ETLs run on the
# 2h scheduler, so warn_hours=26 means "missed a full day of runs" and
# critical_hours=168 means "dead for a week". Known-slow sources get looser
# thresholds.
SOURCE_FILES: list[dict[str, Any]] = [
    # Tech Radar (12 columns)
    {"key": "google_ai", "label": "Google AI Blog", "path": "news/google_ai_blog_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "verge_ai", "label": "The Verge AI", "path": "news/verge_ai_latest.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "kdnuggets", "label": "KDnuggets", "path": "kdnuggets/kdnuggets.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    # Three feeds in one file (AWS What's New, the CNCF blog, the GitHub Blog), rewritten whenever one of them answers: until 2026-12-07
    # a feed that could not be read left the file and nothing said so. Its entries carry "source", "cloud_" and the key of the feed,
    # and "published" (an entry without a date carries "", which dates nothing). Judged by its worst feed (T-439): a week without
    # news in one of them is stale and a month critical. A test ties the feeds to the ETL's FEEDS.
    {
        "key": "cloud_updates",
        "label": "Cloud Updates",
        "path": "cloud_updates/cloud_updates_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_feed": "source",
        "content_feeds": ["cloud_aws_whats_new", "cloud_cncc_blog", "cloud_github_blog"],
    },
    # Self-Hosted merges the feeds of RSS_FEEDS of news_get_selfhosted.py, and the file is rewritten whenever one of them answers: its
    # age says that the ETL ran, never that each feed is alive. Since T-413 a feed that gave nothing keeps the entries it had in the
    # previous file, with their dates, and until 2026-12-07 this entry had no "content_date": on 2026-12-06 the file passed as fresh,
    # an hour old, with a feed down and its newest entry months old. Judged by its worst feed (T-439): "platform" names the feed of an
    # entry and "published" dates it; a week without news in one of them is stale and a month critical. A test ties the feeds to RSS_FEEDS.
    {
        "key": "selfhosted",
        "label": "Self-Hosted (selfh.st + LS.io)",
        "path": "selfhosted/selfhosted_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_feed": "platform",
        "content_feeds": ["selfh.st", "linuxserver.io"],
        # LS.io publishes 4-5 times a year and a week would keep it stale all year: it is exempt from the age (T-490).
        # It is still held to its presence and a readable date, and said when the ETL last fetched it long ago.
        "content_age_exempt": ["linuxserver.io"],
    },
    # By its age alone: the Reddit ETL rewrites SelfHosted_latest.json only when r/SelfHosted's own feed gives posts, so the age of the
    # file is the time since that feed last answered, which is what the pulse is; its posts ("published") are minutes to an hour old
    # whenever it is written. The combined Reddit file, under Research below, carries the date window.
    {"key": "reddit_pulse", "label": "Reddit pulse (r/SelfHosted)", "path": "reddit_unified/SelfHosted_latest.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "infoq", "label": "InfoQ", "path": "infoq/infoq_news.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "thenewstack", "label": "The New Stack", "path": "thenewstack/thenewstack_news.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "changelog", "label": "Changelog", "path": "changelog/changelog_news.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "hn_frontpage", "label": "Hacker News front page", "path": "news/hn_frontpage_latest.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "wired", "label": "Wired", "path": "news/wired_latest.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "mit_techreview", "label": "MIT Tech Review", "path": "news/mit_techreview_latest.json", "warn_hours": 26, "critical_hours": 168},
    # News + research
    {"key": "techcrunch", "label": "TechCrunch", "path": "news/techcrunch_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    # News and Feeds tabs (T-176). Their files are rewritten every cycle, so their age only
    # tells that the ETL ran; "content_date" names the field that dates each item.
    {"key": "venturebeat", "label": "VentureBeat", "path": "news/venturebeat_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "arstechnica", "label": "Ars Technica", "path": "news/arstechnica_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "futuretools", "label": "FutureTools (News)", "path": "futuretools/futuretoolsnews.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "bensbites", "label": "Ben's Bites", "path": "bensbites/bensbites_news.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "hackernews", "label": "Hacker News", "path": "hackernews/hackernews.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "medium_genai", "label": "Medium GenAI", "path": "medium_genai/medium_genai.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "medium_general", "label": "Medium", "path": "medium_general/medium_general.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "meneame_general", "label": "Meneame General", "path": "meneame/meneame_general_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "meneame_tecnologia", "label": "Meneame Tech", "path": "meneame/meneame_tecnologia_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "indiehackers", "label": "Indie Hackers", "path": "indie_hackers/posts.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "kagi_business", "label": "Kagi Business", "path": "kagi_business/kagi_business.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "kagi_science", "label": "Kagi Science", "path": "kagi_science/kagi_science.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "kagi_gaming", "label": "Kagi Gaming", "path": "kagi_gaming/kagi_gaming.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "kagi_ai", "label": "Kagi AI (News)", "path": "kagi_ai/kagi_ai.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "kagi_europe", "label": "Kagi Europe", "path": "kagi_europe/kagi_europe.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "kagi_spain", "label": "Kagi Spain", "path": "kagi_spain/kagi_spain.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "microsiervos", "label": "Microsiervos", "path": "microsiervos/output/microsiervos_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "spanish_tech", "label": "Spanish Tech (Xataka, Hipertextual, Genbeta)", "path": "news/spanish_tech_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "tldr", "label": "tldr.tech (Tech/AI/Data)", "path": "tldr/tldr_news.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    # NewsAPI.org (T-407): two ETLs write only with WATCHTOWER_API__NEWS_API_KEY, the key the user opted into, so "requires"
    # leaves each out of the assessment while its file is absent, like the keyed game trackers above. Each writes only when a
    # run brings articles, so the file's age says whether it wrote, and "published_at" is the date of its newest article.
    {"key": "newsapi", "label": "NewsAPI.org", "path": "raw/newsapi/newsapi_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at", "requires": "raw/newsapi/newsapi_latest.json"},
    {
        "key": "newsapi_expanded",
        "label": "NewsAPI (expanded)",
        "path": "newsapi_expanded/output/newsapi_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published_at",
        "requires": "newsapi_expanded/output/newsapi_latest.json",
    },
    # Valencia local news (the News tab's Valencia local subtab and /api/v1/valencia-local, T-234). The ETL saves only when a run
    # brings entries, so the age of the file says whether it wrote. Its 38 items on 2026-12-01 (through the public API) had a
    # median gap of 2.5 h between them and a longest one of 74 h: the newest "published" is stale after five days without news
    # and critical after two weeks. "published" is the ETL's key, like its siblings'; until the audit of 2026-12-05 this rule
    # named "published_at", which no record of the file carries, and it never fired.
    {
        "key": "valencia_local",
        "label": "Valencia local (20minutos CV, Metro VLC)",
        "path": "valencia_local/valencia_local_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 120,
        "content_critical_hours": 336,
    },
    # Research
    # T-234: ArXiv, all papers and its ten categories (the ArXiv Research tab). One ETL ("arxiv") writes the eleven files in the
    # same run and keeps them as they were when a run brings nothing, so the age of a file says whether the run wrote. arXiv
    # announces from Sunday to Thursday evening (US time) and skips holidays, and "published" is a paper's submission: the newest
    # paper is about four and a half days old on the morning after a holiday Monday and twelve days at the end of its Christmas
    # break (19 h old when the files of 2026-12-01 were written; 395 of their 564 papers were dated on a Monday, none on a Sunday).
    # A week without a newer paper is stale (around Christmas that is the holiday, not a fault) and two weeks critical.
    # A category is asked for on its own, or shares the hundred papers of the main query; until 2026-12-06 cs.NE only
    # shared them, got one paper of the 571 of a run, and the category went stale on that one, a week old, on its way
    # to critical. It has its own query since.
    {
        "key": "arxiv",
        "label": "ArXiv papers",
        "path": "arxiv/arxiv_papers_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    {
        "key": "arxiv_machine_learning",
        "label": "ArXiv (aprendizaje automático)",
        "path": "arxiv/arxiv_machine_learning_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    {
        "key": "arxiv_computer_vision",
        "label": "ArXiv (visión artificial)",
        "path": "arxiv/arxiv_computer_vision_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    {
        "key": "arxiv_nlp",
        "label": "ArXiv (PLN)",
        "path": "arxiv/arxiv_natural_language_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    {
        "key": "arxiv_neural_networks",
        "label": "ArXiv (redes neuronales)",
        "path": "arxiv/arxiv_neural_networks_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    {
        "key": "arxiv_robotics",
        "label": "ArXiv (robótica)",
        "path": "arxiv/arxiv_robotics_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    {
        "key": "arxiv_reinforcement_learning",
        "label": "ArXiv (RL e IA)",
        "path": "arxiv/arxiv_reinforcement_learning_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    {
        "key": "arxiv_security",
        "label": "ArXiv (seguridad y privacidad)",
        "path": "arxiv/arxiv_security_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    {
        "key": "arxiv_systems_cloud",
        "label": "ArXiv (sistemas y nube)",
        "path": "arxiv/arxiv_systems_cloud_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    {
        "key": "arxiv_quantum",
        "label": "ArXiv (computación cuántica)",
        "path": "arxiv/arxiv_quantum_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    {
        "key": "arxiv_data_engineering",
        "label": "ArXiv (ingeniería de datos)",
        "path": "arxiv/arxiv_data_engineering_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    {"key": "hf_trending", "label": "HF Trending papers", "path": "arxiv/hf_daily_papers_latest.json", "warn_hours": 30, "critical_hours": 168},
    # alphaXiv's trending list (T-355): the ETL rewrites the file at every cycle and keeps the previous one when the
    # page no longer carries the list, so the file's age says how long the source has been unreadable.
    {"key": "alphaxiv_trending", "label": "alphaXiv trending papers", "path": "arxiv/alphaxiv_trending_latest.json", "warn_hours": 26, "critical_hours": 168},
    # The keyed «Hot» feed of 30 days (T-356): without the key in the environment the ETL skips and writes nothing, and
    # "requires" leaves the row out of the assessment until the file is there (it went five days without it after PR 172:
    # the source was listed as critical, with no file and no age). With the key, a run that reads nothing keeps the
    # previous file, and the file's age says so.
    {"key": "alphaxiv_hot", "label": "alphaXiv hot papers", "path": "arxiv/alphaxiv_hot_latest.json", "warn_hours": 30, "critical_hours": 168, "requires": "arxiv/alphaxiv_hot_latest.json"},
    # The union of the fifteen Reddit feeds (the Reddit category entries are judged by their newest entry since T-213). The ETL rewrites
    # this file only when at least seven feeds answer, so its age says whether Reddit answers at all; and its newest post says whether
    # what answered is new: on healthy runs it was 9 min old (2026-08-27) and about an hour old (production, 2026-11-17, read through
    # /api/v1/freshness), so a day without a newer post across all of Reddit is stale and a week critical.
    {
        "key": "reddit_unified",
        "label": "Reddit unified",
        "path": "reddit_unified/reddit_unified_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
    },
    {"key": "trends", "label": "Cross-source trends", "path": "analytics/trends/latest_trends.json", "warn_hours": 26, "critical_hours": 168},
    # Knowledge Garden. The ETL keeps the last good file when trendshift.io answers nothing, so a
    # blocked site shows up here as an aging snapshot.
    {"key": "trendshift", "label": "Trendshift (GitHub trending)", "path": "github/trendshift_daily_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    # T-224: the weekly and monthly rankings, on the daily rule. The ETL rewrites every ranking's file on each
    # cycle whatever the cadence the site republishes it at, so a day without a new snapshot means the page was
    # not answered; the ranking's own age would only say that the site is quiet, which is not for this watcher.
    {"key": "trendshift_weekly", "label": "Trendshift weekly (GitHub trending)", "path": "github/trendshift_weekly_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "trendshift_monthly", "label": "Trendshift monthly (GitHub trending)", "path": "github/trendshift_monthly_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    # T-152: the printable models of Printables and MakerWorld, on the same rule. Each ETL keeps the last good file when its
    # site answers nothing, and rewrites every listing's file on each cycle, so a day without a new snapshot means the site
    # was not answered; a listing changes every day, and its own age would only say that the site is quiet.
    {"key": "printables_popular", "label": "Printables (modelos populares)", "path": "stl/printables_popular_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "printables_newest", "label": "Printables (modelos nuevos)", "path": "stl/printables_newest_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "makerworld_popular", "label": "MakerWorld (modelos populares)", "path": "stl/makerworld_popular_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "makerworld_newest", "label": "MakerWorld (modelos nuevos)", "path": "stl/makerworld_newest_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    # The rest of the garden (T-213): eleven files that no entry watched, which is how Open Source could stay
    # silent for seven months. "content_date" dates a file by its newest item, because these ETLs rewrite their
    # file every cycle whatever the sources published. The thresholds follow the publishing gaps measured on the
    # production files of 2026-11-26: a feed with several items an hour warns after a day, and a channel, a show or
    # a newsletter after the room its own gaps need.
    {"key": "lobsters", "label": "Lobsters", "path": "news/lobsters_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "hackernews_ask", "label": "HN Ask", "path": "hackernews_ask/hackernews_ask_latest.json", "warn_hours": 48, "critical_hours": 168, "content_date": "created_at"},  # a few a day, fewer on weekends
    {"key": "devto", "label": "Dev.to", "path": "devto/devto.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published_at"},
    {"key": "lesswrong", "label": "LessWrong", "path": "lesswrong/lesswrong_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "gooddevs", "label": "Good Devs", "path": "gooddevs/gooddevs_latest.json", "warn_hours": 96, "critical_hours": 336, "content_date": "published_at"},  # channels: median gap 40 h
    {"key": "podcasts", "label": "Podcasts", "path": "podcasts/podcasts_latest.json", "warn_hours": 72, "critical_hours": 240, "content_date": "published_at"},
    {"key": "substack", "label": "Substack", "path": "substack/output/latest.json", "warn_hours": 168, "critical_hours": 504, "content_date": "published_at"},  # newsletters: a weekly one is on time
    {"key": "rss_feeds", "label": "RSS Feeds", "path": "rss_feeds/output/latest.json", "warn_hours": 96, "critical_hours": 336, "content_date": "published_at"},
    # The three Reddit files by the age of their newest entry.
    {"key": "reddit_opensource", "label": "Reddit Open Source", "path": "reddit_unified/reddit_opensource_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "reddit_tech", "label": "Reddit Tech", "path": "reddit_unified/reddit_tech_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "hypeurls", "label": "HypeURLs", "path": "reddit_unified/reddit_news_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "homelab", "label": "Reddit homelab", "path": "reddit_unified/homelab_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    # Benchmarks. BridgeBench (T-047) rewrites its file after every cycle in which it reads the leaderboard, so its age says whether
    # the ETL still writes (as every per-cycle file); "generated_at" is when each model was last read, and guards the day the file
    # is rewritten without a fresh read: stale after a week, critical after two.
    # T-038: the model leaderboard ETL (model_leaderboard_etl.py, keyless) rewrites each of its three files on every cycle
    # whenever the file's own sources answer: a day (the text leaderboard) or two days (the Arena boards, which answered 5xx
    # for a whole run once in six of the live runs) without a rewrite is stale, a week (two weeks) dead. The Arena boards
    # publish weekly, on Sundays: ten days without a new board is stale (one missed publication is on time), three weeks
    # critical. The text leaderboard is dated by the release of its newest model (at most six days between two release days
    # in the last ninety): a fortnight without a new model is stale, a month critical.
    {
        "key": "model_leaderboard",
        "label": "Model leaderboard (Ranking de modelos tab)",
        "path": "benchmarks/model_leaderboard_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "release_date",
        "content_warn_hours": 336,
        "content_critical_hours": 720,
    },
    {
        "key": "llm_leaderboard",
        "label": "LLM leaderboard",
        "path": "benchmarks/llm_leaderboard.json",
        "warn_hours": 48,
        "critical_hours": 336,
        "content_date": "leaderboard_publish_date",
        "content_warn_hours": 240,
        "content_critical_hours": 504,
    },
    {
        "key": "arena_image",
        "label": "Arena image leaderboard (Ranking de modelos tab)",
        "path": "benchmarks/arena_image_latest.json",
        "warn_hours": 48,
        "critical_hours": 336,
        "content_date": "leaderboard_publish_date",
        "content_warn_hours": 240,
        "content_critical_hours": 504,
    },
    {
        "key": "bridgebench",
        "label": "BridgeBench · clasificación de modelos",
        "path": "benchmarks/bridgebench_overall.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "generated_at",
        "content_warn_hours": 168,
        "content_critical_hours": 336,
    },
    # T-234, then T-047: the two category rankings the V3 ETL writes next to the overall one, every cycle it reads (security and
    # reasoning; debugging, refactoring and hallucination went with V2). No date in their items: the age of the file, on the
    # overall ranking's thresholds.
    {"key": "bridgebench_security", "label": "BridgeBench (seguridad)", "path": "benchmarks/bridgebench_security.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "bridgebench_reasoning", "label": "BridgeBench (razonamiento)", "path": "benchmarks/bridgebench_reasoning.json", "warn_hours": 26, "critical_hours": 168},
    # LiveBench (Ranking de modelos tab, T-363), read through a browser. The ETL writes its file only when a run read the
    # leaderboard and keeps the previous one otherwise, so the age of the file says whether the page is still read. "fetched_at"
    # is the time of the run, and a leaderboard changes with each release: the file alone is judged, like Replicate below.
    {"key": "livebench", "label": "LiveBench (Ranking de modelos tab)", "path": "benchmarks/livebench_latest.json", "warn_hours": 26, "critical_hours": 168},
    # T-234: the five sources of /api/v1/expanded, none of which had an entry. Measured on 2026-12-01. GitHub Trending, the
    # package registries and Kaggle rewrite their file on every run, so 26/168 says whether the run wrote; the dates in their
    # items are a repository's creation or a release's, which age with the source and not with the ETL, so no "content_date".
    # Stack Exchange rewrites its file every run too and dates every question by its last activity ("last_activity_at", 600 of
    # 600 on the copy of 2026-07-22): a day without activity on the newest question is stale. OpenAlex keeps its previous file
    # once its daily quota is spent (status "empty" on four cycles in a row on the copy), and one good run a day is its budget:
    # stale after 36 h. Kaggle's ETL is a placeholder that writes one sample record; watched so that its file is not left out.
    {"key": "github_analytics", "label": "GitHub Trending", "path": "github_analytics/output/github_analytics_latest.json", "warn_hours": 26, "critical_hours": 168},
    {
        "key": "stackexchange",
        "label": "Stack Exchange",
        "path": "stackexchange/output/stackexchange_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "last_activity_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
    },
    {"key": "openalex", "label": "OpenAlex (investigación)", "path": "openalex/output/openalex_latest.json", "warn_hours": 36, "critical_hours": 168},
    {"key": "package_registry", "label": "Registros de paquetes", "path": "package_registry/output/packages_latest.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "kaggle", "label": "Kaggle (conjuntos de datos)", "path": "kaggle/output/kaggle_latest.json", "warn_hours": 26, "critical_hours": 168},
    # Replicate's explore page (served by /api/v1/ai-platforms; no tab reads it), T-234. The ETL saves only when a run brings
    # models and stamps each with "fetched_at", its own run time, so the file is rewritten every cycle and its age says whether
    # the page was read (through the public API, its 100 models carried the minute of one run). No date of the platform itself
    # in the items, so no "content_date".
    {"key": "replicate", "label": "Replicate (modelos)", "path": "ai_platforms/replicate_explore_latest.json", "warn_hours": 26, "critical_hours": 168},
    # Replicate's trending models (T-407), next to the explore page above. The ETL writes only with REPLICATE_API_TOKEN
    # ("requires": without the key no file, no alarm) and only when the collection brings models. Its items carry
    # "fetched_at", the clock of the run, so the file alone is judged, like the explore page.
    {
        "key": "replicate_trending",
        "label": "Replicate (tendencias)",
        "path": "ai_platforms/replicate_trending_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "requires": "ai_platforms/replicate_trending_latest.json",
    },
    # Markets
    {"key": "coingecko", "label": "CoinGecko markets", "path": "markets/coingecko_latest.json", "warn_hours": 26, "critical_hours": 168},
    # Security. The KEV catalog and three news feeds in one envelope (T-050): a listing that fails is skipped and the others are saved,
    # so the file stayed new with a listing gone. Each record names its listing by "source" and carries "published": the day a news
    # entry was published, and for the catalog the day a vulnerability was added. Judged by its worst feed (T-439); a test ties the
    # feeds to the ETL. The catalog is added to about once a week, with longer gaps, so a week is too short a line for it: two weeks
    # without news in any listing is stale and a month critical. Chosen from that cadence, not measured on the files of production.
    {
        "key": "security",
        "label": "Security feed (KEV + news)",
        "path": "security/security_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_feed": "source",
        "content_feeds": ["cisa_kev", "thehackernews", "securityweek", "krebs"],
        "content_warn_hours": 336,
        "content_critical_hours": 720,
    },
    # Games
    {"key": "humblebundles", "label": "Humble bundles", "path": "games/humblebundles.json", "warn_hours": 72, "critical_hours": 336},
    {"key": "itchio_trending", "label": "Itch.io trending", "path": "games/itchio_trending.json", "warn_hours": 72, "critical_hours": 336},
    # IsThereAnyDeal. Both files stayed untouched from 2026-07-22 on (the feeds answered 403 and the ETL exited 0)
    # while nothing watched them. The deals feed holds the current day only, so a day without items is already news.
    {
        "key": "games_deals",
        "label": "Game deals (IsThereAnyDeal)",
        "path": "games/deals.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
    },
    {
        "key": "games_bundles",
        "label": "Game bundles (IsThereAnyDeal)",
        "path": "games/bundles.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 72,
        "content_critical_hours": 336,
    },
    # Game giveaways (IsThereAnyDeal): the third file of games_get_deals.py and the only one without an entry until
    # 2026-12-05. Judged by the age of the file alone: a week can pass without a live giveaway.
    {
        "key": "games_giveaways",
        "label": "Game giveaways (IsThereAnyDeal)",
        "path": "games/giveaways.json",
        "warn_hours": 26,
        "critical_hours": 168,
    },
    # Game price trackers (T-139, T-140). A tracker keeps its previous file when its source answers nothing, and
    # a file restored from a backup is new on disk with old items: "last_seen_at" says when its items were seen.
    {
        "key": "games_eshop_jp_deals",
        "label": "eShop JP sales (My Nintendo Store JP)",
        "path": "games/eshop_jp_deals.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "last_seen_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
    },
    {
        "key": "games_key_shop_deals",
        "label": "Key shop deals (Instant Gaming)",
        "path": "games/key_shop_deals.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "last_seen_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
    },
    {
        "key": "games_gift_card_deals",
        "label": "Gift card deals (Eneba, Instant Gaming)",
        "path": "games/gift_card_deals.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "last_seen_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
    },
    # Fanatical, IsThereAnyDeal and GG.deals write only with a key the user may not have set (FANATICAL_API_KEY, API_ITAD_KEY,
    # GGDEALS_API_KEY), and a file they wrote stays after the key is gone: it grew old inside the table of the key shops and
    # nothing named it (T-394). The file itself decides whether the entry exists: "requires" leaves it out while there is no
    # file, so an installation without the keys never alarms; once the file is there it is judged as the trackers above.
    {
        "key": "games_fanatical_deals",
        "label": "Fanatical deals",
        "path": "games/fanatical_deals.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "last_seen_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
        "requires": "games/fanatical_deals.json",
    },
    {
        "key": "games_isthereanydeal_deals",
        "label": "IsThereAnyDeal deals",
        "path": "games/isthereanydeal_deals.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "last_seen_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
        "requires": "games/isthereanydeal_deals.json",
    },
    {
        "key": "games_ggdeals_bundles",
        "label": "GG.deals bundles",
        "path": "games/ggdeals_bundles.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "last_seen_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
        "requires": "games/ggdeals_bundles.json",
    },
    # Epic's free games (Shopping + Scavenging, T-157). The ETL rewrites the file after every run, so its age only
    # says whether the mirror was still read; the offers rotate on Thursdays at 16:00 UTC, so the newest offer
    # ("published": when it became free) is a week old at most, plus the time until the next run. A file nothing
    # rewrote for four days means the ETL stopped writing: stale while the offers on show may still be claimable,
    # critical once a whole rotation has passed. The age of the newest offer covers the worst case, an ETL that
    # stopped right before a rotation: stale a day after the rotation it missed, critical after two missed.
    {
        "key": "epic_free",
        "label": "Epic free games (Free To Keep)",
        "path": "epic_free_games/output/epic_free_games_latest.json",
        "warn_hours": 96,
        "critical_hours": 192,
        "content_date": "published",
        "content_warn_hours": 192,
        "content_critical_hours": 336,
    },
    # Knowledge Garden — Open Source Projects. Its file kept April data for seven months (T-204).
    # The site publishes one batch a day but skips two or three days every few weeks (40 such
    # gaps in the 518 days to 2026-11-28, three longer ones), so the age of the newest post
    # is stale after five days and critical after ten; a file nothing rewrote for three
    # days means the ETL itself stopped writing.
    {
        "key": "opensource_projects",
        "label": "Open Source Projects (Knowledge Garden)",
        "path": "open_source_intelligence/output/latest.json",
        "warn_hours": 72,
        "critical_hours": 168,
        "content_date": "published_at",
        "content_warn_hours": 120,
        "content_critical_hours": 240,
    },
    # Cinema sessions (Cine tab, T-151). Rewritten every cycle. Its "date" is a screening day that lies
    # ahead and could never age; "first_detected_at" is when a session was first listed, and the cinemas
    # open new days all the time, so a week without a session nobody had seen means the listings no
    # longer change or are no longer parsed.
    {"key": "cinema", "label": "Cinema sessions (Cine tab)", "path": "cinema/cinema_sessions_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "first_detected_at"},
    # Valencia events (Valencia Events tab, T-143), on the same rule: the thirteen agendas list new
    # events every day. A run in which no source gives an event fails and leaves the file as it was.
    {"key": "valencia_events", "label": "Valencia events (Valencia Events tab)", "path": "valencia_events/valencia_events.json", "warn_hours": 26, "critical_hours": 168, "content_date": "first_detected_at"},
    # Spanish public aid (Ayudas Públicas tab, T-142/T-216): one file per portal, each written by its own
    # ETL every cycle. A run that reads nothing keeps the previous file, so the file's age says whether the
    # ETL still produces records. "published_date" is when a record entered its source (concession for a
    # grant, registration for a call): it says whether the portal still publishes anything new.
    {
        "key": "spanish_aid_espana_convocatorias",
        "label": "España · convocatorias (BDNS)",
        "path": "spanish_public_aid/output/bdns_convocatorias_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published_date",
    },
    {
        "key": "spanish_aid_espana_concesiones",
        "label": "España · subvenciones concedidas (BDNS)",
        "path": "spanish_public_aid/output/bdns_concesiones_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published_date",
    },
    # GVA Oberta publishes concessions about a month after their date (data updated 2026-11-28: newest
    # concession 2026-10-30), so its items are a month old on a good day: stale after two months without
    # a newer concession, critical after four.
    {
        "key": "spanish_aid_gva_oberta",
        "label": "Comunitat Valenciana · subvenciones concedidas (GVA Oberta)",
        "path": "spanish_public_aid/output/spanish_public_aid_comunidad_valenciana_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published_date",
        "content_warn_hours": 1440,
        "content_critical_hours": 2880,
    },
    # The Generalitat's calls (T-245) come from BDNS, which registers them on working days (measured 2026-12-01: the newest 100
    # were registered from 2026-11-11 to 2026-11-30, none on a weekend). The defaults judge the content: stale after a week
    # without a newer call, critical after a month.
    {
        "key": "spanish_aid_gva_convocatorias",
        "label": "Comunitat Valenciana · convocatorias (BDNS)",
        "path": "spanish_public_aid/output/spanish_public_aid_gva_convocatorias_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published_date",
    },
    # LABORA publishes a handful of calls a year and no date: judged by the file's age only.
    {"key": "spanish_aid_labora", "label": "Comunitat Valenciana · convocatorias (LABORA)", "path": "spanish_public_aid/output/spanish_public_aid_labora_latest.json", "warn_hours": 26, "critical_hours": 168},
    {
        "key": "spanish_aid_valencia",
        "label": "València · subvenciones (portal + BDNS)",
        "path": "spanish_public_aid/output/spanish_public_aid_valencia_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published_date",
    },
    # Two town halls publish a few calls and grants a month: a month without any new record is stale.
    {
        "key": "spanish_aid_godella",
        "label": "Godella · subvenciones",
        "path": "spanish_public_aid/output/spanish_public_aid_godella_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published_date",
        "content_warn_hours": 720,
        "content_critical_hours": 2160,
    },
    {
        "key": "spanish_aid_burjassot",
        "label": "Burjassot · subvenciones (BDNS)",
        "path": "spanish_public_aid/output/spanish_public_aid_burjassot_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published_date",
        "content_warn_hours": 720,
        "content_critical_hours": 2160,
    },
    # YouTube (Videos tab), by group (T-174): each group's state file is rewritten after every fetch that counts. The main
    # groups run every cycle, so their age says whether YouTube is still answering; the daily groups once a day. main_0 and
    # main_1 each date one shard of aa-dev (T-327).
    {"key": "youtube_state_main_0", "label": "YouTube (goldigging) main 0", "path": "youtube/etl_state/main_0/etl_state.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "youtube_state_main_1", "label": "YouTube (goldigging) main 1", "path": "youtube/etl_state/main_1/etl_state.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "youtube_state_main_2", "label": "YouTube (goldigging) main 2", "path": "youtube/etl_state/main_2/etl_state.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "youtube_state_daily_1", "label": "YouTube (goldigging) daily 1", "path": "youtube/etl_state/daily_1/etl_state.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "youtube_state_daily_2", "label": "YouTube (goldigging) daily 2", "path": "youtube/etl_state/daily_2/etl_state.json", "warn_hours": 26, "critical_hours": 168},
    # XTeink firmware releases (Knowledge Garden, T-133). The ETL rewrites its file on every run and fails as a whole
    # when one of its three sources is refused, so the age of the file says whether it ran; the age of its newest
    # release says whether the firmwares publish. A few times a month between them: a month without one is stale.
    {
        "key": "xteink_firmware",
        "label": "XTeink firmware releases",
        "path": "xteink/xteink_firmware_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 720,
        "content_critical_hours": 2160,
    },
    # The posts of r/xteinkereader, r/XTEINK and r/xteinkHax on the same subtab, dated by the newest of them.
    {"key": "reddit_xteink", "label": "Reddit XTeink", "path": "reddit_unified/reddit_xteink_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    # Skills & MCPs (T-141), the rankings of the tab by that name. Nine files, each rewritten on every cycle as
    # long as its source answers, whatever the cadence the site republishes at. A refusal (403, 429, a Cloudflare
    # challenge) or a changed page keeps the last good file, so a blocked source shows up here as an aging
    # snapshot, like Trendshift above.
    {"key": "skills_sh_trending", "label": "skills.sh Trending 24 h", "path": "skills_mcp/skills_sh_trending_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "skills_sh_hot", "label": "skills.sh Hot", "path": "skills_mcp/skills_sh_hot_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "skills_sh_all_time", "label": "skills.sh All time", "path": "skills_mcp/skills_sh_all_time_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "linkly_best_skills", "label": "Linkly Best 100 skills", "path": "skills_mcp/linkly_best_skills_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "linkly_top_repos", "label": "Linkly top skill repositories", "path": "skills_mcp/linkly_top_repos_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "smithery_servers", "label": "Smithery servers by use count", "path": "skills_mcp/smithery_servers_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "mcpso_top_servers", "label": "mcp.so Top 100 servers", "path": "skills_mcp/mcpso_top_servers_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "github_mcp_registry", "label": "GitHub MCP Registry by stars", "path": "skills_mcp/github_mcp_registry_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    {"key": "artifacta_top_servers", "label": "Artifacta Top 100 servers", "path": "skills_mcp/artifacta_top_servers_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "snapshot_at"},
    # Price watch (Precios tab, T-145). An opt-in: the user's list under data/price_watch/products.json decides
    # whether there is anything to read, and without it the ETL writes nothing — so "requires" leaves the source
    # out of the assessment until the list is there. Chollometro is read every cycle, so the file is rewritten
    # each time; a daily platform stamps "checked_at" per row, and a file restored from a backup is new on disk
    # with old rows, so the newest stamp says when a price was really read.
    {
        "key": "price_watch",
        "label": "Precios (seguimiento de precios)",
        "path": "price_watch/price_watch_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "checked_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
        "requires": "price_watch/products.json",
    },
    # The page of the latest CVEs (Security tab, T-261). The ETL rewrites the file only when a run brings records, so the file's
    # age says whether it saved anything (three empty cycles in a row was T-258's finding), and the publication date of the
    # newest CVE says whether what it saved is the newest page, which is what the tab shows. NVD publishes dozens of CVEs a
    # day: both warn after a day, as a feed with several items an hour does, and are critical after a week.
    {
        "key": "nvd_cve",
        "label": "NVD (últimos CVE)",
        "path": "nvd_cve/output/nvd_cve_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
    },
    # LinkedIn Learning (Learning tab, T-124), read through Class Central behind Cloudflare. The ETL rewrites its
    # file only when it read at least one course, so a run that reads nothing (a challenge, a changed page) keeps
    # the previous file: the file's age says whether the site is still read, a day missed / a week dead like the
    # game trackers above. "scraped_at" is when a course was last seen on the site: a file restored from a backup
    # is new on disk with old stamps.
    {
        "key": "linkedin_learning",
        "label": "LinkedIn Learning (Class Central)",
        "path": "linkedin_learning/linkedin_learning_courses.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "scraped_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
    },
    # Uneed (Shopping + Scavenging tab, T-362): the launches of uneed.best. A run that reads nothing fails and keeps the previous file, so the
    # age of the file is the time since the page was last read: a day without a write is stale and a week dead. Judged by that age alone:
    # the ETL dates a record with the time of its own run ("created_at"), the age of the file told again, not a launch date that ages by itself.
    {"key": "uneed", "label": "Uneed (Shopping + Scavenging tab)", "path": "uneed/uneed_latest.json", "warn_hours": 26, "critical_hours": 168},
    # Lifetimo's deals and the Product Hunt radar, the two other subtabs of Shopping + Scavenging that had no entry (seen on
    # 2026-12-05, T-363). Each writes its file only when a run brings items, so a failed fetch keeps the previous file: the radar
    # ends at exit code 0, and Lifetimo, a BaseETL, fails only on a streak of empty runs. Their items carry a date of their own
    # (a deal's, a launch's) that ages with the listing and not with the ETL, so the file alone is judged, like Uneed above.
    {"key": "lifetimo", "label": "Lifetimo (Shopping + Scavenging tab)", "path": "deals/lifetimo_deals.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "producthunt_radar", "label": "Product Hunt (Shopping + Scavenging tab)", "path": "news/producthunt_radar_latest.json", "warn_hours": 26, "critical_hours": 168},
    # The audit of the 125 scripts of the cycle (2026-12-05, T-365) found sixteen outputs that no entry watched although a tab or
    # the public API reads them. Each runs every cycle, so a day missed is stale and a week dead.
    # The six feeds of the Tech Radar, judged like every other feed of the tab: the ETL rewrites its file each cycle whatever
    # the date of its items, so the file says whether it still runs and the newest item whether the source still publishes.
    # Unraid's announcements and the Azure blog are quiet by nature, measured on the files of 2026-12-05: an announcement every
    # week or three (41 days was the longest gap of the last eight months) and a blog that publishes in bursts two or three times
    # a month. Each waits for its own gap before its newest item counts as old: 45 days stale, 90 critical; three weeks and six.
    {"key": "phoronix", "label": "Phoronix (Tech Radar tab)", "path": "news/phoronix_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {
        "key": "unraid_forums",
        "label": "Unraid Forums (Tech Radar tab)",
        "path": "news/unraid_forums_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 1080,
        "content_critical_hours": 2160,
    },
    {"key": "servethehome", "label": "ServeTheHome (Tech Radar tab)", "path": "news/servethehome_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "xataka", "label": "Xataka (Tech Radar tab)", "path": "news/xataka_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {"key": "lemmy", "label": "Lemmy (Tech Radar tab)", "path": "news/lemmy_latest.json", "warn_hours": 26, "critical_hours": 168, "content_date": "published"},
    {
        "key": "azure_blog",
        "label": "Azure Blog (Tech Radar tab)",
        "path": "news/azure_blog_latest.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "published",
        "content_warn_hours": 504,
        "content_critical_hours": 1080,
    },
    # Three course catalogs of the Learning tab: the two scrapers of Class Central's Coursera catalog (the tab prefers one and falls
    # back to the other) and Pluralsight's, read like the LinkedIn Learning file above: each is rewritten only when a run read
    # courses, and "scraped_at" is when a course was last seen on the site.
    # The two Coursera files have the same name and the name of neither module says which writes which (T-393): each entry names
    # its script. coursera/coursera_courses.json is the catalog that grows, merged run after run, by goldigging_coursera_courses.py;
    # classcentral/coursera_courses.json is replaced on every run with what it read (the last ten pages, fifty on a first run) by
    # goldigging_deeplearningai_courses.py, which has not touched DeepLearning.AI for a long time.
    {
        "key": "coursera",
        "label": "Coursera catalog, whole (goldigging_coursera_courses.py)",
        "path": "coursera/coursera_courses.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "scraped_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
    },
    {
        "key": "classcentral",
        "label": "Coursera catalog, last ten pages (goldigging_deeplearningai_courses.py)",
        "path": "classcentral/coursera_courses.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "scraped_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
    },
    {
        "key": "pluralsight",
        "label": "Pluralsight catalog (Learning tab)",
        "path": "pluralsight_courses/output/pluralsight_courses.json",
        "warn_hours": 26,
        "critical_hours": 168,
        "content_date": "scraped_at",
        "content_warn_hours": 26,
        "content_critical_hours": 168,
    },
    # The other seven, by the age of the file alone. Six write it only when a run read something and keep the previous one
    # otherwise; the weekly digest is rewritten every run whatever its inputs gave. Their items carry dates of their own
    # (a release's, a model's) that a quiet week would turn into a false alarm.
    {"key": "ollama", "label": "Ollama library (Tech Radar tab)", "path": "ai_platforms/ollama_library_latest.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "github_trending", "label": "GitHub trending (Tech Radar tab)", "path": "github/github_trending_latest.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "mi_stack", "label": "mi stack releases (Tech Radar tab)", "path": "github/stack_releases_latest.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "weekly_digest", "label": "Weekly digest (Digest tab)", "path": "insights/digest_latest.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "osv_stack", "label": "OSV advisories of the stack (Security tab)", "path": "security/osv_stack_latest.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "stack_eol", "label": "End of life of the stack (Tech Radar tab)", "path": "stack/eol_latest.json", "warn_hours": 26, "critical_hours": 168},
    {"key": "openrouter_models", "label": "OpenRouter catalog (Benchmarks tab)", "path": "benchmarks/openrouter_models_latest.json", "warn_hours": 26, "critical_hours": 168},
]


# The newest item of a source registered with "content_date" is judged with its own
# thresholds: a week is long enough for a weekday newsletter or a digest that
# publishes twice a week. A source that publishes every day can set tighter ones
# with "content_warn_hours" and "content_critical_hours".
CONTENT_WARN_HOURS = 168
CONTENT_CRITICAL_HOURS = 720

_LEVEL_RANK = {"fresh": 0, "stale": 1, "critical": 2}

# A date that names a month and no day ("2026-11"): models.dev gives one for a model whose day it does not know.
_YEAR_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _level(age_hours: float, warn_hours: float, critical_hours: float) -> str:
    """Fresh, stale or critical for an age and its two thresholds."""
    if age_hours >= critical_hours:
        return "critical"
    if age_hours >= warn_hours:
        return "stale"
    return "fresh"


def _date_epoch(value: Any) -> float | None:
    """Epoch of a date in ISO-8601 or RFC-2822 form; a date without a zone is taken as UTC.

    A date that names a month and no day (``2026-11``) is the instant the month
    began, as one that names a day is its midnight: the oldest the item can be,
    so that an alarm comes early and never late. A year alone is not read: its
    first instant can be a year away from the day.

    An ISO date is read through ``read_stamp()`` (T-428): the instant in UTC without
    its zone, whichever way it is said. The zone is named before the epoch is taken.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    month = _YEAR_MONTH.match(text)
    if month:
        try:
            return datetime(int(text[:4]), int(month.group(1)), 1, tzinfo=UTC).timestamp()
        except ValueError:  # "0000-01": there is no year zero
            return None
    try:
        parsed = read_stamp(text)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _items_of(path: Path) -> list[Any] | None:
    """The items of a JSON file: the list itself, or the first list among the values of an object (the envelope of a feed keeps its
    items there). ``None`` when the file cannot be read, which is said."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning(f"Could not read {path.name} to date its content")
        return None
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return next((value for value in data.values() if isinstance(value, list)), [])
    return []


def _newest_epoch(items: list[Any], field: str) -> float | None:
    """Epoch of the newest readable ``field`` among ``items``; ``None`` when no item carries one."""
    epochs = [epoch for item in items if isinstance(item, dict) for epoch in (_date_epoch(item.get(field)),) if epoch is not None]
    return max(epochs) if epochs else None


def newest_item_epoch(path: Path, field: str) -> float | None:
    """Epoch of the newest ``field`` among the items of a JSON file.

    The file holds a list of records, or an object with one list among its
    values. Returns ``None`` when the file cannot be read, holds no item or no
    date is understood. An item saved without a date ("" or null: its ETL
    leaves it to ``fetched_at``) dates nothing: ``fetched_at`` is the clock of
    the run, not of a publication, and is never taken for a date here.
    """
    items = _items_of(path)
    return None if items is None else _newest_epoch(items, field)


def newest_feed_epochs(items: list[Any], field: str, feed_field: str) -> dict[str, float]:
    """Epoch of the newest readable ``field`` of each feed among ``items``, the feed an item names by ``feed_field``.

    A feed none of whose entries carries a readable date is not in the result: it dates nothing, and is not a feed forever old.
    """
    of_each: dict[str, float] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        epoch = _date_epoch(item.get(field))
        feed = item.get(feed_field)
        if epoch is None or feed is None:
            continue
        if feed not in of_each or epoch > of_each[feed]:
            of_each[feed] = epoch
    return of_each


def _last_fetched(items: list[Any], feed_field: str, feed: str) -> float | None:
    """Epoch of the newest ``fetched_at`` among the entries of ``feed``; ``None`` when none carries one."""
    return _newest_epoch([item for item in items if isinstance(item, dict) and item.get(feed_field) == feed], "fetched_at")


def _newest_content_epoch(path: Path, src: dict[str, Any], now: float) -> tuple[float, int, int] | None:
    """The epoch a file's content is judged by, with the thresholds of that judgement; ``None`` when its entries date nothing.

    The newest entry dated ``src["content_date"]``. An entry with ``content_feed`` merges several feeds and is judged by its worst
    one (T-439): each feed is levelled by the source's thresholds and the verdict of the worst one wins, with its age. A feed of
    ``content_age_exempt`` is never levelled (T-490): it publishes a few times a year, and it is held only to being in the file
    with a readable date. What is not a date is said in a line: a feed of ``content_feeds`` that the file does not date, because it
    is missing from the file or because its entries carry no readable date; and a file no entry of which carries a readable date,
    which its own age then judges, as it judges a source without ``content_date``. An exempt feed is said too when its entries were
    last fetched before the run that wrote the file by more than the source's warn hours: the ETL keeps the entries of a feed that
    gives nothing, with the clock of the run that fetched them, so that is how one that stopped answering shows.
    """
    items = _items_of(path)
    if items is None:
        return None
    field = src["content_date"]
    feed_field = src.get("content_feed")
    if not feed_field:
        newest = _newest_epoch(items, field)
        if newest is None:
            return None
        return newest, src.get("content_warn_hours", CONTENT_WARN_HOURS), src.get("content_critical_hours", CONTENT_CRITICAL_HOURS)
    of_each = newest_feed_epochs(items, field, feed_field)
    if not of_each:
        logger.warning(f"Freshness of {src['label']}: no entry of {path.name} carries a readable '{field}'; the file's own date decides")
        return None
    expected = src.get("content_feeds") or []
    undated = [feed for feed in expected if feed not in of_each]
    if undated:
        present = {item.get(feed_field) for item in items if isinstance(item, dict)}
        # Each feed that dates nothing, and why: the file holds none of it, or what it holds of it carries no readable date (T-439)
        said = ", ".join(f"{feed} (missing from the file)" if feed not in present else f"{feed} (no readable '{field}')" for feed in undated)
        logger.warning(f"Freshness of {src['label']}: {len(undated)} of its {len(expected)} feeds dates nothing in {path.name}: {said}")
    warn = src.get("content_warn_hours", CONTENT_WARN_HOURS)
    critical = src.get("content_critical_hours", CONTENT_CRITICAL_HOURS)
    exempt = src.get("content_age_exempt") or []
    run_epoch = _newest_epoch(items, "fetched_at") if exempt else None  # the clock of the run that wrote the file
    worst: tuple[int, float, float] | None = None  # rank of the verdict, age, epoch
    for feed, epoch in of_each.items():
        if feed in exempt:
            fetched = _last_fetched(items, feed_field, feed)
            if run_epoch is not None and fetched is not None and run_epoch - fetched > warn * 3600:
                logger.warning(
                    f"Freshness of {src['label']}: {feed}, exempt from the age, was last fetched {(run_epoch - fetched) / 3600:.0f} h before the run that wrote {path.name}: it gave nothing in the runs since"
                )
            continue
        age = max(0.0, (now - epoch) / 3600)
        rank = _LEVEL_RANK[_level(age, warn, critical)]
        if worst is None or (rank, age) > worst[:2]:
            worst = (rank, age, epoch)
    if worst is None:
        return None  # every feed that dates anything is exempt: the file's own age decides
    return worst[2], warn, critical


def assess_freshness(source_files: list[dict[str, Any]] | None = None, data_dir: Path | None = None, now: float | None = None) -> dict[str, Any]:
    """Assess every registered source file's staleness.

    The age of the file is checked against the entry's thresholds. An entry with
    ``content_date`` is also judged by the age of its newest item (see
    ``CONTENT_WARN_HOURS``), by the newest item of its worst feed when it names
    a feed with ``content_feed``, and the worse of the two verdicts wins;
    ``age_hours`` then holds the age that decided and ``content_age_hours`` the
    item's.

    Pure function (seam for tests): paths resolve under ``data_dir`` (defaults
    to the project's ``data/``), and ``now`` defaults to the current epoch.

    Returns:
        Summary dict with per-source records and fresh/stale/critical counts, plus ``missing``: how many
        of the critical sources have no file at all.
    """
    root = data_dir if data_dir is not None else Path(get_project_root()) / "data"
    now = now if now is not None else time.time()
    records: list[dict[str, Any]] = []
    for src in source_files or SOURCE_FILES:
        path = root / src["path"]
        if src.get("requires") and not (root / src["requires"]).exists():
            # An opt-in source (the price watch needs the user's list): nothing watches it until that file is there.
            continue
        exists = path.exists()
        record: dict[str, Any] = {
            "key": src["key"],
            "label": src["label"],
            "path": src["path"],
            "exists": exists,
            # T-249: a file that was never written and a file that grew old are both critical; this says which (the summary counts it apart).
            "missing": not exists,
            "age_hours": None,
            "status": "critical",  # a missing file is critical by definition
        }
        if exists:
            file_age_hours = max(0.0, (now - path.stat().st_mtime) / 3600)
            record["age_hours"] = round(file_age_hours, 1)
            record["status"] = _level(file_age_hours, src["warn_hours"], src["critical_hours"])
            content = _newest_content_epoch(path, src, now) if src.get("content_date") else None
            if content is not None:
                content_epoch, content_warn, content_critical = content
                content_age_hours = max(0.0, (now - content_epoch) / 3600)
                record["content_age_hours"] = round(content_age_hours, 1)
                content_status = _level(content_age_hours, content_warn, content_critical)
                if _LEVEL_RANK[content_status] > _LEVEL_RANK[record["status"]]:
                    # The alert rule built from this record reads age_hours: hand it the age that decided
                    record["status"] = content_status
                    record["age_hours"] = round(content_age_hours, 1)
        records.append(record)

    by_status = {s: [r for r in records if r["status"] == s] for s in ("fresh", "stale", "critical")}
    return {
        "checked_at": datetime.now(UTC).isoformat(),
        # ``missing`` counts a subset of ``critical``: the sources whose file is not there at all (T-249).
        "counts": {s: len(v) for s, v in by_status.items()} | {"missing": sum(1 for r in records if r["missing"])},
        "sources": records,
    }


class DataFreshnessWatcher(BaseWatcher):
    """Watcher that flags data sources whose latest file went stale."""

    def __init__(self):
        super().__init__(name="data_freshness", url="local://watchtower/data", check_interval=7200)
        self.output_file = self.data_dir / "freshness_latest.json"

    def extract_value(self, html_content: str) -> Any:
        """Not used — this watcher reads local files, not a URL."""
        return None

    def has_changed(self, old_value: Any, new_value: Any) -> bool:
        """Not used — transition detection is handled per-source in check()."""
        return True

    def check_freshness(self, data_dir: Path | None = None, now: float | None = None, rules_file: Path | None = None) -> dict[str, Any]:
        """Assess freshness, persist the summary, record transition events, and sync alert rules.

        Args:
            data_dir: Data root to check (defaults to the project's ``data/``).
            now: Epoch for staleness math (defaults to the current time).
            rules_file: Alert-rule store to write (defaults to ``data/alerts/rules.json``).

        Returns:
            The freshness summary dict (unchanged schema).

        Raises:
            RulesStoreError: The alert-rule store could not be read or written. The check itself is not lost:
                its summary is written and its state saved first, and the run ends with this error (T-386).
        """
        now = time.time() if now is None else now
        summary = assess_freshness(data_dir=data_dir, now=now)
        previous_statuses: dict[str, str] = self.previous_state.get("statuses", {})

        for record in summary["sources"]:
            prev = previous_statuses.get(record["key"])
            details = {"label": record["label"], "age_hours": record["age_hours"], "content_age_hours": record.get("content_age_hours"), "exists": record["exists"]}
            if prev and prev != record["status"]:
                self._record_event(f"freshness_{prev}_to_{record['status']}", old_value=prev, new_value=record["status"], details=details)
            elif not prev and record["status"] != "fresh":
                self._record_event("freshness_initial_alert", old_value=None, new_value=record["status"], details=details)

        self.output_file.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        new_state = {
            "last_check": summary["checked_at"],
            "statuses": {r["key"]: r["status"] for r in summary["sources"]},
            "first_seen": self.previous_state.get("first_seen", datetime.now(UTC).isoformat()),
        }
        self._save_state(new_state)
        # Advance in-memory state too — without this a second in-process check kept
        # seeing the pre-check statuses and transition events could never fire.
        self.previous_state = new_state
        counts = summary["counts"]
        without_file = f" ({counts['missing']} sin fichero)" if counts.get("missing") else ""
        logger.info(f"Freshness check: {counts['fresh']} fresh, {counts['stale']} stale, {counts['critical']} critical{without_file} — summary at {self.output_file}")

        try:
            alert_counts = sync_freshness_rules(summary, rules_file=rules_file, now=now)
        except Exception as exc:
            # The check itself is not lost: its summary is written and its state saved above. What failed is the sync of
            # the alert rules, and the run must say so (T-386): it ends with the error of the store, and the scheduler
            # counts the watcher as failed while the store cannot be read or written. The type alone: never the message.
            logger.error(f"Failed to sync freshness alert rules: {type(exc).__name__}")
            raise
        logger.info(f"Freshness alert rules: {alert_counts['created']} created, {alert_counts['updated']} updated, {alert_counts['unchanged']} unchanged, {alert_counts['resolved']} resolved")
        return summary


def main() -> None:
    """Run one freshness check (invoked as the last orchestrator step)."""
    watcher = DataFreshnessWatcher()
    watcher.check_freshness()


if __name__ == "__main__":
    main()
