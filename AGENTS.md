# AGENTS.md — Watchtower (MEGALITH)

Workspace instructions for ZCode agents working in this repository. They apply
in addition to the user-scope instructions in `~/.zcode/AGENTS.md`; where they
conflict, this file wins for this project. It is the single source of truth for
conventions here: `CLAUDE.md`, `GEMINI.md` and `.cursorrules` only point back.

Watchtower is a data-intelligence platform in three layers — **ETL → Watchers
→ Dashboard** — plus a FastAPI. Python 3.13 in the image, in CI and in
production (3.11.5 is still the floor, which a second CI job runs), managed
with **uv**. Data is JSON under `data/`, which is gitignored.

**The repository is public.** Never write a LAN address, a private hostname or
a credential into a tracked file, a commit message, a PR or an issue; use a
placeholder such as `<host>`.

## Start of session

A SessionStart hook (`.zcode/hooks/session_context.py`, wired in
`.zcode/config.json`) injects a `<repo-state>` digest: branch and distance to
`origin/main`, whether the git hooks are installed, the task marked
`in-progress` on the board, and entries of `docs/FEEDBACK.md` not triaged yet.
Act on it:

1. Hooks missing: run
   `uv run pre-commit install --hook-type pre-commit --hook-type pre-push`.
   A fresh clone has none, and then nothing gates a commit or a push.
2. Read `docs/TASK_BOARD.md` before planning work. One task is `in-progress`
   at a time. Triage untriaged feedback into the board.

To see the digest mid-session:
`uv run --no-project python .zcode/hooks/session_context.py .`

## Tooling & commands

ALWAYS run Python through **uv** so the locked environment is used.

| Task | Command |
| :--- | :--- |
| Install | `uv sync` (includes the `dev` group) |
| Run a script | `uv run python <script>` |
| Dashboard (Dash, port **7780**) | `uv run python run_watchtower_dashboard.py` |
| API (FastAPI, port **45714**) | `uv run uvicorn src.api.main:app --port 45714` |
| All ETLs | `./run_all_etl.sh` → `run_all_etl_orchestrator.py --workers 5` |
| Tests | `uv run pytest` |
| Coverage | `uv run pytest --cov=src --cov-report=html` |
| Lint | `uv run ruff check .` |
| Format | `uv run ruff format .` |
| Type check (advisory) | `uv run mypy src` |
| All hooks | `uv run pre-commit run --all-files` |
| Deploy (Unraid) | `uv run --with paramiko python deployment/deploy.py` |
| Rehearse the image (Unraid) | `uv run --with paramiko python deployment/rehearse.py` |
| The production container on this machine | `docker compose up -d --build` (dashboard on **7777**) |

## Code style

- **Ruff** is the only linter and formatter (`[tool.ruff]` in `pyproject.toml`):
  line length **210**, double quotes, 4-space indent. `Tests/` is excluded from
  ruff. Do not reintroduce black or flake8.
- Docstrings are Google-style by convention; the `D` rules are not enabled yet.
- Type hints for **Python 3.11+**, modern syntax (`list[...]`, `X | None`).
- **Logging:** a module takes its own logger one way: `logger = get_logger(__name__)` from `src/utils/logging`, at module level. That holds for an imported module only: the orchestrator runs each script of the cycle by its own path, where `__name__` is `__main__`, so such a script names its logger explicitly (`get_logger("src.etl.<package>.<module>")`; a script at the root or under `scripts/` names its path from the root, as `run_backup` does) and sends no record through the root logger (`Tests/unit/test_etl_logger_names.py` fails both, and reads every `.py` of the tree outside `Tests`; T-388, T-497). A logger that a class builds for each of its instances names the path of the module of its class first, then what tells one instance from another — its name, or the class where it has none (`get_logger(f"{type(self).__module__}.{name}")`; `Tests/unit/test_instance_logger_names.py`; T-497). The first `get_logger` call in a process configures the root logger (level, stdout, rotating `logs/watchtower.log`), and a plain `logging.getLogger(...)` never does: without a `get_logger` call earlier in the process the records go to stderr alone and never to the file. `logging.getLogger(...)` is for loggers a module does not own and only tunes, such as the root logger or a library's (`urllib3`).
- **Stamps:** every stamp written into `data/` is UTC and names its zone
  (`utc_stamp()` writes, `read_stamp()` reads, in `src/utils/datetime_utils.py`),
  and every reader accepts one with a zone and one without. The fields of the
  models are typed `Stamp`. `Tests/unit/test_stamp_writers.py` reads every module
  of `src` outside `etl/news` and fails on a stamp that names no zone; a line that
  stays goes into `ALLOWED` of `Tests/unit/stamp_writers_allowed_etl.py` or
  `stamp_writers_allowed_platform.py`, with its reason. One module at a time:
  `-k "<a word of its path>"`. `Tests/unit/test_stamp_readers.py` reads every
  module of `src` but the time helpers for a date read by hand (`fromisoformat`,
  `strptime`, `timestamp`, and `fromtimestamp` when the call gives no zone): a
  stamp of ours is read through `read_stamp()`
  (`in_utc(read_stamp(text))` next to an aware clock), and a line that stays goes
  into `ALLOWED` of `Tests/unit/stamp_readers_allowed.py` with a reason that
  starts with `SOURCE:`, `OURS:` or `UNREAD:`. The `UNREAD` entries are reader
  lines of the ETL packages that nobody has read yet: `UNREAD_CEILING` in
  `stamp_readers_support.py` is their number, and a wave that reads a package
  lowers it. A date of a source that ends in a zone name (`GMT`, `CET`) is
  read through `zone_name_as_offset()` first, in the same module, and never
  with `%Z`, which knows the zone of the machine alone and drops the zone:
  `Tests/unit/test_zone_names.py` fails on a string of `src` that holds it
  (T-482).
- Resolve paths with `src.utils.file_system.get_project_root()` — never hardcode
  absolute paths.
- Dependencies: runtime in `[project.dependencies]`, dev tools in
  `[dependency-groups].dev`; then `uv lock` and `uv sync`.
  `Tests/unit/test_declared_dependencies.py` fails when `src` imports a
  third-party module that the runtime dependencies of `uv.lock` do not bring
  (the image installs no `dev` group).
- A new data source needs **no API key** unless the user opts in. RSS feeds and
  public endpoints first.

## Architecture

Counts were measured on 2026-12-06, after PR #139, again on
2026-12-15, with T-512, and on 2026-12-16, with T-360 and T-407; re-check
before quoting them.

- **ETL** (`src/etl/`: 26 subpackages, its first-level folders, and 207
  modules, every `.py` file under it, `__init__.py` included). Of the
  modules, 123 are the ETL scripts of the cycle; helpers that are not
  scripts, such as `news/_feed.py` and `run_summary.py`, count as modules.
  Two styles coexist:
  - **`BaseETL[I, O]`** (`src/etl/base.py`, 34 of the 123 ETL scripts). The
    constructor requires `name`; implement `extract()`, `transform()` and
    `load()`. `run()` adds retries, checkpointing, deduplication, a circuit
    breaker and run summaries under `data/<name>/output/`. An open circuit
    breaker skips the run silently (exit code 0); any other failure raises
    `ETLError`. Let a failed request propagate out of `extract()`: caught
    there and turned into an empty list, it counts as an empty run, and only
    the third in a row fails.
  - **Plain module with `main()`** (the other 89 ETL scripts, the majority).
    Fetch, transform, write JSON, with the path helpers in
    `src/utils/file_system.py`. Example: `src/etl/news/news_get_changelog.py`.
  - Both styles run in production only when listed in `ETL_SCRIPTS` in
    `run_all_etl_orchestrator.py` (124 entries: 123 ETLs and
    1 watcher; 5 workers). The data-freshness watcher runs on its own after
    the pool, so a cycle is 125 scripts. The launcher (`src/launcher/`) reads
    the same list at every cycle.
- **Data models** (`src/models/`, 20 modules besides its `__init__.py`):
  Pydantic, built on the bases
  `TimestampedModel`, `StatusModel`, `ErrorModel`, `PaginatedResponse`.
  Nothing forces an ETL to use them (the base class validates nothing:
  `BaseETL.validate_data()` went on 2026-12-02, only its test called it),
  so an ETL that uses a model builds the instances itself; keep to it.
- **Watchers** (`src/watchers/`, 3 subclasses of `BaseWatcher`): implement
  `extract_value()` and `has_changed()`; state lives in
  `data/watchers/<name>/`.
- **Dashboard** (`src/web/dashboard/`): Dash + Bootstrap, 21 registered tabs
  (22 tab modules) in `components/`. **Use the Single Callback Pattern** — one
  callback per output component, `prevent_initial_call=True` — to avoid
  callback conflicts. The layout function draws a tab's first page itself;
  the only callbacks that fire on load are the six that draw a tab
  (`render_active_tab` in `app.py` and the subtab dispatcher of Courses,
  Feeds, Knowledge Garden, Scavenging and Skills & MCPs, each with one
  `active_tab` Input), and `Tests/unit/test_initial_calls.py` fails any
  other (T-330).
  Components must look premium and stay minimalist and responsive. Seven tabs
  load their data through `BaseRepository` subclasses (`src/repositories/`,
  documented in `docs/REPOSITORY_PATTERN.md`).
- **API** (`src/api/`): FastAPI, 21 GET endpoints: 20 under `/api/v1` and
  `/health`.
- **Config**: `src/config/settings.py`, Pydantic Settings, env-driven as
  `WATCHTOWER_<COMPONENT>__<SETTING>`. Get it via the `@lru_cache`d
  `get_settings()`.

## Data storage layout

`data/` is gitignored, historical and **never clobbered or committed**. There
is no single layout: most scripts write one file per source, `BaseETL` runs
add per-run output. JSON only: no module of `src/etl` writes a CSV copy of
its data, which had no reader (T-379; `Tests/unit/test_etl_csv_writers.py`
fails on one).

```
data/
├── <domain>/<name>.json     # e.g. data/changelog/changelog_news.json
├── <domain>/<name>_latest.json
├── <etl_name>/output/       # BaseETL runs: run_summary_{timestamp}.json, run_summary_latest.json
├── watchers/<watcher_name>/
│   ├── state.json
│   └── events/{timestamp}_{event_type}.json
└── metrics/etl_runs_latest.json
```

Follow the sibling scripts of the subpackage you are editing. The dashboard
and the API load data **by exact path**, so a new output is invisible until a
consumer reads it: `NEWS_SOURCES_CONFIG` in `src/services/data_loader.py`,
the tab's source list, and `SOURCE_FILES` in
`src/watchers/data_freshness_watcher.py`.

## New ETL

1. Read a sibling in the target subpackage and copy its style, output path and
   file name.
2. `BaseETL` style needs `name` in the constructor and an entry point:

   ```python
   from typing import Any

   from src.etl.base import BaseETL


   class MyCustomETL(BaseETL[dict[str, Any], dict[str, Any]]):
       """One-line summary of what the pipeline extracts and where it loads."""

       def extract(self) -> list[dict[str, Any]]:
           """Fetch raw records from the source."""
           ...

       def transform(self, data: list[dict[str, Any]]) -> list[dict[str, Any]]:
           """Normalize raw records into dictionaries shaped like the model."""
           ...

       def load(self, data: list[dict[str, Any]]) -> None:
           """Persist to the path the consumer reads."""
           ...


   if __name__ == "__main__":
       MyCustomETL(name="my_custom_etl").run()
   ```

3. Add the script to `ETL_SCRIPTS` in `run_all_etl_orchestrator.py`. An
   unlisted script never runs in production and its data goes stale (the
   launcher imports the list at run time, so it follows).
4. Wire a consumer (see "Data storage layout") and the freshness watcher, in
   the same change as step 3: a registered script whose output nothing reads
   is an invisible source (that is why `linkedin_learning_etl.py` stayed out
   of the cycle until T-124 wired its consumer).
5. Add a test under `Tests/etl/`.

**Fail loudly.** A failed request propagates; a run that reads nothing
ends non-zero and keeps the previous file; an aggregator fails only when
nothing at all could be read; a legitimately empty answer keeps exit 0.
Never catch a request error and return an empty list: the orchestrator
prints `SUCCESS` and the source goes stale unseen. Test the refusal too (a
failed request ends non-zero and writes nothing).

**Read the file of the run before whole.** A run that merges what it reads
into the file of the run before, or keeps from that file what the source
does not give again (a first sighting, a record no longer listed, the rows
of a registry that gave none), reads it through `read_previous()`
(`src/etl/previous_file.py`): a file that is there and cannot be read whole
ends the run with `ETLError` before anything is asked or written. Never
answer an empty value from a handler around that reading: the run writes
the file again from what it read alone, and what only the file held is
lost, with `SUCCESS`. A cache, which the source gives again, is not read
through it. `Tests/unit/test_previous_file_readers.py` walks `src/etl` and
`src/watchers` and fails on a reader that still takes a file as empty and
is not on its list with its reason, and on a row whose reader is gone;
`Tests/etl/test_unreadable_previous_file.py` holds a table with every
strict reader and each way a file cannot be read — add a row for a new one.

The `etl-pipeline` skill has the full procedure.

## New dashboard tab

A tab is a module in `src/web/dashboard/components/` with a `render_<x>_tab()`
layout function and a `register_<x>_callbacks(app)` function:

```python
import dash_bootstrap_components as dbc
from dash import Dash, Input, Output, dcc, html


def render_my_tab():
    """Return the Dash layout for this tab."""
    return dbc.Container(
        [
            html.H3("My Tab"),
            dcc.Input(id="my-input", placeholder="Filter...", debounce=True),
            html.Div(id="my-content"),
        ]
    )


def register_my_callbacks(app: Dash):
    """Register this tab's callbacks on the Dash app."""

    @app.callback(
        Output("my-content", "children"),
        Input("my-input", "value"),
        prevent_initial_call=True,
    )
    def update_content(value: str | None) -> str:
        """Show what the user typed."""
        return f"Updated: {value or ''}"
```

Wiring it takes four more edits, all in `src/web/dashboard/app.py` except the
last:

1. A `dbc.Tab(label=..., tab_id="tab-my-tab")` in the nav `dbc.Tabs`.
2. The same id in `_TAB_RENDERERS` (tabs are rendered lazily from it).
3. A `register_my_callbacks(app)` call next to the other registrations.
4. A row in `RENDERERS` in `Tests/unit/test_tab_render.py`.

Read data with `get_data_path(...)` from `src/web/dashboard/utils.py`. The
`dashboard-tab` skill has the full procedure.

## Testing

- Tests live in `Tests/`, named `test_*.py`, grouped by area (`unit/`, `etl/`,
  `api/`, `dashboard/`, `e2e/`, ...). `--strict-markers` is on and only `e2e`
  and `slow` are registered. The hook `check-test-names` fails a module under
  `Tests/` that holds tests under another name and a `test_*.py` outside
  `Tests/`: pytest never collects either.
- Unit tests never hit real external services: fixtures and stubs only.
- A test that runs a coroutine calls `run_coroutine()` from `Tests/conftest`,
  never `asyncio.run()`: the browser specs keep Playwright's sync client alive
  for the session and leave asyncio's "running loop" marker set, so a plain
  `asyncio.run()` passes alone and fails in the whole suite (T-321). When the
  code under test calls `asyncio.run()` itself, redirect it with
  `monkeypatch.setattr(asyncio, "run", run_coroutine)`.
- The project's logging is configured once in `pytest_configure`, before
  any test runs: the first `get_logger()` of a process clears the handlers
  of the root logger, and inside a test that clear dropped the handler
  `caplog` had just put there — that test captured nothing and passed in
  its file but failed alone (T-463). Never let a test be the first.
- Python 3.13 runs in the image, in CI's main job and on the developer's
  machine (T-515); CI's second job runs the floor, 3.11, and a machine may
  sit in another zone. The date code of the standard library differs between
  the two: `datetime.combine()` keeps the `fold` on 3.13 and drops it on a
  subclass on 3.11 (T-466 cost two red CIs with the suite green at home).
  Before a push, run under 3.11 and under `TZ=UTC0` every test that leans on
  that code:
  `TZ=UTC0 uv run --no-project --python 3.11 --with pytest --with tzdata python -m pytest <file>`
  (add with `--with` what the file imports beyond the standard library).
- A change to what a module says or does runs, before the push, every
  test that reads that module, not only the files written with the
  change: a test of an earlier wave can hold the old behaviour on purpose
  (eighteen cases of the goldigging log types failed only on the tree where
  PR 161 and PR 162 met, each green on its own branch).
- Two guards fail when a shared list gets out of date:
  `Tests/unit/test_tab_render.py` (tab renderers) and
  `Tests/unit/test_deploy.py` (what the container ships).

## Commit & workflow

- Branch off `main` before committing; commit and push only when asked.
- Conventional Commits: `feat:`, `fix:`, `docs:`, `test:`, `refactor:`,
  `perf:`, `style:`, `build:`, `ci:`, `chore:` and `revert:`; `deps:`,
  `quality:` and `infra:` are in the history and are not used again
  (`docs/CONTRIBUTING.md` says what replaces each). Subject ≤50 chars,
  imperative; small, focused commits; branches `feat/`, `fix/`, `chore/`,
  `docs/` + kebab-case.
- pre-commit (`.pre-commit-config.yaml`) runs on every commit: Ruff, codespell,
  detect-secrets, shellcheck, file hygiene hooks and `check-test-names`
  (`scripts/check_test_names.py`, stdlib only). The pre-push hook runs the
  full pytest suite in two sequential halves (`scripts/pre_push_tests.py`: the
  half without browsers peaks at about 5 GB, one process of the whole suite at
  7–8 GB; about 5 minutes on a laptop, 1 in CI) when the push touches code —
  `src/`, `Tests/`, `deployment/`, the root scripts, `pyproject.toml` or
  `uv.lock`; a docs-only push skips it. Over SSH, GitHub can close
  the idle session before the hook ends, and the push then fails after a green
  run: set it once per clone with
  `git config --local core.sshCommand "ssh -o ServerAliveInterval=30"`, or
  push over HTTPS. Never bypass the hook.
- mypy is a manual stage (`uv run pre-commit run --hook-stage manual mypy`)
  and does not block commits, but `uv run mypy src` is clean today. Keep it
  clean.
- Never commit secrets. `.secrets.baseline` is the detect-secrets allowlist;
  real credentials come from env vars or `.env` (gitignored). When
  detect-secrets flags a line that is not a secret, change the line first (the
  name in lower case, `Apartamentos` instead of `APARTAMENTOS`); only if the
  text cannot change, end it with `# pragma: allowlist secret` and say what it
  is. Never widen the hook: its options skip whole lines by pattern, whole
  files, whole secrets or a whole detector.

## Working with this repo (agent good practices)

Non-obvious rules that keep work correct and reviewable:

- **Verify before claiming done.** Run the actual commands and paste the
  output — never assert success without evidence. Before handing over:
  `uv run ruff check .`, `uv run ruff format --check .`, `uv run pytest` and
  `uv run pre-commit run --all-files`. If a step was skipped, say so. See
  `superpowers:verification-before-completion`.
- **Never `cat .env`.** It holds live credentials. List key names with
  `grep -oE '^[A-Z_][A-Z0-9_]*=' .env`.
- **Agents working in parallel** get disjoint file scopes. Never `git stash`,
  `git restore`, `git checkout` or `git reset` outside your own files: another
  agent's uncommitted work lives in the same tree.
- **Commit between test runs.** pre-commit takes the unstaged changes out
  of the worktree while its hooks run and puts them back at the end: a
  test run that reads the same worktree during a commit sees, for a few
  seconds, the tree as it was committed and fails on work that is there.
  Let the run end, then commit; never commit from a second shell of a
  worktree while a run is in flight.
- **Worktrees** have no `.venv` (the first `uv run` syncs one) and no `.env`.
  If `git status` shows many modified files right after a checkout, check
  `git diff --ignore-cr-at-eol --stat` before believing it.
- **Task tracking:** `docs/TASK_BOARD.md` holds open work, one task
  `in-progress` at a time; `docs/TASK_BOARD_ARCHIVE.md` the closed tasks;
  `docs/ROADMAP.md` the horizons; `docs/FEEDBACK.md` the feedback notebook.
  Use the `task-board` skill and record work there as you go.

## Signals in the user's prompts

Phrases the user uses to raise or lower the bar:

- "I'll tip you…", "bet you can't…": maximum depth, and prove that it works.
- "Take a deep breath…": work through the problem step by step before coding.
- "Important to my career…": safety first. Check for destructive side effects
  and warn about risks before acting.
- "Rate your confidence…": answer with a probability. Below 0.9, list the
  risks and the alternatives.

## Deploys

- `uv run --with paramiko python deployment/deploy.py` ships to the Unraid
  server. The `unraid-deploy` skill has the procedure and the recovery steps.
- The deploy packs the **working tree**, uncommitted changes included. Deploy
  from a clean tree on the branch you mean. Text files are normalized to LF
  as the archive is packed, so the bytes on the server match the commit even
  on a checkout with `core.autocrlf=true`.
- `deployment/Dockerfile` is the one image recipe: `deploy.py`, CI, the
  rehearsal and `docker-compose.yml` (the container on a developer's machine)
  all build it. `.dockerignore` keeps the compose context to `INCLUDE_PATHS`,
  and `Tests/unit/test_docker_context.py` checks both.
- `deploy.py` uploads an archive of `INCLUDE_PATHS`, builds
  `deployment/Dockerfile` on the server (`--pull`, and without the `dev`
  group; about a minute, eight when the base image has moved — the deploy
  skill's Timing section says how to know beforehand), swaps the container and waits for its health check. On failure it rolls back to the image tagged
  `watchtower:previous` and exits non-zero. A script the container must run,
  or a repo-root file the code reads by name (`changelog.json`), belongs in
  `INCLUDE_PATHS`; `Tests/unit/test_deploy.py` enforces it.
- API keys reach the container only through the allowlist `CONTAINER_ENV_KEYS`
  in `deploy.py`. The names on it that are set in `.env` (or the shell) are
  written to an owner-only file on the server and passed with
  `docker run --env-file`; nothing else travels, and `UNRAID_*` is not on the
  list. A new key needs its name there and in `.env.example`, and
  `Tests/unit/test_deploy.py` fails on a variable the ETLs read that is not
  forwarded.
- When `deployment/Dockerfile`, `pyproject.toml` or `uv.lock` change, rehearse
  first: `uv run --with paramiko python deployment/rehearse.py` builds the
  archive on the server under the tag `watchtower:candidate` and boots
  disposable containers — the API over production data read-only, then an
  empty one that imports every module of `src` and runs three real ETLs. Its
  last line is `REHEARSAL OK` or `REHEARSAL FAILED: …`, and it never touches the
  running container. CI builds the same image on its own runner and boots
  only the API; three image defects showed up only on the server.
- Every deploy or container restart starts a **full ETL cycle** (125 scripts,
  5 workers) before the scheduler settles into its 2-hour rhythm. Do not
  restart casually, and deploy between cycles: one takes about 15–17 minutes
  (21 on the day the daily YouTube themes are due), and up to 46 the first
  after a deploy that changes the YouTube groups (the five groups fetch every
  theme while their state files are new); the next starts 2 hours after it
  ends.
- Exit 0 means the API answered `/health`. The health gate never opens the
  dashboard. The dashboard has one page, at `/`: since T-348 any other path
  answers 404, where every path used to answer 200 with the dashboard. Read
  the API against the container or its own hostname, and check a deployed
  feature in the browser before calling it done.
- Production `data/` lives in a Docker volume; a deploy never touches it.
  After each cycle `run_backup.py` makes a verified archive of `data/` and
  `logs/` — at most one a day — in the `backups` volume next to it, and
  keeps 7. Same disk as the data: there is no off-site copy. The
  `unraid-deploy` skill says how to check it and how to restore.

## Skills and reference docs

- Skills in `.agents/skills/`: `etl-pipeline`, `dashboard-tab`,
  `unraid-deploy`, `task-board`. Invoke the one that matches the task.
- Agents in `.zcode/agents/`: `watchtower-dev` (ETLs, repositories,
  dashboard tabs), `watchtower-deployer` (production, the only role that
  touches it) and `watchtower-board` (the task documents). Each loads its
  skill before planning. A skill's `scripts/` hold the helpers its text
  runs by path; its `references/`, the long form of a topic.
- `CODEBASE_SUMMARY.md` — map of the codebase as it is today.
- `README.md`, `docs/QUICKSTART.md`, `docs/CONTRIBUTING.md`, `docs/INDEX.md`.
- `docs/archive/` — historical material kept for reference, not maintained.
  Do not follow it over this file.
