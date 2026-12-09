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

import pytest

from src.web.dashboard.components import shortcuts_tab


class _File:
    """Path-like stand-in for custom_shortcuts.json: ``text`` is what it holds, and ``None`` that it is missing."""

    def __init__(self, text=None):
        self.text = text
        self.writes = []
        self.parent = self

    def exists(self):
        return self.text is not None

    def read_text(self, encoding="utf-8"):
        if self.text is None:
            raise OSError("no such file")
        return self.text

    def mkdir(self, **_kwargs):
        return None

    def write_text(self, text, encoding="utf-8"):
        self.text = text
        self.writes.append(text)
        return len(text)


@pytest.fixture
def custom_file(monkeypatch):
    """Point the tab at a stand-in file."""
    fake = _File()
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


def test_a_write_that_fails_is_said_and_answers_false(custom_file, caplog, monkeypatch):
    """The way of before: a file that cannot be written is said with one line at ERROR, and the caller answers False."""
    custom_file.text = "{}"

    def refusing(text, encoding="utf-8"):
        raise OSError("disk full")

    monkeypatch.setattr(custom_file, "write_text", refusing)

    with caplog.at_level(logging.ERROR, logger=shortcuts_tab.logger.name):
        assert shortcuts_tab._persist_custom(NEW) is False

    [line] = caplog.records
    assert line.getMessage() == "Could not write custom shortcuts: OSError: disk full"
