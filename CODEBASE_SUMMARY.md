# Watchtower (MEGALITH) — Codebase Map

Snapshot of the repository on 2026-11-26; the counts of the ETL family, the cycle, the tests and the routes were re-measured on 2026-12-06 (after PR #129, with the ETL of T-405 on top), the rest date from that day. It maps what exists today: where each layer lives, how it is started, tested and deployed, and which conventions the code follows. `AGENTS.md` is the source of truth for commands and conventions.

## What the platform is

Watchtower collects data from public web sources, normalizes it into JSON files under `data/`, and serves those files through a dashboard and a read-only HTTP API. Python 3.11.5 or later is required, the containers run Python 3.11, and dependencies are managed with `uv`.

| Layer | Package | Role |
| :-- | :-- | :-- |
| ETL | `src/etl/` | Scrapes or downloads a source, validates and deduplicates, writes JSON |
| Watchers | `src/watchers/` | Polls a page, keeps the last seen value, records an event when it changes |
| Dashboard | `src/web/dashboard/` | Dash application with one component per tab |
| API | `src/api/` | FastAPI service that reads the same JSON files |

## Source map

| Path | Contents |
| :-- | :-- |
| `src/etl/` | 26 domain packages; 123 of their scripts are in the ETL cycle. Shared modules: `base.py` (`BaseETL`), `circuit_breaker.py`, `proxy_manager.py` |
| `src/models/` | 23 Pydantic modules; the bases (`TimestampedModel`, `StatusModel`, `ErrorModel`, `PaginatedResponse`) are in `base.py` |
| `src/watchers/` | `base_watcher.py` (`BaseWatcher`), four watchers, the `run_watcher.py` runner |
| `src/web/dashboard/` | `app.py` (layout and tab registry), `components/` (22 tab modules and shared helpers), `assets/` (CSS and JS) |
| `src/api/` | `main.py` (app, CORS, health), `routers.py`, `public.py`, `search.py`, `models.py`, `export_openapi.py` |
| `src/config/` | `settings.py` (`Settings`, `get_settings()`), `models.py` (per-component config classes) |
| `src/repositories/` | Cached file access for seven dashboard components; see `docs/REPOSITORY_PATTERN.md` |
| `src/services/` | `data_loader.py` (reads for the dashboard and the API), `content_search.py`, `watcher_events.py` |
| `src/alerts/` | `rules_store.py`, used by the notifications tab, three ETLs and the freshness watcher |
| `src/intelligence/` | LLM client and `enrichment.py`, used by `BaseETL` when `enable_enrichment` is on |
| `src/data_quality/` | `deduplication.py` (`DeduplicationEngine`), used by `BaseETL` |
| `src/exceptions/` | `WatchtowerError` and the ETL, scraping and watcher errors |
| `src/utils/` | `file_system.py` (`get_project_root()`), logging, retry, snapshot retention, backup helpers |
| `src/constants/` | `etl.py`, constants shared by many ETLs |
| `src/miners/` | `crypto_sentiment_miner.py` (out of the ETL cycle since PR #107; no reader — board T-373); the vendored `udemy-universal/` subproject was removed on 2026-12-02 |
| `src/launcher/` | The launcher (`uv run python src/launcher/cli.py`) and its health monitor; used by the files in `services/`. Its ETL step imports `ETL_SCRIPTS` from `run_all_etl_orchestrator.py` at each cycle |

## Entry points

| Command | What it does |
| :-- | :-- |
| `uv run python run_watchtower_dashboard.py` | Starts the dashboard on port 7780. The port comes from `WATCHTOWER_DASHBOARD_PORT`; there are no command-line flags |
| `uv run uvicorn src.api.main:app --port 45714` | Starts the API: 21 GET routes, 20 under `/api/v1` plus `/health` |
| `./run_all_etl.sh` | Runs `run_all_etl_orchestrator.py --workers 5` |
| `uv run python src/watchers/run_watcher.py` | Watcher runner (`--list`, `--once`); today it can only launch `ms_applied_skills` |
| `uv run python src/launcher/cli.py dev` | Starts the launcher on a developer machine: the dashboard and the ETL cycle (`ETL_SCRIPTS`, five at a time) in one process tree. Also `prod`, `etl`, `dashboard`, `podman-prod`, `podman-stop`, `service`, `status` |
| `uv run --with paramiko python deployment/deploy.py` | Deploys to the Unraid server |

The orchestrator runs the 124 entries of `ETL_SCRIPTS` (123 ETLs, 1 watcher), each as `uv run python <script>` in a pool of 5 workers, with one log per script under `logs/`. After the pool it runs `src/watchers/data_freshness_watcher.py` on its own, then `src/utils/snapshot_retention.py`, then `run_backup.py` — a verified archive of `data/` and `logs/` in `backups/`, made only when the newest one is more than 20 hours old.

## Contracts to build on

- **ETL**: subclass `BaseETL[I, O]` and implement `extract()`, `transform()` and `load()`. `run()` is the template method and returns `ETLMetrics`. The base class brings the circuit breaker, proxy rotation, tenacity retries, checkpointing, deduplication and optional LLM enrichment. 35 of the 123 ETL scripts in the cycle use it (25 directly, 2 through `SimpleETL`, 8 through the `PortalAidETL` base of the public-aid portals); the other 88 are plain scripts.
- **Watcher**: subclass `BaseWatcher` and implement `extract_value(html_content)` and `has_changed(old_value, new_value)`. State is written to `data/watchers/<name>/state.json` and events to `data/watchers/<name>/events/`. `MSAppliedSkillsWatcher`, `CoursesWatcher` and `DataFreshnessWatcher` are entries of the ETL cycle, and `ArxivWatcher` is a component of the ArXiv ETL.
- **Dashboard tab**: one module under `components/` exposing a `render_*_tab()` function, registered in `_TAB_RENDERERS` in `app.py`; only the active tab is rendered. Callbacks follow the Single Callback Pattern: one callback per output component, with `prevent_initial_call=True`. 21 tabs are registered, out of 22 tab modules: the tab of `shortcuts_tab.py` is hidden, but `app.py` still calls `register_shortcuts_callbacks`.
- **API**: three routers (`router`, `public_router`, `search_router`) mounted under `/api/v1`. GET only, with Pydantic response models.
- **Settings**: `get_settings()` returns a cached pydantic-settings `Settings` that reads `.env` and `.env.local`. Nested variables are written `WATCHTOWER_<COMPONENT>__<SETTING>`.
- **Output**: ETLs write `data/<component>/`; `BaseETL` also updates `data/metrics/etl_runs_latest.json`. `data/` is gitignored.

## Testing

- 291 test files under `Tests/`, 106 of them in `Tests/unit/` (2026-12-06). The rest sit beside it, grouped by layer (`etl`, `api`, `dashboard`, `models`, `alerts`, `data_quality`, `web`) and by kind (`e2e`, `integration`, `performance`), plus one file at the root of `Tests/`.
- `uv run pytest` runs everything; `uv run pytest --cov=src --cov-report=html` adds coverage.
- The only registered markers are `e2e` and `slow`, and `--strict-markers` is on, so any other marker fails.
- Unit tests must not call real services: use fixtures and stubs.

## Deployment

- **Production (Unraid)**: `deployment/deploy.py` archives the paths in its `INCLUDE_PATHS` (`src`, `deployment`, `config` and the project files; `Tests/` does not travel: the image installs no pytest), uploads the archive over SSH, builds `deployment/Dockerfile` on the server (`--pull`, without the `dev` group) and replaces the container. If the new container does not pass its health check, the previous image is restored. `deployment/rehearse.py` builds the same archive under the tag `watchtower:candidate` and boots disposable containers (the API over production data read-only, then an empty one that imports every module and runs three real ETLs) without touching the running one; run it before a deploy that changes the image. `.env` and `secrets/` are not part of the archive. The API keys reach the container only through the allowlist `CONTAINER_ENV_KEYS` in `deploy.py`: the ones set in `.env` are written to an owner-only file on the server and passed with `docker run --env-file`; nothing else from `.env` travels.
- **Inside the container**: `deployment/supervisord.conf` runs three programs: `dashboard`, `api` and `etl_scheduler`. The scheduler runs the whole ETL cycle when it starts and then every `WATCHTOWER_ETL_INTERVAL` seconds (2 hours by default), and restarts the API after each cycle. The host publishes the dashboard on 7777 and the API on 45714; the `data`, `logs` and `backups` volumes are mounted.
- **Local Docker**: `docker-compose.yml` builds `deployment/Dockerfile` from the checkout, the one recipe; `.dockerignore` keeps the context to `INCLUDE_PATHS`, so `.env` and `secrets/` never enter the image. Same ports (7777 → 7780, 45714) and volumes (`data`, `logs`, `backups`) as `deploy.py`, but the whole `.env` reaches the container through `env_file`, not only `CONTAINER_ENV_KEYS`. `Tests/unit/test_docker_context.py` ties both files to `deploy.py`.
- **CI**: on every push to `main` and on pull requests, the `CI` workflow runs `uv sync`, `ruff check`, `ruff format --check`, a bytecode compile of the shipped code and `uv run pytest Tests/`. The `Docker Build` workflow builds the image from the deploy archive and checks `/health`.

## Conventions

- **Ruff only**: `uv run ruff check .` and `uv run ruff format .`. Line length 210, double quotes, rules `E`, `F`, `W`, `I`, `UP`, `C4`, `B`, `RUF` and `SIM`. `Tests/` is excluded. Docstrings follow the Google convention, but the `D` rules are not enabled.
- **mypy is advisory**: `uv run mypy src` runs on the `manual` pre-commit stage and does not block commits.
- **Pre-commit is mandatory**: `uv run pre-commit install --hook-type pre-commit --hook-type pre-push`. The commit stage runs the basic `pre-commit-hooks`, ruff, codespell, shellcheck and detect-secrets; the push stage runs the tests.
- **Pydantic models** for everything an ETL or the API outputs.
- **Paths**: resolve them with `get_project_root()`; no absolute paths.
- **License**: `pyproject.toml` declares MIT. The repository has no `LICENSE` file.

## Deliberately gone

These were removed on purpose and are not in the code: the ETL factory, the dependency-injection container, the scraping strategies and the alert engine (September 2026 cleanup), and the Streamlit dashboard (removed earlier). The design notes for the first three are in `docs/archive/` with an "Archived" first line: `ETL_FACTORY_PATTERN.md`, `DEPENDENCY_INJECTION.md` and `SCRAPING_STRATEGY_PATTERN.md`. `src/alerts/rules_store.py` is the only part left of the alerts package.
