# Configuration Guide

How Watchtower reads its configuration: what exists, how to set it, and which code reads each value.

The source of truth is the code: `Settings` in `src/config/settings.py` and the component models in `src/config/models.py`. Every value and every "read by" below was taken from those files and from a search of `src/`, and the examples were run. Where this guide and the code disagree, the code wins and this guide is wrong.

## Table of Contents

- [Overview](#overview)
- [How a setting is read](#how-a-setting-is-read)
- [Application settings](#application-settings)
- [Component settings](#component-settings)
- [The .env file](#the-env-file)
- [Variables read outside Settings](#variables-read-outside-settings)
- [Using settings in code](#using-settings-in-code)
- [Testing](#testing)
- [Troubleshooting](#troubleshooting)
- [Adding a setting](#adding-a-setting)

## Overview

Watchtower configures itself with Pydantic Settings. `Settings` holds seven application values and seven component models:

```
Environment variables (WATCHTOWER_*)          .env and .env.local
                 \                             /
                  v                           v
               Settings (src/config/settings.py)
      logging   scraping   api   etl   google_drive
      spanish_public_aid   llm
                           |
                           v
         get_settings(): one instance per process
```

Every value has a default, so nothing has to be configured for a keyless run: `uv sync` and the commands of `AGENTS.md` work on a fresh clone. A `.env` file holds what someone wants to change, mostly the API keys of the sources that need one.

There is no database configuration and no dashboard configuration model: data is JSON under `data/`, and the dashboard takes its port from a variable it reads itself (see [Variables read outside Settings](#variables-read-outside-settings)).

## How a setting is read

`Settings` declares where to look in one block (`src/config/settings.py`):

```python
    class Config:
        """Pydantic configuration."""

        env_file = [".env", ".env.local"]
        env_prefix = "WATCHTOWER_"
        env_file_encoding = "utf-8"
        env_nested_delimiter = "__"
        case_sensitive = False
        extra = "ignore"  # Allow extra fields to be ignored instead of causing validation errors
```

**Names.** A variable carries the prefix and the name of the field, in upper case: `WATCHTOWER_DEBUG` for `debug`. A value inside a component model adds the name of the component and a double underscore: `WATCHTOWER_ETL__BATCH_SIZE` for `etl.batch_size`, `WATCHTOWER_API__NEWS_API_KEY` for `api.news_api_key`.

**Precedence**, highest first:

1. A keyword argument to `Settings(...)`.
2. A variable of the process environment.
3. `.env.local`.
4. `.env`.
5. The default of the field.

So `.env.local` holds what one machine or one person wants on top of `.env`. Both files are looked up in the working directory, and no other `.env.*` file is read: `.env.production` is not a thing here.

**Values.**

- Names are case-insensitive (`watchtower_etl__batch_size` works). Values are not: `WATCHTOWER_ENVIRONMENT=production` and `WATCHTOWER_LOGGING__LEVEL=DEBUG` have to be written exactly.
- Booleans take `true` or `false`, numbers are converted, and lists take JSON: `WATCHTOWER_API__CORS_ORIGINS=["http://localhost:3000"]`.
- A value outside the declared range (`etl.batch_size` goes from 10 to 10000) raises `pydantic.ValidationError` the first time `get_settings()` runs, naming the field.
- A variable that matches no field is ignored without a word, whether it is a stray name or a misspelling. See [Troubleshooting](#troubleshooting).

**Paths.** `data_dir`, `logs_dir` and `logging.file_path` become absolute paths against `project_root` when they are relative. `project_root` comes from `WATCHTOWER_PROJECT_ROOT`, or else from the first parent directory of `src/config/settings.py` that holds `pyproject.toml`, `README.md`, `.git` or `requirements.txt`, or else from the working directory.

## Application settings

The seven top-level fields of `Settings`:

| Field | Default | Variable | Read by |
| :--- | :--- | :--- | :--- |
| `app_name` | `"Watchtower"` | `WATCHTOWER_APP_NAME` | nothing yet |
| `app_version` | `"0.1.0"` | `WATCHTOWER_APP_VERSION` | nothing yet |
| `environment` | `development` (one of `development`, `testing`, `staging`, `production`) | `WATCHTOWER_ENVIRONMENT` | nothing yet |
| `debug` | `False` | `WATCHTOWER_DEBUG` | nothing yet |
| `project_root` | detected (see above) | `WATCHTOWER_PROJECT_ROOT` | `BaseETL` (`src/etl/base.py:209`) |
| `data_dir` | `"data"` | `WATCHTOWER_DATA_DIR` | the validator of `Settings` only, which makes it absolute |
| `logs_dir` | `"logs"` | `WATCHTOWER_LOGS_DIR` | the validator of `Settings` only, which makes it absolute; the standalone self-test of `src/utils/backup_utils.py` |

Loading the settings creates nothing (T-207): `data/` and `logs/` appear when something first writes into them. `BaseETL` makes its own folders under `get_project_root() / "data" / <name>`, the file handler of the log makes the folder of `logging.file_path` when the first record is written (`src/utils/logging.py`, `delay=True`), and the helpers of `src/utils/file_system.py` make the parent of every file they write. Two root scripts name `logs` without reading any setting: `run_all_etl_orchestrator.py` and `run_backup.py`.

Two things the names do not say:

- `data_dir` does not move the data of an ETL. A `BaseETL` writes under `<project_root>/data/<name>/` (`src/etl/base.py:209`), and the plain-module ETLs and the dashboard locate the repository from the location of their own file: `get_project_root()` in `src/utils/file_system.py` and in `src/web/dashboard/utils.py` read no variable.
- `WATCHTOWER_PROJECT_ROOT` therefore moves every `BaseETL`, and the `data/` and `logs/` that `setup_logging` creates, but it moves no plain-module ETL and no dashboard read. The temporary-root scripts of the `etl-pipeline` and `dashboard-tab` skills redirect all three helpers; run anything that writes through them.

## Component settings

Each model lives in `src/config/models.py`. "Nothing yet" in the last column means the field is validated when `Settings` is built and then read by no code under `src/`: setting it changes nothing today.

### Logging

`settings.logging`, variables `WATCHTOWER_LOGGING__*`. All eight fields are read by `setup_logging` (`src/utils/logging.py:94-126`).

| Field | Default | Note |
| :--- | :--- | :--- |
| `level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`, in upper case |
| `format` | `%(asctime)s - %(name)s - %(levelname)s - %(message)s` | A Python log format string, used when `structured` is `False` |
| `structured` | `False` | `True` logs JSON |
| `console_enabled` | `True` | |
| `file_enabled` | `True` | The file is `watchtower.log` inside `file_path` |
| `file_path` | `"logs"` | A directory, resolved against `project_root` |
| `file_max_bytes` | `10485760` | At least 1024 |
| `file_backup_count` | `5` | From 1 to 50 |

`WATCHTOWER_LOGGING__FORMAT=json` does not turn JSON logging on: it makes the word `json` the format string, and every line reads `json`. The switch is `WATCHTOWER_LOGGING__STRUCTURED=true`.

### Scraping

`settings.scraping`, variables `WATCHTOWER_SCRAPING__*`. Only `proxies` is read (`src/etl/proxy_manager.py:23`).

| Field | Default | Range | Read by |
| :--- | :--- | :--- | :--- |
| `user_agent` | `"Watchtower/1.0 (+https://github.com/josmerod/watchtower)"` | | nothing yet |
| `timeout` | `30` | 5 to 300 seconds | nothing yet |
| `max_retries` | `3` | 0 to 10 | nothing yet |
| `retry_delay` | `5` | 1 to 60 seconds | nothing yet |
| `concurrent_limit` | `10` | 1 to 100 | nothing yet |
| `rate_limit` | `1.0` | 0.1 to 60 requests per second | nothing yet |
| `playwright_headless` | `True` | | nothing yet |
| `playwright_timeout` | `30000` | 5000 to 300000 milliseconds | nothing yet |
| `proxies` | `[]` | List of proxy URLs | `ProxyManager` |

### API

`settings.api`, variables `WATCHTOWER_API__*`.

| Field | Default | Read by |
| :--- | :--- | :--- |
| `host` | `"0.0.0.0"` | nothing yet: the command line of uvicorn decides |
| `port` | `8000` (1000 to 65535) | nothing yet: the command line of uvicorn decides |
| `reload` | `False` | nothing yet |
| `workers` | `1` (1 to 32) | nothing yet |
| `cors_origins` | `http://localhost:45714`, `http://localhost:7780` and the public dashboard's origin | `src/api/main.py:21` |
| `cors_methods` | `["GET"]` | `src/api/main.py:23` |
| `news_api_key` | `None` | `src/etl/news/news_get_newsapi.py:292`, `src/etl/expanded/newsapi_etl.py:62` |
| `stackexchange_key` | `None` | `src/etl/expanded/stackexchange_etl.py:66` |

The API is started with `uv run uvicorn src.api.main:app --port 45714` (`AGENTS.md`; the container runs it with `--host 0.0.0.0 --port 45714`, `deployment/supervisord.conf`), so `WATCHTOWER_API__HOST` and `WATCHTOWER_API__PORT` do not change where it listens.

The two keys default to `None`. Without `news_api_key`, `news_get_newsapi.py` logs a warning, skips the collection and writes empty output files (`src/etl/news/news_get_newsapi.py`, lines 293 to 297); the Stack Exchange ETL runs without its key.

### ETL

`settings.etl`, variables `WATCHTOWER_ETL__*`.

| Field | Default | Range | Read by |
| :--- | :--- | :--- | :--- |
| `batch_size` | `1000` | 10 to 10000 | `BaseETL.__init__` (`src/etl/base.py:197`), as the default batch size of a pipeline |
| `max_workers` | `4` | 1 to 32 | nothing yet: the orchestrator takes its worker count from `--workers` |
| `checkpoint_enabled` | `True` | | nothing yet: a `BaseETL` checkpoints unless its constructor is told otherwise |
| `cleanup_old_data_days` | `90` | 1 to 730 | the purge of old run artifacts in `BaseETL` (`src/etl/base.py:465`) |

`./run_all_etl.sh` runs `run_all_etl_orchestrator.py --workers 5`, which reads no settings at all.

### Google Drive

`settings.google_drive`, variables `WATCHTOWER_GOOGLE_DRIVE__*`. Both fields are read by the backup upload in `src/utils/backup_utils.py` (lines 86 to 103) and by `run_backup.py`.

| Field | Default | Note |
| :--- | :--- | :--- |
| `credentials_file` | `"client_secrets.json"` | Path to the credentials JSON, relative to `project_root` or absolute |
| `backup_folder_id` | `""` | Folder ID of the Drive folder that receives backups |

### Spanish public aid

`settings.spanish_public_aid`, variables `WATCHTOWER_SPANISH_PUBLIC_AID__*`. One field is read, `request_delay_seconds` (`src/etl/spanish_public_aid/spanish_public_aid_etl.py:94-95`); the other eighteen are kept from the former multi-source ETL and are read by nothing.

| Field | Default |
| :--- | :--- |
| `enabled_sources` | `["bdns", "gva", "dogv", "valencia", "burjassot", "labora"]` |
| `max_aids_per_source` | `100` (10 to 1000) |
| `data_quality_threshold` | `0.7` (0.0 to 1.0) |
| `update_frequency_hours` | `6` (1 to 168) |
| `enable_duplicate_detection` | `True` |
| `max_description_length` | `2000` (100 to 10000) |
| `bdns_enabled`, `gva_enabled`, `dogv_enabled`, `valencia_enabled`, `burjassot_enabled`, `labora_enabled` | `True` each |
| `request_delay_seconds` | `2.0` (0.5 to 10.0), the one field that is read |
| `max_retries_per_source` | `3` (1 to 10) |
| `auto_categorize` | `True` |
| `keyword_extraction` | `True` |
| `notify_new_aids` | `False` |
| `notify_closing_soon` | `False` |
| `closing_soon_days` | `7` (1 to 30) |

### LLM

`settings.llm`, variables `WATCHTOWER_LLM__*`. Read by `src/intelligence/llm_client.py` (line 150 onwards): `provider`, `model`, `openai_api_key` and `openai_base_url`.

| Field | Default | Note |
| :--- | :--- | :--- |
| `provider` | `mock` | One of `mock`, `openai`, `anthropic` |
| `model` | `"gpt-4o-mini"` | |
| `openai_api_key` | `None` | |
| `openai_base_url` | `None` | For a compatible API |
| `anthropic_api_key` | `None` | Nothing reads it yet |
| `temperature` | `0.0` (0.0 to 2.0) | Nothing reads it yet |
| `max_tokens` | `1000` (1 to 100000) | Nothing reads it yet |

`get_llm_client()` (`src/intelligence/llm_client.py`, lines 146 to 164) builds one client from these: `mock` gives `MockLLMClient`, which needs no key; `openai` without a key and `anthropic`, which is not implemented yet, both log a warning and fall back to the mock client.

## The .env file

```bash
# Start from the list of names the repository ships
cp .env.example .env
```

Everything in `.env.example` is optional. It mixes three kinds of names:

- Settings of this page, all prefixed `WATCHTOWER_`, validated by `Settings`.
- API keys and identifiers that ETLs read from the environment directly (`GITHUB_TOKEN`, `NVD_API_KEY`, `OPENALEX_MAILTO`, ...): these are not fields of `Settings`.
- `UNRAID_*`, read by `deployment/deploy.py` and never forwarded to the container.

Rules:

- `.env` and `.env.local` are gitignored (`.gitignore` lines 57 to 59); `.env.example` is the only env file tracked. A real key never goes into a tracked file, a commit, an issue or a pull request: the repository is public.
- `detect-secrets` runs on every commit, and `.secrets.baseline` is its allowlist.
- A new data source needs no API key unless the maintainer opts in (`AGENTS.md`): RSS feeds and public endpoints first.

**In the container**, a variable reaches the process only if its name is on `CONTAINER_ENV_KEYS` in `deployment/deploy.py` (line 87): `deploy.py` writes the names on that list that are set, to an owner-only file on the server. Of the settings on this page, the list carries `WATCHTOWER_API__NEWS_API_KEY`, `WATCHTOWER_API__STACKEXCHANGE_KEY` and `WATCHTOWER_ETL_INTERVAL`. Every other `WATCHTOWER_*` setting stays in the developer's `.env`. A new key needs its name there and in `.env.example`, and `Tests/unit/test_deploy.py` fails on a variable the ETLs read that is not forwarded. The deployment guides say the rest.

## Variables read outside Settings

Two variables decide how the repository runs, and `Settings` does not read them:

| Variable | Default | Read by | Effect |
| :--- | :--- | :--- | :--- |
| `WATCHTOWER_DASHBOARD_PORT` | `7780` | `run_watchtower_dashboard.py` (line 13) | Port of the dashboard; the host is fixed to `0.0.0.0` |
| `WATCHTOWER_ETL_INTERVAL` | `7200` | `deployment/etl_scheduler.py` (line 57) | Seconds between two ETL cycles in the container; a value that is not an integer falls back to 7200 |

Neither script loads a `.env` file, so these two work from the shell's environment only.

The optional launcher `src/launcher/main.py`, run through `src/launcher/cli.py`, reads six variables the same way: `WATCHTOWER_MODE`, `WATCHTOWER_LOG_LEVEL`, `WATCHTOWER_HOT_RELOAD`, `WATCHTOWER_NETWORK_CHECK` (the health monitor's network probe, off by default), and the two above with the same defaults (`7780` and `7200`). The container does not use it: `deployment/supervisord.conf` starts `run_watchtower_dashboard.py`, `deployment/etl_scheduler.py` and uvicorn.

## Using settings in code

```python
from src.config.settings import get_settings

settings = get_settings()  # the same instance for the whole process
print(settings.project_root)
print(settings.etl.batch_size)  # 1000 unless WATCHTOWER_ETL__BATCH_SIZE says otherwise
```

- Get settings through `get_settings()`, never by reading `WATCHTOWER_*` variables with `os.getenv`: a variable read that way skips validation, the `.env` files and the path resolution.
- `get_settings()` is cached with `functools.lru_cache`: the first call reads the environment and every later call returns that instance. Code that must see a changed environment builds `Settings()` itself, or calls `get_settings.cache_clear()` first; `Tests/unit/test_config_comprehensive.py` does the latter.
- `Settings()` read directly builds a fresh instance with the same rules.

## Testing

`Tests/unit/test_config_comprehensive.py` covers the defaults, the environment, nested access, the discovery of the project root and the resolution of paths. For a test of your own that needs other values, set the variables with `monkeypatch`, build a `Settings()` and pass `_env_file=None` so no `.env` file is read:

```python
# Tests/unit/test_my_feature.py
from src.config.settings import Settings


def test_batch_size_from_the_environment(monkeypatch, tmp_path):
    """The environment sets a nested value and the project root resolves the paths."""
    monkeypatch.setenv("WATCHTOWER_ETL__BATCH_SIZE", "200")
    monkeypatch.setenv("WATCHTOWER_PROJECT_ROOT", str(tmp_path))

    settings = Settings(_env_file=None)

    assert settings.etl.batch_size == 200
    assert settings.logs_dir == str(tmp_path / "logs")
```

`Tests/conftest.py` sends the log file of a test session to a temporary directory and fails the session if anything is left under `data/` or `logs/` of the checkout.

## Troubleshooting

### A variable has no effect

Check, in this order:

1. **The name.** Only these spellings work, and a wrong one is ignored silently:

   ```bash
   WATCHTOWER_ETL__BATCH_SIZE=200   # correct
   ETL__BATCH_SIZE=200              # no prefix
   ETL_BATCH_SIZE=200               # no prefix
   WATCHTOWER_ETL_BATCH_SIZE=200    # single underscore: a top-level field that does not exist
   WATCHTOWER_ETL__BATCHSIZE=200    # not the field's name
   ```

2. **The value.** `production`, not `prod`; `DEBUG`, not `debug`; `true` or `false` for a boolean; a JSON array for a list.
3. **The precedence.** A variable of the process environment beats both files, and `.env.local` beats `.env`.
4. **Whether something reads it.** The tables above say it; "nothing yet" means the value is accepted and unused.
5. **Whether it is a `Settings` field at all.** `WATCHTOWER_DASHBOARD_PORT` and `WATCHTOWER_ETL_INTERVAL` are read by two scripts with `os.getenv`, and nothing loads `.env` into the environment for them: set them in the shell, not in a file.

### See what was loaded

Two commands that read and print, and create nothing:

```bash
# The values in effect
uv run python -c "from src.config.settings import get_settings; s = get_settings(); print(s.project_root, s.data_dir, s.logs_dir, s.etl.batch_size, s.logging.level)"

# Where Settings looks
uv run python -c "from src.config.settings import Settings; print(Settings.model_config['env_file'], Settings.model_config['env_prefix'], Settings.model_config['env_nested_delimiter'])"
```

The first prints five values that hold no secret. A full `model_dump()` would print the API keys too: do not paste one into an issue.

### A validation error at start-up

The message names the field and the accepted range:

```
pydantic_core._pydantic_core.ValidationError: 1 validation error for Settings
etl.batch_size
  Input should be greater than or equal to 10 [type=greater_than_equal, input_value='5', input_type=str]
```

## Adding a setting

1. Add the field to the component model in `src/config/models.py`, with a default, a type, a range where one exists and a description: `batch_size: int = Field(default=1000, ge=10, le=10000, description="...")`. A new component is a new model and one more field in `Settings`.
2. Give it a default that needs no key: the repository runs keyless.
3. Read it through `get_settings()`. Use `@field_validator` for a custom rule: `@validator` is the Pydantic 1 spelling, and `Field(..., env=...)` belonged to pydantic-settings 1. On a `BaseSettings` subclass the variable name follows from the prefix and the field name, so there is no `env` argument to give: a field's variable is `WATCHTOWER_` plus its name.
4. Add the name to `.env.example`, commented out unless a keyless run needs it, with a placeholder and never a real value.
5. If the container must receive it, add the name to `CONTAINER_ENV_KEYS` in `deployment/deploy.py`; `Tests/unit/test_deploy.py` fails when a variable the ETLs read is missing there.
6. Extend `Tests/unit/test_config_comprehensive.py`, and the table of this guide.

## Additional Resources

- `src/config/settings.py` and `src/config/models.py`: the settings and the models.
- `.env.example`: the names the repository knows.
- [Pydantic Settings documentation](https://docs.pydantic.dev/latest/concepts/pydantic_settings/).
- [Deployment guides](DEPLOYMENT_GUIDE.md) for the container's environment.
