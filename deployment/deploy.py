"""Deploy Watchtower to the Unraid server.

Archives the working tree (only what the container needs), uploads it over
SSH, builds the production image remotely and replaces the running container.
The image being replaced is kept as ``watchtower:previous``: if the new
container does not become healthy, the previous image is put back.

Settings come from ``.env`` (gitignored): ``UNRAID_HOST``, ``UNRAID_USER``
(default ``root``) and either ``UNRAID_PASSWORD`` or an SSH key at
``~/.ssh/id_ed25519``. Paramiko is a deploy-time dependency, so run it with
``uv run --with paramiko python deployment/deploy.py``.

The archive is built from the working tree, not from a commit: uncommitted
changes under ``INCLUDE_PATHS`` ship too. What git ignores under them does
not, nor does an environment file in any folder (T-350). Text files are
normalized to LF on the way in, so the server gets the committed bytes even
when the working tree holds CRLF copies (``core.autocrlf=true``); binary files
pass through as-is.

The API keys the ETLs read do not travel as a file: ``.env`` holds the Unraid
credentials too. The variables in ``CONTAINER_ENV_KEYS`` that are set here are
written to an owner-only file on the server and handed to ``docker run
--env-file``; nothing else from the environment reaches the container.
"""

import io
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from dotenv import load_dotenv

# What travels to the server. The container only finds a helper if its file is
# on this list — the orchestrator skips a missing post-cycle script without an
# error, and the dashboard drops a feature whose data file is absent — so
# Tests/unit/test_deploy.py checks it against the runtime wiring. Nothing the
# container cannot run travels: Tests/ needs the dev group, which the image
# does not install (T-317).
INCLUDE_PATHS = [
    "src",
    "deployment",
    "config",
    "pyproject.toml",
    "uv.lock",
    "run_all_etl.sh",
    "run_watchtower_dashboard.py",
    "run_all_etl_orchestrator.py",
    "run_backup.py",  # the backup the orchestrator runs after each cycle (T-106)
    "README.md",  # readme = "README.md" is required to build the project
    "GEMINI.md",
    "changelog.json",  # the dashboard's 🆕 Novedades modal reads it at layout time
]
# Never shipped, whatever folder they sit in (T-350): bytecode and tool caches,
# git's own folder and an IDE's, a folder of secrets, and an environment file
# (``_is_environment_file``) — ``.env`` holds the Unraid credentials too. What
# else git ignores under the shipped paths is left out by ``git_ignored_paths``.
# ``.dockerignore`` repeats these rules for a build from the checkout.
EXCLUDED_DIR_NAMES = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".venv", ".git", ".idea", ".vscode", "secrets"})
EXCLUDED_SUFFIXES = (".pyc", ".pyo")

REMOTE_DIR = "/tmp/watchtower_deploy"
TAR_FILENAME = "watchtower_src.tar.gz"
DOCKER_IMAGE = "watchtower"
LATEST_TAG = "latest"
PREVIOUS_TAG = "previous"
# Host port (Unraid) -> Container port (Dash app)
HOST_PORT = "7777"
CONTAINER_PORT = "7780"
API_PORT = 45714
DATA_VOLUME = "/mnt/user/appdata/watchtower/data"
LOGS_VOLUME = "/mnt/user/appdata/watchtower/logs"
# The backup archives ``run_backup.py`` makes after a cycle. Next to the other
# two, so a deploy never removes them and they never land in the container's
# own layer. Same disk as the data: a copy against mistakes, not an off-site one.
BACKUP_VOLUME = "/mnt/user/appdata/watchtower/backups"
HEALTH_TIMEOUT_SECONDS = 240
HEALTH_POLL_SECONDS = 5
# "none" means the image has no HEALTHCHECK; the Dockerfile is tested to declare one.
HEALTH_QUERY = f"docker inspect {DOCKER_IMAGE} --format '{{{{if .State.Health}}}}{{{{.State.Health.Status}}}}{{{{else}}}}none{{{{end}}}}'"
# Variables allowed to travel from this machine's environment / ``.env`` into
# the container — an allowlist on purpose, because the same ``.env`` holds the
# Unraid credentials, which must never reach the container. These are the keys
# the ETL cycle reads: directly from the environment, or through
# pydantic-settings (``WATCHTOWER_<SECTION>__<FIELD>``). The last group holds
# no secrets, but the cycle reads them from the environment just the same.
# ``.env.example`` documents the same names, and Tests/unit/test_deploy.py
# checks both lists against what the code reads.
CONTAINER_ENV_KEYS = (
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "NVD_API_KEY",
    "REPLICATE_API_TOKEN",
    "ALPHAXIV_API_KEY",
    "API_ITAD_KEY",
    "FANATICAL_API_KEY",
    "GGDEALS_API_KEY",
    "IPT_USER_ID",
    "IPT_PASSKEY",
    "ABTORRENTS_RSS_URL",
    "WATCHTOWER_API__NEWS_API_KEY",
    "WATCHTOWER_API__STACKEXCHANGE_KEY",
    "OPENALEX_MAILTO",
    "OPENALEX_API_KEY",
    "REDDIT_CLIENT_ID",
    "REDDIT_CLIENT_SECRET",
    "REDDIT_USER_AGENT",
    "CROSSREF_MAILTO",
    "WATCHTOWER_ETL_INTERVAL",
)
# Where the forwarded variables live on the server: next to the ``data`` and
# ``logs`` volumes, outside the build context, readable by the owner only.
CONTAINER_ENV_VOLUME = "/mnt/user/appdata/watchtower/container.env"


@dataclass(frozen=True)
class DeploySettings:
    """Connection settings read from the environment."""

    server_ip: str
    username: str
    password: str | None
    browserless_endpoint: str


def load_settings() -> DeploySettings:
    """Read the ``UNRAID_*`` variables and ``BROWSERLESS_ENDPOINT`` from the environment / ``.env``."""
    load_dotenv()
    server_ip = os.getenv("UNRAID_HOST")
    if not server_ip:
        print("Error: UNRAID_HOST must be set in .env file")
        sys.exit(1)

    # Remote browserless / Chromium endpoint for the Playwright ETLs (LiveBench,
    # BridgeBench...). Read from .env so the LAN address isn't baked into the
    # repo; falls back to the Unraid host on browserless' standard port.
    browserless_endpoint = os.getenv("BROWSERLESS_ENDPOINT") or f"ws://{server_ip}:3000"
    return DeploySettings(
        server_ip=server_ip,
        username=os.getenv("UNRAID_USER", "root"),
        password=os.getenv("UNRAID_PASSWORD"),
        browserless_endpoint=browserless_endpoint,
    )


def normalize_for_archive(data: bytes) -> bytes:
    """Normalize text to LF line endings, leaving binary data untouched.

    A NUL byte marks the content as binary (git's heuristic), and then nothing
    is rewritten. Text files are collapsed from CRLF to LF so the archive is
    byte-identical to the commit even when the working tree was checked out
    with ``core.autocrlf=true``.
    """
    if b"\x00" in data:
        return data
    return data.replace(b"\r\n", b"\n")


def _is_environment_file(name: str) -> bool:
    """``.env``, ``.env.<something>`` or ``<something>.env``: the names credentials are kept under.

    The template goes with them (``.env.example``): nothing in the container reads it.
    """
    return name.endswith(".env") or name.startswith(".env.")


def git_ignored_paths(root: str, include_paths: list[str]) -> frozenset[str]:
    """Paths under ``include_paths`` that git ignores in ``root``, named as git names them (forward slashes).

    An ignored folder is one entry (``src/etl/x/data``), so the archive skips
    it before walking it. Empty when git does not answer — no git, or no
    repository at ``root`` — and then only the names the filter always drops
    keep things out.
    """
    # git of this root, whatever repository the shell that runs the deploy points at
    environment = {name: value for name, value in os.environ.items() if name not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    try:
        done = subprocess.run(
            ["git", "-C", os.path.abspath(root), "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory", "--", *include_paths],
            capture_output=True,
            env=environment,
            check=False,
        )
    except OSError as error:
        print(f"  Warning: git did not answer ({error.strerror or error}): only the names the archive always drops are left out.")
        return frozenset()
    if done.returncode:
        print(f"  Warning: git did not list the ignored paths ({done.stderr.decode('utf-8', 'replace').strip().splitlines()[-1]}): only the names the archive always drops are left out.")
        return frozenset()
    return frozenset(name[:-1] if name.endswith("/") else name for name in done.stdout.decode("utf-8", "surrogateescape").split("\0") if name)


def archive_filter(info: tarfile.TarInfo, ignored: frozenset[str] = frozenset()) -> tarfile.TarInfo | None:
    """Drop from the deploy archive what must not travel: caches, bytecode, environment files and the paths git ignores."""
    parts = info.name.replace("\\", "/").split("/")
    if set(parts) & EXCLUDED_DIR_NAMES or _is_environment_file(parts[-1]) or info.name in ignored:
        return None
    return None if info.name.endswith(EXCLUDED_SUFFIXES) else info


def create_archive(output_filename: str, root: str = ".", include_paths: list[str] | None = None) -> None:
    """Write the deploy archive of ``include_paths`` (default: ``INCLUDE_PATHS``) under ``root``."""
    paths = include_paths if include_paths is not None else INCLUDE_PATHS
    print(f"[{datetime.now()}] Creating source archive: {output_filename}")
    ignored = git_ignored_paths(root, paths)
    with tarfile.open(output_filename, "w:gz") as tar:
        for path in paths:
            full_path = os.path.join(root, path)
            if not os.path.exists(full_path):
                print(f"  Warning: {path} not found.")
                continue
            print(f"  Adding {path}...")
            _add_path(tar, full_path, path, ignored)


def _add_path(tar: tarfile.TarFile, full_path: str, arcname: str, ignored: frozenset[str] = frozenset()) -> None:
    """Add one entry (and, for directories, its children) exactly like ``TarFile.add``.

    The only differences are the payload of regular files, which goes through
    ``normalize_for_archive``, and what ``archive_filter`` drops; metadata,
    symlink and hardlink handling and the sorted recursion order stay
    tarfile's own.
    """
    tarinfo = archive_filter(tar.gettarinfo(full_path, arcname), ignored)
    if tarinfo is None:
        return  # unsupported type or excluded; a dropped directory skips its subtree too
    if tarinfo.isreg():
        with open(full_path, "rb") as source:
            data = normalize_for_archive(source.read())
        tarinfo.size = len(data)
        tar.addfile(tarinfo, io.BytesIO(data))
    else:
        tar.addfile(tarinfo)
    if tarinfo.isdir():
        for child in sorted(os.listdir(full_path)):
            _add_path(tar, os.path.join(full_path, child), os.path.join(arcname, child), ignored)


def collect_container_env() -> dict[str, str]:
    """Return the allowlisted variables that are set, as name -> value.

    Call it after ``load_settings()``: that is what reads ``.env`` into the
    environment. Blank values are skipped — an empty key is no key.
    """
    forwarded: dict[str, str] = {}
    for name in CONTAINER_ENV_KEYS:
        value = (os.getenv(name) or "").strip()
        if value:
            forwarded[name] = value
    return forwarded


def write_env_file(variables: dict[str, str]) -> str:
    """Write ``variables`` to a private temporary file in the format ``docker run --env-file`` reads.

    That format is one ``NAME=value`` per line with the value taken verbatim:
    no quotes, no escapes, and no way to carry a line break. A value with one
    is refused here, before anything on the server is touched.
    """
    for name, value in variables.items():
        if "\n" in value or "\r" in value:
            raise ValueError(f"{name} contains a line break: docker --env-file cannot carry it")
    # mkstemp creates the file owner-only, so the values are never on disk with
    # wider permissions.
    descriptor, path = tempfile.mkstemp(prefix="watchtower_container_", suffix=".env")
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as target:
        target.write("".join(f"{name}={value}\n" for name, value in variables.items()))
    return path


def upload_env_file(ssh: Any, variables: dict[str, str]) -> None:
    """Put the forwarded variables on the server, readable by the owner only."""
    local_path = write_env_file(variables)
    env_dir = CONTAINER_ENV_VOLUME.rsplit("/", 1)[0]
    try:
        # Created under umask 077, so the values never exist on the server with
        # wider permissions, not even between the upload and a chmod.
        created = remote(ssh, f"umask 077 && mkdir -p {env_dir} && touch {CONTAINER_ENV_VOLUME} && chmod 600 {CONTAINER_ENV_VOLUME}")[0] == 0
        if not created:
            raise RuntimeError(f"could not create {CONTAINER_ENV_VOLUME} on the server")
        sftp = ssh.open_sftp()
        sftp.put(local_path, CONTAINER_ENV_VOLUME)
        sftp.close()
    finally:
        os.remove(local_path)


def docker_run_command(image: str, browserless_endpoint: str, env_file: str | None = None) -> str:
    """``docker run`` for the given image tag: both published ports, the ``data``, ``logs`` and ``backups`` volumes, ``TZ`` and, with ``env_file``, the forwarded variables."""
    forwarded = f"--env-file {env_file} " if env_file else ""
    return (
        f"docker run -d --name {DOCKER_IMAGE} --restart unless-stopped "
        f"{forwarded}"
        f"-p {HOST_PORT}:{CONTAINER_PORT} -p {API_PORT}:{API_PORT} "
        f"-v {DATA_VOLUME}:/app/data -v {LOGS_VOLUME}:/app/logs -v {BACKUP_VOLUME}:/app/backups "
        f"-e TZ=Europe/Madrid -e BROWSERLESS_ENDPOINT={browserless_endpoint} {image}"
    )


def build_command() -> str:
    """Stage the archive, tag the running image as rollback and build the new one.

    Joined with ``&&``: the first failure ends it there, so no later step can
    mask it. The best-effort tag is braced for the same reason — a bare
    ``|| true`` would also swallow every failure before it.

    ``--pull`` re-resolves every base image on its registry at build time, so a
    rebuilt ``python:3.11-slim`` or ``uv`` image reaches production with the next
    deploy instead of staying cached on the server for as long as it exists.

    Nothing seeds the data volume: the archive carries no ``data/`` (it is
    gitignored and historical), and the volume is created empty, as the backups
    folder next to it is (T-317).
    """
    return " && ".join(
        [
            f"rm -rf {REMOTE_DIR}",
            f"mkdir -p {REMOTE_DIR}",
            f"tar -xzf /tmp/{TAR_FILENAME} -C {REMOTE_DIR}",
            # Both volumes exist before the first container mounts them, created empty: nothing seeds them.
            f"mkdir -p {DATA_VOLUME} {BACKUP_VOLUME}",
            f"cd {REMOTE_DIR}",
            f"{{ docker tag {DOCKER_IMAGE}:{LATEST_TAG} {DOCKER_IMAGE}:{PREVIOUS_TAG} || true; }}",
            f"docker build --pull -t {DOCKER_IMAGE} -f deployment/Dockerfile .",
        ]
    )


def swap_command(image: str, browserless_endpoint: str, env_file: str | None = None) -> str:
    """Replace the container with ``image``; the exit status is ``docker run``'s.

    The removal is best-effort (a clean host has nothing to remove), so it is
    braced: it must neither skip nor mask the ``docker run`` after it.
    """
    return f"{{ docker rm -f {DOCKER_IMAGE} || true; }} && {docker_run_command(image, browserless_endpoint, env_file)}"


def wait_until_healthy(
    probe: Callable[[], str],
    timeout: float | None = None,
    poll: float | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Poll the container health until it settles or ``timeout`` passes; return the last status seen."""
    deadline = clock() + (HEALTH_TIMEOUT_SECONDS if timeout is None else timeout)
    while True:
        status = probe()
        if status != "starting":
            return status
        if clock() >= deadline:
            return status
        sleep(HEALTH_POLL_SECONDS if poll is None else poll)


def connect(settings: DeploySettings) -> Any:
    """Open the SSH session (password, or the default key when no password is set)."""
    import paramiko  # deploy-time dependency: uv run --with paramiko

    print(f"[{datetime.now()}] Connecting to {settings.server_ip}...")
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    connect_kwargs: dict[str, Any] = {"username": settings.username, "timeout": 30}
    if settings.password:
        connect_kwargs["password"] = settings.password
    else:
        connect_kwargs["key_filename"] = os.path.expanduser("~/.ssh/id_ed25519")
    ssh.connect(settings.server_ip, **connect_kwargs)
    # The remote build runs for minutes; keep the channel alive through NAT timeouts.
    transport = ssh.get_transport()
    if transport is not None:
        transport.set_keepalive(30)
    return ssh


def remote(ssh: Any, command: str) -> tuple[int, str]:
    """Run ``command`` on the server, streaming its output as it arrives."""
    channel = ssh.get_transport().open_session()
    channel.set_combine_stderr(True)  # errors arrive interleaved with output, as they happened
    channel.exec_command(command)
    lines: list[str] = []
    # The channel itself has no readline(); its file object has.
    with channel.makefile("rb") as output:
        for line in output:
            lines.append(line.decode(errors="replace"))
            print(lines[-1].rstrip())
    return channel.recv_exit_status(), "".join(lines)


def print_diagnostics(ssh: Any) -> None:
    """Show the state of the container before giving up."""
    for label, command in (
        ("container", f"docker ps -a --filter name={DOCKER_IMAGE} --format '{{{{.Names}}}} | {{{{.Image}}}} | {{{{.Status}}}}'"),
        ("supervisor", f"docker exec {DOCKER_IMAGE} supervisorctl status"),
        ("logs", f"docker logs --tail 40 {DOCKER_IMAGE}"),
    ):
        _code, output = remote(ssh, f"{command} 2>&1 || true")
        print(f"--- {label} ---\n{output.rstrip()}")


def restore_previous(ssh: Any, browserless_endpoint: str, had_previous: bool, env_file: str | None = None) -> bool:
    """Put ``watchtower:previous`` back behind the container after a swap that did not get healthy."""
    if not had_previous:
        print("No previous image to roll back to.")
        return False
    previous = f"{DOCKER_IMAGE}:{PREVIOUS_TAG}"
    print(f"[{datetime.now()}] Rolling back to {previous}...")
    rolled_back = remote(ssh, swap_command(previous, browserless_endpoint, env_file))[0] == 0
    if not rolled_back and env_file:
        # The forwarded variables are the optional part of that command line.
        # If they are what docker refused, the rollback must not fail with
        # them: a container without API keys beats no container.
        print(f"[{datetime.now()}] Retrying the rollback without the forwarded variables...")
        rolled_back = remote(ssh, swap_command(previous, browserless_endpoint))[0] == 0
    print(f"[{datetime.now()}] Rollback {'done' if rolled_back else 'FAILED — start the container by hand'}.")
    return rolled_back


def deploy() -> int:
    """Archive, upload, build and swap the container; exit code 0 only when it is healthy."""
    settings = load_settings()
    container_env = collect_container_env()  # after load_settings(): that is what reads .env
    local_tar_path = os.path.join(os.environ.get("TEMP", "/tmp"), TAR_FILENAME)
    ssh = None
    try:
        create_archive(local_tar_path)
        ssh = connect(settings)
        had_previous = remote(ssh, f"docker image inspect {DOCKER_IMAGE}:{LATEST_TAG} --format ok")[0] == 0

        # The file on the server mirrors what this deploy forwards: written
        # when variables are set, removed when none is, so a key that was
        # rotated or dropped here does not linger there.
        env_file: str | None = None
        if container_env:
            print(f"[{datetime.now()}] Forwarding {len(container_env)} variable(s) to the container: {', '.join(container_env)}")
            upload_env_file(ssh, container_env)
            env_file = CONTAINER_ENV_VOLUME
        else:
            remote(ssh, f"rm -f {CONTAINER_ENV_VOLUME}")

        print(f"[{datetime.now()}] Uploading archive...")
        sftp = ssh.open_sftp()
        sftp.put(local_tar_path, f"/tmp/{TAR_FILENAME}")
        sftp.close()

        print(f"[{datetime.now()}] Building image...")
        if remote(ssh, build_command())[0] != 0:
            print(f"[{datetime.now()}] Build FAILED — the running container was not touched.")
            print_diagnostics(ssh)
            return 1

        print(f"[{datetime.now()}] Swapping container...")
        swapped = remote(ssh, swap_command(DOCKER_IMAGE, settings.browserless_endpoint, env_file))[0] == 0
        status = wait_until_healthy(lambda: remote(ssh, HEALTH_QUERY)[1].strip()) if swapped else "not running"

        if swapped and status == "healthy":
            print(f"[{datetime.now()}] Deployment Successful! Container is {status}.")
            return 0

        print(f"[{datetime.now()}] Deployment FAILED (health={status}).")
        print_diagnostics(ssh)
        restore_previous(ssh, settings.browserless_endpoint, had_previous, env_file)
        return 1
    except Exception as e:
        print(f"Error: {e}")
        return 1
    finally:
        if ssh is not None:
            try:
                remote(ssh, f"rm -rf {REMOTE_DIR} /tmp/{TAR_FILENAME}")
            except Exception as e:  # cleanup must never mask the deploy result
                print(f"Warning: could not clean the remote staging dir: {e}")
            ssh.close()
        if os.path.exists(local_tar_path):
            os.remove(local_tar_path)


if __name__ == "__main__":
    sys.exit(deploy())
