"""Two ways to get a logger, one output: what ``get_logger`` adds, and what a stdlib logger writes (T-096).

Measured in fresh processes, on a temporary project root, because the session of the suite has its logging configured
long before any test runs, which is exactly the condition a plain run may not have.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
STAMP = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} ")

STDLIB_ONLY = """
import logging
log = logging.getLogger("stdlib.only")
log.warning("the warning")
log.info("the info")
"""

# Any get_logger call configures logging for the whole process: root level, a handler on stdout, one on the file.
AFTER_ONE_GET_LOGGER_CALL = """
from src.utils.logging import get_logger
get_logger("the.first")
import logging
log = logging.getLogger("stdlib.only")
log.warning("the warning")
log.info("the info")
"""

HELPER_ITSELF = """
from src.utils.logging import get_logger
import logging
log = get_logger("stdlib.only")
log.warning("the warning")
log.info("the info")
print(get_logger("y") is logging.getLogger("y"))
"""


def _session(tmp_path: Path, code: str) -> tuple[list[str], str, list[str] | None, list[str]]:
    """Run ``code`` in a fresh process: its stdout without the timestamps, its stderr, the log file without the timestamps, and its last lines."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    environment = {key: value for key, value in os.environ.items() if not key.startswith("WATCHTOWER_")}
    environment["WATCHTOWER_PROJECT_ROOT"] = str(tmp_path)  # the settings, and so the log file, point here
    environment["PYTHONPATH"] = str(REPO_ROOT)
    process = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=tmp_path, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert process.returncode == 0, f"the process ended with {process.returncode}\nstdout:\n{process.stdout}\nstderr:\n{process.stderr}"
    log_file = tmp_path / "logs" / "watchtower.log"
    lines = [STAMP.sub("", line) for line in process.stdout.splitlines()]
    file = [STAMP.sub("", line) for line in log_file.read_text(encoding="utf-8").splitlines()] if log_file.exists() else None
    return lines, process.stderr, file, process.stdout.splitlines()


def test_a_stdlib_logger_alone_writes_bare_lines_and_no_file(tmp_path: Path) -> None:
    """Without a ``get_logger`` call nothing configures logging.

    Python's last-resort handler prints the message alone, on stderr, from WARNING up: no time, no name, no level;
    INFO is lost; and nothing reaches ``logs/watchtower.log``.
    """
    stdout, stderr, file, _ = _session(tmp_path, STDLIB_ONLY)

    assert stdout == []
    assert stderr == "the warning\n"
    assert file is None


def test_after_one_get_logger_call_a_stdlib_logger_writes_what_the_helper_writes(tmp_path: Path) -> None:
    """The two styles differ in who configures the process, not in the record.

    Once any ``get_logger`` call has run, a stdlib logger and a ``get_logger`` logger write the same lines, on
    stdout and in the file: the helper returns the stdlib logger itself.
    """
    expected = ["- stdlib.only - WARNING - the warning", "- stdlib.only - INFO - the info"]

    by_stdlib = _session(tmp_path / "stdlib", AFTER_ONE_GET_LOGGER_CALL)
    by_helper = _session(tmp_path / "helper", HELPER_ITSELF)

    for stdout, stderr, file, _ in (by_stdlib, by_helper):
        assert stderr == ""
        assert stdout[:2] == expected, stdout
        assert file == expected, file
    assert by_helper[3][-1] == "True", by_helper[3]  # get_logger("y") is logging.getLogger("y")
