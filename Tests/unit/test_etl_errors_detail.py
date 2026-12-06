"""A record of the ETLs never stores the message of a request error, and a raise names the error it wraps with ``from``.

The message of a failed request repeats the whole address that was asked for, and an address can carry a credential (T-394).
``Tests/unit/test_etl_log_types.py`` reads the log lines outside ``news``. A run summary, a metrics file or the output of an ETL is
another place the text went: ``{"message": str(e)}`` under ``errors_detail``, ``add_error_detail(error_message=str(e))``, a field
assigned through a subscript. Six stores in four modules of ``news`` were under no guard.

The tree is read, not run: ``Tests/etl/etl_errors_detail_support.py`` walks every module under ``src/etl``. ``news`` and the base
class are walked here. Inside each ``except`` handler whose ``try`` holds a request, and in the rest of its function after the
``try``, seven kinds of store fail, with their line:

- ``RECORD``: a record holds the text of the exception.
- ``DETAIL``: a call to ``add_error_detail`` receives it.
- ``COLLECTED``: the exception is added to a list or a set.
- ``RETURNED``: the handler returns the text to whoever called.
- ``RAISED``: ``sys.exit`` is given the text.
- ``HANDS``: any other call receives the exception.
- ``UNCHAINED``: an error raised with the text of the exception caught and without ``from``. ``error_text`` follows an error to
  its cause by that ``from`` alone, so the address would travel inside the new error.

The type of the error (``error_text``, ``type(e).__name__``), its HTTP status and a traceback without its message (``error_frames``)
are not stores. A handler that catches local exceptions alone stores no address. A function that takes an exception and writes a
record from it (``the_error_itself``, ``_note_error``) is read where it is defined, and a handler may hand it the exception.

What stays is in ``ALLOWED``, each with its reason, and fails the second test when it is no longer there.
"""

import ast

import pytest

from Tests.etl import etl_errors_detail_support as g
from Tests.etl import etl_log_types_support as s

# What stays, by the module, the function that holds the store and the start of its text, with the reason. A store that no longer
# fails, or that moved or changed, fails the second test: the list cannot rot. The text is the line as the interpreter prints
# its syntax tree (single quotes), cut at the same sixty characters as the key of a finding.
ALLOWED = {
    ("base.py", "process_in_batches", "self.should_stop_on_error(e)"): "an isinstance check on the three classes that stop the run: it keeps nothing of the error, and no line of the function is written from what it answers",
    ("base.py", "run", "handle_exception(e, logger=self.logger, reraise=False, add_context=err_ctx)"[:60]): "handle_exception writes one line with the class of the error and the stage, at ERROR, or at DEBUG since T-423 when the stage already said the failure, and never its message as a request raised it; the error it returns is dropped here, and the raise below keeps the cause as an attribute, not as __cause__",
    ("goldigging/goldigging_youtube_posts.py", "fetch_video_details", "youtube_wont_serve(str(exc))"): "it reads the text to tell whether YouTube will not serve the video to everyone: youtube_wont_serve answers a yes or a no, and nothing of the text is kept",
    ("news/reddit_unified_etl.py", "fetch_all_subreddits", "fell_back.append((subreddit, str(exc).removeprefix(f'r/{subreddit}: \")))))"[:60]): "RedditOAuthError is built only from the module's own words (the group, the type of a request error, an HTTP status, a fixed sentence: reddit_oauth.py), never from the message of a request nor an address; the reason is logged once, at WARNING, and kept nowhere else",
    ("news/valencia_events/sources/__init__.py", "_fetch_featured", "silent.append(error)"): "the error of the parser that says a public page changed: its message names the page and carries no address of a request, and the first one is raised again when nothing was read",
}

ALLOWED_KEYS = {key[1:] for key in ALLOWED}
SOURCE = s.Source()
MODULES = g.walked()


def _findings(path):
    """Every finding of the module, the allowed ones included."""
    return g.failures(path, SOURCE) + g.unchained(s.Reading(path, SOURCE), path)


def _said(path):
    """The findings of the module, less the ones allowed."""
    return [finding for finding in _findings(path) if finding.key() not in ALLOWED_KEYS]


def _line_of(finding):
    """A finding as one line: its kind, its line, the function that holds it and what makes it one."""
    return f"{finding.kind} {finding.where} in {finding.holder}: {finding.evidence}"


@pytest.mark.parametrize("path", MODULES, ids=s.relative)
def test_no_record_stores_the_message_of_a_request_error(path):
    """A record, a detail, a collection, a return, an exit or a call holds the message of the exception of a request, or a raise
    wraps it without ``from``. The type of the error, and the HTTP status when there is one: ``error_text(e)``."""
    assert not _said(path), "\n".join(_line_of(finding) for finding in _said(path))


@pytest.mark.parametrize("key", sorted(ALLOWED))
def test_an_allowed_store_is_still_there_and_allowed_for_a_said_reason(key):
    """Each entry of ALLOWED names a store that is there: one that no longer fails, or that moved or changed, is an entry to
    remove. And the reason is said."""
    findings = [finding for finding in _findings(s.ETL / key[0]) if finding.key() == key[1:]]

    assert findings, f"{key}: nothing to allow; remove the entry"
    assert len(ALLOWED[key]) > 20, f"{key}: say why it stays"


def test_news_the_base_class_and_the_fanatical_etl_are_walked():
    """``news`` has guards for its log lines alone, and the stages of the base class make the requests: both are walked here. So is
    ``games_get_fanatical.py``, whose key travels in the query string of its address."""
    names = [s.relative(path) for path in MODULES]

    assert "base.py" in names and "run_summary.py" in names and "expanded/newsapi_etl.py" in names
    assert any(name.startswith("news/") for name in names)
    assert "games/games_get_fanatical.py" in names


def test_each_storing_function_is_still_defined():
    """Every name of STORING is a function of a module the guard walks: one that was renamed or removed is a name to remove."""
    defined = {node.name for path in MODULES for node in ast.parse(path.read_text(encoding="utf-8")).body if isinstance(node, s.FUNCTIONS)}

    assert not g.STORING - defined


SAMPLE = """
import json
import logging
import sys

import requests

from src.exceptions.base import ETLError, error_text

logger = logging.getLogger(__name__)


def in_a_record(url, stats, name):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        stats["errors_detail"].append({"message": f"could not read {name}: {e}", "type": type(e).__name__})
        stats["errors"][name] = str(e)
        stats["count"] = 1
    return data


def through_a_field(url, result):
    try:
        page = requests.get(url, timeout=5)
        page.raise_for_status()
    except requests.RequestException as exc:
        result.error = str(exc).removeprefix(url).strip(": ")
        result.status = exc.response.status_code
    return result


def by_keyword(url, stats):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        failure = dict(message=str(e), source="x")
    return data


def detail(url, metrics):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        metrics.add_error_detail(error_message=str(e), error_type=type(e).__name__, stack_trace=None)
        metrics.add_error_detail(error_message=error_text(e), error_type=type(e).__name__)
    return data


def collected(url, unreadable):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        unreadable.append(e)
    return data


def handed_over(url, notifier):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        notifier(e)
        logger.error(f"could not read: {e}")
        return {"source": "x", "error": error_text(e)}
    return data


def returned(url):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        return str(e)
    return data


def exits(url, name):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        sys.exit(f"could not read {name}: {e}")
    return data


def raised(url):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        raise ETLError(f"{url}: no answer ({type(e).__name__})") from e
    return data


def loose(url, stats):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        raise ETLError(f"could not read {url}: {e}")
    return data


def chained(url):
    try:
        data = requests.get(url, timeout=5).json()
    except requests.RequestException as e:
        raise ETLError(f"no answer from {url}: {e}") from e
    return data


def loose_local(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ETLError(f"not JSON: {e}")
    return data


def loose_safe(url):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        raise ETLError(f"could not read: {error_text(e)}")
    return data


def after_the_try(url, stats):
    message = ""
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        message = str(e)
    stats["errors_detail"].append({"message": message})
    return data


def reads_the_status(url, stats):
    try:
        data = requests.get(url, timeout=5).json()
    except requests.RequestException as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        reason = error_text(e) if isinstance(e, requests.RequestException) else type(e).__name__
        stats["status"] = status
        stats["reason"] = reason
    return data


def reads_the_attribute(url, stats):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        stats["args"] = list(getattr(e, "args", ()))
    return data


def local_only(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        return {"error": str(e)}
    return data


def under_a_request_but_local(url):
    try:
        data = json.loads(requests.get(url, timeout=5).text)
    except ValueError as e:
        return {"error": str(e)}
    return data


def the_error_itself(exc, moment):
    return {"timestamp": moment.isoformat(), "message": error_text(exc), "type": type(exc).__name__}


def _note_error(stats, product, exc, message):
    stats["errors"][product] = error_text(exc)
    stats["errors_detail"].append({"timestamp": "x", "message": message, "type": type(exc).__name__})


def stored_through_a_helper(url, stats, moment):
    try:
        data = requests.get(url, timeout=5).json()
    except Exception as e:
        _note_error(stats, "product", e, "could not read the product")
        errors = [the_error_itself(e, moment)]
        note_failed_run(logger, stats, errors)
    return data


def main():
    try:
        in_a_record("https://example.test", {}, "x")
    except Exception as e:
        return {"status": "error", "message": str(e)}
    try:
        local_only("x")
    except Exception as e:
        return {"status": "error", "message": error_text(e)}
    return 0
"""


def _line(fragment, occurrence=1):
    """The line of SAMPLE where ``fragment`` stands for the ``occurrence``-th time."""
    return [number for number, text in enumerate(SAMPLE.split("\n"), 1) if fragment in text][occurrence - 1]


EXPECTED = [
    ("in_a_record", _line('stats["errors_detail"].append({"message": f"could not read {name}'), g.COLLECTED),
    ("in_a_record", _line('stats["errors_detail"].append({"message": f"could not read {name}'), g.RECORD),
    ("in_a_record", _line('stats["errors"][name] = str(e)'), g.RECORD),
    ("through_a_field", _line("result.error = str(exc).removeprefix(url)"), g.RECORD),
    ("by_keyword", _line("failure = dict(message=str(e)"), g.RECORD),
    ("detail", _line("metrics.add_error_detail(error_message=str(e)"), g.DETAIL),
    ("collected", _line("unreadable.append(e)"), g.COLLECTED),
    ("handed_over", _line("notifier(e)"), g.HANDS),
    ("returned", _line("return str(e)"), g.RETURNED),
    ("exits", _line("sys.exit(f"), g.RAISED),
    ("after_the_try", _line('stats["errors_detail"].append({"message": message})'), g.COLLECTED),
    ("after_the_try", _line('stats["errors_detail"].append({"message": message})'), g.RECORD),
    ("reads_the_attribute", _line('stats["args"] = list('), g.RECORD),
    ("main", _line('return {"status": "error", "message": str(e)}'), g.RECORD),
    ("loose", _line('raise ETLError(f"could not read {url}: {e}")'), "UNCHAINED"),
]

QUIET = {"raised", "chained", "loose_local", "loose_safe", "reads_the_status", "local_only", "under_a_request_but_local", "the_error_itself", "_note_error", "stored_through_a_helper"}


def _sample(tmp_path):
    """The sample module under ``tmp_path``. Its path and the source of the tree."""
    root = tmp_path / "tree"
    path = root / "src" / "etl" / "sample.py"
    path.parent.mkdir(parents=True)
    path.write_text(SAMPLE, encoding="utf-8")
    return path, s.Source(root)


def _found(tmp_path):
    path, source = _sample(tmp_path)
    return g.failures(path, source) + g.unchained(s.Reading(path, source), path)


def test_the_sample_stores_where_it_should_and_nowhere_else(tmp_path):
    """Every finding of the sample, by the function that holds it, its line and its kind. The function that returns a record is said
    once, as a record. The ten functions that store nothing are not among them."""
    said = _found(tmp_path)

    assert sorted((finding.holder, finding.node.lineno, finding.kind) for finding in said) == sorted(EXPECTED)
    assert not {finding.holder for finding in said} & QUIET
    assert all(finding.where == f"sample.py:{finding.node.lineno}" for finding in said)


def test_the_evidence_says_what_makes_the_store(tmp_path):
    """The field, the key of the record, the function that receives the exception or the exit: what makes it a store."""
    said = {(finding.holder, finding.kind): finding.evidence for finding in _found(tmp_path)}

    assert said[("through_a_field", g.RECORD)] == "result.error is given the text of the exception"
    assert said[("by_keyword", g.RECORD)] == "dict() is given the text of the exception (message)"
    assert said[("handed_over", g.HANDS)] == "notifier() receives the exception"
    assert said[("exits", g.RAISED)] == "sys.exit is given the text of the exception"
    assert said[("loose", "UNCHAINED")] == "raises ETLError with the text of the exception and no from"


def test_the_allowlist_is_what_the_first_test_leaves_out(tmp_path):
    """A finding whose function and text are in ALLOWED is not said; the others still are."""
    path, source = _sample(tmp_path)
    findings = g.failures(path, source) + g.unchained(s.Reading(path, source), path)
    kept = next(finding for finding in findings if finding.holder == "detail")
    allowed = {("sample.py", *kept.key()): "the sample says so, long enough to be a reason"}
    said = [finding for finding in findings if finding.key() not in {key[1:] for key in allowed}]

    assert "detail" not in {finding.holder for finding in said}
    assert "in_a_record" in {finding.holder for finding in said}


if __name__ == "__main__":
    pytest.main([__file__])
