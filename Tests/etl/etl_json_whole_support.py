"""What the tests of "the JSON of an ETL is written whole" share: the leftovers of T-391 outside ``news``.

A dump straight onto a file truncates it first, so one that fails in the middle leaves half a file where the previous one was.
``json.dump`` writes as it goes: with a long record before a value it refuses, the half is most of the document. Every path a
test hands to a module is under ``tmp_path``.
"""

import json
import os
from pathlib import Path
from typing import Any

import src.utils.file_system as file_system

PREVIOUS = b'{"previous": true}'


class Model:
    """Anything with ``model_dump``, as the pydantic models an ETL dumps: what it was built with, and whatever is set on it later."""

    def __init__(self, **fields: Any) -> None:
        self.__dict__.update(fields)

    def model_dump(self, mode: str = "python") -> dict[str, Any]:
        return dict(self.__dict__)


def record(**fields: Any) -> Model:
    """A record with a title the non-ASCII of which tells an escaped dump from one that keeps it."""
    return Model(title="Ñandú · 木", **fields)


def refused(**fields: Any) -> Model:
    """A record ``json.dump`` begins and cannot finish: a long title, then a set."""
    return Model(title="long " * 50, tags={1, 2}, **fields)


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
    """The JSON files under ``folder`` by name, with their bytes."""
    return {path.name: path.read_bytes() for path in sorted(folder.glob("*.json"))}


def temporary_files(folder: Path) -> list[str]:
    return [name for name in entries(folder) if name.endswith(".tmp")]


def dump_fails_on(monkeypatch, call: int) -> list[str]:
    """Make the ``call``-th JSON dump from now on stop after one brace and raise ``OSError``, as on a full disk; the others run.

    ``json`` is one module object, so this reaches the helper and a dump in place alike, whatever module writes. Returns the list
    the names of the files written so far go to: after the run, its ``call``-th name is the file whose write failed.

    Args:
        monkeypatch: The test's, undone when the test ends.
        call: The number of the dump that fails, from 1.
    """
    real = json.dump
    written: list[str] = []

    def half_way(data: Any, handle: Any, **options: Any) -> None:
        written.append(os.path.basename(getattr(handle, "name", "?")))
        if len(written) == call:
            handle.write("{")
            raise OSError("disk full")
        real(data, handle, **options)

    monkeypatch.setattr(file_system.json, "dump", half_way)
    return written
