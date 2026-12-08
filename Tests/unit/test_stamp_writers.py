"""A stamp Watchtower writes into ``data/`` names its zone (T-409). The guard.

A stamp written without its zone (``2026-12-06 12:00:00.123456``) says the wall clock alone, and a reader that gives it a
zone takes the local time of the process: in the container (``Europe/Madrid``) a record dated ten sorts as eleven, and
``.timestamp()`` on a naive value gives the epoch of another hour. On 2026-12-06, in the 400 files the first cycle after a
deploy renewed, 59,239 date strings named no zone.

The rule: every stamp of ours is UTC and names its zone when it is written (``2026-12-06T12:00:00+00:00``), every reader
of our stamps accepts one with a zone and one without (which is UTC, as the files carried it), and each module keeps its
clock in memory. The helpers are in ``src/utils/datetime_utils`` (``utc_stamp()``, ``read_stamp()``, ``naive_utc()``), and
the fields of the models are typed ``Stamp`` (``src/models/base.py``).

This guard reads the source, as ``Tests/unit/test_etl_json_written_whole.py`` does: the syntax tree of every module under
``src`` outside ``etl/news`` (which has its own guards) and the time helpers. Six kinds of line fail; what each one is
and how it is changed is in the docstring of ``Tests/unit/stamp_writers_support.py``:

- ``LOCAL``: the clock of the machine (``datetime.now()``).
- ``NAIVE``: a clock without its zone written as it is (``utc_now().isoformat()``).
- ``HANDED``: ``utc_now()`` handed to something that has to say the zone itself.
- ``NAKED_READ``: the epoch or the zone taken without naming the zone.
- ``MIXED``: a date read and a clock on the two sides of one comparison.
- ``BUILT``: a ``datetime(...)`` built by hand with no ``tzinfo`` keyword (``datetime(*parts[:6])``).

Left alone on purpose: the name of a file (``run_20261206_140000.json``), a day (``date.today()``, or ``datetime.now()`` read as one:
``.date()``, ``.year``, a ``strftime`` with no time: the business day of a source is the one of its country, and it is not turned into
UTC), a text shown on a page (``f"{now:%H:%M}"``), a duration (two clocks subtracted), and a source's date republished as it came.

A line that stays needs an entry with its reason: ``ALLOWED`` in ``stamp_writers_allowed_etl`` (the ETLs) and in
``stamp_writers_allowed_platform`` (the rest). An entry that matches no finding any more fails too: it is removed.

The reader itself is tested on snippets below, one case per rule, so that a rule that stops seeing is noticed.
"""

from pathlib import Path

import pytest

from Tests.unit import stamp_writers_support as guard
from Tests.unit.stamp_writers_allowed_etl import ALLOWED as ALLOWED_ETL
from Tests.unit.stamp_writers_allowed_platform import ALLOWED as ALLOWED_PLATFORM

ALLOWED = {**ALLOWED_PLATFORM, **ALLOWED_ETL}
MODULES = [guard.relative(path, guard.CHECKOUT / "src") for path in guard.walked()]
HOW_TO_FIX = {
    "LOCAL": "a stamp of ours takes utc_now(); a day of a source keeps the clock of its country, read as a day alone (.date(), .year, a strftime with no time); allow the line with its reason when two clocks of the machine cancel or it never reaches a file",
    "NAIVE": "write it with utc_stamp(…), or into a field typed Stamp",
    "HANDED": "type the field it lands in as Stamp, or allow the line with the reason why nothing of it reaches a file",
    "NAKED_READ": "read through read_stamp(), or name the zone first with in_utc() or .replace(tzinfo=UTC)",
    "MIXED": "read through read_stamp() and compare with utc_now(), or name the zone on both sides",
    "BUILT": "give the call its zone (datetime(…, tzinfo=UTC)) when it is an instant of ours; a day of a source, or a date that never reaches a file, stays: allow the line with the reason why nothing of it is written into data/ without its zone",
}


@pytest.fixture(scope="module")
def source() -> guard.Source:
    return guard.Source()


@pytest.mark.parametrize("module", MODULES)
def test_a_module_writes_no_stamp_without_its_zone(module: str, source: guard.Source) -> None:
    allowed = {key for key in ALLOWED if key[0] == module}
    left = [finding for finding in source.findings(module) if (module, finding.kind, finding.text) not in allowed]
    assert not left, "\n" + "\n".join(f"{finding.said(module)}\n      -> {HOW_TO_FIX[finding.kind]}" for finding in left)


@pytest.mark.parametrize("key", sorted(ALLOWED))
def test_an_allowed_line_is_still_there(key: tuple[str, str, str], source: guard.Source) -> None:
    module, kind, text = key
    assert module in MODULES, f"{module} is not walked: the entry is in the wrong file or the module is gone"
    assert any(finding.kind == kind and finding.text == text for finding in source.findings(module)), f"nothing is found any more as {kind} on {module}: {text!r}: remove the entry"
    reason = ALLOWED[key]
    assert len(reason) >= 25 and reason.endswith("."), "say why the line stays, in a sentence"


def test_the_two_allowlists_do_not_meet() -> None:
    assert not ALLOWED_PLATFORM.keys() & ALLOWED_ETL.keys()


def test_the_guard_walks_every_module_outside_news() -> None:
    assert "etl/base.py" in MODULES
    assert "models/base.py" in MODULES
    assert not any(module.startswith("etl/news/") for module in MODULES)
    assert "utils/datetime_utils.py" not in MODULES
    assert len(MODULES) > 200


def test_a_finding_quotes_the_text_that_was_parsed(tmp_path: Path) -> None:
    """A module that changes under the guard keeps the line and the words of the text that was parsed (T-484).

    A commit in another shell takes the unstaged changes out of the worktree while its hooks run and puts them back: until
    T-484 the tree was kept and the file read again for every finding, and a module read in between gave the line number of
    one text with the words of another.
    """
    module = tmp_path / "src" / "etl" / "sample.py"
    module.parent.mkdir(parents=True)
    module.write_text("x = datetime.now()\n", encoding="utf-8")
    source = guard.Source(tmp_path)
    module.write_text("\n\n\nx = utc_now()\n", encoding="utf-8")
    found = source.findings("etl/sample.py")
    assert lines(found) == [("LOCAL", 1)]
    assert found[0].text == "x = datetime.now()"


def lines(findings: list[guard.Finding]) -> list[tuple[str, int]]:
    return [(finding.kind, finding.line) for finding in findings]


# (the case, the snippet, what is found: the kind and the line)
CASES = [
    # A clock without its zone, written as it is.
    ("isoformat", "x = utc_now().isoformat()", [("NAIVE", 1)]),
    ("str", "x = str(utc_now())", [("NAIVE", 1)]),
    ("an f-string", 'x = f"at {utc_now()}"', [("NAIVE", 1)]),
    ("a value of a dict", 'x = {"scraped_at": utc_now()}', [("NAIVE", 1)]),
    ("an item of a dict", 'row["scraped_at"] = utc_now()', [("NAIVE", 1)]),
    ("after a replace", "x = utc_now().replace(microsecond=0).isoformat()", [("NAIVE", 1)]),
    ("the text with a time", 'x = {"at": utc_now().strftime("%Y-%m-%d %H:%M:%S")}', [("NAIVE", 1)]),
    ("the text under a name, then written", 'stamp = utc_now().strftime("%Y-%m-%d %H:%M:%S")\nrow = {"at": stamp}', [("NAIVE", 2)]),
    ("the clock under a name, then written", "moment = utc_now()\nreturn moment.isoformat()", [("NAIVE", 2)]),
    # Through the helper, a zone named on the line, a day alone.
    ("utc_stamp", "x = utc_stamp(utc_now())", []),
    ("a zone named on the line", "x = utc_now().replace(tzinfo=UTC).isoformat()", []),
    ("a day alone", 'x = {"day": utc_now().strftime("%Y-%m-%d")}', []),
    ("the day of a name", 'stamp = utc_now().strftime("%Y-%m-%d")\nrow = {"day": stamp}', []),
    ("into a helper", "x = in_utc(utc_now()).isoformat()", []),
    # The name of a file.
    ("a file name under a name", 'stamp = utc_now().strftime("%Y%m%d_%H%M%S")\npath = folder / f"run_{stamp}.json"', []),
    ("a file name inline", "path = folder / f\"run_{utc_now().strftime('%Y%m%d_%H%M%S')}.json\"", []),
    ("a file name joined", 'name = f"{utc_now().isoformat()}.json"\nos.path.join(folder, name)', []),
    # The clock of the machine.
    ("now", "x = datetime.now()", [("LOCAL", 1)]),
    ("utcnow", "x = datetime.utcnow()", [("LOCAL", 1)]),
    ("today as an instant", "x = datetime.today()", [("LOCAL", 1)]),
    ("fromtimestamp", "x = datetime.fromtimestamp(mtime)", [("LOCAL", 1)]),
    ("written", 'x = {"fetched_at": datetime.now().isoformat()}', [("LOCAL", 1)]),
    ("its text under a name, then written", 'stamp = datetime.now().strftime("%Y%m%d_%H%M%S")\ndata = {"generated": stamp}', [("LOCAL", 2)]),
    ("now with a zone", "x = datetime.now(UTC)", []),
    ("fromtimestamp with a zone", "x = datetime.fromtimestamp(mtime, UTC)", []),
    ("a day", "x = date.today()", []),
    ("made aware", "x = datetime.now().astimezone(UTC).isoformat()", []),
    ("in_utc", "x = in_utc(datetime.now()).isoformat()", []),
    ("its epoch", "x = datetime.now().timestamp()", []),
    ("its file name", 'stamp = datetime.now().strftime("%Y%m%d_%H%M%S")\npath = folder / f"run_{stamp}.json"', []),
    # A day of the machine: the business day of a source is the one of its country, and it is not turned into UTC.
    ("the day of the machine", 'x = {"day": datetime.now().strftime("%Y-%m-%d")}', []),
    ("the date of the machine", "x = datetime.now().date()", []),
    ("the year of the machine", "x = datetime.now().year", []),
    ("the weekday of the machine", "x = datetime.now().weekday()", []),
    ("the day of the machine under a name, then written", 'day = datetime.now().strftime("%Y-%m-%d")\nreturn {"day": day}', []),
    ("the day of the machine under a name", 'now = datetime.now()\ntoday = now.strftime("%Y-%m-%d")', []),
    ("the date of the machine under a name", "now = datetime.now()\ntoday = now.date()", []),
    ("the month of the machine", 'now = datetime.now()\nreturn f"{now.year}-{now.month:02d}"', []),
    # The day of the machine is left alone, and a date built from it by hand is a BUILT line of its own (T-426).
    ("a parameter or the machine, read as a day", "def f(now=None):\n    now = now or datetime.now()\n    return datetime(now.year, now.month, 1)", [("BUILT", 3)]),
    ("the day of the machine at the top of a module", "_NOW = datetime.now()\n_YEARS = {str(_NOW.year), str(_NOW.year + 1)}", []),
    ("a name of the machine never read", "now = datetime.now()", [("LOCAL", 1)]),
    ("the same name in a nested function", "def outer():\n    now = datetime.now()\n    day = now.year\n\n    def inner(now):\n        return now.isoformat()\n\n    return day", []),
    ("a day of the machine and then a moment", 'now = datetime.now()\nday = now.year\nreturn {"at": now.isoformat()}', [("LOCAL", 1), ("LOCAL", 3)]),
    ("a day of the machine and then the hour", 'now = datetime.now()\nday = now.year\nstamp = now.strftime("%Y-%m-%d %H:%M")', [("LOCAL", 1)]),
    # A read that takes the epoch or the zone.
    ("a read takes the epoch", "moment = datetime.fromisoformat(text)\nepoch = moment.timestamp()", [("NAKED_READ", 2)]),
    ("a read takes the zone", "moment = datetime.fromisoformat(text)\nepoch = moment.astimezone(UTC).timestamp()", [("NAKED_READ", 2)]),
    ("on one line", "epoch = datetime.fromisoformat(text).timestamp()", [("NAKED_READ", 1)]),
    ("strptime", 'epoch = datetime.strptime(text, "%Y-%m-%d").timestamp()', [("NAKED_READ", 1)]),
    ("the helper reads", "epoch = read_stamp(text).timestamp()", []),
    ("a zone named before the read is used", "moment = datetime.fromisoformat(text).replace(tzinfo=UTC)\nepoch = moment.timestamp()", []),
    ("a conditional that names the zone", "moment = datetime.fromisoformat(text)\nreturn moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)", []),
    ("the helper's clock takes the epoch", "x = utc_now().timestamp()", [("NAKED_READ", 1)]),
    ("in_utc first", "x = in_utc(utc_now()).timestamp()", []),
    ("the clock of the machine takes its epoch", "x = datetime.now().timestamp()", []),
    # A date read and a clock on the two sides of one operation.
    ("a comparison", "if datetime.fromisoformat(text) < utc_now():\n    pass", [("MIXED", 1)]),
    ("a subtraction", "age = utc_now() - datetime.fromisoformat(text)", [("MIXED", 1)]),
    ("a zone on one side only", "if datetime.fromisoformat(text).replace(tzinfo=UTC) < utc_now():\n    pass", [("MIXED", 1)]),
    ("read through the helper", "if read_stamp(text) < utc_now():\n    pass", []),
    ("a clock that takes the date's zone", "expires = datetime.fromisoformat(text)\nif expires < datetime.now(expires.tzinfo):\n    pass", []),
    # A datetime received as a parameter: its clock is the caller's.
    ("written", "def build(started: datetime, ended: datetime):\n    return {'start_time': started.isoformat(), 'end_time': ended.isoformat()}", [("NAIVE", 2)]),
    ("its epoch", "def cut(now: datetime):\n    return now.timestamp()", [("NAKED_READ", 2)]),
    ("handed on", "def note(moment: datetime):\n    log.info(moment)", []),
    ("made aware first", "def refresh(now: datetime):\n    now = in_utc(now)\n    return now.timestamp()", []),
    ("shown as text", 'def show(now: datetime):\n    return f"{now:%H:%M}"', []),
    # A datetime built by hand, without its zone (T-426): the pieces of a date are a wall clock until the line names their zone, and
    # a starred argument excuses nothing.
    ("the pieces of a date, starred", "published_at = datetime(*parts[:6]).isoformat()", [("BUILT", 1)]),
    ("the pieces of a date, named", "first = datetime(year, month, day)", [("BUILT", 1)]),
    ("built with its zone", "published_at = datetime(2026, 12, 6, tzinfo=UTC).isoformat()", []),
    ("the pieces of a date, starred, with its zone", "published_at = datetime(*parts[:6], tzinfo=UTC).isoformat()", []),
    # A duration: the zone cancels.
    ("two clocks of the helper", "start = utc_now()\nduration = (utc_now() - start).total_seconds()", []),
    ("two clocks of the machine", "start = datetime.now()\nduration = (datetime.now() - start).total_seconds()", [("LOCAL", 1)]),
    ("a difference kept under a name", "delta = datetime.now() - datetime.fromtimestamp(int(ts))\nseconds = int(delta.total_seconds())", []),
    # What is not a stamp.
    ("a year", "x = utc_now().year", []),
    ("a look", "stamp = utc_now()\nif isinstance(stamp, str):\n    pass", []),
    ("a sum under a name", "x = utc_now() - timedelta(days=1)", []),
]


@pytest.mark.parametrize(("case", "text", "expected"), CASES, ids=[case for case, _, _ in CASES])
def test_the_reader_names_the_lines(case: str, text: str, expected: list[tuple[str, int]]) -> None:
    assert lines(guard.read(text)) == expected


def test_a_field_typed_stamp_says_the_zone_itself() -> None:
    stamped, names = {("Item", "created_at")}, {"created_at"}
    assert lines(guard.read("item = Item(created_at=utc_now())")) == [("HANDED", 1)]
    assert lines(guard.read("item = Item(created_at=utc_now())", stamped, names)) == []
    assert lines(guard.read("item = Item(updated_at=utc_now())", stamped, names)) == [("HANDED", 1)]
    assert lines(guard.read("self.state.last_failure_time = utc_now()")) == [("HANDED", 1)]
    assert lines(guard.read("self.state.last_failure_time = utc_now()", stamp_names={"last_failure_time"})) == []


def test_the_default_of_a_field_typed_stamp_is_the_clock_of_the_models() -> None:
    assert lines(guard.read("created_at: datetime = Field(default_factory=utc_now)")) == []
    assert lines(guard.read("created_at: datetime = Field(default_factory=lambda: utc_now())")) == []
