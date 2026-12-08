"""A callback request Dash refuses gets a 204 and one line, not a traceback (T-175).

Production logged four of these as tracebacks: a tab left open across a deploy asks for the callbacks it was
loaded with. The page gets nothing from either answer, so the server answers the way it answers a callback that
has nothing to update, and says in one line what the request asked for. Fixtures only: no data/ is read.

Since T-422 the line says of the error what ``error_text`` keeps (T-410): its class, and its message when it names no address.
Since T-451 the 204 is for the three classes Dash raises before any callback of ours runs, and for nothing beneath them: what Dash
raises after a callback of ours ran, about what it returned, goes back to Flask, a 500 with its traceback.
Since T-452 what the page sent is written cut to 200 characters: the two keys it is asked by, and the error's text too, because
Dash's message for a callback it does not have quotes the output the page asked for. A line break in it is written as its escape.
"""

import ast
import logging
import os
import re
from pathlib import Path

import pytest
from dash import Dash, Input, Output, html
from dash._grouping import SchemaKeysValidationError, SchemaLengthValidationError, SchemaTypeValidationError
from dash.exceptions import CallbackException, InvalidCallbackReturnValue

from src.web.dashboard import app as app_module
from src.web.dashboard.app import app as dashboard_app

LOGGER = app_module.logger.name  # read off the module, never typed: a renamed logger leaves no test of this file mute (T-491)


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
        assert app_module.callback_request_refused(error) == ("", 204)

    assert _the_line(caplog).startswith(f"Dash refused a callback request: {said}.")


def test_an_error_whose_message_quotes_an_address_is_named_by_its_class_alone(caplog) -> None:
    """The class of a refused request, with an address in its message: the line names the class and keeps nothing of the message."""
    address = "https://example.invalid/watch?key=NOT-A-REAL-KEY"  # made up for this test
    error = CallbackException(f"Inputs do not match callback definition: {address}")

    with dashboard_app.server.test_request_context("/_dash-update-component"), caplog.at_level(logging.WARNING, logger=LOGGER):
        assert app_module.callback_request_refused(error) == ("", 204)

    line = _the_line(caplog)
    assert line.startswith("Dash refused a callback request: CallbackException.")
    assert address not in line and "NOT-A-REAL-KEY" not in line


# What Dash raises after a callback of ours ran, about what it returned (dash 4.1.0): all four are subclasses of CallbackException,
# and each carries the value in its message. Their arguments are those of their classes; the values are made up.
AFTER_OUR_CALLBACK = [
    InvalidCallbackReturnValue("The callback returned a value which is not JSON serializable: {'a secret of the page'}"),
    SchemaTypeValidationError({"not": "a string"}, "string", "out.children", "string"),
    SchemaLengthValidationError([1, 2, 3], ["a", "b"], "out.children", 2),
    SchemaKeysValidationError({"id": "out", "property": "children", "extra": 1}, ["id", "property"], "out.children", ["id", "property"]),
]


@pytest.mark.parametrize("error", AFTER_OUR_CALLBACK, ids=lambda error: type(error).__name__)
def test_what_dash_raises_after_a_callback_of_ours_ran_goes_back_to_flask_and_is_not_logged(caplog, error: Exception) -> None:
    """T-451: the handler took every subclass of CallbackException as a request Dash refused and answered 204: a bug of ours was
    swallowed, and the line spoke of a page older than the last deploy. It is a 500 with its traceback now, as any other bug."""
    with dashboard_app.server.test_request_context("/_dash-update-component"), caplog.at_level(logging.WARNING, logger=LOGGER), pytest.raises(type(error)):
        app_module.callback_request_refused(error)

    assert [record.getMessage() for record in caplog.records if record.name == LOGGER] == []


def _app_whose_callback_returns(value):
    """An app of one callback that returns ``value``: its server has our handler, as the dashboard has."""
    test_app = Dash(__name__)
    test_app.layout = html.Div([html.Button("go", id="go", n_clicks=0), html.Div(id="out")])
    test_app.callback(Output("out", "children"), Input("go", "n_clicks"), prevent_initial_call=True)(lambda n_clicks: value)
    for cls in (CallbackException, KeyError, IndexError):
        test_app.server.errorhandler(cls)(app_module.callback_request_refused)
    return test_app


def _ask_the_app(test_app: Dash, body: dict):
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(test_app.server, "logger", _quiet())  # what Flask says of the 500 goes elsewhere: the handler is what is read
        return test_app.server.test_client().post("/_dash-update-component", json=body)


def test_a_callback_that_returns_what_dash_cannot_send_is_a_500_and_our_handler_says_nothing(caplog) -> None:
    """T-451, end to end: a callback of ours returns what Dash cannot serialize. The handler answered 204 with a WARNING about a page older
    than the last deploy, and the browser waited for nothing. Flask answers the 500 with the traceback, as it would without the handler."""
    body = {"output": "out.children", "outputs": {"id": "out", "property": "children"}, "inputs": [{"id": "go", "property": "n_clicks", "value": 1}], "changedPropIds": ["go.n_clicks"]}

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _ask_the_app(_app_whose_callback_returns({"a", "set"}), body)

    assert response.status_code == 500
    assert [record.getMessage() for record in caplog.records if record.name == LOGGER] == []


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


# --- What the client sent, cut to 200 characters (T-452) ---
# ``output`` and ``outputs`` are the browser's strings, and so is the output that Dash's KeyError quotes when it finds no callback
# for it: the line wrote whatever the page sent, twice, with no bound. Each piece is 200 characters at most now; a longer one
# keeps its first 199 and ends with "…".

LIMIT = 200
LONG = "x" * 5_000
THE_SENTENCE = ". The page that sent it may date from before the last deploy, which asks for callbacks that changed: reload it."
THE_ASK = "It asked for output="


def _cut(text: str) -> str:
    """What the handler keeps of a text longer than 200 characters: its first 199 and an ellipsis."""
    return text if len(text) <= LIMIT else text[: LIMIT - 1] + "…"


def _answered(error: Exception, body: dict, caplog) -> str:
    """The one line the handler writes for ``error`` when the request carried ``body``."""
    with dashboard_app.server.test_request_context("/_dash-update-component", method="POST", json=body), caplog.at_level(logging.WARNING, logger=LOGGER):
        assert app_module.callback_request_refused(error) == ("", 204)

    return _the_line(caplog)


def _the_ask(line: str) -> str:
    """The end of the line, after its fixed sentence and without the final dot: the two keys and what it keeps of their values."""
    assert THE_SENTENCE in line
    return line.split(THE_SENTENCE, 1)[1][1:-1]


def test_a_long_output_is_cut_in_both_places_where_the_line_quotes_it(caplog) -> None:
    """T-452: 5,000 characters in ``output``. The line wrote them whole twice: in Dash's message (a callback it does not have is
    named by its output) and after "It asked for". Each place keeps 199 of them and an ellipsis."""
    assert len(LONG) == 5_000
    body = {"output": LONG, "outputs": {"id": "gone-with-the-deploy", "property": "children"}, "inputs": [], "changedPropIds": []}

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert _post(body).status_code == 204

    line = _the_line(caplog)
    dash_said = f"KeyError: \"Callback function not found for output '{LONG}'\"."
    assert line.startswith("Dash refused a callback request: " + _cut(dash_said) + THE_SENTENCE + " ")
    assert _the_ask(line) == THE_ASK + _cut(LONG) + "; outputs={'id': 'gone-with-the-deploy', 'property': 'children'}"
    assert LONG[:200] not in line  # nowhere in the line do 200 characters of the client stand in a row
    assert len(line) == len("Dash refused a callback request: ") + LIMIT + len(THE_SENTENCE) + 1 + len(THE_ASK) + LIMIT + len("; outputs=") + len(str(body["outputs"])) + 1


@pytest.mark.parametrize(
    "held",
    [
        pytest.param(LONG, id="a string"),
        pytest.param({"id": LONG, "property": "children"}, id="an object"),
        pytest.param([{"id": "a", "property": LONG}, {"id": "b", "property": "style"}], id="the list of a multi-output"),
        pytest.param({"deep": [LONG, {"deeper": {"deepest": LONG}}]}, id="something nested"),
    ],
)
def test_outputs_is_cut_to_200_characters_as_its_text(caplog, held) -> None:
    """Whatever its shape, ``outputs`` is written as Python prints it, and that text is cut: a long string inside it does not pass."""
    line = _answered(KeyError("id"), {"output": "gone-with-the-deploy.children", "outputs": held}, caplog)

    assert _the_ask(line) == THE_ASK + "gone-with-the-deploy.children; outputs=" + _cut(str(held))


@pytest.mark.parametrize(("length", "kept"), [(1, "o"), (199, "o" * 199), (200, "o" * 200), (201, "o" * 199 + "…")], ids=["one character", "199 characters", "200 characters", "201 characters"])
def test_a_value_of_200_characters_is_written_whole_and_one_more_is_cut(caplog, length: int, kept: str) -> None:
    line = _answered(KeyError("id"), {"output": "o" * length, "outputs": {"id": "p" * length, "property": "children"}}, caplog)

    assert _the_ask(line) == THE_ASK + kept + "; outputs=" + _cut(str({"id": "p" * length, "property": "children"}))


def test_the_line_says_the_two_keys_and_nothing_else_of_the_request(caplog) -> None:
    """Not the inputs, nor what changed, nor the state, nor a key nobody knows: nothing of the request but its two keys."""
    not_to_be_written = "nowhere-in-the-log"
    body = {
        "output": "gone-with-the-deploy.children",
        "outputs": {"id": "gone-with-the-deploy", "property": "children"},
        "inputs": [{"id": not_to_be_written, "property": "value", "value": not_to_be_written.upper()}],
        "changedPropIds": [f"{not_to_be_written}.value"],
        "state": [{"id": f"{not_to_be_written}-state", "property": "data", "value": 1}],
        not_to_be_written: not_to_be_written,
    }

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert _post(body).status_code == 204

    line = _the_line(caplog)
    assert not_to_be_written not in line.lower()
    assert not re.search(r"\b(inputs|changedPropIds|state)\b", line), line
    assert _the_ask(line) == THE_ASK + "gone-with-the-deploy.children; outputs={'id': 'gone-with-the-deploy', 'property': 'children'}"
    assert line.count("It asked for ") == 1


# --- The two lists of classes, and a line break in what the client sent ---

DECORATED = "server.errorhandler"


def test_the_classes_that_answer_204_are_the_classes_the_handler_is_registered_for() -> None:
    """The decorators name the classes Flask hands the handler, and the condition the ones that answer 204: the same three. One that
    drifts from the other is a class answered 204 without meaning to, or one refused the 204 it was registered for."""
    tree = ast.parse(Path(app_module.__file__).read_text(encoding="utf-8"))
    handler = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "callback_request_refused")
    registered = {call.args[0].id for call in handler.decorator_list if isinstance(call, ast.Call) and call.args}  # type: ignore[attr-defined]
    admitted = {element.id for comparison in ast.walk(handler) if isinstance(comparison, ast.Compare) for value in comparison.comparators if isinstance(value, ast.Tuple) for element in value.elts}  # type: ignore[attr-defined]

    assert registered == admitted == {"CallbackException", "KeyError", "IndexError"}


@pytest.mark.parametrize(
    ("sent", "written"),
    [
        pytest.param("first\nsecond", "first\\nsecond", id="a line feed"),
        pytest.param("first\r\nsecond", "first\\r\\nsecond", id="the pair of Windows"),
        pytest.param("first\u2028second", "first\\u2028second", id="the separator of Unicode"),
        pytest.param(["first\nsecond"], "['first\\nsecond']", id="inside a list"),
    ],
)
def test_a_line_break_in_what_the_client_sent_is_written_as_its_escape(caplog, sent, written: str) -> None:
    """What the page sends is the client's text, and a raw line break in it cut the line of the log in two: the second half looked like a
    line of its own. Every character ``str.splitlines()`` cuts at is written as its escape."""
    line = _answered(KeyError("id"), {"output": sent, "outputs": sent}, caplog)

    assert "\n" not in line and "\r" not in line and "\u2028" not in line, line
    assert _the_ask(line) == THE_ASK + written + "; outputs=" + written
