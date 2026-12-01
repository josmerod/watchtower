"""The service files find the launcher from their own location, on any machine.

Nothing is installed: ``subprocess.run`` is replaced by a recorder, and the
installers work on a copy of ``services/`` under ``tmp_path``.
"""

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.launcher import main as launcher

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES = REPO_ROOT / "services"
# A path that exists on one machine only: what no committed service file may hold.
PERSONAL = ("c:\\users\\", "/home/", "/users/")


def service_files() -> list[Path]:
    return sorted(path for path in SERVICES.iterdir() if path.is_file())


def load_manager():
    """``services/manage_service.py`` as a module: ``services`` stays off the import path and no bytecode is written there."""
    spec = importlib.util.spec_from_file_location("watchtower_manage_service", SERVICES / "manage_service.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every command the service manager would run."""
    commands: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: commands.append([str(part) for part in cmd]) or SimpleNamespace(returncode=0))
    return commands


def manager_on(module, tmp_path: Path):
    """A manager whose ``services/`` is a copy under ``tmp_path``, as if the checkout lived there."""
    services_copy = tmp_path / "checkout" / "services"
    shutil.copytree(SERVICES, services_copy, ignore=shutil.ignore_patterns("__pycache__"))
    manager = module.ServiceManager()
    manager.services_dir = services_copy
    manager.project_root = services_copy.parent
    return manager, services_copy


def test_no_service_file_holds_a_personal_path():
    """A committed wrapper once named one user's checkout: it could run on no other machine."""
    for path in service_files():
        text = path.read_text(encoding="utf-8", errors="replace").lower()
        found = [marker for marker in PERSONAL if marker in text]
        assert not found, f"{path.name} holds the path of one machine: {found}"


def test_the_windows_wrapper_finds_the_launcher_from_its_own_folder():
    """``%~dp0`` is the wrapper's own folder: the launcher is two levels above ``services/``, whoever the checkout belongs to."""
    wrapper = (SERVICES / "watchtower_service.bat").read_text(encoding="utf-8")
    assert 'uv run python "%~dp0..\\src\\launcher\\main.py" --mode production' in wrapper
    assert (SERVICES / ".." / "src" / "launcher" / "main.py").resolve().is_file()
    # The administrator script writes the same line.
    admin = (SERVICES / "install_service_admin.bat").read_text(encoding="utf-8")
    assert 'uv run python "%%~dp0..\\src\\launcher\\main.py" --mode production' in admin


def test_installing_with_sc_points_at_the_committed_wrapper(tmp_path: Path, recorded: list[list[str]]):
    """``sc`` is pointed at the committed wrapper as it is: no path is written into it at install time.

    The installer used to rewrite the wrapper with the checkout's absolute path, and that rewritten file is the one that was committed.
    """
    module = load_manager()
    manager, services_copy = manager_on(module, tmp_path)
    before = {path.name: path.read_bytes() for path in services_copy.iterdir()}

    manager._install_sc()

    assert {path.name: path.read_bytes() for path in services_copy.iterdir()} == before  # nothing rewritten
    (sc,) = recorded
    assert sc[:4] == ["sc", "create", "WatchtowerPlatform", "binPath="]
    assert sc[4] == f'"{services_copy / "watchtower_service.bat"}"'  # the wrapper of this checkout, quoted for a path with spaces
    assert sc[5:] == ["start=", "auto", "DisplayName=", "Watchtower Intelligence Platform"]


def test_installing_with_sc_needs_the_committed_wrapper(tmp_path: Path, recorded: list[list[str]]):
    """Without the wrapper there is nothing to point at: the installer stops before calling ``sc``, and writes no wrapper."""
    module = load_manager()
    manager, services_copy = manager_on(module, tmp_path)
    (services_copy / "watchtower_service.bat").unlink()

    with pytest.raises(SystemExit) as stopped:
        manager._install_sc()

    assert stopped.value.code == 1
    assert recorded == []
    assert not (services_copy / "watchtower_service.bat").exists()


def test_the_powershell_installer_writes_its_wrapper_outside_the_checkout():
    """Its wrapper names this machine's uv and python, so it is written under ProgramData: never over the committed wrapper.

    It wrote ``services/watchtower_service.bat``, and a wrapper holding one machine's paths was committed in its place.
    """
    script = (SERVICES / "install_watchtower_service.ps1").read_text(encoding="utf-8")
    assert 'Join-Path $env:ProgramData "Watchtower"' in script
    assert "$PSScriptRoot\\watchtower_service.bat" not in script


def test_installing_with_nssm_names_the_launcher_of_this_checkout(tmp_path: Path, recorded: list[list[str]]):
    """NSSM takes the launcher's path on its command line, worked out from where the manager script lives."""
    module = load_manager()
    manager, _ = manager_on(module, tmp_path)

    manager._install_nssm()

    install, *rest = recorded
    assert install == [r"C:\Program Files\nssm\win64\nssm.exe", "install", "WatchtowerPlatform", "uv", "run", "python", str(tmp_path / "checkout" / "src" / "launcher" / "main.py"), "--mode", "production"]
    assert rest and all(command[1:3] == ["set", "WatchtowerPlatform"] for command in rest)


def test_the_units_pin_the_launchers_own_defaults():
    """Where a unit pins the interval or the port, it pins the launcher's defaults: one cadence and one port everywhere.

    They pinned 3600 s and 7777: an hourly cycle and a port nothing else used. The plist pins in XML, the other units with NAME=value.
    """
    pins = r"WATCHTOWER_%s\s*(?:=|</key>\s*<string>)\s*(\d+)"
    intervals = []
    ports = []
    for path in service_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        intervals += [(path.name, int(value)) for value in re.findall(pins % "ETL_INTERVAL", text)]
        ports += [(path.name, int(value)) for value in re.findall(pins % "DASHBOARD_PORT", text)]
    units = {"watchtower.service", "com.watchtower.platform.plist", "install_watchtower_service.ps1"}
    assert {name for name, _ in intervals} == units  # the scan really reads the three units
    assert {name for name, _ in ports} == units
    assert [value for _, value in intervals] == [launcher.DEFAULT_ETL_INTERVAL] * len(intervals)
    assert [value for _, value in ports] == [launcher.DEFAULT_DASHBOARD_PORT] * len(ports)


def test_the_system_units_keep_their_system_paths():
    """``.service`` and ``.plist`` name the launcher relative to their working directory and uv by its system path: left as they are."""
    unit = (SERVICES / "watchtower.service").read_text(encoding="utf-8")
    assert "WorkingDirectory=/opt/watchtower" in unit
    assert "ExecStart=/usr/local/bin/uv run python src/launcher/main.py --mode production" in unit
    plist = (SERVICES / "com.watchtower.platform.plist").read_text(encoding="utf-8")
    assert "<string>/usr/local/bin/uv</string>" in plist and "<string>/opt/watchtower</string>" in plist
    assert "src/launcher/main.py" in plist
