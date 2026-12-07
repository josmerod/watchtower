"""A stamp of ours is read through ``read_stamp()``. The guard (T-428).

A stamp of ours written into ``data/`` names its zone (T-409, ``2026-12-06T12:00:00+00:00``), and what was written before it
does not (``2026-12-06T12:00:00``), which is UTC. Read by hand, ``datetime.fromisoformat(text.replace("Z", "+00:00"))`` gives the
first an aware moment and the second a naive one: each works alone, and side by side, in a list, a sort or a comparison, they
raise ``TypeError: can't compare offset-naive and offset-aware datetimes``; a stamp with another offset (``+02:00``) is shown
where it says instead of the instant it names. ``read_stamp(text)`` answers the instant in UTC without its zone, whichever way the
file says it, and each module keeps its clock: ``in_utc(read_stamp(text))`` where it compares with an aware clock.

The guard reads the source: the syntax tree of every module under ``src`` but the time helpers, which define the readers. A
reader line holds a call named ``fromisoformat``, ``strptime``, ``timestamp`` or ``fromtimestamp``. The last is named only when
the call gives no zone, no second argument and no ``tz`` or ``timezone`` keyword (T-458): an epoch read with its zone is right
by construction. It passes when it reads through ``read_stamp()`` (such a line holds no call of the four) or when it has an
entry with its reason: ``ALLOWED`` in ``stamp_readers_allowed``. An entry that matches no reader call any more fails too: it
is removed. What the three words of a reason are is in the docstring of ``Tests/unit/stamp_readers_support.py``.

The reader lines of the ETL packages were entered ``UNREAD`` on ``cded6c22`` and read one by one (T-460): none is left, and
``UNREAD_CEILING`` is 0. The word stays: a test below holds the entries of the packages under the ceiling, so that a new reader
line is read, never entered.

The reader itself is tested on snippets below, so that a call it stops seeing is noticed.

While working, ``-k "<a word of a path>"`` runs the guard on the modules whose path holds the word and on their entries;
the whole file takes a few seconds.
"""

import re
from pathlib import Path

import pytest

from Tests.unit import stamp_readers_support as guard
from Tests.unit.stamp_readers_allowed import ALLOWED

MODULES = [guard.relative(path, guard.CHECKOUT / "src") for path in guard.walked()]
HOW_TO_FIX = "read through read_stamp() when the date is a stamp of ours (in_utc(read_stamp(...)) where the module compares with an aware clock); an epoch read without its zone takes it in the call (datetime.fromtimestamp(value, tz=UTC)); otherwise add the entry with its reason to Tests/unit/stamp_readers_allowed.py"
# What an address, a key or a host looks like: the repository is public and an entry quotes a line of the source.
ADDRESS = re.compile(r"://|www\.|https?|\b\d{1,3}(?:\.\d{1,3}){3}\b|[A-Za-z0-9_-]*@[A-Za-z0-9-]*\.|\b(?:api_?key|token|secret|password)\b|\b[A-Za-z0-9]{32,}\b", re.IGNORECASE)


@pytest.fixture(scope="module")
def source() -> guard.Source:
    return guard.Source()


@pytest.mark.parametrize("module", MODULES)
def test_a_module_reads_no_date_by_hand(module: str, source: guard.Source) -> None:
    allowed = {key for key in ALLOWED if key[0] == module}
    left = guard.left(source.findings(module), [(key[1], key[2]) for key in allowed])
    assert not left, "\n" + "\n".join(f"{finding.said(module)}\n      -> {HOW_TO_FIX}" for finding in left)


@pytest.mark.parametrize("key", sorted(ALLOWED), ids=[f"{key[0]}: {key[1]}" for key in sorted(ALLOWED)])
def test_an_allowed_line_is_still_there(key: tuple[str, str, str], source: guard.Source) -> None:
    module, reader, text = key
    assert module in MODULES, f"{module} is not walked: the entry is in the wrong file or the module is gone"
    assert any(finding.reader == reader and finding.text == text for finding in source.findings(module)), f"nothing is read any more with {reader} on {module}: {text!r}: remove the entry"
    reason = ALLOWED[key]
    word, colon, sentence = reason.partition(":")
    assert word in guard.WORDS and colon and sentence.startswith(" "), "the reason begins with SOURCE:, OURS: or UNREAD: and a space"
    if word == "UNREAD":
        assert reason == guard.UNREAD_WHY, "UNREAD says that and nothing else"
        assert module.startswith("etl/"), f"{module}: UNREAD is for the lines of the ETL packages alone"
    else:
        assert len(sentence) >= 25 and sentence.endswith("."), "say what the line reads and why it stays, in a sentence"


def test_the_unread_lines_never_grow() -> None:
    unread = sum(1 for reason in ALLOWED.values() if reason.startswith("UNREAD:"))
    assert unread <= guard.UNREAD_CEILING, f"{unread} UNREAD entries and the ceiling is {guard.UNREAD_CEILING}: a new reader line is read (SOURCE: or OURS:) or converted, never entered UNREAD"
    assert unread == guard.UNREAD_CEILING, f"{unread} UNREAD entries under a ceiling of {guard.UNREAD_CEILING}: lower UNREAD_CEILING to {unread}"


def test_the_guard_walks_every_module_but_the_helpers() -> None:
    assert "etl/base.py" in MODULES
    assert "etl/news/_feed.py" in MODULES
    assert "models/base.py" in MODULES
    assert "utils/datetime_utils.py" not in MODULES
    assert len(MODULES) > 200


def test_no_entry_holds_an_address_a_key_or_a_host() -> None:
    for key, reason in ALLOWED.items():
        for part in (*key, reason):
            assert not ADDRESS.search(part), f"an entry quotes an address, a key or a host: {ADDRESS.search(part).group(0)!r} in {key[0]}"


def calls(findings: list[guard.Finding]) -> list[tuple[str, int]]:
    return [(finding.reader, finding.line) for finding in findings]


def test_a_finding_quotes_the_text_that_was_parsed(tmp_path: Path) -> None:
    """A module that changes under the guard keeps the line and the words of the text that was parsed (T-484).

    A commit in another shell takes the unstaged changes out of the worktree while its hooks run and puts them back: until
    T-484 the tree was kept and the file read again for every finding, and a module read in between gave the line number of
    one text with the words of another.
    """
    module = tmp_path / "src" / "etl" / "sample.py"
    module.parent.mkdir(parents=True)
    module.write_text("moment = datetime.fromisoformat(text)\n", encoding="utf-8")
    source = guard.Source(tmp_path)
    module.write_text("\n\nmoment = read_stamp(text)\nother = datetime.fromisoformat(text)\n", encoding="utf-8")
    found = source.findings("etl/sample.py")
    assert calls(found) == [("fromisoformat", 1)]
    assert found[0].text == "moment = datetime.fromisoformat(text)"


# (the case, the snippet, the entries the test gives: (the reader, the text of the line), what is left: the reader and the line)
CASES = [
    ("fromisoformat", "moment = datetime.fromisoformat(text)", (), [("fromisoformat", 1)]),
    ("the same line with an entry", "moment = datetime.fromisoformat(text)", (("fromisoformat", "moment = datetime.fromisoformat(text)"),), []),
    ("an entry of another text", "moment = datetime.fromisoformat(text)", (("fromisoformat", "moment = datetime.fromisoformat(other)"),), [("fromisoformat", 1)]),
    ("read_stamp", "moment = read_stamp(text)", (), []),
    ("read_stamp in the clock of the module", "moment = in_utc(read_stamp(text))", (), []),
    ("a day", "day = date.fromisoformat(value)", (), [("fromisoformat", 1)]),
    ("the time of a pass", 'start = time.fromisoformat("19:30")', (), [("fromisoformat", 1)]),
    ("strptime", 'moment = datetime.strptime(text, "%Y-%m-%d")', (), [("strptime", 1)]),
    ("an epoch", "epoch = moment.timestamp()", (), [("timestamp", 1)]),
    ("the epoch of the clock of the module", 'row = {"id": f"rule_{int(utc_now().timestamp())}"}', (), [("timestamp", 1)]),
    ("two readers on one line", "epoch = datetime.strptime(text, fmt).replace(tzinfo=UTC).timestamp()", (), [("strptime", 1), ("timestamp", 1)]),
    ("two readers on one line, one entered", "epoch = datetime.strptime(text, fmt).replace(tzinfo=UTC).timestamp()", (("timestamp", "epoch = datetime.strptime(text, fmt).replace(tzinfo=UTC).timestamp()"),), [("strptime", 1)]),
    ("a call that is no reader", "moment = parsedate_to_datetime(text)", (), []),
    ("a mention in a docstring", '"""It reads with datetime.fromisoformat(text)."""', (), []),
    ("a mention in a comment", "# moment = datetime.fromisoformat(text)", (), []),
    ("an indented line", "def f(text):\n    return datetime.fromisoformat(text)", (), [("fromisoformat", 2)]),
    ("the same reader twice", "a = datetime.fromisoformat(x)\nb = datetime.fromisoformat(y)", (), [("fromisoformat", 1), ("fromisoformat", 2)]),
    ("the same text twice", "if text:\n    moment = datetime.fromisoformat(text)\nelse:\n    moment = datetime.fromisoformat(text)", (), [("fromisoformat", 2), ("fromisoformat", 4)]),
    ("the same text twice, one entry", "if text:\n    moment = datetime.fromisoformat(text)\nelse:\n    moment = datetime.fromisoformat(text)", (("fromisoformat", "moment = datetime.fromisoformat(text)"),), []),
    # The fourth name (T-458): an epoch read with its zone is right by construction and is not named; without its zone, the line is a reader line like any other.
    ("an epoch read without its zone", "moment = datetime.fromtimestamp(value)", (), [("fromtimestamp", 1)]),
    ("an epoch read without its zone, with an entry", "moment = datetime.fromtimestamp(value)", (("fromtimestamp", "moment = datetime.fromtimestamp(value)"),), []),
    ("an epoch read with its zone by position", "moment = datetime.fromtimestamp(value, UTC)", (), []),
    ("an epoch read with the zone of UTC through its class", "moment = datetime.fromtimestamp(value, timezone.utc)", (), []),
    ("an epoch read with its zone by keyword", "moment = datetime.fromtimestamp(value, tz=UTC)", (), []),
    ("an epoch read with its zone by the keyword timezone", "moment = datetime.fromtimestamp(value, timezone=UTC)", (), []),
    ("an epoch read with its zone by keyword, after a keyword argument", "moment = datetime.fromtimestamp(timestamp=value, tz=UTC)", (), []),
    ("an epoch read with None for its zone", "moment = datetime.fromtimestamp(value, None)", (), [("fromtimestamp", 1)]),  # None is the clock of the machine
    ("an epoch read on the clock of the machine, then converted", "moment = datetime.fromtimestamp(value).astimezone(UTC)", (), [("fromtimestamp", 1)]),
    ("two epochs on one line, one with its zone", "delta = datetime.fromtimestamp(a, UTC) - datetime.fromtimestamp(b)", (), [("fromtimestamp", 1)]),
    ("one epoch on each line, the first with its zone", "a = datetime.fromtimestamp(x, UTC)\nb = datetime.fromtimestamp(y)", (), [("fromtimestamp", 2)]),
    ("an epoch read on another object", "day = date.fromtimestamp(value)", (), [("fromtimestamp", 1)]),
    ("the name fromtimestamp in a docstring", '"""It reads with datetime.fromtimestamp(value)."""', (), []),
    ("the name fromtimestamp in a comment", "# moment = datetime.fromtimestamp(value)", (), []),
]


@pytest.mark.parametrize(("case", "text", "allowed", "expected"), CASES, ids=[case for case, _, _, _ in CASES])
def test_the_reader_names_the_lines(case: str, text: str, allowed: tuple[tuple[str, str], ...], expected: list[tuple[str, int]]) -> None:
    assert calls(guard.read(text, allowed)) == expected
