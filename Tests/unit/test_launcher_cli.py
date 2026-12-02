"""The CLI starts the launcher the way the guide documents, and compose builds the one recipe.

No launcher, no container and no service manager runs here: ``subprocess.run``
and ``subprocess.Popen`` are replaced by recorders. A recorder keeps the
command, the working directory and, of each environment, only the launcher's
own variables: the rest is the caller's, and is never stored or printed.
"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
import yaml

from src.launcher import cli

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
WATCHED = ("WATCHTOWER_MODE", "WATCHTOWER_ETL_INTERVAL", "WATCHTOWER_DASHBOARD_PORT", "WATCHTOWER_LOG_LEVEL", "WATCHTOWER_HOT_RELOAD", "WATCHTOWER_NETWORK_CHECK")
GUIDE_COMMANDS = ("dev", "prod", "etl", "dashboard", "podman-prod", "podman-stop", "service", "status")


class Calls:
    """Every subprocess the CLI would start, with what it was given."""

    def __init__(self):
        self.runs: list[dict] = []
        self.popens: list[dict] = []
        self.exit_code = 0

    @staticmethod
    def _call(cmd, kwargs: dict) -> dict:
        """One recorded call: its command, the launcher variables of its environment, and its other keyword arguments."""
        env = kwargs.get("env")
        kept = {name: env[name] for name in WATCHED if name in env} if env is not None else None
        names = set(env) if env is not None else set()
        return {"cmd": [str(part) for part in cmd], "env": kept, "env_names": names, "other": {name: value for name, value in kwargs.items() if name != "env"}}

    def run(self, cmd, **kwargs):
        self.runs.append(self._call(cmd, kwargs))
        if self.exit_code:
            raise subprocess.CalledProcessError(self.exit_code, cmd)
        return SimpleNamespace(returncode=0, stdout="")

    def popen(self, cmd, **kwargs):
        self.popens.append(self._call(cmd, kwargs))
        return SimpleNamespace(pid=4242)

    def environments(self) -> list[dict[str, str | None]]:
        """The launcher variables of every launcher start, foreground or background."""
        return [call["env"] for call in [*self.runs, *self.popens]]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    fake = Calls()
    monkeypatch.setattr(cli.subprocess, "run", fake.run)
    monkeypatch.setattr(cli.subprocess, "Popen", fake.popen)
    return fake


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch):
    """None of the launcher's variables is set, unless the test sets it."""
    for name in WATCHED:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def empty_checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """``status`` looks at an empty folder, never at this checkout's ``data/`` and ``logs/``, and finds no launcher process."""
    monkeypatch.setattr(cli, "project_root", lambda: tmp_path)
    monkeypatch.setattr(psutil, "process_iter", lambda *args, **kwargs: iter([]))


def launch(calls: Calls, *arguments: str) -> dict[str, str | None]:
    """Run one CLI command and return the launcher variables its launcher got."""
    before = len(calls.environments())
    cli.WatchtowerCLI().run(list(arguments))
    environments = calls.environments()
    assert len(environments) == before + 1, [call["cmd"] for call in calls.runs]
    return environments[-1]


def compose_service() -> dict:
    document = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    return document["services"]["watchtower"]


# ---------------------------------------------------------------------------
# The four launcher modes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("command", "mode"), [("dev", "development"), ("prod", "production"), ("etl", "etl_only"), ("dashboard", "dashboard_only")])
def test_each_command_starts_the_launcher_in_its_mode(calls: Calls, command: str, mode: str):
    env = launch(calls, command)
    assert env["WATCHTOWER_MODE"] == mode
    (run,) = calls.runs
    assert run["cmd"] == [sys.executable, str(REPO_ROOT / "src" / "launcher" / "main.py")]
    assert run["other"]["cwd"] == REPO_ROOT  # the launcher finds data/ and logs/ from its own file, whatever this is
    assert run["other"]["check"] is True
    assert {"PATH", "WATCHTOWER_MODE"} <= run["env_names"]  # the rest of the caller's environment travels


def test_dev_turns_on_hot_reload_and_debug_logs(calls: Calls):
    """``dev`` is the guide's development mode: hot reload on, DEBUG logs."""
    env = launch(calls, "dev")
    assert env["WATCHTOWER_HOT_RELOAD"] == "true"
    assert env["WATCHTOWER_LOG_LEVEL"] == "DEBUG"


def test_the_other_modes_force_nothing(calls: Calls):
    """``prod``, ``etl`` and ``dashboard`` leave the settings to the environment and the launcher's defaults."""
    for command in ("prod", "etl", "dashboard"):
        env = launch(calls, command)
        assert not set(env) & {"WATCHTOWER_ETL_INTERVAL", "WATCHTOWER_DASHBOARD_PORT", "WATCHTOWER_LOG_LEVEL", "WATCHTOWER_HOT_RELOAD", "WATCHTOWER_NETWORK_CHECK"}, command


@pytest.mark.parametrize("command", ["dev", "prod"])
@pytest.mark.parametrize(("name", "value"), [("WATCHTOWER_ETL_INTERVAL", "1800"), ("WATCHTOWER_LOG_LEVEL", "WARNING"), ("WATCHTOWER_DASHBOARD_PORT", "8080")])
def test_the_documented_overrides_reach_the_launcher(monkeypatch: pytest.MonkeyPatch, calls: Calls, command: str, name: str, value: str):
    """The guide's "Custom Configuration": a variable the caller set is passed as set.

    The CLI used to overwrite it: a 1800 s interval became 3600, a WARNING
    log level became DEBUG or INFO, a port became 7777.
    """
    monkeypatch.setenv(name, value)
    assert launch(calls, command)[name] == value


def test_etl_interval_flag_wins_over_the_environment(monkeypatch: pytest.MonkeyPatch, calls: Calls):
    """``--interval`` beats ``WATCHTOWER_ETL_INTERVAL``; neither means the launcher's default, 7200 s."""
    assert "WATCHTOWER_ETL_INTERVAL" not in launch(calls, "etl")
    monkeypatch.setenv("WATCHTOWER_ETL_INTERVAL", "900")
    assert launch(calls, "etl")["WATCHTOWER_ETL_INTERVAL"] == "900"
    assert launch(calls, "etl", "--interval", "1800")["WATCHTOWER_ETL_INTERVAL"] == "1800"
    assert launch(calls, "etl", "-i", "600")["WATCHTOWER_ETL_INTERVAL"] == "600"


def test_dashboard_port_flag_wins_over_the_environment(monkeypatch: pytest.MonkeyPatch, calls: Calls):
    """``--port`` beats ``WATCHTOWER_DASHBOARD_PORT``; neither means 7780."""
    assert "WATCHTOWER_DASHBOARD_PORT" not in launch(calls, "dashboard")
    monkeypatch.setenv("WATCHTOWER_DASHBOARD_PORT", "9000")
    assert launch(calls, "dashboard")["WATCHTOWER_DASHBOARD_PORT"] == "9000"
    assert launch(calls, "dashboard", "--port", "8080")["WATCHTOWER_DASHBOARD_PORT"] == "8080"
    assert launch(calls, "dashboard", "-p", "8081")["WATCHTOWER_DASHBOARD_PORT"] == "8081"


def test_log_level_flag_wins_over_the_environment(monkeypatch: pytest.MonkeyPatch, calls: Calls):
    assert "WATCHTOWER_LOG_LEVEL" not in launch(calls, "etl")
    monkeypatch.setenv("WATCHTOWER_LOG_LEVEL", "WARNING")
    assert launch(calls, "etl")["WATCHTOWER_LOG_LEVEL"] == "WARNING"
    assert launch(calls, "etl", "--log-level", "ERROR")["WATCHTOWER_LOG_LEVEL"] == "ERROR"
    assert launch(calls, "dashboard", "-l", "DEBUG")["WATCHTOWER_LOG_LEVEL"] == "DEBUG"


def test_background_detaches_the_launcher(calls: Calls, capsys: pytest.CaptureFixture[str]):
    """``--background`` starts the launcher without a console; it logs to logs/launcher.log."""
    cli.WatchtowerCLI().run(["prod", "--background"])
    assert calls.runs == []
    (popen,) = calls.popens
    assert popen["other"]["stdout"] == subprocess.DEVNULL and popen["other"]["stderr"] == subprocess.DEVNULL
    assert popen["other"]["cwd"] == REPO_ROOT
    assert popen["env"]["WATCHTOWER_MODE"] == "production"
    assert "logs/launcher.log" in capsys.readouterr().out


def test_a_failing_launcher_exits_non_zero(calls: Calls):
    calls.exit_code = 3
    with pytest.raises(SystemExit) as stopped:
        cli.WatchtowerCLI().run(["prod"])
    assert stopped.value.code == 1


def test_the_dashboard_url_printed_is_the_port_the_dashboard_gets(monkeypatch: pytest.MonkeyPatch, calls: Calls, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setenv("WATCHTOWER_DASHBOARD_PORT", "8080")
    cli.WatchtowerCLI().run(["dashboard"])
    assert "http://localhost:8080" in capsys.readouterr().out


def test_main_reads_the_command_line(monkeypatch: pytest.MonkeyPatch, calls: Calls):
    monkeypatch.setattr(sys, "argv", ["cli.py", "etl", "--interval", "1800"])
    cli.main()
    assert calls.environments()[0]["WATCHTOWER_ETL_INTERVAL"] == "1800"


def test_every_command_the_guide_documents_exists(capsys: pytest.CaptureFixture[str]):
    parser = cli.WatchtowerCLI().setup_parser()
    for command in GUIDE_COMMANDS:
        arguments = [command, "install"] if command == "service" else [command]
        assert hasattr(parser.parse_args(arguments), "func"), command


# ---------------------------------------------------------------------------
# Podman Compose: the one recipe, as compose runs it
# ---------------------------------------------------------------------------


def test_compose_builds_the_one_recipe_and_runs_it_detached(calls: Calls):
    """``podman-prod --build``: compose builds deployment/Dockerfile from the checkout and starts the container."""
    cli.WatchtowerCLI().run(["podman-prod", "--build"])
    (run,) = calls.runs
    assert run["cmd"] == ["podman-compose", "-f", str(COMPOSE_FILE), "up", "-d", "--build"]
    assert run["other"]["cwd"] == REPO_ROOT
    assert run["other"]["check"] is True
    service = compose_service()
    assert service["build"] == {"context": ".", "dockerfile": "deployment/Dockerfile"}
    assert (REPO_ROOT / service["build"]["dockerfile"]).is_file()


def test_compose_without_the_build_flag_starts_the_built_image(calls: Calls):
    cli.WatchtowerCLI().run(["podman-prod"])
    assert calls.runs[0]["cmd"] == ["podman-compose", "-f", str(COMPOSE_FILE), "up", "-d"]


def test_compose_stop_takes_the_container_down(calls: Calls):
    cli.WatchtowerCLI().run(["podman-stop"])
    assert [run["cmd"] for run in calls.runs] == [["podman-compose", "-f", str(COMPOSE_FILE), "down"]]


def test_the_urls_the_cli_prints_are_the_ports_compose_publishes(calls: Calls, capsys: pytest.CaptureFixture[str]):
    cli.WatchtowerCLI().run(["podman-prod"])
    out = capsys.readouterr().out
    published = {int(port.split(":")[0]) for port in compose_service()["ports"]}
    assert set(cli.COMPOSE_HOST_PORTS.values()) == published
    for url in (f"http://localhost:{port}" for port in published):
        assert url in out, url


def test_a_failing_compose_command_exits_non_zero(calls: Calls):
    calls.exit_code = 1
    with pytest.raises(SystemExit) as stopped:
        cli.WatchtowerCLI().run(["podman-prod"])
    assert stopped.value.code == 1


def test_a_missing_podman_compose_is_reported_not_crashed(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    def nowhere(cmd, **kwargs):
        raise FileNotFoundError("podman-compose")

    monkeypatch.setattr(cli.subprocess, "run", nowhere)
    with pytest.raises(SystemExit) as stopped:
        cli.WatchtowerCLI().run(["podman-prod"])
    assert stopped.value.code == 1
    cli.WatchtowerCLI().run(["podman-stop"])  # stopping without podman is not an error
    assert capsys.readouterr().out.count("podman-compose not found") == 2


def test_podman_dev_is_not_a_command(capsys: pytest.CaptureFixture[str]):
    """It built Dockerfile.dev through docker-compose.dev.yml, both deleted: nothing is left for it to build."""
    with pytest.raises(SystemExit) as stopped:
        cli.WatchtowerCLI().run(["podman-dev", "--build"])
    assert stopped.value.code == 2
    assert "podman-dev" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Service and status
# ---------------------------------------------------------------------------


def test_service_delegates_to_the_service_manager(calls: Calls):
    cli.WatchtowerCLI().run(["service", "install"])
    assert calls.runs[0]["cmd"] == [sys.executable, str(REPO_ROOT / "services" / "manage_service.py"), "install"]


def test_status_reports_no_container_when_podman_lists_none(calls: Calls, empty_checkout, capsys: pytest.CaptureFixture[str]):
    cli.WatchtowerCLI().run(["status"])
    out = capsys.readouterr().out
    assert "Watchtower Status" in out
    assert "No Watchtower processes running" in out
    assert "No Podman containers running" in out
    assert [run["cmd"] for run in calls.runs] == [["podman-compose", "ps", "-q"]]


def test_status_survives_without_podman(monkeypatch: pytest.MonkeyPatch, empty_checkout, capsys: pytest.CaptureFixture[str]):
    """No podman-compose on the machine: ``status`` still prints the rest."""

    def nowhere(cmd, **kwargs):
        raise FileNotFoundError("podman-compose")

    monkeypatch.setattr(cli.subprocess, "run", nowhere)
    cli.WatchtowerCLI().run(["status"])
    out = capsys.readouterr().out
    assert "Watchtower Status" in out
    assert "No Watchtower processes running" in out
    assert "Podman Compose not available" in out


def test_status_counts_the_containers_podman_reports(monkeypatch: pytest.MonkeyPatch, empty_checkout, capsys: pytest.CaptureFixture[str]):
    answers = iter(["abc\ndef\n", "NAME  STATUS\nwatchtower  Up\n"])

    def podman(cmd, **kwargs):
        return SimpleNamespace(returncode=0, stdout=next(answers))

    monkeypatch.setattr(cli.subprocess, "run", podman)
    cli.WatchtowerCLI().run(["status"])
    out = capsys.readouterr().out
    assert "Podman containers: 2 running" in out
    assert "watchtower  Up" in out
