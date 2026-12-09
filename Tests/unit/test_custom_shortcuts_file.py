"""Unit tests for the file of the custom shortcuts (T-496, the census outside ``src/etl``).

The custom shortcuts are the user's own work, and nowhere else: ``data/shortcuts/custom_shortcuts.json``.
Until 2026-12-09 a file that was there and could not be read was taken as empty, and the save that
followed wrote it again with that one shortcut alone. ``_persist_custom()`` reads the file right before
it writes it, and never writes over one that cannot be read whole. Fixtures only: nothing touches data/.
The tab is hidden since 2026-08-27, so no click reaches these paths today; they are the ones it will
use the day it is shown again.
"""

import json
import logging
import os

import pytest

from src.web.dashboard.components import shortcuts_tab


class _TempFile:
    """The temporary sibling a save writes through: real bytes on disk, recorded for the assertions."""

    def __init__(self, path, owner):
        self.path = path
        self.owner = owner

    def write_text(self, text, encoding="utf-8"):
        self.owner.writes.append(text)
        self.path.write_text(text, encoding="utf-8")
        return len(text)

    def unlink(self, missing_ok=False):
        self.path.unlink(missing_ok=missing_ok)

    def __fspath__(self):
        return str(self.path)


class _File:
    """Path-like stand-in for custom_shortcuts.json: ``text`` is what it holds, and ``None`` that it is missing.

    It backs onto a real path under ``tmp_path`` so ``os.replace`` moves the temporary sibling over it for real;
    from that moment on, what the file holds is what the backing carries, and until then it is ``text``.
    """

    name = "custom_shortcuts.json"

    def __init__(self, text=None, root=None):
        self.text = text
        self.writes = []
        self.parent = self
        self.backing = (root / self.name) if root is not None else None

    def __fspath__(self):
        return str(self.backing)

    def with_name(self, name):
        return _TempFile(self.backing.with_name(name), self)

    def _backed(self):
        return self.backing is not None and self.backing.exists()

    def exists(self):
        if self.text is not None:
            return True
        return self._backed()

    def read_text(self, encoding="utf-8"):
        if self._backed():
            return self.backing.read_text(encoding="utf-8")
        if self.text is None:
            raise OSError("no such file")
        return self.text

    def mkdir(self, **_kwargs):
        return None


@pytest.fixture
def custom_file(monkeypatch, tmp_path):
    """Point the tab at a stand-in file."""
    fake = _File(root=tmp_path)
    monkeypatch.setattr(shortcuts_tab, "CUSTOM_SHORTCUTS_PATH", fake)
    return fake


NEW = {"Docs": [{"name": "New", "url": "https://example.com/new", "icon": "", "description": ""}]}
KEPT = "nothing was changed, and the file is left as it is"


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the error quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)


CUT = '{"Docs": [{"name": "Ke'


@pytest.mark.parametrize(
    ("held", "how"),
    [(CUT, f"JSONDecodeError: {_what_the_decoder_says(CUT)}"), ("[1, 2]", None), ('"a string"', None)],
    ids=["cut", "a-list", "a-string"],
)
def test_no_shortcut_is_saved_over_a_file_that_cannot_be_read_whole(custom_file, caplog, held, how):
    """The file stays byte for byte, the save answers False, and one line at ERROR says what happened to it."""
    custom_file.text = held

    with caplog.at_level(logging.ERROR, logger=shortcuts_tab.logger.name):
        assert shortcuts_tab._persist_custom(NEW) is False

    assert custom_file.text == held and custom_file.writes == []
    [line] = caplog.records
    reason = "The custom shortcuts file is there and cannot be read whole" + (f" ({how})" if how else "")
    expected = reason if how else "The custom shortcuts file is there and holds no object"
    assert line.getMessage() == f"{expected}: {KEPT}"


def test_no_shortcut_is_saved_over_a_file_that_cannot_be_opened(custom_file, caplog, monkeypatch):
    custom_file.text = json.dumps(NEW)

    def refusing(encoding="utf-8"):
        raise PermissionError("denied")

    monkeypatch.setattr(custom_file, "read_text", refusing)

    with caplog.at_level(logging.ERROR, logger=shortcuts_tab.logger.name):
        assert shortcuts_tab._persist_custom({"Docs": []}) is False

    assert custom_file.text == json.dumps(NEW) and custom_file.writes == []
    [line] = caplog.records
    assert line.getMessage() == f"The custom shortcuts file is there and cannot be read whole (PermissionError: denied): {KEPT}"


def test_a_missing_file_takes_the_first_shortcut(custom_file):
    assert shortcuts_tab._persist_custom(NEW) is True

    assert custom_file.writes == [json.dumps(NEW, indent=2, ensure_ascii=False)]


def test_a_sound_file_is_written_as_the_caller_made_it(custom_file):
    custom_file.text = json.dumps({"Docs": [{"name": "Kept", "url": "https://example.com/kept"}]})

    assert shortcuts_tab._persist_custom(NEW) is True

    assert custom_file.writes == [json.dumps(NEW, indent=2, ensure_ascii=False)]


def test_a_real_file_on_disk_is_left_as_it_is(tmp_path, monkeypatch):
    """The same through a real path: the bytes on disk do not change."""
    path = tmp_path / "shortcuts" / "custom_shortcuts.json"
    path.parent.mkdir()
    path.write_bytes(b'{"Docs": [{"name": "Ke')
    monkeypatch.setattr(shortcuts_tab, "CUSTOM_SHORTCUTS_PATH", path)

    assert shortcuts_tab._persist_custom(NEW) is False

    assert path.read_bytes() == b'{"Docs": [{"name": "Ke'


class _RefusingTemp:
    """A temporary sibling whose write fails."""

    def write_text(self, text, encoding="utf-8"):
        raise OSError("disk full")

    def unlink(self, missing_ok=False):
        return None


def test_a_write_that_fails_is_said_and_answers_false(custom_file, caplog, monkeypatch):
    """A temporary file that cannot be written is said with one line at ERROR, and the caller answers False."""
    custom_file.text = "{}"

    monkeypatch.setattr(custom_file, "with_name", lambda name: _RefusingTemp())

    with caplog.at_level(logging.ERROR, logger=shortcuts_tab.logger.name):
        assert shortcuts_tab._persist_custom(NEW) is False

    [line] = caplog.records
    assert line.getMessage() == "Could not write custom shortcuts: OSError: disk full"


def test_a_move_that_fails_leaves_the_file_byte_for_byte(tmp_path, monkeypatch, caplog):
    """A save torn between the temporary sibling and the move over the real file (a process dying mid-write, T-504)
    leaves the real bytes as they are, answers False, says so in one line at ERROR, and sweeps the half-written
    temporary file away: the next save must not refuse a file the save itself tore."""
    path = tmp_path / "shortcuts" / "custom_shortcuts.json"
    path.parent.mkdir()
    held = json.dumps({"Docs": [{"name": "Kept", "url": "https://example.com/kept"}]})
    path.write_text(held, encoding="utf-8")
    monkeypatch.setattr(shortcuts_tab, "CUSTOM_SHORTCUTS_PATH", path)

    def failing_replace(temporary, destination):
        raise OSError("interrupted")

    monkeypatch.setattr(os, "replace", failing_replace)

    with caplog.at_level(logging.ERROR, logger=shortcuts_tab.logger.name):
        assert shortcuts_tab._persist_custom(NEW) is False

    assert path.read_bytes() == held.encode("utf-8")
    assert list(path.parent.glob("*.tmp")) == []
    [line] = caplog.records
    assert line.getMessage() == "Could not write custom shortcuts: OSError: interrupted"
