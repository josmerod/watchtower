"""The file of the run before: read whole, or the run ends before anything is written (T-496).

A run merges what it reads into the file of the run before, or keeps from that file what the source does not give
again: a date of first detection, a record no longer listed, the rows of a registry that gave none this time. Such a
run must not write when it could not read the file whole. Until 2026-12-09 the handlers under ``src/etl`` answered an
empty value instead, with a line of warning or with none, and the run went on and wrote the file again from what it
read alone: what only the file held was lost, and the run ended well. Gumroad ended its run first (T-493);
``read_previous`` is its reading, for every ETL whose file holds what no run reads again.

A cache, which the source gives again, is not read through here: it starts over, as it did. ``Tests/unit/test_previous_file_readers.py`` keeps the list of the readers under ``src/etl`` and ``src/watchers`` that still take a file as empty, each with the reason it may, and fails on one that is not on it. ``Tests/etl/test_unreadable_previous_file.py`` holds a row for every reading through ``read_previous``.

What a damaged file costs: the source ends every run with an error, and the freshness watcher says it is stale, until
the file is mended or taken away by hand. That is the point: a file nothing overwrites can still be mended.
"""

from __future__ import annotations

import json
import logging
from os import PathLike
from pathlib import Path
from typing import Any

from src.exceptions.base import error_text
from src.exceptions.etl import ETLError

ENDS_HERE = "the run ends here and leaves the file as it is"


def unreadable(cause: BaseException, logger: logging.Logger, etl_name: str | None = None, phase: str | None = None, which: str | None = None) -> ETLError:
    """The error of a file of the run before that could not be read whole, said in one line at ERROR by ``logger``.

    The line and the error say how it could not be read, through ``error_text``: the class of what failed and, for a
    local error of a file, its message. The path of the file is not in the line: the logger says which ETL speaks, and
    each names its file in its own way. An ETL that reads several gives ``which``.

    Args:
        cause: What failed in the reading: the error of the file, or the ``ValueError`` of a file that is not what it should hold.
        logger: The logger of the ETL: the line goes out under its name.
        etl_name: The name the base class gives its ETL, for the context of the error; None for a plain module.
        phase: The stage that reads the file, for the same context.
        which: The name of the file among several the ETL reads, when the line has to say which one.

    Returns:
        The error to raise, from ``cause``: ``raise unreadable(e, self.logger, self.name, "load") from e``.
    """
    named = f" ({which})" if which else ""
    reason = f"The file of the run before{named} could not be read whole ({error_text(cause)}): {ENDS_HERE}"
    logger.error(reason)
    return ETLError(reason, etl_name=etl_name, phase=phase)


def _every_record(data: Any, each: type | None) -> bool:
    """Whether every record of ``data`` is of the class ``each``: an element of a list, or a value of a map. True when no class is given."""
    if each is None or not isinstance(data, (list, dict)):
        return True
    return all(isinstance(record, each) for record in (data.values() if isinstance(data, dict) else data))


def _holds_records(data: Any, under: str | None, each: type | None) -> bool:
    """Whether ``data`` holds its records whole: under ``under`` there is a list, and every record is of the class ``each`` when it is given."""
    if under is not None and not (isinstance(data, dict) and isinstance(data.get(under), list)):
        return False
    records = data.get(under) if under is not None else data
    return _every_record(records, each)


def read_previous(
    path: Path | str | PathLike[str],
    *,
    what: str,
    shape: type | tuple[type, ...],
    logger: logging.Logger,
    each: type | None = None,
    etl_name: str | None = None,
    phase: str | None = None,
    under: str | None = None,
    which: str | None = None,
) -> Any | None:
    """The JSON of ``path``, the file of the run before, whole; None when the file is missing.

    A file that is there and cannot be read whole ends the run before anything is written: cut, not JSON, not UTF-8,
    not the ``shape`` of what the ETL writes at the top level, nothing under ``under``, or, when ``each`` is given,
    with a record of another kind among the rest. One line at ERROR says how, and ``ETLError`` comes out of the
    reading. Nothing is written over the file.

    The file is missing before the first run that writes it, and after somebody took it away by hand: the caller then
    starts from an empty value.

    Args:
        path: The file of the run before, as the ETL writes it.
        what: What the file holds, for the line of the day it holds something else ("a list of courses").
        shape: The type, or the types, that ``what`` has at the top level: ``list``, ``dict``, or both.
        logger: The logger of the ETL: the line goes out under its name.
        each: The class of every record of the file, ``dict`` for a list of records or a map of records and ``str`` for
            a map of stamps; None when the records are of more than one kind.
        etl_name: The name the base class gives its ETL; None for a plain module.
        phase: The stage that reads the file.
        under: The key the file keeps its records under (``{"metadata": ..., "items": [...]}``): then the value under
            it must be a list, and ``each`` is the class of its elements.
        which: The name of the file among several the ETL reads, for the line of the day it could not be read.

    Returns:
        What the file holds, or None when it is missing.

    Raises:
        ETLError: The file is there and cannot be read whole.
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as failure:
        raise unreadable(failure, logger, etl_name, phase, which) from failure
    try:
        data = json.loads(text)
    except ValueError as failure:
        raise unreadable(failure, logger, etl_name, phase, which) from failure
    if not isinstance(data, shape) or not _holds_records(data, under, each):
        wrong = ValueError(f"the file holds no {what}")
        raise unreadable(wrong, logger, etl_name, phase, which) from wrong
    return data
