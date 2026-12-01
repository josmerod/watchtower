"""Rehearse a Watchtower deploy without touching the running container.

Builds the same archive ``deployment/deploy.py`` ships, uploads it together
with ``rehearse_remote.sh`` and runs that script on the server. The script
builds the image under the tag ``watchtower:candidate``, boots only the API of
that image in a throwaway container on a temporary port (production data
read-only, no logs volume), checks ``/health`` and the main routes and reports
what the image contains; a second throwaway container with an empty data
directory then imports every module of ``src``, proves the image's own Chromium
runs and runs three real ETLs. The running ``watchtower`` container and the
``latest`` / ``previous`` tags are never touched. Whatever the server prints
reaches the terminal with every IPv4 address rewritten to ``<ip>``.

Run from the repository root, like ``deploy.py``::

    uv run --with paramiko python deployment/rehearse.py

Whatever it prints, on stdout and stderr, already has every IPv4 address
rewritten to ``<ip>``. To keep a log, pipe it through the same rewriting::

    uv run --with paramiko python deployment/rehearse.py 2>&1 | sed -E 's/[0-9]{1,3}(\\.[0-9]{1,3}){3}/<ip>/g' | tee rehearsal.log

Exit code: the remote script's (through a pipe: ``${PIPESTATUS[0]}``). Its last
line is ``REHEARSAL OK`` or ``REHEARSAL FAILED: <reason; reason>``.
"""

import os
import re
import shlex
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
# `deployment/` is a plain directory at the repo root, not an installed package.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from deployment import deploy

SCRIPT_PATH = Path(__file__).resolve().parent / "rehearse_remote.sh"
IMAGE_TAG = "watchtower:candidate"  # the tag the script must build under, and the only one it may touch
PRODUCTION_TAGS = ("watchtower:latest", "watchtower:previous")
REMOTE_TARBALL = "/tmp/watchtower_rehearse_src.tar.gz"
REMOTE_SCRIPT = "/tmp/watchtower_rehearse_remote.sh"
_IPV4 = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,3}){3}")


def mask(text: str) -> str:
    """Rewrite every IPv4 address to ``<ip>``: what the server prints must not name its network."""
    return _IPV4.sub("<ip>", text)


class MaskedStream:
    """A stdout that masks every line written through it (``deploy.remote`` prints as it streams)."""

    def __init__(self, stream: Any):
        self._stream = stream

    def write(self, text: str) -> int:
        """Write ``text`` with its addresses masked; return what the stream reports."""
        self._stream.write(mask(text))
        return len(text)

    def flush(self) -> None:
        """Flush the wrapped stream."""
        self._stream.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def read_remote_script(path: Path | None = None) -> str:
    """The server script as it must travel: LF line endings, whatever the checkout holds.

    Args:
        path: the script to read; ``SCRIPT_PATH`` next to this module when not given.

    Raises:
        SystemExit: a carriage return survives the normalisation (bash on the server would choke), or the
            script does not build under ``watchtower:candidate`` or names a production tag.
    """
    path = SCRIPT_PATH if path is None else path
    with open(path, encoding="utf-8", newline="") as handle:
        text = handle.read().replace("\r\n", "\n")
    if "\r" in text:
        raise SystemExit(f"{path.name} keeps a stray carriage return: bash on the server would choke")
    if f"IMAGE={IMAGE_TAG}\n" not in text or any(tag in text for tag in PRODUCTION_TAGS):
        raise SystemExit(f"{path.name} must build under {IMAGE_TAG} and never name {', '.join(PRODUCTION_TAGS)}")
    return text


def remote_command() -> str:
    """The command that runs the rehearsal: the data volume for the read-only mount and the archive."""
    return f"bash {shlex.quote(REMOTE_SCRIPT)} {shlex.quote(deploy.DATA_VOLUME)} {shlex.quote(REMOTE_TARBALL)}"


def upload(ssh: Any, local_tar_path: str, remote_script: str) -> None:
    """Put the archive and the LF script on the server."""
    print(f"[{datetime.now()}] Uploading archive and {Path(SCRIPT_PATH).name}...")
    sftp = ssh.open_sftp()
    try:
        sftp.put(local_tar_path, REMOTE_TARBALL)
        with sftp.open(REMOTE_SCRIPT, "wb") as handle:
            handle.write(remote_script.encode("utf-8"))
    finally:
        sftp.close()


def main() -> int:
    """Archive, upload, run the rehearsal on the server and return its exit code.

    The SSH session and the local archive (in the temp directory, as ``deploy.py`` keeps it) are cleaned
    up on every exit; the server script removes its own containers and staging files.
    """
    remote_script = read_remote_script()  # before anything is built or sent
    local_tar_path = os.path.join(os.environ.get("TEMP", "/tmp"), deploy.TAR_FILENAME)
    ssh = None
    stdout, stderr = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = MaskedStream(stdout), MaskedStream(stderr)  # from here on nothing is printed unmasked
    try:
        settings = deploy.load_settings()
        deploy.create_archive(local_tar_path)
        ssh = deploy.connect(settings)
        upload(ssh, local_tar_path, remote_script)
        code, _ = deploy.remote(ssh, remote_command())
        try:
            deploy.remote(ssh, f"rm -f {REMOTE_SCRIPT} {REMOTE_TARBALL}")  # the staging tree is the script's own cleanup
        except Exception:  # best effort: the verdict above is what matters
            pass
        return code
    except Exception as error:  # a command-line tool: the operator gets one line, not a traceback
        print(f"Error: {type(error).__name__}: {error}")
        return 1
    finally:
        sys.stdout, sys.stderr = stdout, stderr
        if ssh is not None:
            ssh.close()
        if os.path.exists(local_tar_path):
            os.remove(local_tar_path)


if __name__ == "__main__":
    sys.exit(main())
