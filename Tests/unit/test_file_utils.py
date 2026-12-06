"""Unit tests for file system utilities."""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from pydantic import ValidationError

from src.utils import file_system
from src.utils.file_system import (
    DirectoryInfo,
    FileSystemManager,
    ensure_directories,
    get_project_root,
    replace_file,
    write_json_whole,
)


class TestFileSystemUtils(unittest.TestCase):
    """Test file system utility functions."""

    def setUp(self):
        """Set up test environment."""
        self.test_dir = Path(tempfile.mkdtemp())
        self.fs_manager = FileSystemManager(self.test_dir)

    def tearDown(self):
        """Clean up test environment."""
        import shutil

        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_file_system_manager_initialization(self):
        """Test FileSystemManager initialization."""
        self.assertEqual(self.fs_manager.project_root, self.test_dir)

    def test_ensure_directory_creates_new_directory(self):
        """Test ensure_directory creates new directory."""
        new_dir_name = "new_directory"

        dir_info = self.fs_manager.ensure_directory(new_dir_name)

        self.assertTrue(dir_info.exists)
        self.assertTrue(dir_info.is_writable)
        self.assertEqual(dir_info.path, self.test_dir / new_dir_name)

    def test_ensure_directories_batch_creation(self):
        """Test ensure_directories creates multiple directories under the root of the global manager.

        The module-level helper goes through the global manager, whose root is the checkout (T-288): until the test
        replaced it, it left dir1/, dir2/ and dir3/ under the real project root.
        """
        directories = ["dir1", "dir2", "dir3"]

        with mock.patch.object(file_system, "_global_fs_manager", FileSystemManager(self.test_dir)):
            ensure_directories(directories)

        self.assertEqual(sorted(path.name for path in self.test_dir.iterdir()), directories)

    def test_get_absolute_path(self):
        """Test getting absolute path from relative path."""
        relative_path = "test/path"

        absolute_path = self.fs_manager.get_absolute_path(relative_path)

        self.assertEqual(absolute_path, self.test_dir / relative_path)

    def test_get_project_root(self):
        """Test get_project_root function."""
        root = get_project_root()

        self.assertIsInstance(root, str)
        self.assertTrue(len(root) > 0)

    def test_directory_info_in_the_style_of_pydantic_2(self):
        """T-313: ``field_validator`` with ``classmethod`` and ``model_config``; a string still becomes a path, and what
        is not a path is refused as before."""
        info = DirectoryInfo(path=str(self.test_dir), exists=True, is_writable=True)
        self.assertEqual(info.path, self.test_dir)
        self.assertTrue(DirectoryInfo.model_config.get("arbitrary_types_allowed"))
        with self.assertRaises(ValidationError):
            DirectoryInfo(path=123, exists=True, is_writable=True)

    def test_copy_file_success(self):
        """Test copying file successfully."""
        # Create source file
        source_file = self.test_dir / "source.txt"
        source_file.write_text("test content")

        # Copy to destination
        dest_file = "destination.txt"
        result = self.fs_manager.copy_file(source_file, dest_file)

        self.assertTrue(result)
        self.assertTrue((self.test_dir / dest_file).exists())

    def test_clean_directory(self):
        """Test cleaning directory contents."""
        # Create test directory with files
        test_dir = self.test_dir / "test_clean"
        test_dir.mkdir()

        (test_dir / "file1.txt").write_text("content")
        (test_dir / "file2.txt").write_text("content")

        # Clean directory
        result = self.fs_manager.clean_directory("test_clean")

        self.assertTrue(result)
        self.assertTrue(test_dir.exists())  # Directory should still exist
        self.assertEqual(len(list(test_dir.iterdir())), 0)  # But be empty


class TestReplaceFile(unittest.TestCase):
    """``replace_file``: a rename over a file a reader still holds (T-357)."""

    def setUp(self):
        """The file to replace, with the temporary file that replaces it next to it."""
        self.test_dir = Path(tempfile.mkdtemp())
        self.path = self.test_dir / "youtube_videos.json"
        self.temporary = self.test_dir / "youtube_videos.json.tmp"
        self.path.write_text("old", encoding="utf-8")
        self.temporary.write_text("new", encoding="utf-8")

    def tearDown(self):
        """Clean up test environment."""
        import shutil

        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_replaces_the_file(self):
        """The file ends with the temporary file's text and the temporary file is gone."""
        replace_file(self.temporary, self.path)

        self.assertEqual(self.path.read_text(encoding="utf-8"), "new")
        self.assertFalse(self.temporary.exists())

    def test_tries_again_while_a_reader_refuses(self):
        """A rename refused twice is tried a third time, the pause growing from one attempt to the next."""
        real_replace, attempts, pauses = os.replace, [], []

        def refused_twice(source, target):
            attempts.append(source)
            if len(attempts) < 3:
                raise PermissionError(13, "Access is denied")
            real_replace(source, target)

        with mock.patch.object(file_system.os, "replace", refused_twice), mock.patch.object(file_system.time, "sleep", pauses.append):
            replace_file(self.temporary, self.path)

        self.assertEqual(len(attempts), 3)
        self.assertEqual(pauses, [0.05, 0.1])
        self.assertEqual(self.path.read_text(encoding="utf-8"), "new")

    def test_raises_the_error_of_the_last_attempt(self):
        """A reader that never lets go gets the ``PermissionError`` of the last attempt, and the file stays as it was."""
        attempts = []

        def always_refused(source, target):
            attempts.append(source)
            raise PermissionError(13, "Access is denied")

        with mock.patch.object(file_system.os, "replace", always_refused), mock.patch.object(file_system.time, "sleep", lambda seconds: None):
            with self.assertRaises(PermissionError):
                replace_file(self.temporary, self.path)

        self.assertEqual(len(attempts), file_system.REPLACE_ATTEMPTS)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "old")
        self.assertTrue(self.temporary.exists())

    @unittest.skipUnless(sys.platform == "win32", "only Windows refuses to rename over an open file")
    def test_waits_for_a_reader_of_the_file(self):
        """A handle left open on the file, as a reader of another process leaves it, holds the rename until it closes."""
        held = open(self.path, "rb")
        threading.Timer(0.3, held.close).start()
        started = time.monotonic()
        try:
            replace_file(self.temporary, self.path)
        finally:
            held.close()

        self.assertEqual(self.path.read_text(encoding="utf-8"), "new")
        self.assertGreaterEqual(time.monotonic() - started, 0.25)


class TestWriteJsonWhole(unittest.TestCase):
    """``write_json_whole``: a JSON file is written whole or not at all (T-391)."""

    def setUp(self):
        """A JSON file that already holds data, as the previous run left it, under a folder of its own."""
        self.test_dir = Path(tempfile.mkdtemp())
        self.path = self.test_dir / "news" / "kagi_latest.json"
        self.path.parent.mkdir()
        self.temporary = Path(f"{self.path}.tmp")
        self.previous = '{"old": "Entrada anterior: año y 木"}'.encode()
        self.path.write_bytes(self.previous)

    def tearDown(self):
        """Clean up test environment."""
        import shutil

        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_writes_the_file_whole(self):
        """The file takes the data as JSON, indented by two, in UTF-8 and with the non-ASCII kept; no temporary file stays."""
        data = {"records": [{"title": "El año de ñu y 木"}], "count": 1}

        write_json_whole(self.path, data)

        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), data)
        written = self.path.read_bytes()
        self.assertIn("ñ".encode(), written)
        self.assertIn(b'\n  "records": [', written)
        self.assertFalse(self.temporary.exists())

    def test_accepts_a_path_given_as_text(self):
        """A path given as text is written like one given as a ``Path``."""
        write_json_whole(str(self.path), {"a": 1})

        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"a": 1})

    def test_a_failure_in_the_middle_keeps_the_previous_file(self):
        """Data that cannot be encoded after its first records were written: the previous file stays byte for byte, the half-written temporary file goes and the error is raised as it was."""
        data = {"records": [{"title": "long " * 200}] * 3, "broken": {1, 2}}

        with self.assertRaises(TypeError):
            write_json_whole(self.path, data)

        self.assertEqual(self.path.read_bytes(), self.previous)
        self.assertFalse(self.temporary.exists())

    def test_a_refused_rename_loses_nothing(self):
        """A rename refused to its last attempt raises its ``PermissionError``; the previous file and the complete temporary one are both still there."""
        attempts = []

        def always_refused(source, target):
            attempts.append(source)
            raise PermissionError(13, "Access is denied")

        with mock.patch.object(file_system.os, "replace", always_refused), mock.patch.object(file_system.time, "sleep", lambda seconds: None):
            with self.assertRaises(PermissionError):
                write_json_whole(self.path, {"a": 1})

        self.assertEqual(len(attempts), file_system.REPLACE_ATTEMPTS)
        self.assertEqual(self.path.read_bytes(), self.previous)
        self.assertEqual(json.loads(self.temporary.read_text(encoding="utf-8")), {"a": 1})

    def test_what_default_makes_of_a_value_json_cannot_write_is_written(self):
        """``default`` reaches ``json.dump`` as it is: a value only ``str`` can write goes in as its text, the way a dump in place wrote it."""
        write_json_whole(self.path, {"ended": datetime(2026, 1, 1, 12, 0, 0)}, default=str)

        self.assertEqual(self.path.read_text(encoding="utf-8"), '{\n  "ended": "2026-01-01 12:00:00"\n}')
        self.assertFalse(self.temporary.exists())

    def test_without_default_what_json_cannot_write_is_refused_and_the_previous_file_stays(self):
        """None is the default of ``default``: what ``json`` cannot write is refused, as before the argument existed."""
        with self.assertRaises(TypeError):
            write_json_whole(self.path, {"ended": datetime(2026, 1, 1, 12, 0, 0)})

        self.assertEqual(self.path.read_bytes(), self.previous)
        self.assertFalse(self.temporary.exists())

    def test_the_error_of_default_is_raised_and_the_previous_file_stays(self):
        """``default`` is asked once the temporary file is open: what it raises is raised as it was, the previous file stays and the temporary one goes."""

        def refuse(value):
            raise ValueError(f"cannot write a {type(value).__name__}")

        with self.assertRaisesRegex(ValueError, "cannot write a datetime"):
            write_json_whole(self.path, {"records": [{"title": "first"}], "ended": datetime(2026, 1, 1, 12, 0, 0)}, default=refuse)

        self.assertEqual(self.path.read_bytes(), self.previous)
        self.assertFalse(self.temporary.exists())


if __name__ == "__main__":
    unittest.main()
