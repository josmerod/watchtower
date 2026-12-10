"""A log line of the ETLs outside ``news`` names the type of a request error, never its message, and never an address.

The message of a failed request repeats the whole address that was asked for, and an address can carry a credential (T-394). A
traceback prints that message too. ``news`` logs the type alone since T-397; outside it, a log call in a handler whose ``try``
holds a request still quoted the exception (``{e}``, ``{exc}``, ``str(e)``, ``logger.error("… %s", e)``), a wrapper that closes
the entry point printed a traceback next to its line, and a line at WARNING or ERROR named the address.

This guard reads the source, as ``Tests/unit/test_etl_json_written_whole.py`` does for the JSON. The syntax tree of every
module under ``src/etl`` outside ``news`` is read by ``Tests/etl/etl_log_types_support.py``: each log call is placed in its
handler, and the ``try`` of the handler is read for a request, straight in its body or followed through a helper into the module
it comes from. Four kinds of log call fail, with their line:

- ``REQUEST``: in a handler whose ``try`` holds a request, or that catches an error whose message carries the address
  (``SourceError``, the ``ETLError`` of the base class), the call quotes the exception.
- ``TRACEBACK``: there, the call prints a traceback (``exc_info``, or the ``exception`` level).
- ``WRAPPER``: in the catch-all handler that closes an entry point (``main()``, ``run()``, the ``__main__`` block), the call
  quotes the exception or prints a traceback. The run dies there: the interpreter prints the traceback.
- ``ADDRESS``: at WARNING, ERROR or CRITICAL, the call interpolates a name that is an address (``url``, ``feed_url``, ``item.url``).

What is left as it is: a log call that quotes a local exception, in a handler whose ``try`` holds no request, or that catches
local exceptions alone. It holds no address. ``local_quotes`` lists those, for the report.

Not this guard's: ``news``, with its own guards (T-397). The base class, ``expanded/newsapi_etl.py`` and
``games/games_get_fanatical.py`` are walked like any other module: the stages of the first make the requests of most ETLs, the second
runs in the cycle since T-407 (it skips itself without its key), and the third carries its key in the query string of its address.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from Tests.etl import etl_log_types_support as s

# What stays, by the function that holds the line and the start of its message, with the reason. A line that no longer fails,
# or that moved or changed its message, fails the second test: the list cannot rot.
ALLOWED = {
    # ("relative/module.py", "function", "the start of the message"): "why it stays",
    ("ai_platforms/replicate_models_etl.py", "main", "f'Replicate models ETL failed: {e}'"): (
        "The error is the module's own ReplicateError, built since T-397 from its own words alone (`no answer (ConnectionError)`, "
        "`the API answered 503`) and chained to nothing: no address and no key. Tests/etl/test_etl_log_types_ai_platforms.py pins the line"
    ),
    ("benchmarks/bridgebench_etl.py", "run", "'BridgeBench %s; the last good files are kept'"): (
        "It prints a BridgeBenchError, and the module builds its message: what `error_text` says of the request's error (line 104), an HTTP "
        "status, or a sentence of its own. Tests/etl/test_bridgebench_etl.py pins the line"
    ),
    ("goldigging/goldigging_scavenging_etl.py", "fetch_rss_entries", "f'Malformed feed at {_public_url(url)}: {feed.bozo_exception"): (
        "The address is written through `_public_url`, which leaves out the user info, the query (the account of the tracker) and the "
        "fragment; `bozo_exception` is the parser's error on the document it read, which names no address. "
        "Tests/etl/test_goldigging_scavenging_etl.py holds that no line names the account"
    ),
    ("goldigging/goldigging_scavenging_etl.py", "fetch_rss_entries", "f'Failed fetching {_public_url(url)}: {exc.cause}'"): (
        "The address is written through `_public_url`, which leaves out the user info, the query (the account of the tracker) and the "
        "fragment; `exc.cause` is the status or the class of the error, as the helper of the feed says it. "
        "Tests/etl/test_goldigging_scavenging_etl.py holds that no line names the account"
    ),
    ("goldigging/goldigging_scavenging_etl.py", "fetch_rss_entries", "f'Failed fetching {_public_url(url)}: {type(e).__name__}'"): (
        "The address is written through `_public_url`, which leaves out the user info, the query (the account of the tracker) and the "
        "fragment; the error is named by its class alone. Tests/unit/test_audit_quick_wins.py holds that no line names the account"
    ),
}

SOURCE = s.Source()
MODULES = s.walked()


def _said(path):
    """The findings of the module, less the ones allowed. An entry allows a line in its own module alone."""
    allowed = {key[1:] for key in ALLOWED if key[0] == s.relative(path)}
    return [finding for finding in s.failures(path, SOURCE) if finding.call.key() not in allowed]


def _line_of(finding):
    """A finding as one line: its kind, its line, and what makes it one."""
    return f"{finding.kind} {finding.where}: {finding.evidence}"


@pytest.mark.parametrize("path", MODULES, ids=s.relative)
def test_no_error_line_quotes_a_request_error_or_names_an_address(path):
    """A log call that quotes the exception of a request, prints a traceback where a request failed or the run dies, or names an
    address at WARNING, ERROR or CRITICAL. The type of the error, and the HTTP status when there is one: ``{type(e).__name__}``."""
    assert not _said(path), "\n".join(_line_of(finding) for finding in _said(path))


@pytest.mark.parametrize("key", sorted(ALLOWED))
def test_an_allowed_line_is_still_there_and_allowed_for_a_said_reason(key):
    """Each entry of ALLOWED names a finding that is there: one that no longer fails, or that moved or changed its message, is an
    entry to remove. And the reason is said."""
    findings = [finding for finding in s.failures(s.ETL / key[0], SOURCE) if finding.call.key() == (key[1], key[2])]

    assert findings, f"{key}: nothing to allow; remove the entry"
    assert len(ALLOWED[key]) > 20, f"{key}: say why it stays"


def test_news_alone_is_not_walked():
    """``news`` has T-397 and its own guards. The base class and the NewsAPI ETL are walked: the stages of the first make the
    requests of most ETLs, and the second runs in the cycle since T-407, its lines held by this guard and its own test. So is
    the Fanatical ETL, whose key travels in the query string of its address."""
    names = [s.relative(path) for path in MODULES]

    assert not any(name.startswith("news/") for name in names)
    assert "games/games_get_deals.py" in names and "base.py" in names and "expanded/newsapi_etl.py" in names
    assert "games/games_get_fanatical.py" in names


FETCHING = """
import requests


def page_of(url):
    return requests.get(url, timeout=5).text
"""

BASE_READER = """
class BaseReader:
    def _get(self, url):
        import requests

        return requests.get(url, timeout=5).text
"""

SAMPLE = """
import json
import logging

import requests
from bs4 import Tag

from src.etl.base_reader import BaseReader
from src.utils.fetching import page_of

logger = logging.getLogger(__name__)


def _fault(error):
    return type(error).__name__


def quoted_every_way(url):
    try:
        response = requests.get(url, timeout=5)
        response.raise_for_status()
    except Exception as e:
        logger.error(f"could not read: {e}")
        logger.error(f"could not read: {e!s}")
        logger.error(f"could not read: {str(e)}")
        logger.error("could not read: %s", e)
        logger.error("could not read: {}".format(e))
        logger.error("could not read: " + str(e))
        message = str(e)
        logger.error(f"gave up: {message}")
        return None
    return response


class Reader(BaseReader):
    def _page(self, url):
        return self.session.get(url, timeout=5)

    def read(self, url):
        try:
            return self._page(url)
        except Exception as e:
            logger.error(f"could not read: {e}")

    def listing(self, url):
        try:
            return self._get(url)
        except Exception as e:
            logger.error(f"could not read: {e}")


def named_well(url):
    try:
        response = requests.get(url, timeout=5)
    except requests.RequestException as e:
        logger.error(f"could not read the listing ({_fault(e)})")
        logger.error(f"could not read the listing ({type(e).__name__}, HTTP {e.response.status_code})")
    try:
        page_of(url)
    except requests.RequestException as e:
        logger.exception(f"could not read: {e}")
        logger.warning(f"could not read: {e}", exc_info=True)
    try:
        etl.run()
    except ETLError as exc:
        logger.error("%s failed: %s", etl.name, exc)
    return url


def by_a_conditional(url):
    try:
        response = requests.get(url, timeout=5)
    except Exception as e:
        reason = str(e) if isinstance(e, requests.RequestException) else "no answer"
        logger.error(f"gave up: {reason}")
        logger.error(f"cut: {str(e).split(':')[0]}")
        logger.error(f"the type: {_fault(e)} and {type(e).__name__}")
    return response


def local_only(path):
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
    except OSError as e:
        logger.error(f"could not read {path}: {e}")
    except ValueError as e:
        logger.warning(f"not JSON: {e}")
    try:
        path.write_text(data)
    except OSError as e:
        logger.warning(f"could not write ({e})", exc_info=True)
    return data


def mixed(url):
    try:
        data = json.loads(requests.get(url, timeout=5).text)
    except ValueError as e:
        logger.warning(f"not JSON ({e})")
    return data


class Fetcher:
    def get(self, address):
        return requests.get(address, timeout=5).text


def attribute_of(tag: Tag | None):
    try:
        href = tag.get("href")
    except Exception as e:
        logger.error(f"href: {e}")
    return href


def asked_through(thing: Fetcher):
    try:
        return thing.get("https://example.test")
    except Exception as e:
        logger.error(f"asked: {e}")
    return None


def made_in_the_function():
    thing = Fetcher()
    try:
        return thing.get("https://example.test")
    except Exception as e:
        logger.error(f"made: {e}")
    return None


def of_a_dict(head):
    meta = {"title": "x"} if head is None else {"title": "y"}
    try:
        title = meta.get("title")
    except Exception as e:
        logger.error(f"dict: {e}")
    return title


def main():
    try:
        quoted_every_way("https://example.test")
    except Exception as e:
        logger.error(f"Sample ETL failed: {e}")
    try:
        local_only("x")
    except Exception as e:
        logger.error(f"Sample ETL failed: {type(e).__name__}", exc_info=True)
    return 0


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        logger.error(f"Sample ETL failed: {e}")
    logger.warning(f"the ranking at {feed_url} holds no list")
    logger.warning(f"bundle {bundle.url} was skipped")
    logger.info(f"asking {url}")
"""


def _sample(tmp_path):
    """The sample tree under ``tmp_path``: the module, the helper it imports and the base of its class. The path of the module and the source."""
    root = tmp_path / "tree"
    for relative, text in {"src/etl/sample.py": SAMPLE, "src/utils/fetching.py": FETCHING, "src/etl/base_reader.py": BASE_READER}.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text, encoding="utf-8")
    return root / "src" / "etl" / "sample.py", s.Source(root)


def _line(fragment, occurrence=1):
    """The line of SAMPLE where ``fragment`` stands for the ``occurrence``-th time."""
    return [number for number, text in enumerate(SAMPLE.split("\n"), 1) if fragment in text][occurrence - 1]


def _quoted_lines():
    """The seven log lines of ``quoted_every_way``, each ``logger.error``."""
    return [_line("logger.error", number) for number in range(1, 8)]


def test_the_guard_sees_each_way_of_quoting_a_request_error(tmp_path):
    """An f-string, ``!s``, ``str()``, lazy ``%s``, ``format()``, a sum, and a name the handler filled first: seven lines of one
    handler, and the request stands in its ``try``. Through a helper: a method of the class, a method of its base in another
    module, and a function of another module of the tree: the finding says through which."""
    path, source = _sample(tmp_path)
    said = s.say("sample.py", s.place(path, source))
    request = {finding.call.line: finding.evidence for finding in said if finding.kind == s.REQUEST}

    assert [(finding.call.line, finding.kind) for finding in said if finding.call.holder == "quoted_every_way"] == [(line, s.REQUEST) for line in _quoted_lines()]
    assert f"the try holds a request at line {_line('requests.get(url, timeout=5)')}: requests.get" in request[_quoted_lines()[0]]
    assert "through src/etl/sample.py:_page" in request[_line('logger.error(f"could not read: {e}")', 2)]
    assert "through src/etl/base_reader.py:_get" in request[_line('logger.error(f"could not read: {e}")', 3)]
    assert "through src/utils/fetching.py:page_of" in request[_line('logger.exception(f"could not read: {e}")')]


def test_what_names_the_type_and_the_status_is_not_a_failure(tmp_path):
    """``_fault(e)``, ``type(e).__name__``, ``e.response.status_code``: the type and the code, never the message."""
    path, source = _sample(tmp_path)
    lines = {finding.call.line for finding in s.say("sample.py", s.place(path, source))}

    assert _line('logger.error(f"could not read the listing ({_fault(e)})")') not in lines
    assert _line('logger.error(f"could not read the listing ({type(e).__name__}') not in lines


def test_a_conditional_and_a_method_on_the_text_are_followed(tmp_path):
    """``reason = str(e) if … else "no answer"`` and ``str(e).split(':')[0]``: the text of the exception behind a conditional or a
    method, in a log line. The type next to them is not a failure."""
    path, source = _sample(tmp_path)
    said = {finding.call.line: finding.kind for finding in s.say("sample.py", s.place(path, source)) if finding.call.holder == "by_a_conditional"}

    assert said == {_line('logger.error(f"gave up: {reason}")'): s.REQUEST, _line("cut: {str(e).split"): s.REQUEST}


def test_a_traceback_next_to_a_request_or_where_the_run_dies_fails(tmp_path):
    """``logger.exception`` and ``exc_info=True`` in a handler whose ``try`` holds a request; ``exc_info`` in the wrapper of an
    entry point, under a message that quotes nothing: the traceback still prints the rest. A traceback under a local error stays."""
    path, source = _sample(tmp_path)
    said = s.say("sample.py", s.place(path, source))
    tracebacks = [finding.call.line for finding in said if finding.kind == s.TRACEBACK]
    wrappers = [(finding.call.line, "quotes the exception" in finding.evidence) for finding in said if finding.kind == s.WRAPPER]

    assert tracebacks == [_line('logger.exception(f"could not read: {e}")'), _line('logger.warning(f"could not read: {e}", exc_info=True)')]
    assert wrappers == [
        (_line('logger.error(f"Sample ETL failed: {e}")', 1), True),
        (_line('logger.error(f"Sample ETL failed: {type(e).__name__}", exc_info=True)'), False),
        (_line('logger.error(f"Sample ETL failed: {e}")', 2), True),
    ]


def test_an_error_whose_message_carries_the_address_counts_as_a_request(tmp_path):
    """The handler catches ``ETLError``: the base class raises it with the message of the stage that failed, whatever the ``try``
    calls (``etl.run()`` holds no request the guard can see)."""
    path, source = _sample(tmp_path)
    findings = [finding for finding in s.say("sample.py", s.place(path, source)) if finding.call.line == _line('logger.error("%s failed: %s", etl.name, exc)')]

    assert [(finding.kind, "ETLError" in finding.evidence) for finding in findings] == [(s.REQUEST, True)]


def test_a_local_exception_is_left_alone(tmp_path):
    """A file that cannot be read, a document that is not JSON, a write that fails, the attribute of a tag, the key of a dict: no
    address in any of them, traceback or not. A handler that catches local exceptions alone, under a ``try`` that holds a request, is
    local too: a ``ValueError`` of ``json.loads`` is not the error of the request."""
    path, source = _sample(tmp_path)
    said = s.say("sample.py", s.place(path, source))
    local = s.local_quotes(path, source)

    assert not [finding for finding in said if finding.call.holder in {"local_only", "mixed", "attribute_of", "of_a_dict"}]
    assert sorted(item.call.line for item in local) == sorted([_line('logger.error(f"could not read {path}: {e}")'), _line('logger.warning(f"not JSON: {e}")'), _line('logger.warning(f"could not write ({e})'), _line('logger.warning(f"not JSON ({e})")'), _line('logger.error(f"href: {e}")'), _line('logger.error(f"dict: {e}")')])
    assert not any(item.wrapper for item in local)


def test_an_address_at_warning_fails_and_not_at_info(tmp_path):
    """``feed_url``, ``bundle.url``: a name that is an address, at WARNING. The same at INFO: not a failure."""
    path, source = _sample(tmp_path)
    lines = sorted(finding.call.line for finding in s.say("sample.py", s.place(path, source)) if finding.kind == s.ADDRESS_LINE)

    assert lines == sorted([_line('logger.warning(f"the ranking at {feed_url} holds no list")'), _line('logger.warning(f"bundle {bundle.url} was skipped")')])


def test_a_method_of_a_library_object_is_not_the_method_of_a_class_of_the_module(tmp_path):
    """``tag.get("href")`` on a ``Tag`` of BeautifulSoup and ``meta.get("title")`` on a dict, in a module whose ``Fetcher`` has a
    ``get`` that asks: the same name, not the same method. What types the receiver says which it is: annotated, or made by a
    constructor of the checkout before the call. A receiver typed as a class of the checkout, or made as one, is followed."""
    path, source = _sample(tmp_path)
    said = {finding.call.line: finding.evidence for finding in s.say("sample.py", s.place(path, source)) if finding.kind == s.REQUEST}

    assert _line('logger.error(f"href: {e}")') not in said and _line('logger.error(f"dict: {e}")') not in said
    assert "through src/etl/sample.py:get" in said[_line('logger.error(f"asked: {e}")')]
    assert "through src/etl/sample.py:get" in said[_line('logger.error(f"made: {e}")')]


def test_the_whole_sample_fails_where_it_should_and_nowhere_else(tmp_path):
    """Every finding of the sample: the seven of the handler, the two through a helper, the two through a class of the module, the four
    with a traceback, the one of ETLError, the three wrappers (two of them over a request, so a REQUEST finding too), the two
    addresses and the two behind a conditional or a method. A log call of ``local_only``, of ``mixed``, of ``attribute_of`` or of
    ``of_a_dict``, the one at INFO and the one that names the type are not among them."""
    path, source = _sample(tmp_path)
    said = s.say("sample.py", s.place(path, source))
    first_wrapper, last_wrapper = _line('logger.error(f"Sample ETL failed: {e}")', 1), _line('logger.error(f"Sample ETL failed: {e}")', 2)

    assert sorted((finding.call.line, finding.kind) for finding in said) == sorted([
        *[(line, s.REQUEST) for line in _quoted_lines()],
        (_line('logger.error(f"could not read: {e}")', 2), s.REQUEST),
        (_line('logger.error(f"could not read: {e}")', 3), s.REQUEST),
        (_line('logger.exception(f"could not read: {e}")'), s.REQUEST),
        (_line('logger.exception(f"could not read: {e}")'), s.TRACEBACK),
        (_line('logger.warning(f"could not read: {e}", exc_info=True)'), s.REQUEST),
        (_line('logger.warning(f"could not read: {e}", exc_info=True)'), s.TRACEBACK),
        (_line('logger.error("%s failed: %s", etl.name, exc)'), s.REQUEST),
        (first_wrapper, s.REQUEST),
        (first_wrapper, s.WRAPPER),
        (_line('logger.error(f"Sample ETL failed: {type(e).__name__}", exc_info=True)'), s.WRAPPER),
        (last_wrapper, s.REQUEST),
        (last_wrapper, s.WRAPPER),
        (_line('logger.warning(f"the ranking at {feed_url} holds no list")'), s.ADDRESS_LINE),
        (_line('logger.warning(f"bundle {bundle.url} was skipped")'), s.ADDRESS_LINE),
        (_line('logger.error(f"asked: {e}")'), s.REQUEST),
        (_line('logger.error(f"made: {e}")'), s.REQUEST),
        (_line('logger.error(f"gave up: {reason}")'), s.REQUEST),
        (_line("cut: {str(e).split"), s.REQUEST),
    ])


def test_the_allowlist_is_what_the_first_test_leaves_out(tmp_path):
    """A finding whose function and message are in ALLOWED is not said; one that differs by its message still is."""
    path, source = _sample(tmp_path)
    allowed = {("sample.py", "Reader", "could not read: {e}"): "the sample says so, long enough to be a reason"}
    said = s.say("sample.py", s.place(path, source))
    left = [finding for finding in said if (finding.call.holder, finding.call.text()[:60]) not in {(holder, start) for _, holder, start in allowed}]

    assert [finding.call.line for finding in left] == [finding.call.line for finding in said if finding.call.holder != "Reader"]


def test_an_entry_allows_a_line_in_its_own_module_alone(monkeypatch):
    """The same function and the same line in another module stay said: an entry is its module's. The findings are doubled."""
    key = next(key for key in ALLOWED if key[0].startswith("goldigging/"))
    finding = SimpleNamespace(call=SimpleNamespace(key=lambda: key[1:]))
    monkeypatch.setattr(s, "failures", lambda path, source: [finding])

    for name, said in ((key[0], False), ("games/another_module.py", True)):
        monkeypatch.setattr(s, "relative", lambda path, name=name: name)

        assert bool(_said(Path("module.py"))) is said, name


if __name__ == "__main__":
    pytest.main([__file__])
