"""What the Google Drive backup says of an error (T-479): what ``error_text`` keeps, handler by handler.

``BackupManager`` talks to Google Drive through PyDrive2, and every handler of a request wrote the error as it was; most of
them printed its traceback as well. The message of a failed request repeats the whole address that was asked for, with its
query string, and a traceback prints the message of every error of the chain (T-410). Both say ``error_text`` now, with the
frames of the error through ``error_frames`` where a traceback used to be printed. The level, the logger and the words stay,
as does what each handler does next: raise again, or go on.

The lines that quote a local error alone stay, each pinned here with its reason: a credentials file that does not load (INFO),
a zip that is not written, a file that is not there, an archive that is not removed.

Nothing is read or written under the checkout's ``data/`` or ``logs/``: the standalone block of the module runs with a
``__file__`` under ``tmp_path``, so the dummy folders it creates land there. The address and the key below are made up.
"""

from __future__ import annotations

import ast
import datetime
import logging
import sys
import types
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

from src.config.models import GoogleDriveConfig
from src.utils import backup_utils
from src.utils.backup_utils import BackupManager

LOGGER = backup_utils.module_logger.name  # read off the module (T-491): every use below follows a rename of its logger
BLOCK_LOGGER = "watchtower.__main__"  # typed by hand; ``test_the_standalone_block_names_its_logger_as_this_file_reads_it`` fails if the module names its logger in another way
HOST = "example.invalid"  # made up
KEY = "NOT-A-REAL-KEY"  # made up
KEYED = f"https://{HOST}/upload/drive/v3/files?uploadType=multipart&key={KEY}"  # made up: the address of an upload, as the error of a failed request repeats it
BASE = "backup_data_logs"
LATEST = f"{BASE}_latest.zip"


class LibraryRefused(Exception):
    """What a client library raises for a refused request: a class of its own, whose message repeats the whole address."""


def refused(status: int = 403) -> requests.HTTPError:
    """The error ``requests`` raises for a refusal: its message repeats the address that was asked for, key included."""
    response = requests.Response()
    response.status_code = status
    response.reason = "Forbidden"
    response.url = KEYED
    try:
        response.raise_for_status()
    except requests.HTTPError as error:
        return error
    raise AssertionError("raise_for_status raised nothing")


class Case:
    """An error a request fails with, and what a line may say of it: the class alone when its message quotes an address, the
    message with its class for a local error."""

    def __init__(self, make: Callable[[], Exception], said: str) -> None:
        self.make = make
        self.said = said


CASES = [
    Case(lambda: refused(), "HTTPError 403"),
    Case(lambda: LibraryRefused(f'<HttpError 403 when requesting {KEYED} returned "Forbidden">'), "LibraryRefused"),
    Case(lambda: OSError(28, "No space left on device"), "OSError: [Errno 28] No space left on device"),
]
IDS = ["a request error", "the library quotes the address", "a local error"]


class AnswersYes(type):
    """Says yes to ``isinstance``: the settings of the standalone block carry a config class of their own, and the manager
    asks for a ``GoogleDriveConfig``."""

    def __instancecheck__(cls, instance: object) -> bool:
        return True


WHATEVER = AnswersYes("Whatever", (), {})


@pytest.fixture(autouse=True)
def the_logger_of_the_module_is_listened_to(caplog: pytest.LogCaptureFixture) -> None:
    """``Tests/unit/test_backup_utils.py`` silences the logger of the module for the whole session; here its lines are read."""
    caplog.set_level(logging.INFO, logger=LOGGER)


def settings_for(tmp_path: Path) -> SimpleNamespace:
    """Settings of a project under ``tmp_path``, with a credentials file next to them."""
    (tmp_path / "client_secrets.json").write_text("{}", encoding="utf-8")
    return SimpleNamespace(project_root=str(tmp_path), google_drive=GoogleDriveConfig(credentials_file="client_secrets.json", backup_folder_id="made-up-folder"))


def authenticate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gauth: MagicMock) -> BackupManager:
    """Build a ``BackupManager`` on the double ``gauth`` of ``GoogleAuth`` and on a double of ``GoogleDrive``."""
    drive = MagicMock()
    monkeypatch.setattr(backup_utils, "GoogleAuth", lambda: gauth)
    monkeypatch.setattr(backup_utils, "GoogleDrive", lambda auth: drive)
    return BackupManager(settings_for(tmp_path))


@pytest.fixture()
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[BackupManager, MagicMock, MagicMock]:
    """A ``BackupManager`` whose credentials loaded and are valid: it makes no request until a method asks the drive."""
    gauth = MagicMock()
    gauth.access_token_expired = False
    backup = authenticate(tmp_path, monkeypatch, gauth)
    return backup, gauth, backup.drive


def member(file_id: str, title: str) -> MagicMock:
    """A file of the drive, as PyDrive2 gives one: a mapping of its metadata."""
    entry = {"id": file_id, "title": title}
    double = MagicMock()
    double.get.side_effect = entry.__getitem__
    double.__getitem__.side_effect = entry.__getitem__
    return double


def errors(caplog: pytest.LogCaptureFixture, logger: str = LOGGER) -> list[logging.LogRecord]:
    """What ``logger`` said at ERROR."""
    return [record for record in caplog.records if record.name == logger and record.levelno == logging.ERROR]


def assert_frames(record: logging.LogRecord, head: str, last: str, where: str) -> None:
    """``record`` begins with ``head``, goes on with the frames of the error (those of ``where`` among them) and ends with
    ``last``, the line that names the class of the error and what may be said of it. No traceback is printed."""
    message = record.getMessage()
    assert message.startswith(f"{head}\nTraceback (most recent call last):\n"), message
    assert f" in {where}\n" in message, message
    assert message.endswith(f"{last}\n"), message
    assert not record.exc_info, message


def assert_said(record: logging.LogRecord, head: str, error: BaseException, said: str, where: str) -> None:
    """``record`` begins with ``head``, goes on with the frames of ``error`` (those of ``where`` among them) and ends with the
    class of ``error`` and what may be said of it. No traceback is printed."""
    assert_frames(record, head, f"{type(error).__module__}.{type(error).__qualname__}: {said}", where)


# --- the authentication ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_the_first_authentication_says_the_class_of_the_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: Case) -> None:
    """No saved credentials: the OAuth flow runs, and its failure is logged as ``error_text`` keeps it; the error that closes
    the manager is raised again, as before."""
    gauth = MagicMock()
    gauth.credentials = None
    gauth.LocalWebserverAuth.side_effect = case.make()
    saved = tmp_path / "pydrive_credentials.json"

    with pytest.raises(RuntimeError):
        authenticate(tmp_path, monkeypatch, gauth)

    # the second line is the advice that follows it, unchanged: a local path and nothing of the error
    failed, advice = errors(caplog)
    assert failed.getMessage() == f"LocalWebserverAuth failed: {case.said}. This requires user interaction or a pre-generated '{saved}'."
    assert advice.getMessage() == f"For server environments, ensure '{saved}' is present and valid, or use a service account."
    assert HOST not in advice.getMessage() and KEY not in advice.getMessage()


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_the_refresh_of_the_token_says_the_class_of_the_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: Case) -> None:
    """Credentials that expired: the token is refreshed, and the failure of the request is logged as ``error_text`` keeps
    it; the error that closes the manager is raised again, as before."""
    gauth = MagicMock()
    gauth.credentials = MagicMock()
    gauth.access_token_expired = True
    gauth.Refresh.side_effect = case.make()
    saved = tmp_path / "pydrive_credentials.json"

    with pytest.raises(RuntimeError):
        authenticate(tmp_path, monkeypatch, gauth)

    failed, advice = errors(caplog)
    assert failed.getMessage() == f"Failed to refresh Google Drive token: {case.said}"
    assert advice.getMessage() == f"Consider re-authenticating by removing '{saved}' and running interactively once."


def test_a_credentials_file_that_does_not_load_keeps_its_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The saved credentials are a local file: an error of the read is local, and the INFO line keeps its message, as before."""
    gauth = MagicMock()
    gauth.LoadCredentialsFile.side_effect = ValueError("not a credentials file")

    authenticate(tmp_path, monkeypatch, gauth)

    said = [record.getMessage() for record in caplog.records if record.name == LOGGER and record.levelno == logging.INFO]
    assert f"Could not load saved credentials from {tmp_path / 'pydrive_credentials.json'}: not a credentials file. Will attempt new auth." in said


# --- one request, one handler ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("step", ["the listing", "the old copy", "the upload"])
@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_the_upload_says_the_class_of_the_error(tmp_path: Path, manager: tuple[BackupManager, MagicMock, MagicMock], caplog: pytest.LogCaptureFixture, case: Case, step: str) -> None:
    """The upload asks the drive three times; whichever fails, the error is logged as ``error_text`` keeps it, with its
    frames, and raised again, as before."""
    backup, _, drive = manager
    error = case.make()
    listing = drive.ListFile.return_value.GetList
    listing.side_effect = error if step == "the listing" else None
    listing.return_value = [member("id-old", LATEST)] if step == "the old copy" else []
    if step == "the old copy":
        listing.return_value[0].Delete.side_effect = error
    if step == "the upload":
        drive.CreateFile.return_value.Upload.side_effect = error
    archive = tmp_path / "backup.zip"
    archive.write_text("a zip, made up", encoding="utf-8")

    with pytest.raises(type(error)):
        backup._upload_single_file(archive, LATEST)

    (record,) = errors(caplog)
    assert_said(record, f"Failed to upload {archive} as '{LATEST}' to Google Drive: {case.said}", error, case.said, "_upload_single_file")


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_the_rename_says_the_class_of_the_error(manager: tuple[BackupManager, MagicMock, MagicMock], caplog: pytest.LogCaptureFixture, case: Case) -> None:
    """A rename is an upload of the metadata: the error is logged as ``error_text`` keeps it, with its frames, and raised
    again, as before."""
    backup, _, drive = manager
    error = case.make()
    drive.CreateFile.return_value.Upload.side_effect = error

    with pytest.raises(type(error)):
        backup._rename_drive_file("id-old", f"{BASE}_20260101_100000.zip")

    (record,) = errors(caplog)
    assert_said(record, f"Failed to rename file ID id-old to '{BASE}_20260101_100000.zip': {case.said}", error, case.said, "_rename_drive_file")


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_the_modified_date_says_the_class_of_the_error(manager: tuple[BackupManager, MagicMock, MagicMock], caplog: pytest.LogCaptureFixture, case: Case) -> None:
    """The modified date is read from the drive: the error is logged as ``error_text`` keeps it, with its frames, and raised
    again, as before."""
    backup, _, drive = manager
    error = case.make()
    drive.CreateFile.return_value.FetchMetadata.side_effect = error

    with pytest.raises(type(error)):
        backup._get_drive_file_modified_date("id-old")

    (record,) = errors(caplog)
    assert_said(record, f"Failed to get modified date for file ID id-old: {case.said}", error, case.said, "_get_drive_file_modified_date")


def test_a_modified_date_that_does_not_read_keeps_its_message(manager: tuple[BackupManager, MagicMock, MagicMock], caplog: pytest.LogCaptureFixture) -> None:
    """A date the drive wrote otherwise than ISO 8601: a local error of the line that reads it, and the line keeps its
    message, with its class and its frames."""
    backup, _, drive = manager
    drive.CreateFile.return_value.__getitem__.side_effect = lambda key: "yesterday"
    try:
        datetime.datetime.fromisoformat("yesterday")
    except ValueError as error:
        said = f"ValueError: {error}"

    with pytest.raises(ValueError):
        backup._get_drive_file_modified_date("id-old")

    (record,) = errors(caplog)
    assert_said(record, f"Failed to get modified date for file ID id-old: {said}", ValueError("yesterday"), said, "_get_drive_file_modified_date")


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_a_latest_backup_that_is_not_renamed_says_the_class_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: Case, manager: tuple[BackupManager, MagicMock, MagicMock]) -> None:
    """The old latest backup is dated, and dated it is renamed; the date cannot be read, so two handlers see the error, the
    inner one and the outer one, and each logs it as ``error_text`` keeps it, with its frames. The error is raised again, as
    before."""
    backup, _, drive = manager
    error = case.make()
    drive.ListFile.return_value.GetList.return_value = [member("id-old", LATEST)]

    def no_date(file_id: str) -> datetime.datetime:
        raise error

    monkeypatch.setattr(backup, "_get_drive_file_modified_date", no_date)

    with pytest.raises(type(error)):
        backup._prepare_latest_in_drive(BASE)

    inner, outer = errors(caplog)
    assert_said(inner, f"Could not rename previous latest file {LATEST} (ID: id-old): {case.said}", error, case.said, "_prepare_latest_in_drive")
    assert_said(outer, f"Error while preparing for new latest backup (listing existing latest): {case.said}", error, case.said, "_prepare_latest_in_drive")


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_a_listing_that_fails_while_preparing_says_the_class_of_the_error(manager: tuple[BackupManager, MagicMock, MagicMock], caplog: pytest.LogCaptureFixture, case: Case) -> None:
    """The latest backup is looked for, and the listing fails: the error is logged as ``error_text`` keeps it, with its
    frames, and raised again, as before."""
    backup, _, drive = manager
    error = case.make()
    drive.ListFile.return_value.GetList.side_effect = error

    with pytest.raises(type(error)):
        backup._prepare_latest_in_drive(BASE)

    (record,) = errors(caplog)
    assert_said(record, f"Error while preparing for new latest backup (listing existing latest): {case.said}", error, case.said, "_prepare_latest_in_drive")


def old_backups(count: int) -> list[MagicMock]:
    """``count`` historical backups of consecutive days, the oldest first."""
    return [member(f"id{number}", f"{BASE}_2026010{number}_100000.zip") for number in range(1, count + 1)]


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_an_old_backup_that_is_not_deleted_says_the_class_of_the_error(manager: tuple[BackupManager, MagicMock, MagicMock], caplog: pytest.LogCaptureFixture, case: Case) -> None:
    """One backup too many, and the oldest cannot be deleted: the error is logged as ``error_text`` keeps it, with its
    frames, and the policy goes on, as before."""
    backup, _, drive = manager
    error = case.make()
    files = old_backups(6)
    files[0].Delete.side_effect = error
    drive.ListFile.return_value.GetList.return_value = files

    backup._enforce_retention_policy(BASE, max_historical_copies=5)

    (record,) = errors(caplog)
    assert_said(record, f"Failed to delete old backup {BASE}_20260101_100000.zip (ID: id1): {case.said}", error, case.said, "_enforce_retention_policy")
    assert files[1].Delete.called is False


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_a_listing_that_fails_during_retention_says_the_class_of_the_error(manager: tuple[BackupManager, MagicMock, MagicMock], caplog: pytest.LogCaptureFixture, case: Case) -> None:
    """The historical backups are listed, and the listing fails: the error is logged as ``error_text`` keeps it, with its
    frames, and nothing is raised, as before."""
    backup, _, drive = manager
    error = case.make()
    drive.ListFile.return_value.GetList.side_effect = error

    backup._enforce_retention_policy(BASE, max_historical_copies=5)

    (record,) = errors(caplog)
    assert_said(record, f"Error during backup retention policy enforcement: {case.said}", error, case.said, "_enforce_retention_policy")


# --- the process ----------------------------------------------------------------------------------------------------------


@pytest.fixture()
def process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manager: tuple[BackupManager, MagicMock, MagicMock]):
    """The steps of the process, as far as step 2: the archive is made under ``tmp_path``, and the caller makes step 2 fail."""
    backup, _, _ = manager
    archive = tmp_path / "temp.zip"
    archive.write_text("a zip, made up", encoding="utf-8")
    monkeypatch.setattr(backup, "compress_folders", lambda folders, archive_name_base: archive)
    step = MagicMock()
    step.side_effect = RuntimeError("the caller says what fails")
    monkeypatch.setattr(backup, "_prepare_latest_in_drive", step)
    return backup, archive, step


CONNECTION_CASES = [
    Case(lambda: ConnectionRefusedError(111, "Connection refused", KEYED), "ConnectionRefusedError"),
    Case(lambda: ConnectionResetError("Connection reset by peer"), "ConnectionResetError: Connection reset by peer"),
]
CONNECTION_IDS = ["a connection error that names the address", "a connection error of the socket"]


@pytest.mark.parametrize("case", CONNECTION_CASES, ids=CONNECTION_IDS)
def test_the_process_says_the_class_of_a_connection_error(process: tuple[BackupManager, Path, MagicMock], caplog: pytest.LogCaptureFixture, case: Case) -> None:
    """The connection drops: the line says what ``error_text`` keeps, with its frames; the run fails and the archive is
    removed, as before."""
    backup, archive, step = process
    error = case.make()
    step.side_effect = error

    assert backup.run_backup_process(["data", "logs"]) is False

    (record,) = errors(caplog)
    assert_said(record, f"Backup process failed due to a connection or authentication error: {case.said}", error, case.said, "run_backup_process")
    assert archive.exists() is False


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_the_process_says_the_class_of_an_unexpected_error(process: tuple[BackupManager, Path, MagicMock], caplog: pytest.LogCaptureFixture, case: Case) -> None:
    """Any other failure of a step: the line says what ``error_text`` keeps, with its frames; the run fails and the archive
    is removed, as before."""
    backup, archive, step = process
    error = case.make()
    step.side_effect = error

    assert backup.run_backup_process(["data", "logs"]) is False

    (record,) = errors(caplog)
    assert_said(record, f"An unexpected error occurred during the backup process: {case.said}", error, case.said, "run_backup_process")
    assert archive.exists() is False


def test_a_missing_file_keeps_its_message(process: tuple[BackupManager, Path, MagicMock], caplog: pytest.LogCaptureFixture) -> None:
    """A file that is not there is a local error: the line keeps its message and its traceback, as before."""
    backup, _, step = process
    step.side_effect = FileNotFoundError(2, "No such file or directory", "missing.zip")

    assert backup.run_backup_process(["data", "logs"]) is False

    (record,) = errors(caplog)
    assert record.getMessage() == "Backup process failed due to a missing file: [Errno 2] No such file or directory: 'missing.zip'"
    assert record.exc_info[0] is FileNotFoundError


def test_an_archive_that_is_not_removed_keeps_its_message(process: tuple[BackupManager, Path, MagicMock], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The archive is not removed at the end: a local error of the disk, and the line keeps its message and its traceback,
    as before. The run succeeded, and says so."""
    backup, archive, step = process
    step.side_effect = None
    monkeypatch.setattr(backup, "_upload_single_file", lambda path, name: "id-new")
    monkeypatch.setattr(backup, "_enforce_retention_policy", lambda base, max_historical_copies: None)

    def locked(path: Path) -> None:
        raise OSError(13, "Permission denied", str(path))

    monkeypatch.setattr(backup_utils.os, "remove", locked)

    assert backup.run_backup_process(["data", "logs"]) is True

    (record,) = errors(caplog)
    # an OSError with a file name prints it as ``repr`` does
    assert record.getMessage() == f"Failed to clean up local archive {archive}: {OSError(13, 'Permission denied', str(archive))}"
    assert record.exc_info[0] is PermissionError  # errno 13 names a file that may not be touched


def test_an_archive_that_is_not_written_keeps_its_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, manager: tuple[BackupManager, MagicMock, MagicMock]) -> None:
    """A zip that cannot be written, and a partial one that cannot be removed: local errors of the disk, and both lines keep
    their message and their traceback, as before. The error is raised again."""
    backup, _, _ = manager

    def no_space(zipf: object, folder_path: Path, project_root: Path) -> int:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backup_utils, "add_folder_to_zip", no_space)

    def locked(path: Path) -> None:
        raise OSError(13, "Permission denied", str(path))

    monkeypatch.setattr(backup_utils.os, "remove", locked)
    archive = tmp_path / "backup_test.zip"

    with pytest.raises(OSError):
        backup.compress_folders(["data"], "backup_test")

    written, removed = errors(caplog)
    assert written.getMessage() == f"Failed to create archive {archive}: {OSError(28, 'No space left on device')}"
    assert written.exc_info[0] is OSError
    assert removed.getMessage() == f"Failed to remove partial archive {archive}: {OSError(13, 'Permission denied', str(archive))}"


# --- the standalone block of the module ------------------------------------------------------------------------------------

PLACEHOLDER = "YOUR_ACTUAL_GDRIVE_FOLDER_ID_HERE"


def run_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gauth: MagicMock, drive: MagicMock, folder_id: str | None = None) -> Path:
    """Run the standalone block of the module as a script does (``__name__`` is ``__main__``), with a ``__file__`` under
    ``tmp_path``: the block places its dummy folders three levels above its file, so they land there and not under the
    checkout. PyDrive2 is no dependency of the development environment: doubles of its three classes are put where the module
    imports them from. ``folder_id`` set does what the block asks the user to do; None leaves its placeholder, and the block
    skips its run. Returns the root the block works from.
    """
    package = types.ModuleType("pydrive2")
    auth_module, drive_module, files_module = (types.ModuleType(name) for name in ("pydrive2.auth", "pydrive2.drive", "pydrive2.files"))
    auth_module.GoogleAuth = lambda: gauth
    drive_module.GoogleDrive = lambda auth: drive
    files_module.GoogleDriveFile = MagicMock()
    for module in (package, auth_module, drive_module, files_module):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    source = Path(backup_utils.__file__).read_text(encoding="utf-8")
    placeholder = f'TEST_GDRIVE_BACKUP_FOLDER_ID = "{PLACEHOLDER}"'
    assert placeholder in source, "the block no longer asks for a folder ID"
    if folder_id is not None:
        source = source.replace(placeholder, f'TEST_GDRIVE_BACKUP_FOLDER_ID = "{folder_id}"')
    script = tmp_path / "src" / "utils" / "backup_utils.py"
    exec(compile(source, str(script), "exec"), {"__name__": "__main__", "__file__": str(script)})
    return script.resolve().parent.parent.parent


def test_the_standalone_block_names_its_logger_as_this_file_reads_it() -> None:
    """``BLOCK_LOGGER`` is the one name of a logger of the source this file types by hand, and no module keeps it: it exists only while the
    block runs the module under ``__main__``. The module makes its one logger out of ``__name__``, so the name is what that call of
    ``get_logger`` gives there. The day the module names its logger in another way, this fails: the four tests below would read the
    lines of a logger nobody writes under, and pass (T-491)."""
    tree = ast.parse(Path(backup_utils.__file__).read_text(encoding="utf-8"))
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "get_logger"]
    assert len(calls) == 1, "the module names one logger: the block writes through it and makes none of its own"
    (named,) = calls
    # as ``run_alone`` runs the module: under ``__main__``, with its file
    given = eval(compile(ast.Expression(named.args[0]), backup_utils.__file__, "eval"), {"__name__": "__main__", "__file__": backup_utils.__file__})
    assert given == BLOCK_LOGGER, "the module names its logger in another way than this file reads the lines of its block"


def test_the_standalone_block_says_the_class_of_an_error_of_its_dummy_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The block makes its dummy folders before anything else; a failure there is logged as ``error_text`` keeps it, and the
    block goes on to say that it skips the run, as before."""
    caplog.set_level(logging.INFO, logger=BLOCK_LOGGER)

    def refuses(self: Path, *args: object, **kwargs: object) -> int:
        raise LibraryRefused(f"a share that does not answer: {KEYED}")

    monkeypatch.setattr(Path, "write_text", refuses)

    run_alone(tmp_path, monkeypatch, MagicMock(), MagicMock())

    (record,) = errors(caplog, BLOCK_LOGGER)
    assert record.getMessage() == "Could not create dummy data/logs for testing: LibraryRefused"


def test_the_standalone_block_keeps_the_message_of_a_local_error_of_its_dummy_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A file where the block wants a folder: a local error, and the line keeps its message, as before."""
    caplog.set_level(logging.INFO, logger=BLOCK_LOGGER)
    (tmp_path / "data").write_text("a file where a folder should go", encoding="utf-8")

    run_alone(tmp_path, monkeypatch, MagicMock(), MagicMock())

    folder = (tmp_path / "data").resolve()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        said = f"{type(error).__name__}: {error}"
    (record,) = errors(caplog, BLOCK_LOGGER)
    assert record.getMessage() == f"Could not create dummy data/logs for testing: {said}"


def test_the_standalone_block_says_the_class_of_an_error_of_its_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The block builds a manager and runs the process. The token cannot be refreshed: the line of the refresh says the
    class, and the error that reaches the block is a wrapper whose message repeats the address of the request. The block says
    the class of the wrapper, with its frames, and nothing of the address nor of the key."""
    caplog.set_level(logging.INFO, logger=BLOCK_LOGGER)
    gauth = MagicMock()
    gauth.access_token_expired = True
    gauth.Refresh.side_effect = refused()
    (tmp_path / "client_secrets.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("src.config.models.GoogleDriveConfig", WHATEVER)

    root = run_alone(tmp_path, monkeypatch, gauth, MagicMock(), folder_id="made-up-folder")

    refresh, advice, run = errors(caplog, BLOCK_LOGGER)
    assert_frames(run, "Error during direct test run of BackupManager: RuntimeError", "builtins.RuntimeError: RuntimeError", "<module>")
    assert refresh.getMessage() == "Failed to refresh Google Drive token: HTTPError 403"
    assert advice.getMessage() == f"Consider re-authenticating by removing '{root / 'pydrive_credentials.json'}' and running interactively once."
    assert HOST not in run.getMessage() and KEY not in run.getMessage()


def test_the_standalone_block_as_shipped_stops_at_its_own_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """With its folder ID set and its settings as they are, the block gets a refusal of its own before it asks the drive:
    its config class is no ``GoogleDriveConfig``. A local error, and the line keeps its message, with its frames."""
    caplog.set_level(logging.INFO, logger=BLOCK_LOGGER)
    (tmp_path / "client_secrets.json").write_text("{}", encoding="utf-8")

    run_alone(tmp_path, monkeypatch, MagicMock(), MagicMock(), folder_id="made-up-folder")

    refusal, run = errors(caplog, BLOCK_LOGGER)
    assert refusal.getMessage() == "GoogleDriveConfig not found in settings."
    said = "ValueError: GoogleDriveConfig not found or misconfigured in settings."
    assert_frames(run, f"Error during direct test run of BackupManager: {said}", f"builtins.ValueError: {said}", "<module>")
