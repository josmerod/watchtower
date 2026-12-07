"""The zone names a date ends in, and the one way to read them (T-482).

``strptime`` reads a zone name only through ``%Z``, which knows the names of the zone of the machine and no other, gives them the
offset of the machine and drops the zone. Read on 2026-12-07 at 21:09 CET inside the production container (``TZ=Europe/Madrid``,
``time.tzname == ('CET', 'CEST')``) on the code of deploy V: ``Sat, 05 Dec 2026 10:00:00 CET`` gave ``2026-12-05T10:00:00``,
without its zone (every reader takes it as UTC: an hour late), ``CEST`` the same, and ``sortable_date()`` gave ``0.0`` for a date
that ends in ``UT``.

Now ``ZONE_OFFSETS`` in ``src/utils/datetime_utils.py`` is the table: a name of it is written as its offset first and read with
``%z``, so the instant is the same on every machine. A name with more than one meaning (``EST``, ``IST``) is not read: the date
stays as it was written and one warning names the zone. No module under ``src`` reads with ``%Z`` any more, and one test below
fails on the first that does again.

No test reaches the network, and none reads ``data/``.
"""

import ast
import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import src.utils.datetime_utils as time_helpers
from src.etl.news import _feed
from src.etl.news import microsiervos_etl, news_get_azure_blog, news_get_cloud_updates, news_get_google_ai_blog, news_get_lemmy, news_get_mit_techreview, news_get_phoronix, news_get_producthunt_radar, news_get_selfhosted, news_get_spanish_tech, news_get_sth, news_get_unraid_forums, news_get_valencia_local, news_get_verge_ai, news_get_wired, news_get_xataka
from src.etl.security import security_feeds_etl
from src.utils.datetime_utils import ZONE_OFFSETS, sortable_date, zone_name_as_offset
from src.web.dashboard import utils as dashboard_utils

REPO_ROOT = Path(__file__).resolve().parents[2]
RFC = "Sat, 05 Dec 2026 10:00:00"
TEN = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
SAID = "A date ends in a zone name that is not read here ({}): it stays as it was written"
# Names of zones that other zones write with other offsets: the zone of China is CST too, and IST is the hour of India, of Israel and of Ireland.
TWO_MEANINGS = ["EST", "EDT", "CST", "CDT", "MST", "MDT", "PST", "PDT", "IST", "BST", "AEST"]


@pytest.fixture(autouse=True)
def nothing_said_yet(monkeypatch):
    """Each test starts with no zone name said: what another test said is no reason to be silent here."""
    monkeypatch.setattr(time_helpers, "_SAID", set())


# --- the table ---------------------------------------------------------------------------------------------------------


def test_the_table_is_written_here_once():
    """The table changes on purpose: a name comes in when a feed writes it and it has one meaning, and the names of two meanings stay out."""
    assert ZONE_OFFSETS == {"UT": "+00:00", "UTC": "+00:00", "GMT": "+00:00", "Z": "+00:00", "WET": "+00:00", "WEST": "+01:00", "CET": "+01:00", "CEST": "+02:00", "EET": "+02:00", "EEST": "+03:00"}
    assert not ZONE_OFFSETS.keys() & set(TWO_MEANINGS)


@pytest.mark.parametrize("name, offset", sorted(ZONE_OFFSETS.items()), ids=[name for name, _ in sorted(ZONE_OFFSETS.items())])
def test_a_name_of_the_table_is_written_as_its_offset(name: str, offset: str):
    """In any case, with a space before, without one, and with one after: only the name is replaced."""
    spaced = f"{RFC} {offset}"
    for text in (f"{RFC} {name}", f"{RFC} {name.lower()}", f"{RFC} {name} "):
        assert zone_name_as_offset(text) == spaced, text
    assert zone_name_as_offset(f"{RFC}{name}") == f"{RFC}{offset}"
    stamp = datetime.strptime(zone_name_as_offset(f"{RFC} {name}"), "%a, %d %b %Y %H:%M:%S %z")
    assert stamp.isoformat() == f"2026-12-05T10:00:00{offset}"


def test_the_offset_is_the_instant_not_the_clock_of_the_machine():
    """Ten in Madrid in winter is nine in UTC, and in summer eight: the stamp keeps what the feed wrote, with its offset."""
    winter = datetime.strptime(zone_name_as_offset("Sat, 05 Dec 2026 10:00:00 CET"), "%a, %d %b %Y %H:%M:%S %z")
    summer = datetime.strptime(zone_name_as_offset("Sun, 05 Jul 2026 10:00:00 CEST"), "%a, %d %b %Y %H:%M:%S %z")
    assert winter.utcoffset() == timedelta(hours=1) and winter.astimezone(UTC).hour == 9
    assert summer.utcoffset() == timedelta(hours=2) and summer.astimezone(UTC).hour == 8


def test_the_z_of_iso_8601_is_the_offset():
    assert zone_name_as_offset("2026-12-05T10:00:00Z") == "2026-12-05T10:00:00+00:00"
    assert zone_name_as_offset("2026-12-05T10:00:00.123Z ") == "2026-12-05T10:00:00.123+00:00"


@pytest.mark.parametrize("text", ["Sat, 05 Dec 2026 10:00:00 CUT", "Sat, 05 Dec 2026 10:00:00 UTZ", "Sat, 05 Dec 2026 10:00:00 CE", "Sat, 05 Dec 2026 10:00:00 CEE", "2026-12-05T10:00:00+00:00", "GMT+1", "Sat, 05 Dec 2026 10:00:00 -0500", ""])
def test_a_letter_before_or_after_a_name_is_another_word(text: str):
    assert zone_name_as_offset(text) == text, text


# --- a name that is not read -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", TWO_MEANINGS)
def test_a_name_with_more_than_one_meaning_is_not_read_and_is_said_once(caplog, name: str):
    """The date stays as it was written. One warning names the zone, and never the date; the same run does not say it twice, and another logger does."""
    one, two = logging.getLogger("test.zone.one"), logging.getLogger("test.zone.two")
    text = f"{RFC} {name}"
    with caplog.at_level(logging.WARNING):
        assert zone_name_as_offset(text, logger=one) == text
        assert zone_name_as_offset(text, logger=one) == text
    assert [(record.name, record.levelname, record.getMessage()) for record in caplog.records] == [("test.zone.one", "WARNING", SAID.format(name))]
    with caplog.at_level(logging.WARNING):
        assert zone_name_as_offset(text, logger=two) == text
        other = "PST" if name != "PST" else "AEST"
        assert zone_name_as_offset(f"{RFC} {other}", logger=one) == f"{RFC} {other}"  # another zone is another line
    assert [record.getMessage() for record in caplog.records[1:]] == [SAID.format(name), SAID.format(other)]
    assert caplog.records[1].name == "test.zone.two"


def test_without_a_logger_nothing_is_said(caplog):
    with caplog.at_level(logging.WARNING):
        assert zone_name_as_offset(f"{RFC} EST") == f"{RFC} EST"
    assert caplog.records == []


@pytest.mark.parametrize("text", ["Sat, 05 Dec 2026 10:00:00", "2026-12-05", "3 days ago", "5 DECEMBER 2026", "Sat, 05 Dec 2026 10:00:00 est", "Sat, 05 Dec 2026 10:00:00 +01:00", "Sat, 05 Dec 2026 10:00:00 A", "1701234567", "Dec 2026 10:00", "", "N/A"])
def test_a_text_that_ends_in_no_zone_name_stays_and_says_nothing(caplog, text: str):
    """A zone name comes right after a time, in capitals, with two to five letters: any other ending is no zone name."""
    with caplog.at_level(logging.WARNING):
        assert zone_name_as_offset(text, logger=logging.getLogger("test.zone.silent")) == text
    assert caplog.records == [], text


# --- every reader ------------------------------------------------------------------------------------------------------


def _microsiervos(text: str) -> str:
    """``parse_date()`` of the ETL on an instance built without its constructor, as another test builds it: the method reads nothing of the instance."""
    return microsiervos_etl.MicrosiervosETL.parse_date(object.__new__(microsiervos_etl.MicrosiervosETL), text)


# (the name of the module, its reader of a date, the name of the logger its lines go out under)
READERS: list[tuple[str, Callable[[str], str], str]] = [
    ("azure_blog", news_get_azure_blog._parse_date, "src.etl.news.news_get_azure_blog"),
    ("cloud_updates", news_get_cloud_updates._parse_date, "src.etl.news.news_get_cloud_updates"),
    ("google_ai_blog", news_get_google_ai_blog._parse_date, "src.etl.news.news_get_google_ai_blog"),
    ("lemmy", news_get_lemmy._parse_date, "src.etl.news.news_get_lemmy"),
    ("microsiervos", _microsiervos, "src.etl.news.microsiervos_etl"),
    ("mit_techreview", news_get_mit_techreview._parse_date, "src.etl.news.news_get_mit_techreview"),
    ("phoronix", news_get_phoronix._parse_date, "src.etl.news.news_get_phoronix"),
    ("producthunt_radar", news_get_producthunt_radar._parse_date, "src.etl.news.news_get_producthunt_radar"),
    ("selfhosted", news_get_selfhosted._parse_date, "src.etl.news.news_get_selfhosted"),
    ("spanish_tech", news_get_spanish_tech._parse_date, "src.etl.news.news_get_spanish_tech"),
    ("sth", news_get_sth._parse_date, "src.etl.news.news_get_sth"),
    ("unraid_forums", news_get_unraid_forums._parse_date, "src.etl.news.news_get_unraid_forums"),
    ("valencia_local", news_get_valencia_local._parse_date, "src.etl.news.news_get_valencia_local"),
    ("verge_ai", news_get_verge_ai._parse_date, "src.etl.news.news_get_verge_ai"),
    ("wired", news_get_wired._parse_date, "src.etl.news.news_get_wired"),
    ("xataka", news_get_xataka._parse_date, "src.etl.news.news_get_xataka"),
    ("security_feeds", security_feeds_etl._parse_date, "src.etl.security.security_feeds_etl"),
]
THEIRS = [("GMT", "+00:00"), ("UT", "+00:00"), ("CET", "+01:00"), ("CEST", "+02:00")]


@pytest.mark.parametrize("name, offset", THEIRS, ids=[name for name, _ in THEIRS])
@pytest.mark.parametrize("module, reader, logger_name", READERS, ids=[module for module, _, _ in READERS])
def test_every_reader_keeps_the_offset_of_a_name_of_the_table(module: str, reader: Callable[[str], str], logger_name: str, name: str, offset: str):
    """Microsiervos answers in UTC; the others keep what the feed wrote, with the offset."""
    stamp = datetime.fromisoformat(f"2026-12-05T10:00:00{offset}")
    assert reader(f"{RFC} {name}") == (stamp.astimezone(UTC).isoformat() if module == "microsiervos" else stamp.isoformat()), module


@pytest.mark.parametrize("module, reader, logger_name", READERS, ids=[module for module, _, _ in READERS])
def test_every_reader_keeps_a_name_that_is_not_read_as_written_and_says_it(module: str, reader: Callable[[str], str], logger_name: str, caplog):
    """Until T-482 the seventeen read ``GMT`` through ``%Z`` as well, without its zone, and the container read ``CET`` and ``CEST`` so."""
    text = f"{RFC} EST"
    with caplog.at_level(logging.WARNING):
        assert reader(text) == text
    assert [(record.name, record.getMessage()) for record in caplog.records] == [(logger_name, SAID.format("EST"))], module


def test_techcrunch_and_venturebeat_keep_a_name_that_is_not_read_raw_by_refusing():
    """``published_date()`` raises for a date it cannot read; the two modules catch it and keep the raw value with a line of their own."""
    assert _feed.published_date(f"{RFC} CET") == "2026-12-05T10:00:00+01:00"
    assert _feed.published_date(f"{RFC} GMT") == "2026-12-05T10:00:00+00:00"
    with pytest.raises(ValueError, match="Could not parse RFC 2822 date"):
        _feed.published_date(f"{RFC} EST")


def test_the_dashboard_reads_the_offset_and_says_a_name_it_does_not_read(caplog):
    assert dashboard_utils.parse_date_universal(f"{RFC} CET", "Test") == TEN - timedelta(hours=1)
    assert dashboard_utils.parse_date_universal(f"{RFC} UT", "Test") == TEN
    assert dashboard_utils.parse_date_universal("05 Dec 2026 10:00:00 CET", "Test") == TEN - timedelta(hours=1)
    with caplog.at_level(logging.WARNING):
        assert dashboard_utils.parse_date_universal(f"{RFC} EST", "Test") is None
    assert [(record.name, record.getMessage()) for record in caplog.records] == [("src.web.dashboard.utils", SAID.format("EST"))]


def test_sortable_date_reads_the_names_of_the_table():
    """One reader for the search index, the public API, the radar tab and the weekly digest: a date in ``UT`` sorted last until T-482."""
    for name, offset in ZONE_OFFSETS.items():
        assert sortable_date(f"{RFC} {name}") == datetime.fromisoformat(f"2026-12-05T10:00:00{offset}").timestamp(), name
    assert sortable_date(f"{RFC} EST") == 0.0  # not read: last, as a date that names no way known here


# --- the same on every machine -----------------------------------------------------------------------------------------


ZONES = {  # POSIX names of the zones, which Windows and the Unix systems read the same: the offset of the machine changes under each
    "the machine": None,
    "Madrid": "CET-1CEST,M3.5.0,M10.5.0/3",
    "UTC": "UTC0",
    "New York": "EST5EDT,M3.2.0,M11.1.0",
}
SNIPPET = """
import json, sys, time
sys.path.insert(0, sys.argv[1])
from src.etl.news._feed import published_date
from src.utils.datetime_utils import ZONE_OFFSETS, sortable_date
published = {name: published_date("Sat, 05 Dec 2026 10:00:00 " + name) for name in ZONE_OFFSETS}
sortable = {name: sortable_date("Sat, 05 Dec 2026 10:00:00 " + name) for name in ZONE_OFFSETS}
print(json.dumps({"offset": -time.timezone, "published": published, "sortable": sortable}))
"""


def _read_under(tz: str | None) -> dict:
    env = dict(os.environ)
    env.pop("TZ", None)
    if tz:
        env["TZ"] = tz
    run = subprocess.run([sys.executable, "-X", "utf8", "-c", SNIPPET, str(REPO_ROOT)], cwd=REPO_ROOT, env=env, capture_output=True, text=True, encoding="utf-8")
    assert run.returncode == 0, run.stderr[-600:]
    return json.loads(run.stdout.strip().splitlines()[-1])


def test_every_name_reads_the_same_under_every_zone_of_the_machine():
    """A test per name, in Madrid, in UTC and on this machine: what ``%Z`` read by the zone of the process is now read by the table."""
    readings = {zone: _read_under(tz) for zone, tz in ZONES.items()}
    assert len({reading["offset"] for reading in readings.values()}) >= 3, "the zones of the machine were not told apart: " + str({zone: reading["offset"] for zone, reading in readings.items()})
    for zone, reading in readings.items():
        for name, offset in ZONE_OFFSETS.items():
            assert reading["published"][name] == f"2026-12-05T10:00:00{offset}", (zone, name)
            assert reading["sortable"][name] == datetime.fromisoformat(f"2026-12-05T10:00:00{offset}").timestamp(), (zone, name)


# --- the guard ---------------------------------------------------------------------------------------------------------


def _strings_outside_docstrings(tree: ast.AST, path: Path):
    """Every string of the module with its line, but the docstrings; a comment is not in the tree."""
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str):
            docstrings.add(id(node.body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings and "%Z" in node.value:
            yield f"{path}:{node.lineno}"


def test_no_module_under_src_reads_a_zone_name_with_z():
    """``%Z`` knows the names of the zone of the machine alone and drops the zone: a name is written as its offset first (``zone_name_as_offset()``) and read with ``%z``."""
    found = []
    for path in sorted((REPO_ROOT / "src").rglob("*.py")):
        found.extend(_strings_outside_docstrings(ast.parse(path.read_text(encoding="utf-8"), str(path)), path.relative_to(REPO_ROOT).as_posix()))
    assert found == [], "a string reads a zone name with %Z: " + ", ".join(found)


def test_the_guard_sees_a_format_and_no_docstring(tmp_path):
    """The guard on a module written here: a format with ``%Z`` is named, and the same words in a docstring or a comment are not."""
    module = tmp_path / "sample.py"
    module.write_text('"""Reads %Z nowhere."""\n\n# %Z in a comment\nFORMAT = "%a, %d %b %Y %H:%M:%S %Z"\nOTHER = "%z"\n\n\ndef read(text):\n    """A docstring with %Z."""\n    return datetime.strptime(text, FORMAT)\n', encoding="utf-8")
    assert list(_strings_outside_docstrings(ast.parse(module.read_text(encoding="utf-8"), str(module)), tmp_path / "sample.py")) == [f"{tmp_path / 'sample.py'}:4"]
