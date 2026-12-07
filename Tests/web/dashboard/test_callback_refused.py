"""A callback request Dash refuses gets a 204 and one line, not a traceback (T-175).

Production logged four of these as tracebacks: a tab left open across a deploy asks for the callbacks it was
loaded with. The page gets nothing from either answer, so the server answers the way it answers a callback that
has nothing to update, and says in one line what the request asked for. Fixtures only: no data/ is read.

Since T-422 the line says of the error what ``error_text`` keeps (T-410): its class, and its message when it names no address.

Since T-451 the 204 is for the three exact classes alone, ``CallbackException``, ``KeyError`` and ``IndexError``. Flask finds a
handler through the classes above the error's own, so a subclass arrives at this one too; Dash raises subclasses of
``CallbackException`` after a callback of ours ran, with what it returned in their message. Those go back to Flask now, for a
500 with their traceback: until T-451 they got a 204 and a line that talked of an old page, and a bug of ours was swallowed.

Since T-452 what the request asked for, which is the client's text of any length, is written cut: each value as text, 200 characters
and ``…`` when it was cut.
"""

import ast
import logging
import os
from pathlib import Path

import dash
import pytest
from dash import Input, Output, dcc, html
from dash._grouping import SchemaKeysValidationError, SchemaLengthValidationError, SchemaTypeValidationError
from dash.exceptions import CallbackException, InvalidCallbackReturnValue

from src.web.dashboard import app as app_module
from src.web.dashboard.app import app as dashboard_app

LOGGER = "src.web.dashboard.app"


def _quiet() -> logging.Logger:
    """A logger that drops what Flask says about a handled error."""
    return logging.getLogger("refused-callback-test")


def _post(body: dict):
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(dashboard_app.server, "logger", _quiet())
        return dashboard_app.server.test_client().post("/_dash-update-component", json=body)


def _the_line(caplog) -> str:
    """The one line the handler wrote, as it wrote it."""
    return next(record.getMessage() for record in caplog.records if record.name == LOGGER)


def test_a_callback_this_server_no_longer_has_is_answered_quietly(caplog) -> None:
    body = {"output": "gone-with-the-deploy.children", "outputs": {"id": "gone-with-the-deploy", "property": "children"}, "inputs": [], "changedPropIds": []}

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post(body)

    assert response.status_code == 204
    assert "Dash refused a callback request" in caplog.text
    assert "reload it" in caplog.text
    assert "gone-with-the-deploy" in caplog.text  # what it asked for, which tells which tab was left open


def test_a_request_whose_outputs_came_empty_is_answered_the_same(caplog) -> None:
    callback = next(cb for cb in dashboard_app._callback_list if "digest-content.children" in cb["output"])

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post({"output": callback["output"], "outputs": {}, "inputs": [], "changedPropIds": []})

    assert response.status_code == 204
    assert "digest-content" in caplog.text


def test_a_request_short_of_the_inputs_its_callback_declares_is_answered_the_same(caplog) -> None:
    """A tab left open across a deploy that added an Input sends the shorter list it was loaded with; Dash raised IndexError."""
    callback = next(cb for cb in dashboard_app._callback_list if cb["output"] == "ms-certs-table-container.children")
    assert len(callback["inputs"]) == 3  # the search box, the retired toggle and the activation store
    only_the_search = [{"id": "ms-certs-search-input", "property": "value", "value": "x"}]

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post({"output": callback["output"], "outputs": {"id": "ms-certs-table-container", "property": "children"}, "inputs": only_the_search, "changedPropIds": ["ms-certs-search-input.value"]})

    assert response.status_code == 204
    assert "ms-certs-table-container" in caplog.text and "reload it" in caplog.text


def test_the_line_names_the_class_of_what_dash_raised(caplog) -> None:
    """What Dash raises reaches the line as error_text keeps it: the class first, then its message, which names no address."""
    body = {"output": "gone-with-the-deploy.children", "outputs": {"id": "gone-with-the-deploy", "property": "children"}, "inputs": [], "changedPropIds": []}

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post(body)

    assert response.status_code == 204
    assert _the_line(caplog).startswith('Dash refused a callback request: KeyError: "Callback function not found for output \'gone-with-the-deploy.children\'.".')


@pytest.mark.parametrize(
    "error, said",
    [
        (CallbackException("Inputs do not match callback definition"), "CallbackException: Inputs do not match callback definition"),
        (IndexError("list index out of range"), "IndexError: list index out of range"),
        (KeyError("id"), "KeyError: 'id'"),
    ],
)
def test_the_words_of_dash_are_kept_with_their_class(caplog, error: Exception, said: str) -> None:
    """Raised by Dash before any callback runs: the sentence of a request short of inputs, an index out of range, a key the request did not carry."""
    with dashboard_app.server.test_request_context("/_dash-update-component"), caplog.at_level(logging.WARNING, logger=LOGGER):
        app_module.callback_request_refused(error)

    assert _the_line(caplog).startswith(f"Dash refused a callback request: {said}.")


def test_an_error_whose_message_quotes_an_address_is_named_by_its_class_alone(caplog) -> None:
    """What Dash raises before any callback runs, of one of the three classes, reaches the line as ``error_text`` keeps it: the class alone when its message names an address."""
    address = "https://example.invalid/watch?key=NOT-A-REAL-KEY"  # made up for this test
    error = CallbackException(f"Inputs do not match callback definition: {address}")

    with dashboard_app.server.test_request_context("/_dash-update-component"), caplog.at_level(logging.WARNING, logger=LOGGER):
        app_module.callback_request_refused(error)

    line = _the_line(caplog)
    assert line.startswith("Dash refused a callback request: CallbackException.")
    assert address not in line and "NOT-A-REAL-KEY" not in line


# --- T-451: the 204 is for the three exact classes alone ---

# What Dash raises once a callback of ours returned: subclasses of ``CallbackException``, never the class itself, with what the
# callback returned in their message. The three of ``_grouping`` are subclasses of a subclass.
SUBCLASSES = [InvalidCallbackReturnValue, SchemaTypeValidationError, SchemaLengthValidationError, SchemaKeysValidationError]


def _as_dash_raises(klass: type[Exception]) -> Exception:
    """An error of ``klass`` built as Dash builds it."""
    arguments = {
        InvalidCallbackReturnValue: ("The callback returned a value having type `set`",),
        SchemaTypeValidationError: ([1], "the schema", (), dict),
        SchemaLengthValidationError: ([1], "the schema", (), 2),
        SchemaKeysValidationError: ({}, "the schema", (), {"a"}),
    }[klass]
    return klass(*arguments)


def _lines_of_the_handler(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == LOGGER]


def _the_capture_hears_the_logger(caplog) -> None:
    """Write one line of the test through the logger of the dashboard and forget it: the capture hears that logger, so an empty
    list after this means the handler wrote nothing. The first ``get_logger`` of a process clears the handlers of the root logger,
    and with them the one of ``caplog`` (``src/utils/logging.py``): a capture that hears nothing would pass an empty list."""
    logging.getLogger(LOGGER).warning("the capture hears the logger of the dashboard")
    assert _lines_of_the_handler(caplog) == ["the capture hears the logger of the dashboard"]
    caplog.clear()


def _a_probe_app() -> dash.Dash:
    """A Dash app of the test with the handler of the dashboard registered on its server the way ``app.py`` registers it: by class.

    The dashboard itself is not used for that: a callback added to it here would stay registered for the whole session.
    """
    probe = dash.Dash("n7h_probe")
    for klass in (CallbackException, KeyError, IndexError):
        probe.server.register_error_handler(klass, app_module.callback_request_refused)
    return probe


@pytest.mark.parametrize("klass", SUBCLASSES, ids=lambda klass: klass.__name__)
def test_a_subclass_of_callback_exception_goes_back_to_flask(caplog, klass: type[Exception]) -> None:
    """T-451: Dash raises subclasses of ``CallbackException`` after a callback of ours ran, with what it returned in their message, and
    no frame under ``src/`` is left in their traceback: the callback has returned. Flask finds this handler for them through the classes
    above their own, those of ``_grouping`` included, which are subclasses of a subclass, and hands it the error itself. Until T-451 the
    handler answered 204 and wrote the line of an old page. Now the error goes back to Flask as it is, the same instance, for a 500 with
    its traceback, and no line is written."""
    error = _as_dash_raises(klass)
    probe = _a_probe_app()

    with probe.server.test_request_context("/_dash-update-component"), caplog.at_level(logging.WARNING, logger=LOGGER), pytest.raises(klass) as refused:
        _the_capture_hears_the_logger(caplog)
        probe.server.handle_user_exception(error)  # the way Flask hands an error to the handler registered for its class

    assert refused.value is error
    assert _lines_of_the_handler(caplog) == []


def test_a_callback_that_returns_what_dash_cannot_write_ends_in_a_500_and_no_line_of_the_handler(caplog) -> None:
    """T-451, through a real request to the test client: the callback ran and answered a set, and Dash raised
    ``InvalidCallbackReturnValue``. Until T-451 the request got a 204 and a warning that talked of an old page. It gets a 500 now,
    with the traceback Flask writes of it, and the handler writes no line."""
    probe = _a_probe_app()
    probe.layout = html.Div([dcc.Input(id="n7h-probe-in", value=""), html.Div(id="n7h-probe-out")])
    probe.callback(Output("n7h-probe-out", "children"), Input("n7h-probe-in", "value"), prevent_initial_call=True)(lambda value: {"keys": {value}})  # a set: Dash cannot write one as JSON
    body = {"output": "n7h-probe-out.children", "outputs": {"id": "n7h-probe-out", "property": "children"}, "inputs": [{"id": "n7h-probe-in", "property": "value", "value": "x"}], "changedPropIds": ["n7h-probe-in.value"]}

    with pytest.MonkeyPatch.context() as monkeypatch, caplog.at_level(logging.WARNING, logger=LOGGER):
        monkeypatch.setattr(probe.server, "logger", _quiet())  # what Flask says of the 500 is dropped, as in the other tests
        _the_capture_hears_the_logger(caplog)
        response = probe.server.test_client().post("/_dash-update-component", json=body)

    assert response.status_code == 500
    assert _lines_of_the_handler(caplog) == []


def test_the_classes_that_answer_204_are_the_classes_the_handler_is_registered_for() -> None:
    """The decorators name the classes Flask hands the handler, and the condition the ones that answer 204: the same three. One that
    drifts from the other is a class answered 204 without meaning to, or one refused the 204 it was registered for."""
    tree = ast.parse(Path(app_module.__file__).read_text(encoding="utf-8"))
    handler = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "callback_request_refused")
    registered = {call.args[0].id for call in handler.decorator_list if isinstance(call, ast.Call) and call.args}  # type: ignore[attr-defined]
    admitted = {element.id for comparison in ast.walk(handler) if isinstance(comparison, ast.Compare) for value in comparison.comparators if isinstance(value, ast.Tuple) for element in value.elts}  # type: ignore[attr-defined]

    assert registered == admitted == {"CallbackException", "KeyError", "IndexError"}


def test_an_error_one_of_our_callbacks_raised_keeps_its_traceback() -> None:
    """A KeyError in a callback of ours is a bug to see whole, not a stale tab to shrug at."""
    frame_file = os.path.join(app_module._SRC_DIR, "web", "dashboard", "components", "some_tab.py")
    try:
        exec(compile("raise KeyError('a column the code expects')", frame_file, "exec"), {})
    except KeyError as error:
        with dashboard_app.server.test_request_context("/_dash-update-component"), pytest.raises(KeyError, match="a column the code expects"):
            app_module.callback_request_refused(error)
    else:
        raise AssertionError("the snippet did not raise")


def test_an_error_on_another_route_is_left_to_flask() -> None:
    with dashboard_app.server.test_request_context("/health"), pytest.raises(KeyError, match="boom"):
        app_module.callback_request_refused(KeyError("boom"))


# --- T-452: what the client sent is written cut ---

LONG = "n" * 5_000  # what a client can send: nothing bounds the length of the body of a request
# The text of a value that was cut: its first 200 characters, then ``…``.


def test_a_long_string_is_written_cut_to_200_characters() -> None:
    """T-452: 200 characters and ``…`` at the end to say it was cut: 201 at the most, of 5.000 and of 201."""
    assert app_module._cut_text(LONG) == "n" * 200 + "…"
    assert app_module._cut_text("n" * 201) == "n" * 200 + "…"


def test_a_string_that_fits_is_written_as_it_came() -> None:
    """Up to 200 characters: whole, with no ``…``."""
    assert app_module._cut_text("n" * 200) == "n" * 200
    assert app_module._cut_text("gone-with-the-deploy.children") == "gone-with-the-deploy.children"


def test_a_list_is_written_as_its_text_cut_the_same() -> None:
    """A list becomes its text, the text the line wrote for it until now, and is cut the same way."""
    assert app_module._cut_text(["n" * 300]) == "['" + "n" * 198 + "…"
    assert app_module._cut_text([{"id": "a", "property": "children"}]) == "[{'id': 'a', 'property': 'children'}]"


def test_a_dict_is_written_as_its_text_cut_the_same() -> None:
    """A dict becomes its text too: ``{'id': '`` is 8 characters, so 192 of the 5.000 are left before ``…``."""
    assert app_module._cut_text({"id": LONG}) == "{'id': '" + "n" * 192 + "…"
    assert app_module._cut_text({"id": "a", "property": "children"}) == "{'id': 'a', 'property': 'children'}"


def test_a_missing_value_stays_missing_and_a_number_becomes_its_text() -> None:
    assert app_module._cut_text(None) is None
    assert app_module._cut_text({}.get("output")) is None  # the way the handler reads each value of the request
    assert app_module._cut_text(7) == "7"


def test_what_the_client_sent_is_cut_in_the_line(caplog) -> None:
    """T-452, through a real request: ``output`` is a string of 5.000 characters. The line says of the error what ``error_text`` keeps,
    as until now, and what the request asked for with each value cut: 201 characters at the most, ending in ``…``."""
    body = {"output": f"{LONG}.children", "outputs": {"id": LONG, "property": "children"}, "inputs": [], "changedPropIds": []}

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post(body)

    assert response.status_code == 204
    line = _the_line(caplog)
    assert line.startswith(f'Dash refused a callback request: KeyError: "Callback function not found for output \'{LONG}.children\'.".')  # the part of the error: as until now
    asked_for = line.split("It asked for ", 1)[1]
    output_text = asked_for.split("'output': '", 1)[1].split("'", 1)[0]
    assert len(output_text) <= 201 and output_text.endswith("…")
    assert line.endswith("It asked for {'output': '" + "n" * 200 + "…', 'outputs': \"{'id': '" + "n" * 192 + "…\"}.")


def test_the_line_of_a_request_that_fits_says_whole_what_it_asked_for(caplog) -> None:
    """Nothing to cut: each value whole, a dict as its text."""
    body = {"output": "gone-with-the-deploy.children", "outputs": {"id": "gone-with-the-deploy", "property": "children"}, "inputs": [], "changedPropIds": []}

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _post(body)

    assert response.status_code == 204
    assert _the_line(caplog).endswith("It asked for {'output': 'gone-with-the-deploy.children', 'outputs': \"{'id': 'gone-with-the-deploy', 'property': 'children'}\"}.")
