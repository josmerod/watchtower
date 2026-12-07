"""A slow tab render leaves its trace in the log: the stacks of every thread while it runs, one line when it ends (T-180).

Two renders took 4.3 s in production on 2026-11-27 and the log could not say why. The hooks and the watch are exercised
here through Flask's test request context and a fake in-flight request; no data/ is read, no server runs.
"""

import logging
import threading
import time

import pytest

from src.web.dashboard import app as app_module
from src.web.dashboard.app import server

LOGGER = app_module.logger.name  # read off the module, never typed: a renamed logger leaves no test of this file mute (T-491)
BODY = {"output": "slow-tab-content.children", "outputs": {"id": "slow-tab-content", "property": "children"}, "inputs": [{"id": "search", "value": "the user's own text"}], "changedPropIds": ["search.value"]}


@pytest.fixture(autouse=True)
def clean_state():
    """No request of another test is in flight, and the threshold is the real one."""
    app_module._render_started.clear()
    app_module._render_stacks_written.clear()
    app_module.SLOW_RENDER_SECONDS = 2.0
    yield
    app_module._render_started.clear()
    app_module._render_stacks_written.clear()
    app_module.stop_slow_render_watchdog()


def _run_hooks(path: str, body: dict | None = None, elapsed: float = 0.0) -> None:
    """before_request, after_request and teardown as Flask runs them for one request that took ``elapsed`` seconds."""
    with server.test_request_context(path, method="POST", json=body or {}):
        app_module._callback_request_started()
        noted = app_module._render_started.get(threading.get_ident())
        if noted is not None:
            app_module._render_started[threading.get_ident()] = (noted[0] - elapsed, noted[1])
        app_module._slow_callback_request("response")
        app_module._callback_request_finished()


def test_a_slow_callback_request_leaves_one_line_without_the_values_it_sent(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        _run_hooks("/_dash-update-component", BODY, elapsed=4.3)

    assert "Slow render: 4.30 s" in caplog.text
    assert "slow-tab-content" in caplog.text and "search.value" in caplog.text
    assert "the user's own text" not in caplog.text  # ids say which tab; values may be the user's own text
    assert not app_module._render_started  # teardown forgot the request


def test_the_slow_line_cuts_what_the_client_sent_and_writes_its_line_breaks_escaped(caplog) -> None:
    """The slow-render line quotes what the page asked for, and that is the client's text: nothing bounded its length, and a raw line
    break in it cut the line of the log in two (the family of T-452). The three keys it quotes are cut and written in one line."""
    body = {"output": "first\nsecond" + "x" * 5_000, "outputs": ["y" * 5_000], "inputs": [], "changedPropIds": ["search.value\na forged line"]}
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        _run_hooks("/_dash-update-component", body, elapsed=4.3)

    slow = [record.getMessage() for record in caplog.records if record.getMessage().startswith("Slow render:")]
    assert len(slow) == 1
    assert "\n" not in slow[0] and "\r" not in slow[0]
    assert "first\\nsecond" in slow[0] and "search.value\\na forged line" in slow[0]
    assert "x" * 200 not in slow[0] and "y" * 200 not in slow[0]  # nowhere in the line do 200 characters of the client stand in a row
    assert len(slow[0]) < 600


def test_a_quick_callback_request_leaves_nothing(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        _run_hooks("/_dash-update-component", BODY, elapsed=0.4)

    assert "Slow render" not in caplog.text


def test_other_paths_are_not_timed(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        _run_hooks("/health", elapsed=30.0)

    assert "Slow render" not in caplog.text
    assert not app_module._render_started


def test_the_hooks_run_on_a_real_request_and_dash_still_reads_the_body(caplog) -> None:
    """Through Flask's own dispatch: the hook reads the body first, and Dash still gets it (it refuses the unknown output)."""
    app_module.SLOW_RENDER_SECONDS = 0.0
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = server.test_client().post("/_dash-update-component", json=BODY)

    assert response.status_code == 204
    assert "Dash refused a callback request" in caplog.text and "slow-tab-content" in caplog.text
    assert "Slow render:" in caplog.text  # said once the request ended, after the refusal
    assert not app_module._render_started  # and forgotten


def test_the_stacks_are_written_once_while_a_render_is_still_running(caplog) -> None:
    ident = threading.get_ident()
    app_module._render_started[ident] = (time.perf_counter() - 10.0, {"asked": {"output": "slow-tab-content.children"}, "changed": ["search.value"]})
    try:
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            assert app_module._write_stacks_of_slow_renders() == 1
            assert app_module._write_stacks_of_slow_renders() == 0  # once per request, not on every look
    finally:
        app_module._callback_request_finished()

    assert "A render is still running after 10.0 s" in caplog.text
    assert "--- thread " in caplog.text and "in test_the_stacks_are_written_once_while_a_render_is_still_running" in caplog.text  # this very frame is in the dump
    assert ident not in app_module._render_stacks_written


def test_a_request_under_the_threshold_gets_no_stacks(caplog) -> None:
    app_module._render_started[threading.get_ident()] = (time.perf_counter(), {"asked": {}, "changed": None})
    try:
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            assert app_module._write_stacks_of_slow_renders() == 0
    finally:
        app_module._callback_request_finished()
    assert "stacks of every thread" not in caplog.text


def test_the_watch_is_one_daemon_thread_that_can_be_stopped() -> None:
    first = app_module.start_slow_render_watchdog(interval=0.01)
    second = app_module.start_slow_render_watchdog(interval=0.01)
    try:
        assert first is second and first.daemon and first.name == "slow-render-watch"
        assert first.is_alive()
    finally:
        app_module.stop_slow_render_watchdog()
    assert not first.is_alive()


def test_a_bad_round_costs_one_line_not_the_watch(caplog, monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise RuntimeError("no frames today")

    monkeypatch.setattr(app_module, "_write_stacks_of_slow_renders", boom)
    thread = app_module.start_slow_render_watchdog(interval=0.01)
    try:
        deadline = time.monotonic() + 5
        with caplog.at_level(logging.ERROR, logger=LOGGER):
            while "goes on" not in caplog.text and time.monotonic() < deadline:
                time.sleep(0.01)
        assert "The slow-render watch failed on one round and goes on: RuntimeError: no frames today" in caplog.text  # the type before the message (T-410)
        assert "Traceback (most recent call last):" in caplog.text and "in boom" in caplog.text  # the frames of the failure, as text of the line
        assert thread.is_alive()  # and it keeps looking
    finally:
        app_module.stop_slow_render_watchdog()
