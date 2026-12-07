# scripts/

Operational and one-off helper scripts. The documented application entry
points stay at the repository root:

- `run_watchtower_dashboard.py` — launch the Dash dashboard (primary).
- `run_all_etl_orchestrator.py` — run all ETL pipelines.

The launcher with subcommands (`dev`, `prod`, `etl`, `dashboard`, `service`…)
is `src/launcher/cli.py`. Dependencies come from `uv sync`.

Deploying is not done from here: `deployment/deploy.py` is the one maintained
path (`uv run --with paramiko python deployment/deploy.py`). The scripts that
made up the old path — `deploy_watchtower_direct.py` and
`finish_deployment*.py` — and the installer of a checkout —
`install_watchtower.py` and the `deploy/` folder, one script per OS — were
removed on 2026-12-02; `docs/QUICKSTART.md` is the install path.

Scripts here are organized loosely by purpose:

- **Remote ops**: `restart_container.py`, `restart_unraid_docker.py`,
  `start_unraid_docker.py`, `get_logs.py`, `debug_remote_logs.py`.
- **Install / validation**: `install_dev.py`
  (`validate_project.py` removed 2026-11-25: it validated a requirements.txt
  that no longer exists — deps come from `uv sync`).
- **Hook**: `pre_push_tests.py` — the test run of the pre-push hook
  (`pytest-check` in `.pre-commit-config.yaml`): the whole suite in two
  sequential halves, the one without browsers first.
- **Hook**: `check_test_names.py` — the `check-test-names` hook of every
  commit (`.pre-commit-config.yaml`): a module under `Tests/` that holds tests
  under another name, and a `test_*.py` outside `Tests/`: pytest never
  collects either.
- **ETL runners (subset / specialty)**: `run_new_watchtower_etls.py`,
  `run_valencia_etls.py`, `run_remote_audible.py`.
- **Coda integration**: `fetch_coda_tasks.py`, `sync_to_coda.py`,
  `upload_new_tasks.py`.
- **Maintenance / utilities**: `audit_stale_sources.py`, `parse_cc.py`,
  `update_shortcuts.py`.

Run any of them from the repo root, e.g.:

```bash
uv run python scripts/install_dev.py
```
