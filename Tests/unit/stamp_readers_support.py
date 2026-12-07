"""What the guard of "a stamp of ours is read through read_stamp()" reads from the source.

A stamp of ours written into ``data/`` names its zone (T-409, ``2026-12-06T12:00:00+00:00``), and what was written before it
does not (``2026-12-06T12:00:00``), which is UTC. Read by hand, ``datetime.fromisoformat(text.replace("Z", "+00:00"))`` gives the
first an aware moment and the second a naive one: each works alone, and side by side, in a list, a sort or a comparison, they
raise ``TypeError: can't compare offset-naive and offset-aware datetimes``; a stamp with another offset (``+02:00``) stays where
it says instead of the instant it names. ``read_stamp()`` (``src/utils/datetime_utils``) answers the instant in UTC without its
zone, whichever way the file says it, and each module keeps its clock: ``in_utc(read_stamp(text))`` where it compares with an
aware clock.

A READER line holds a call whose name is ``fromisoformat``, ``strptime`` or ``timestamp``, whatever the object it is called on:
``datetime.fromisoformat(text)``, ``date.fromisoformat(value)``, ``time.fromisoformat("19:30")``, ``datetime.strptime(text, fmt)``,
``moment.timestamp()``. The fourth name is ``fromtimestamp``, and only when the call gives no zone (T-458): an epoch read with its
zone, ``datetime.fromtimestamp(value, tz=UTC)``, is right by construction and needs no entry; one read without it is on the
clock of the machine, and is a reader line like any other. The call gives a zone with a second argument that is not ``None`` or
with a ``tz`` or ``timezone`` keyword; the arguments are read as they are written (nothing is looked up behind a ``*args`` or a
``**kwargs``).
The tree is read, not run, for every module under ``src`` but the time helpers, which define the readers.
``etl/news`` is walked here: its own guards read what its scripts write, and none read what they read.

The rule: a reader line passes when it reads through ``read_stamp(...)``, and such a line holds no call of the four; or when it has
an entry, ``(module under src, reader, text of the line) -> why``. Any other reader line fails. One line with two reader calls needs
two entries, one by reader.

A reason begins with one of three words and a colon:

- ``SOURCE:`` a date in the format of a source (a day, a week, an epoch, the time of a cinema pass, the name of a file), not a
  stamp of ours; the sentence says what it reads and why a stamp of ours cannot reach it, or what happens when one does.
- ``OURS:`` a stamp of ours read by hand, right as it is; the sentence says why it needs no conversion.
- ``UNREAD:`` it existed on ``cded6c22`` and nobody has read it yet. Nothing else. The word is for the lines of the ETL packages
  alone: a new entry is never ``UNREAD``. ``UNREAD_CEILING`` is their number, and a wave that reads a package lowers it; the row
  closes at zero.

``Tests/unit/test_stamp_readers.py`` walks the tree with :class:`Source`; :func:`read` reads a snippet, for the tests of this reader.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

CHECKOUT = Path(__file__).resolve().parents[2]

# Not walked: the time helpers define the readers the guard reads for.
NOT_WALKED = "utils/datetime_utils.py"

READERS = frozenset({"fromisoformat", "strptime", "timestamp", "fromtimestamp"})
# The one reader that is named only without its zone (T-458), and the keywords a call of it gives its zone with.
ONLY_WITHOUT_A_ZONE = "fromtimestamp"
ZONE_KEYWORDS = ("tz", "timezone")
ONE_WAY = "read_stamp"
WORDS = ("SOURCE", "OURS", "UNREAD")
UNREAD_WHY = "UNREAD: it existed on cded6c22 and nobody has read it yet."
# The number of UNREAD entries: the reader lines of the ETL packages on the day the guard was born. A wave that reads a package
# converts its lines and lowers the ceiling in the same change.
UNREAD_CEILING = 2


class Finding(NamedTuple):
    reader: str
    line: int
    text: str

    def said(self, relative: str) -> str:
        return f"{self.reader} {relative}:{self.line}: {self.text[:110]} — a date read by hand"


def walked(root: Path = CHECKOUT) -> list[Path]:
    """Every module under ``src`` but the time helpers."""
    return sorted(path for path in (root / "src").rglob("*.py") if "__pycache__" not in path.parts and path.relative_to(root / "src").as_posix() != NOT_WALKED)


def relative(path: Path, root: Path = CHECKOUT) -> str:
    return path.relative_to(root).as_posix()


def _leaf(node: ast.AST) -> str:
    """The last name of a call: ``fromisoformat`` for ``datetime.fromisoformat()``, ``timestamp`` for ``moment.timestamp()``."""
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _is_none(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _gives_a_zone(call: ast.Call) -> bool:
    """Whether a call of ``fromtimestamp`` says the zone it reads its epoch in: a second argument that is not ``None``, or a ``tz`` keyword that is not ``None``.

    The second argument may be the zone by position (``UTC``, ``timezone.utc``); ``None`` is the clock of the machine, and gives none.
    """
    if len(call.args) > 1 and not _is_none(call.args[1]):
        return True
    return any(keyword.arg in ZONE_KEYWORDS and not _is_none(keyword.value) for keyword in call.keywords)


def reader_calls(tree: ast.AST, lines: list[str]) -> list[Finding]:
    """Every reader call of ``tree``, by line and by reader: two on one line are two.

    A call of ``fromtimestamp`` that gives its zone is not one (T-458).
    """
    found: dict[tuple[int, str], Finding] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            reader = _leaf(node.func)
            if reader in READERS and not (reader == ONLY_WITHOUT_A_ZONE and _gives_a_zone(node)):
                found.setdefault((node.lineno, reader), Finding(reader, node.lineno, lines[node.lineno - 1].strip()))
    return [found[key] for key in sorted(found)]


def left(calls: Iterable[Finding], allowed: Iterable[tuple[str, str]]) -> list[Finding]:
    """The reader calls that have no entry, an entry being ``(the reader, the text of the line)``."""
    entered = set(allowed)
    return [finding for finding in calls if (finding.reader, finding.text) not in entered]


def read(text: str, allowed: Iterable[tuple[str, str]] = ()) -> list[Finding]:
    """The reader calls of a snippet that have no entry, for the tests of this reader."""
    return left(reader_calls(ast.parse(text), text.split("\n")), allowed)


class Source:
    """Every module walked, read once and parsed once.

    The text stays next to its tree, and a finding quotes it: a commit in another shell takes the unstaged changes out of
    the worktree while its hooks run and puts them back, and a module read in between gave the line of one text with the
    words of another (T-484).
    """

    def __init__(self, root: Path = CHECKOUT):
        self.root = root
        self.modules = walked(root)
        self.texts = {path: path.read_text(encoding="utf-8") for path in self.modules}
        self.trees = {path: ast.parse(text) for path, text in self.texts.items()}

    def findings(self, relative: str) -> list[Finding]:
        """The reader calls of a module, by line and by reader."""
        path = self.root / "src" / relative
        return reader_calls(self.trees[path], self.texts[path].split("\n"))
