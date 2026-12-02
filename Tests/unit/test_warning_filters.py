"""The HTTP client of ``starlette.testclient`` is ``httpx2``, on purpose (T-263, T-325).

Without it Starlette falls back to ``httpx`` (the one ``openai`` brings) and warns on import with a ``UserWarning``,
which the two ``ignore::DeprecationWarning`` lines of ``pyproject.toml`` do not cover. Until T-325 the warning was
filtered and this file proved the filter matched; now the dev group names the package and the filter is gone.
"""

import tomllib
from pathlib import Path

import starlette.testclient as testclient_module

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
MESSAGE = "Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead."


def _pyproject() -> dict:
    with PYPROJECT.open("rb") as handle:
        return tomllib.load(handle)


def test_httpx2_is_a_dev_dependency():
    """It is a test-only client: the group, never the runtime dependencies the image installs."""
    groups = _pyproject()["dependency-groups"]
    assert any(name.startswith("httpx2") for name in groups["dev"])
    runtime = _pyproject()["project"]["dependencies"]
    assert not any(name.startswith("httpx2") for name in runtime)


def test_the_testclient_runs_on_httpx2():
    """What Starlette imported in this process: the module it names ``httpx`` is the new client, not the old one."""
    assert testclient_module.httpx.__name__ == "httpx2"


def test_the_warning_is_no_longer_filtered():
    """The line that silenced the fallback is gone: should Starlette fall back again, every test run says so."""
    filters = _pyproject()["tool"]["pytest"]["ini_options"]["filterwarnings"]
    assert not [line for line in filters if "httpx2" in line], filters
    assert MESSAGE not in "\n".join(filters)
