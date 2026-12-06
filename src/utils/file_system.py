"""Enhanced file system utilities for Watchtower."""

import contextlib
import json
import os
import shutil
import time
from collections.abc import Callable, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.exceptions.base import WatchtowerError


class PathError(WatchtowerError):
    """Exception raised for path-related errors."""

    pass


# What says a folder is the project: the nearest parent of this file holding one of them is the root.
PROJECT_MARKERS = ("pyproject.toml", "README.md", ".git", "requirements.txt")


@lru_cache(maxsize=1)
def _root_of_the_package() -> Path:
    """The nearest folder of this file with a project marker; the working directory when there is none."""
    for parent in Path(__file__).resolve().parents:
        if any((parent / marker).exists() for marker in PROJECT_MARKERS):
            return parent
    return Path.cwd()


def find_project_root() -> Path:
    """The project root: the one ``WATCHTOWER_PROJECT_ROOT`` names, else the folder of the package's own tree.

    One lookup for the three that needed it (T-323). The settings followed the variable and the file-system manager
    and the dashboard did not, so a launcher that redirected only one half read the real ``data/`` and wrote into
    the checkout. A named root is taken as it is written, a relative one included, which is how the settings always
    read it. The folder search runs once; the variable is read on every call.
    """
    named = os.environ.get("WATCHTOWER_PROJECT_ROOT")
    if named:
        return Path(named)
    return _root_of_the_package()


class DirectoryInfo(BaseModel):
    """Information about a directory."""

    path: Path = Field(..., description="Directory path")
    exists: bool = Field(description="Whether directory exists")
    is_writable: bool = Field(description="Whether directory is writable")
    size_bytes: int | None = Field(default=None, description="Directory size in bytes")
    file_count: int | None = Field(default=None, description="Number of files in directory")

    @field_validator("path", mode="before")
    @classmethod
    def convert_to_path(cls, value: Any) -> Path:
        """A string becomes a path; what is not one is refused as a validation error."""
        try:
            return Path(value)
        except TypeError as error:
            raise ValueError(f"not a path: {value!r}") from error

    model_config = ConfigDict(arbitrary_types_allowed=True)


class FileSystemManager:
    """Enhanced file system manager with validation and error handling."""

    def __init__(self, project_root: str | Path | None = None):
        """Initialize file system manager.

        Args:
            project_root: Project root directory. If None, auto-detects.
        """
        self.project_root = self._find_project_root() if project_root is None else Path(project_root)

    def _find_project_root(self) -> Path:
        """The project root every other module resolves too (``find_project_root``)."""
        return find_project_root()

    def get_absolute_path(self, relative_path: str | Path) -> Path:
        """Get absolute path from relative path.

        Args:
            relative_path: Path relative to project root.

        Returns:
            Absolute path.
        """
        path = Path(relative_path)
        if path.is_absolute():
            return path
        return self.project_root / path

    def ensure_directory(self, directory: str | Path, mode: int = 0o755) -> DirectoryInfo:
        """Ensure directory exists, creating it if necessary.

        Args:
            directory: Directory path (relative to project root).
            mode: Directory permissions (default: 0o755).

        Returns:
            DirectoryInfo object with directory information.

        Raises:
            PathError: If directory cannot be created.
        """
        abs_path = self.get_absolute_path(directory)

        try:
            abs_path.mkdir(parents=True, exist_ok=True, mode=mode)

            # Get directory information
            info = DirectoryInfo(
                path=abs_path,
                exists=abs_path.exists(),
                is_writable=os.access(abs_path, os.W_OK),
            )

            # Calculate size and file count if directory exists
            if info.exists:
                try:
                    info.file_count = len(list(abs_path.iterdir()))
                    info.size_bytes = sum(f.stat().st_size for f in abs_path.rglob("*") if f.is_file())
                except (OSError, PermissionError):
                    # Continue without size/count info if access denied
                    pass

            return info

        except OSError as e:
            raise PathError(
                message=f"Cannot create directory {abs_path}",
                error_code="DIRECTORY_CREATION_FAILED",
                context={"directory": str(abs_path), "error": str(e)},
            ) from e

    def ensure_directories(self, directories: Sequence[str | Path], mode: int = 0o755) -> list[DirectoryInfo]:
        """Ensure multiple directories exist.

        Args:
            directories: List of directory paths.
            mode: Directory permissions.

        Returns:
            List of DirectoryInfo objects.
        """
        return [self.ensure_directory(directory, mode) for directory in directories]

    def clean_directory(self, directory: str | Path, keep_directory: bool = True) -> bool:
        """Clean directory contents.

        Args:
            directory: Directory to clean.
            keep_directory: Whether to keep the directory itself.

        Returns:
            True if successful, False otherwise.

        Raises:
            PathError: If directory cannot be cleaned.
        """
        abs_path = self.get_absolute_path(directory)

        if not abs_path.exists():
            return True

        try:
            if keep_directory:
                for item in abs_path.iterdir():
                    if item.is_dir():
                        shutil.rmtree(item)
                    else:
                        item.unlink()
            else:
                shutil.rmtree(abs_path)

            return True

        except OSError as e:
            raise PathError(
                message=f"Cannot clean directory {abs_path}",
                error_code="DIRECTORY_CLEAN_FAILED",
                context={"directory": str(abs_path), "error": str(e)},
            ) from e

    def copy_file(self, source: str | Path, destination: str | Path) -> bool:
        """Copy file with error handling.

        Args:
            source: Source file path.
            destination: Destination file path.

        Returns:
            True if successful.

        Raises:
            PathError: If file cannot be copied.
        """
        source_path = self.get_absolute_path(source)
        dest_path = self.get_absolute_path(destination)

        try:
            # Ensure destination directory exists
            dest_path.parent.mkdir(parents=True, exist_ok=True)

            shutil.copy2(source_path, dest_path)
            return True

        except OSError as e:
            raise PathError(
                message=f"Cannot copy file {source_path} to {dest_path}",
                error_code="FILE_COPY_FAILED",
                context={
                    "source": str(source_path),
                    "destination": str(dest_path),
                    "error": str(e),
                },
            ) from e


# Global instance for backward compatibility
_global_fs_manager = None


def get_file_system_manager() -> FileSystemManager:
    """Get global file system manager instance.

    Returns:
        FileSystemManager instance.
    """
    global _global_fs_manager
    if _global_fs_manager is None:
        _global_fs_manager = FileSystemManager()
    return _global_fs_manager


def get_project_root() -> str:
    """Get the absolute path to the project root directory.

    Returns:
        str: Absolute path to the project root directory.
    """
    return str(get_file_system_manager().project_root)


def ensure_directories(directories: list[str]) -> None:
    """Ensure that the specified directories exist, creating them if necessary.

    All paths are relative to the project root.

    Args:
        directories: A list of directory paths to check and create if they don't exist.

    Example:
        ensure_directories(['data/games', 'logs'])
    """
    get_file_system_manager().ensure_directories(directories)


# Windows refuses to rename over a file that a reader has open (a sharing violation); a reader holds it for milliseconds.
REPLACE_ATTEMPTS = 20


def replace_file(temporary: Path | str, path: Path | str) -> None:
    """Rename ``temporary`` over ``path``, trying again while a reader of ``path`` holds it open.

    ``os.replace`` is atomic where it works, so no reader sees half a file. On Windows it fails while another process
    has ``path`` open: a dashboard reading a theme's videos, or a shard composing them while the other files its part
    (T-357). A reader holds a file for milliseconds, so the rename is tried again, with a longer pause after each
    failure (under ten seconds in all); the error of the last attempt is raised as it was.

    Args:
        temporary: The file just written, next to ``path``.
        path: The file it replaces.
    """
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


def write_json_whole(path: Path | str, data: Any, *, default: Callable[[Any], Any] | None = None) -> None:
    """Write ``data`` to ``path`` as JSON, whole or not at all.

    The text goes first to ``path`` with ``.tmp`` appended, in UTF-8, and ``replace_file`` then swaps it in. A dump
    straight onto ``path`` truncates it first: a failure in the middle (data that cannot be encoded, a disk full, a
    power cut) leaves half a file where the previous one was (T-391). The parent folder is not created.

    Args:
        path: The file to write, as the consumer reads it.
        data: What ``json.dump`` writes: two-space indent, the non-ASCII kept as it is.
        default: What ``json.dump`` makes of a value it cannot write, its own argument of that name: ``str`` writes a
            ``datetime`` as its text, and None (the default) refuses it. The run summaries of the base ETL class need
            it: the context of an error holds the metrics with their datetimes, which the dumps in place wrote
            through ``str``, and their bytes stay the same through here.

    Raises:
        TypeError: When ``data`` cannot be encoded; the previous file stays and the half-written temporary one is
            removed. What ``default`` raises goes the same way.
        OSError: When the file cannot be written, or the rename is refused to its last attempt; as with ``replace_file``,
            the complete temporary file then stays next to the previous one.
    """
    temporary = f"{path}.tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False, default=default)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(temporary)
        raise
    replace_file(temporary, path)
