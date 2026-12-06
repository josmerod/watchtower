"""What the tests of "the JSON of an ETL is written whole" share: the leftovers of T-391 outside ``news``.

A dump straight onto a file truncates it first, so one that fails in the middle leaves half a file where the previous one was.
``json.dump`` writes as it goes: with a long record before a value it refuses, the half is most of the document. Every path a
test hands to a module is under ``tmp_path``.
"""

import importlib
import json
import logging
import os
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

import src.utils.file_system as file_system
from src.etl.base import ETLMetrics

PREVIOUS = b'{"previous": true}'
TITLE = "Ñandú · 木"  # not ASCII on purpose: it tells a dump that keeps it from one that escapes it
# Taken before any test patches them: a patch made inside a loop then wraps the real ones, not the patch of the round before.
_REAL_DUMP = json.dump
_REAL_WRITE_TEXT = Path.write_text
_REAL_COPY = {"copy": shutil.copy, "copy2": shutil.copy2}


class Model:
    """Anything with ``model_dump``, as the pydantic models an ETL dumps: what it was built with, and whatever is set on it later."""

    def __init__(self, **fields: Any) -> None:
        self.__dict__.update(fields)

    def model_dump(self, mode: str = "python") -> dict[str, Any]:
        return dict(self.__dict__)


def record(**fields: Any) -> Model:
    """A record with a title the non-ASCII of which tells an escaped dump from one that keeps it."""
    return Model(title=TITLE, **fields)


def refused(**fields: Any) -> Model:
    """A record ``json.dump`` begins and cannot finish: a long title, then a set."""
    return Model(title="long " * 50, tags={1, 2}, **fields)


def dict_record(**fields: Any) -> dict[str, Any]:
    """A record as the ETLs that work with dictionaries hold it."""
    return {"title": TITLE, **fields}


def refused_dict_record(**fields: Any) -> dict[str, Any]:
    """A dictionary ``json.dump`` begins and cannot finish: a long title, then a set."""
    return {"title": "long " * 50, "tags": {1, 2}, **fields}


def previous(path: Path) -> bytes:
    """Put the file of the run before where ``path`` is, and return its bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PREVIOUS)
    return PREVIOUS


def text_of(data: Any) -> str:
    """The text ``write_json_whole`` writes for ``data``, as ``read_text`` gives it back: two-space indent, the non-ASCII kept."""
    return json.dumps(data, indent=2, ensure_ascii=False)


def entries(folder: Path) -> list[str]:
    """The names under ``folder``: a temporary file left behind shows here."""
    return sorted(entry.name for entry in folder.iterdir())


def json_files(folder: Path) -> dict[str, bytes]:
    """The JSON files under ``folder`` and below, by their path from ``folder``, with their bytes."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob("*.json"))}


def temporary_files(folder: Path) -> list[str]:
    """The temporary files under ``folder`` and below: a half-written one that was not removed shows here."""
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*.tmp") if path.is_file())


def writes_fail_on(monkeypatch, call: int | None) -> list[str]:
    """Make the ``call``-th JSON write from now on stop after one brace and raise ``OSError``, as on a full disk; the others run.

    The ways of writing are all watched, and ``json`` is one module object, so this reaches ``write_json_whole`` and a dump in
    place alike, whatever module writes: ``json.dump`` onto a handle, ``Path.write_text`` with the text of a JSON document, and
    a file copy (``shutil.copy`` and ``shutil.copy2``), which the two stack ETLs made their latest file with.
    Returns the list the names of the files written so far go to: after a run, its ``call``-th name is the file whose write failed.

    Args:
        monkeypatch: The test's, undone when the test ends.
        call: The number of the write that fails, from 1; None counts the writes and lets them all run.
    """
    written: list[str] = []

    def counted(name: str) -> None:
        written.append(name)
        if call is not None and len(written) == call:
            raise OSError("disk full")

    def dump(data: Any, handle: Any, **options: Any) -> None:
        if call is not None and len(written) + 1 == call:
            handle.write("{")
        counted(os.path.basename(getattr(handle, "name", "?")))
        _REAL_DUMP(data, handle, **options)

    def write_text(path: Path, text: str, *args: Any, **options: Any) -> int:
        if not text.lstrip().startswith(("{", "[")):  # not a JSON document: not one of the writes watched
            return _REAL_WRITE_TEXT(path, text, *args, **options)
        if call is not None and len(written) + 1 == call:
            _REAL_WRITE_TEXT(path, "{")
        counted(path.name)
        return _REAL_WRITE_TEXT(path, text, *args, **options)

    def copy(real: Callable[..., Any]) -> Callable[..., Any]:
        # A copy onto the previous file truncates it first, as a dump does: it stops after one brace too. The two public names
        # are patched, not ``copyfile``: on Windows ``copy2`` goes through ``CopyFile2`` and never reaches it.
        def watching(source: Any, destination: Any, *args: Any, **options: Any) -> Any:
            if call is not None and len(written) + 1 == call:
                with open(destination, "wb") as cut:
                    cut.write(b"{")
            counted(os.path.basename(os.fspath(destination)))
            return real(source, destination, *args, **options)

        return watching

    monkeypatch.setattr(file_system.json, "dump", dump)
    monkeypatch.setattr(Path, "write_text", write_text)
    for name, real in _REAL_COPY.items():
        monkeypatch.setattr(shutil, name, copy(real))
    return written


def etl_of_class(cls: type, output_dir: Path) -> Any:
    """An ETL of ``cls`` built with ``__new__``, with what ``load`` reads to write: its two folders, a logger and the metrics of a run.

    Nothing else is set: ``__init__`` makes folders, reads the settings and may build a session, and ``load`` makes no request.
    ``output_dir`` is under ``data_dir``, as the base class places them.
    """
    etl = cls.__new__(cls)
    etl.data_dir = output_dir.parent
    etl.output_dir = output_dir
    etl.logger = logging.getLogger(f"test.json_whole.{cls.__name__}")
    etl.metrics = ETLMetrics(start_time=datetime(2026, 12, 6, 6, 0, 0))
    return etl


def etl_without_a_run(module_path: str, class_name: str, output_dir: Path) -> Any:
    """The ETL class ``class_name`` of the module ``module_path``, as :func:`etl_of_class` builds it. An abstract class cannot be
    built, even this way: a concrete subclass of it goes to ``etl_of_class``."""
    return etl_of_class(getattr(importlib.import_module(module_path), class_name), output_dir)


def freeze_clock(module: Any, monkeypatch, moment: datetime) -> None:
    """One moment for the clocks a module reads: ``utc_now`` and ``datetime.now``, when it has them.

    For a step whose files carry the time of the run: one run then writes the bytes of the one before, and a file that differs
    after a failed run was written where it should not have been. Not for a step that asks ``isinstance`` of its ``datetime``:
    a value of the real class is not an instance of the clock.
    """

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)

    if hasattr(module, "utc_now"):
        monkeypatch.setattr(module, "utc_now", lambda: moment)
    if hasattr(module, "datetime"):
        monkeypatch.setattr(module, "datetime", Clock)


class Saver(NamedTuple):
    """A save step under test, with its output under ``tmp_path``.

    run: Called with the records to save; raises what the module raises.
    folder: Where its JSON files land, with what is under it.
    good: The records of a run that can be saved; extra fields go into each record.
    refused: The records of a run ``json`` cannot encode, or None when the module writes such a value through ``str``.
    default: ``"str"`` when the module hands ``str`` to ``json.dump`` for a value it does not know; None when it refuses one.
    raises_on_write: True when the run must stop at the write that fails; False when the step keeps its error to a log line
        and goes on; None when it does one for some of its writes and the other for the rest. The files always say what happened.
    raises_on_refused: False when the step keeps the error of the encoder to a log line and goes on.
    """

    run: Callable[[list[Any]], Any]
    folder: Path
    good: Callable[..., list[Any]]
    refused: Callable[..., list[Any]] | None
    default: str | None
    raises_on_write: bool | None = True
    raises_on_refused: bool = True


def saver(run: Callable[[list[Any]], Any], folder: Path, *, good: Callable[..., list[Any]] | None = None, refused: Callable[..., list[Any]] | None = None, default: str | None = None, raises_on_write: bool | None = True, raises_on_refused: bool = True) -> Saver:
    """A ``Saver`` of dictionary records, unless its records are given."""
    make = good or (lambda **extra: [dict_record(**extra)])
    turn_away = refused or (None if default else (lambda **extra: [*make(**extra), refused_dict_record()]))
    return Saver(run, folder, make, turn_away, default, raises_on_write, raises_on_refused)
