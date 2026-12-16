import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from src.utils.datetime_utils import read_stamp, utc_now

ETL_SCRIPTS = [
    # News ETL
    "src/etl/news/news_get_google_ai_blog.py",
    "src/etl/news/news_get_lobsters.py",
    "src/etl/news/news_get_arstechnica.py",
    "src/etl/news/news_get_techcrunch.py",
    "src/etl/news/news_get_venturebeat.py",
    "src/etl/news/news_get_bensbites.py",
    "src/etl/news/news_get_futuretools.py",
    "src/etl/news/news_get_genai_medium.py",
    "src/etl/news/news_get_medium.py",  # Medium, technology + programming tags — feeds the "Medium" subtab of Feeds
    "src/etl/news/news_get_gooddevs.py",
    "src/etl/news/news_get_selfhosted.py",
    "src/etl/news/news_get_verge_ai.py",  # The Verge AI feed — feeds Tech Radar tab
    "src/etl/news/news_get_hn_frontpage.py",  # HN front page via Algolia (spec 13) — feeds Tech Radar tab
    "src/etl/news/news_get_wired.py",  # Wired feed — feeds Tech Radar tab
    "src/etl/news/news_get_mit_techreview.py",  # MIT Tech Review feed — feeds Tech Radar tab
    "src/etl/news/news_get_indiehackers.py",
    "src/etl/news/news_get_kagi.py",
    "src/etl/news/news_get_kdnuggets.py",
    "src/etl/news/microsiervos_etl.py",
    "src/etl/news/news_get_meneame.py",
    "src/etl/news/news_get_podcasts.py",
    "src/etl/news/news_get_ycombinator.py",
    "src/etl/news/news_get_hackernews_ask.py",
    "src/etl/news/news_get_uneed.py",
    "src/etl/news/news_get_devto.py",  # Dev.to public API — feeds Knowledge Garden "Dev.to" subtab
    "src/etl/news/news_get_tldr.py",  # tldr.tech newsletters (Tech/AI/Data) — feeds News tab
    "src/etl/news/news_get_infoq.py",  # InfoQ feed — feeds Tech Radar tab
    "src/etl/news/news_get_thenewstack.py",  # The New Stack feed — feeds Tech Radar tab
    "src/etl/news/news_get_changelog.py",  # changelog.com feed — feeds Tech Radar tab
    "src/etl/news/news_get_phoronix.py",  # Phoronix feed — feeds Tech Radar tab (T-070)
    "src/etl/news/news_get_unraid_forums.py",  # Unraid forums (Invision RSS) — feeds Tech Radar tab (T-070)
    "src/etl/news/news_get_sth.py",  # ServeTheHome feed — feeds Tech Radar tab (T-078)
    "src/etl/news/news_get_xataka.py",  # Xataka feed — feeds Tech Radar tab (T-078)
    "src/etl/news/news_get_lemmy.py",  # Lemmy !selfhosted+!homelab merged feed — Radar "🍋 Lemmy" (T-082)
    "src/etl/news/news_get_producthunt_radar.py",  # PH keyless front-page Atom — Radar "🚀 Product Hunt" (T-082)
    "src/etl/news/news_get_azure_blog.py",  # Azure blog feed — Radar "☁️ Azure Blog" (T-082)
    "src/etl/news/news_get_newsapi.py",  # NewsAPI.org, keyed (WATCHTOWER_API__NEWS_API_KEY): skips with one line without it — News tab (T-407)
    "src/etl/analytics/trends_etl.py",  # Cross-source trend analysis — feeds 🔥 badges (News/ArXiv). Local files only; must run after news ETLs
    "src/etl/analytics/weekly_digest_etl.py",  # Weekly digest (T-054) — compiles trends/radar/markets/watchers into data/insights/. Local files only; feeds 📅 Digest tab
    # data_freshness_watcher.py moved out of the pool (T-111): it flags sources
    # that failed to refresh THIS run, so it runs after the pool in main().
    "src/etl/news/valencia_events_etl.py",  # Feeds dashboard Valencia Events tab
    "src/etl/news/news_get_spanish_tech.py",  # Xataka, Hipertextual, Genbeta
    "src/etl/news/news_get_cloud_updates.py",  # AWS, GCP, CNCF, GitHub Blog
    "src/etl/markets/coingecko_etl.py",  # Top-50 crypto — feeds Markets tab (T-043)
    "src/etl/security/security_feeds_etl.py",  # CISA KEV + security news — feeds Security tab (T-050)
    "src/etl/security/osv_stack_advisories_etl.py",  # OSV/GHSA advisories >=high for the stack — feeds Security tab (T-091)
    "src/etl/news/news_get_valencia_local.py",  # 20minutos CV, Metro Valencia
    # Reddit
    "src/etl/news/reddit_unified_etl.py",
    "src/etl/news/xteink_firmware_etl.py",  # Duet, VCodex and BookFusion Ink releases — Knowledge Garden "XTeink" subtab (T-133)
    # Deals
    "src/etl/deals/lifetimo_etl.py",
    # Goldigging
    "src/etl/goldigging/goldigging_coursera_courses.py",
    "src/etl/goldigging/goldigging_pluralsight_courses.py",
    # YouTube by group, one process each (T-174); the single-process script stays the library and the manual path, unlisted.
    # aa-dev is in two groups, one per shard of its channels (T-327): it alone took as long as the other four main themes
    # together, and with five workers the groups no longer take the pool from the rest of the cycle.
    "src/etl/goldigging/goldigging_youtube_main_0.py",
    "src/etl/goldigging/goldigging_youtube_main_1.py",
    "src/etl/goldigging/goldigging_youtube_main_2.py",
    "src/etl/goldigging/goldigging_youtube_daily_1.py",
    "src/etl/goldigging/goldigging_youtube_daily_2.py",
    "src/etl/goldigging/goldigging_scavenging_etl.py",
    "src/etl/goldigging/abtorrents_etl.py",  # ABTorrents audiobooks feed; skips while ABTORRENTS_RSS_URL is unset (T-135)
    "src/etl/goldigging/goldigging_deeplearningai_courses.py",
    "src/etl/goldigging/gumroad_scraper_etl.py",
    "src/etl/goldigging/audible_releases_etl.py",
    "src/etl/goldigging/viajeros_piratas_etl.py",
    "src/etl/goldigging/humble_books_etl.py",
    "src/etl/goldigging/epic_free_games_etl.py",  # Epic's free games of the week through Free To Keep's JSON API: Epic's own storefront answers a bot challenge (T-157)
    # Arxiv
    "src/etl/arxiv/arxiv_etl.py",
    "src/etl/arxiv/hf_daily_papers_etl.py",  # HF trending papers — PWC successor (old ETL deleted: API dead, 0 consumers)
    "src/etl/arxiv/alphaxiv_trending_etl.py",  # alphaXiv trending papers, keyless: the JSON-LD of its home page (T-355)
    "src/etl/arxiv/alphaxiv_hot_etl.py",  # alphaXiv hot papers, keyed: the «Hot» feed of 30 days over its MCP API (T-356)
    # AI Platforms
    "src/etl/ai_platforms/replicate_models_etl.py",
    "src/etl/ai_platforms/replicate_explore_playwright_etl.py",
    "src/etl/ai_platforms/ollama_library_etl.py",  # T-075: newest ollama.com/library models — Radar "🦙 Ollama"
    # Youtube
    "src/etl/youtube_shorts_etl.py",
    # Courses
    "src/etl/courses/udemy_spreadsheet_etl.py",
    "src/etl/courses/ms_applied_skills_etl.py",
    "src/etl/courses/aws_skill_builder_etl.py",
    "src/etl/courses/gcp_skills_boost_etl.py",
    "src/etl/courses/linkedin_learning_etl.py",  # Class Central's LinkedIn Learning page (Playwright, keyless): feeds the Learning tab, the courses watcher and the freshness watcher (T-124)
    "src/watchers/courses_watcher.py",  # Diffs course catalogs, emits new_matching_course events (T-066); best after courses ETLs
    # Intelligence
    "src/etl/intelligence/nvd_cve_etl.py",
    "src/etl/intelligence/lesswrong_etl.py",
    # (intelligence/security_feeds_etl removed: exact duplicate of the newer
    #  src/etl/security/security_feeds_etl.py, whose output feeds the Security tab)
    # ADHD & Neurodivergent
    # adhd/adhd_publications_etl.py left out of the cycle (T-360): it read the whole history set of a PubMed query every
    # cycle, for a dormant tab. The module stays on disk, out of the cycle.
    # neurodivergent/adhd_friendly_locations_etl.py left out of the cycle (T-360):
    # maqueta — su salida nadie la lee. The module stays on disk, out of the cycle
    # like every other collector nothing reads yet.
    # Games
    "src/etl/games/games_get_deals.py",
    "src/etl/games/games_get_humblebundles.py",
    "src/etl/games/games_get_itchio_trending.py",
    "src/etl/games/games_get_isthereanydeal_api.py",
    "src/etl/games/games_get_eshop_jp.py",
    "src/etl/games/games_get_key_shops.py",
    "src/etl/games/games_get_fanatical.py",  # feeds the Key Shops tracker; skips itself without FANATICAL_API_KEY (T-225)
    "src/etl/games/games_get_ggdeals_bundles.py",  # feeds the Packs subtab; skips itself without GGDEALS_API_KEY (T-405)
    "src/etl/games/games_get_gift_cards.py",
    # Entertainment
    "src/etl/cinema/cinema_sessions_etl.py",  # Cine Tívoli, Babel, Filmoteca, FilmAffinity — feeds dashboard Cine tab (T-151)
    # Ecommerce: shoppy_etl.py removed (T-110) — it was a mock stub with no
    # __main__ that registered fake "Placeholder" data every cycle. The
    # shoppy.gg product models live on in src/models/ecommerce.py.
    # Spanish Public Aid (T-142): one keyless ETL per portal, each writing its own file under
    # data/spanish_public_aid/output/ for the «Ayudas Públicas» tab and /api/v1/spanish-aid.
    # BDNS answers slowly: the four ETLs that read it space their requests about a second apart.
    "src/etl/spanish_public_aid/spanish_public_aid_etl.py",  # LABORA · calls with ABIERTO/CERRADO (the only source no portal covers)
    "src/etl/spanish_public_aid/bdns_convocatorias_etl.py",  # España · newest state calls (BDNS API, T-076)
    "src/etl/spanish_public_aid/bdns_concesiones_etl.py",  # España · newest state grants (BDNS API)
    "src/etl/spanish_public_aid/gva_subvenciones_etl.py",  # Comunitat Valenciana · GVA Oberta grants (T-216)
    "src/etl/spanish_public_aid/gva_convocatorias_etl.py",  # Comunitat Valenciana · GVA calls (BDNS organs of the region, T-245)
    "src/etl/spanish_public_aid/valencia_ayudas_etl.py",  # València · portal «en tramitación» + BDNS L462508
    "src/etl/spanish_public_aid/godella_ayudas_etl.py",  # Godella · transparency portal API (calls + grants)
    "src/etl/spanish_public_aid/burjassot_ayudas_etl.py",  # Burjassot · BDNS organ L01460787
    # 4chan
    "src/etl/fourchan/fourchan_generals_etl.py",
    # Expanded Phase 1. hashnode_etl.py was retired (T-508): its GraphQL API has answered
    # nothing without a token since 2026-05-13 (without one the endpoint serves HTML, not
    # GraphQL: read on 2026-12-10), and nothing reads it. newsapi_etl.py joined the cycle
    # (T-407): without WATCHTOWER_API__NEWS_API_KEY it skips with one line, and with it
    # the run writes data/newsapi_expanded/output/ for the freshness watcher.
    "src/etl/expanded/github_analytics_etl.py",
    "src/etl/expanded/newsapi_etl.py",  # keyed (WATCHTOWER_API__NEWS_API_KEY): skips with one line without it (T-407)
    "src/etl/expanded/package_registry_etl.py",
    # Expanded Phase 2
    "src/etl/expanded/stackexchange_etl.py",
    "src/etl/expanded/openalex_etl.py",
    "src/etl/expanded/kaggle_etl.py",
    # Open Source Projects
    "src/etl/opensource/opensource_projects_etl.py",
    "src/etl/github/stack_releases_etl.py",  # TR-F4: GitHub releases of the self-hosted stack — Radar "Mi stack" (T-051)
    "src/etl/github/stack_eol_etl.py",  # T-092: endoflife.date support cycles — Radar "Mi stack" EOL badges
    "src/etl/github/github_trending_etl.py",  # T-078: github.com/trending repos — Radar "🐙 GH Trending"
    # Knowledge Garden
    "src/etl/substack/substack_etl.py",
    "src/etl/github/trendshift_etl.py",  # T-134: trendshift.io daily ranking, one record per repository
    "src/etl/stl/printables_etl.py",  # T-152: Printables, most popular and newest models — Garden "Impresión 3D"
    "src/etl/stl/makerworld_etl.py",  # T-152: MakerWorld, most popular and newest models — Garden "Impresión 3D"
    # Skills & MCPs (T-141): keyless rankings, one file per ranking under data/skills_mcp/
    "src/etl/skills_mcp/skills_sh_etl.py",  # skills.sh: trending (24 h), hot and all time, one request each
    "src/etl/skills_mcp/linkly_etl.py",  # LinklyAI/best-skills: Best 100 skills and top skill repositories (CSV)
    "src/etl/skills_mcp/smithery_etl.py",  # Smithery registry: first 100 servers, by use count
    "src/etl/skills_mcp/mcpso_etl.py",  # mcp.so Top 100 servers (HTML + JSON-LD)
    "src/etl/skills_mcp/github_mcp_etl.py",  # github.com/mcp: the registry's first 30 servers by stars
    "src/etl/skills_mcp/artifacta_etl.py",  # artifacta.io MCP leaderboard: Top 100 (JSON)
    # Benchmarks
    "src/etl/benchmarks/bridgebench_etl.py",
    "src/etl/benchmarks/livebench_etl.py",  # LiveBench leaderboard with the image's Chromium (T-069, T-363)
    "src/etl/benchmarks/model_leaderboard_etl.py",  # OpenRouter x models.dev x LMArena: text and image leaderboards, keyless (T-038)
    "src/etl/benchmarks/openrouter_models_etl.py",  # OpenRouter new-models feed, keyless (T-071)
    "src/etl/rss_feeds/rss_feed_etl.py",
    # Price watch (Precios tab, T-145): the user's products on Chollometro, Amazon through camelcamelcamel and
    # ShopMania; skips with one line while data/price_watch/products.json is absent.
    "src/etl/price_watch/price_watch_etl.py",
]


def kill_process_tree(process: subprocess.Popen) -> None:
    """Kill a timed-out script process and its whole child tree.

    ``process.kill()`` only takes out the parent ``uv`` wrapper; the python
    child survives as an orphan (verified 2026-09-15 with openalex_etl: pid
    stuck at 0% CPU for 37min after TIMEOUT). ``pkill -9 -P`` covers POSIX
    (verified in the prod container); Windows has no pkill, so use
    ``taskkill /T /F`` — the local failover used to leave hung children alive
    (T-112).
    """
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                capture_output=True,
                timeout=15,
                check=False,
            )
        else:
            subprocess.run(
                ["pkill", "-9", "-P", str(process.pid)],
                capture_output=True,
                timeout=15,
                check=False,
            )
    except Exception:
        pass
    process.kill()


def row(text: str) -> None:
    """Write one line of the cycle's log in one piece.

    The workers of the pool print at once, and with ``PYTHONUNBUFFERED`` ``print`` writes a line in two pieces, the
    text and then its newline: two rows that end at the same instant come out glued on one line, and a reader of
    the log loses one of them (T-403). The lines of the main thread go on with ``print``: they are written while
    no worker is running.
    """
    sys.stdout.write(f"{text}\n")


def run_script(script_path):
    if not os.path.exists(script_path):
        row(f"[{datetime.now()}] Warning: Script {script_path} does not exist. Skipping.")
        return False, script_path, 0.0

    name = os.path.basename(script_path).replace(".py", "")
    log_dir = "logs"
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, f"{name}.log")

    start_time = time.time()

    cmd = ["uv", "run", "python", script_path]
    row(f"[{datetime.now()}] Starting {script_path}")

    try:
        with open(log_file, "w", encoding="utf-8") as f:
            process = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, text=True)
            # Slower-than-average ETLs (Reddit RSS 429 backoffs, goldigging's
            # many channels) can legitimately exceed 30m solo — give them room.
            # The six, and why 4500 s: reddit_unified backs off 60 s on every 429 and paces its feeds; the goldigging five are the group entry scripts of
            # theme_groups.GROUPS, each on a run deadline of 45 min (RUN_DEADLINE_SECONDS, goldigging_youtube_posts): 1800 s would cut it short, 4500 s leaves 30 min to write.
            slow_etls = {
                "reddit_unified_etl.py",
                "goldigging_youtube_main_0.py",
                "goldigging_youtube_main_1.py",
                "goldigging_youtube_main_2.py",
                "goldigging_youtube_daily_1.py",
                "goldigging_youtube_daily_2.py",
            }
            limit = 4500 if os.path.basename(script_path) in slow_etls else 1800
            process.wait(timeout=limit)

        duration = time.time() - start_time
        if process.returncode == 0:
            row(f"[{datetime.now()}] SUCCESS: {script_path} (took {duration:.1f}s)")
            return True, script_path, duration
        else:
            row(f"[{datetime.now()}] ERROR: {script_path} failed with code {process.returncode} (took {duration:.1f}s). Check {log_file}")
            return False, script_path, duration

    except subprocess.TimeoutExpired:
        kill_process_tree(process)
        duration = time.time() - start_time
        row(f"[{datetime.now()}] TIMEOUT: {script_path} took longer than the per-script limit.")
        return False, script_path, duration
    except Exception as e:
        row(f"[{datetime.now()}] EXCEPTION running {script_path}: {e}")
        return False, script_path, 0.0


def _is_excluded(script_path: str, exclude: list[str]) -> bool:
    """Whether ``--exclude`` names this script: by basename or by path substring."""
    return any(exc and (exc in script_path or exc == os.path.basename(script_path)) for exc in exclude)


def report_empty_runs(cycle_start: datetime) -> list[tuple[str, int]]:
    """Name in the cycle log the runs that ended after ``cycle_start`` without records and did not fail (T-214).

    Every ``BaseETL`` script leaves the summary of its last run under ``data/<name>/output/``. A
    run that ends with no record and no error exits 0 until the third in a row, so the first two
    would leave no trace in this log. Read-only. A summary from an earlier cycle is not reported:
    a script that the circuit breaker skipped writes none. A summary names its zone or not (T-409): both are read as the same clock.

    Returns:
        The sources and their streak, by name.
    """
    empty: list[tuple[str, int]] = []
    for summary_path in sorted(Path("data").glob("*/output/run_summary_latest.json")):
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            ended = read_stamp(summary["end_time"])  # naive UTC like ``cycle_start``: an aware value does not compare with it
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if summary.get("status") == "empty" and ended >= cycle_start:
            streak = summary.get("empty_streak")
            empty.append((str(summary.get("etl_name") or summary_path.parts[-3]), streak if isinstance(streak, int) else 0))
    if empty:
        print(f"[{datetime.now()}] No records this cycle (a third empty run in a row counts as failed): " + ", ".join(f"{name} ({streak})" for name, streak in empty))
    return empty


def script_log(script_path: str) -> Path:
    """The log ``run_script`` writes for a script: ``logs/<name>.log``, named after the script without ``.py``.

    ``run_script`` truncates it at the start of every run, so it holds one run: this cycle's.
    """
    return Path("logs") / f"{os.path.basename(script_path).replace('.py', '')}.log"


def _is_error_record(line: str) -> bool:
    """Whether the line is a record of the project's logger at level ERROR.

    The format is ``time - logger - LEVEL - message``, so the level is the third field: the word "error" in a
    message, a line of a traceback and a line printed by another tool are not records at ERROR.
    """
    fields = line.split(" - ", 3)
    return len(fields) == 4 and fields[2] == "ERROR"


def report_error_lines(results: Iterable[tuple[bool, str, float]]) -> list[tuple[str, int]]:
    """Name in the cycle log the runs that ended well and logged ERROR lines (T-397, item 3).

    A script is judged by its exit code, so one that loses a story or a feed in a run, logs it at ERROR and
    ends 0 is printed ``SUCCESS``: its error lines reached no reader of this log. It is no failure:
    ``Successful | Failed`` counts exit codes and is not touched. Each log holds one run (``script_log``).
    Read-only: a log that is missing or cannot be read is passed over. Only names and counts are printed,
    never a line of the log: one may quote an address.

    Args:
        results: What ``run_script`` returned for each script of the cycle.

    Returns:
        The scripts that ended well with ERROR lines, and how many each, by name.
    """
    found: list[tuple[str, int]] = []
    for success, script_path, _duration in results:
        if not success:
            continue
        log = script_log(script_path)
        try:
            with log.open("r", encoding="utf-8", errors="replace") as lines:
                count = sum(1 for line in lines if _is_error_record(line))
        except (OSError, ValueError):
            continue
        if count:
            found.append((log.stem, count))
    found.sort()
    if found:
        print(f"[{datetime.now()}] Ended well but logged ERROR lines (not counted as failed): " + ", ".join(f"{name} ({count})" for name, count in found))
    return found


# The data-freshness watcher runs on its own after the pool (T-111).
FRESHNESS_SCRIPT = "src/watchers/data_freshness_watcher.py"


def run_freshness_watcher(exclude: list[str]) -> bool | None:
    """Run the data-freshness watcher once the pool is done; ``None`` when it did not run.

    T-111: the watcher flags sources that failed to refresh THIS run, so it
    must judge only after every ETL has finished writing. It used to compete
    inside the 4-worker pool and could evaluate freshness while sources were
    still running. It also runs BEFORE snapshot retention, so it never reads a
    pruned tree.
    """
    if not os.path.exists(FRESHNESS_SCRIPT) or _is_excluded(FRESHNESS_SCRIPT, exclude):
        return None
    print(f"[{datetime.now()}] Running data freshness watcher (after the pool)...")
    success, _path, _duration = run_script(FRESHNESS_SCRIPT)
    if success:
        print(f"[{datetime.now()}] Data freshness watcher completed successfully.")
    else:
        print(f"[{datetime.now()}] Data freshness watcher failed. Check logs/data_freshness_watcher.log.")
    return success


# The backup runs after every cycle, but only makes an archive when the newest
# verified one is this old. Cycles start about every 2 h 47 min (47 min of
# ETLs, then a 2 h pause), so 20 h lands on one archive a day.
BACKUP_MAX_AGE_HOURS = 20
BACKUP_SCRIPT = "run_backup.py"
BACKUP_LOG = Path("logs/backup_process.log")
# The backup script ends with this line. The scheduler log only moves when a
# cycle ends, so it is what makes created / skipped / failed visible there.
BACKUP_RESULT_PREFIX = "BACKUP_RESULT "


def backup_outcome(log_path: Path, returncode: int) -> str:
    """What the backup script reported, in one line for the cycle log.

    Args:
        log_path: Where the script's output went.
        returncode: Its exit code, for when it printed no result.

    Returns:
        The outcome of the run (created, skipped or failed) with its details.
    """
    result: dict = {}
    try:
        lines = [line for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if line.startswith(BACKUP_RESULT_PREFIX)]
        if lines:
            result = json.loads(lines[-1][len(BACKUP_RESULT_PREFIX) :])
    except (OSError, ValueError):
        result = {}

    status = result.get("status")
    if status == "skipped":
        return f"skipped: {result.get('reason', '')}"
    if status == "created":
        return f"created {result.get('archive')} ({result.get('size_mib')} MiB, {result.get('files')} files, verified)"
    if status == "failed":
        return "failed: " + "; ".join(part for part in [result.get("reason"), *result.get("errors", [])] if part)
    return f"exit code {returncode}, no result line"


def run_backup(log_path: Path | None = None) -> bool | None:
    """Back up ``data/`` and ``logs/`` after the cycle; ``None`` when there is no script to run.

    T-106: the script runs after every cycle and decides by itself whether an
    archive is due (``--max-age-hours``), so the cadence lives in one place.
    The scheduler log only moves when a cycle ends: its outcome is repeated
    here, or a backup that had stopped running would go unnoticed again.

    Args:
        log_path: Where the script's output goes (default ``logs/backup_process.log``).

    Returns:
        True when an archive was created or the run was skipped, False when
        it failed, None when the script is not there.
    """
    if not os.path.exists(BACKUP_SCRIPT):
        print(f"[{datetime.now()}] Backup script {BACKUP_SCRIPT} not found: no backup this cycle.")
        return None
    print(f"[{datetime.now()}] Running backup (a new archive only when the newest verified one is {BACKUP_MAX_AGE_HOURS} h old)...")
    log_path = BACKUP_LOG if log_path is None else log_path
    cmd = ["uv", "run", "python", BACKUP_SCRIPT, "--max-age-hours", str(BACKUP_MAX_AGE_HOURS)]
    with open(log_path, "w", encoding="utf-8") as f:
        result = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT)

    outcome = backup_outcome(log_path, result.returncode)
    if result.returncode == 0:
        print(f"[{datetime.now()}] Backup {outcome}.")
        return True
    print(f"[{datetime.now()}] Backup {outcome}. Check logs/backup_process.log.")
    return False


def main():
    parser = argparse.ArgumentParser(description="Run ETL scripts using a thread pool.")
    parser.add_argument("--workers", type=int, default=5, help="Maximum number of concurrent ETL processes to run.")
    parser.add_argument("--exclude", action="append", default=[], help="ETL script name to skip (repeatable). Matches basename or full path substring.")
    args = parser.parse_args()

    os.makedirs("logs", exist_ok=True)

    print(f"Starting ETL Orchestrator with {args.workers} workers at {datetime.now()}")
    print(f"Found {len(ETL_SCRIPTS)} ETL scripts to run, plus the data-freshness watcher after the pool.")

    start_time = time.time()
    cycle_started = utc_now()  # the run summaries stamp their end in UTC
    success_count = 0
    fail_count = 0

    excluded = []
    scripts = []
    results = []  # the (success, path, duration) that run_script returns for each script of the cycle, for the report of the error lines
    for script in ETL_SCRIPTS:
        if _is_excluded(script, args.exclude):
            excluded.append(script)
            continue
        scripts.append(script)
    if excluded:
        print(f"Excluded {len(excluded)} script(s) via --exclude:")
        for s in excluded:
            print(f"  SKIP: {s}")

    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(run_script, script): script for script in scripts}

        for future in as_completed(futures):
            success, script_path, duration = future.result()
            results.append((success, script_path, duration))
            if success:
                success_count += 1
            else:
                fail_count += 1

    # T-214: the runs without records that have not reached the streak that fails them are said
    # here, so a source going quiet is read in this log from its first cycle and not from the third.
    report_empty_runs(cycle_started)

    # The watcher counts in the summary: "Successful: N" is every script of the
    # cycle, not only the ones that ran in the pool.
    freshness_ok = run_freshness_watcher(args.exclude)
    if freshness_ok is not None:
        results.append((freshness_ok, FRESHNESS_SCRIPT, 0.0))
        if freshness_ok:
            success_count += 1
        else:
            fail_count += 1

    # T-397 (3): the runs that ended well and logged ERROR lines are named for the reader of this log. It is no
    # failure, and the summary counts exit codes. The watcher's run is read with the others: its log holds one
    # cycle too, and this is the first point where it has run.
    report_error_lines(results)

    total_duration = time.time() - start_time
    print("\n" + "=" * 50)
    print(f"ETL Workflow finished in {total_duration:.1f}s.")
    print(f"Successful: {success_count} | Failed: {fail_count}")
    print("=" * 50)

    # T-055: prune old timestamped JSON snapshots (keep newest 30 per prefix).
    # Runs AFTER the pool so every ETL has finished writing; *_latest.json /
    # watchers / state files are never touched by design.
    retention_script = "src/utils/snapshot_retention.py"
    if os.path.exists(retention_script):
        print(f"[{datetime.now()}] Pruning old data snapshots (keep-last 30)...")
        cmd = ["uv", "run", "python", "-m", "src.utils.snapshot_retention", "--keep-last", "30", "--apply"]
        with open("logs/snapshot_retention.log", "w", encoding="utf-8") as f:
            result = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT)
        if result.returncode == 0:
            print(f"[{datetime.now()}] Snapshot retention completed successfully.")
        else:
            print(f"[{datetime.now()}] Snapshot retention failed. Check logs/snapshot_retention.log.")

    run_backup()


if __name__ == "__main__":
    main()
