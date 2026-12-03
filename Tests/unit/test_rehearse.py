"""Hermetic tests for the deploy rehearsal: no network, no SSH, no ``.env``, no Docker.

``deployment/rehearse.py`` (the local side) runs against scripted fakes of
``deploy.load_settings``, ``deploy.connect``, ``deploy.remote`` and
``deploy.create_archive`` and a fake SFTP channel (a dict), so what is
uploaded, the command that runs, the exit code and the cleanup are asserted
exactly.

``deployment/rehearse_remote.sh`` (the server side) is executed by bash
against a fake ``docker``, a fake ``curl`` and a ``sleep`` that returns at
once, so its control flow, its verdict line and its cleanup are real shell,
not a reading of the text. The fake ``docker`` reads the heredoc programs the
real one would run in the container and answers with the exit code the test
assigns to each, by a marker in the program's text.
"""

import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
# `deployment/` is a plain directory at the repo root, not an installed package.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from deployment import deploy, rehearse

# 192.0.2.0/24 is the documentation range (RFC 5737): a public repo names no real host.
SETTINGS = deploy.DeploySettings(server_ip="192.0.2.10", username="root", password=None, browserless_endpoint="ws://192.0.2.10:3000")
SCRIPT = Path(rehearse.SCRIPT_PATH).read_text(encoding="utf-8")  # universal newlines: what the file means, not its bytes
CLEANUP = "docker rm -f watchtower-candidate watchtower-candidate-etl"

FAKE_DOCKER = """#!/usr/bin/env bash
# Record every invocation; answer as the candidate image would, fail where the test asks.
echo "docker $*" >> "$CALLS_LOG"
case "$1" in
    build) [ "${FAILS:-}" != build ] ;;
    run) [ "${FAILS:-}" != run ] && echo 0123456789ab ;;
    images) echo "watchtower:candidate   1.4GB" ;;
    history) printf '1.4GB\\tRUN /bin/sh -c uv sync\\n300MB\\tCOPY . . # buildkit\\n' ;;
    logs) echo "uvicorn started; fake log line" ;;
    exec)
        stdin=""
        case " $* " in *" -i "*) stdin=$(cat) ;; esac  # the program the real container would run
        code=0
        case "$stdin" in
            *"import gate:"*) code=${GATE_EXIT:-0} ;;
            *"ok: chromium"*) code=${CHROMIUM_EXIT:-0} ;;
            *"from nltk import pathsec"*) code=${NLTK_EXIT:-0} ;;
            *"baked gate:"*) code=${NLTK_DATA_EXIT:-0} ;;
            *"runtime closure gate:"*)
                # The candidate holds the closure; DEV_IN_IMAGE puts two dev tools in it, CLOSURE_EXIT breaks the gate itself.
                if [ "${DEV_IN_IMAGE:-0}" = 1 ]; then
                    echo "installed 4 distributions; the runtime closure of uv.lock has 2"
                    echo "outside the runtime closure: pytest, ruff"
                    code=1
                else
                    echo "installed 2 distributions; the runtime closure of uv.lock has 2"
                    code=${CLOSURE_EXIT:-0}
                fi ;;
        esac
        case "$*" in *"python src/etl/"*) code=${ETL_EXIT:-0} ;; esac
        case "$*" in
            *"uv pip list --format freeze"*) printf 'playwright==1.58.0\\nfastapi==0.115.0\\n' ;;
            *"ls -d /app/Tests"*) [ "${CARRIES:-0}" = 1 ] && echo /app/Tests ;;
        esac
        exit "$code" ;;
esac
"""

FAKE_CURL = """#!/usr/bin/env bash
echo "curl $*" >> "$CALLS_LOG"
case " $* " in
    *" -w "*) printf '%s' "${ROUTE_STATUS:-200}" ;;  # a route check: the HTTP status
    *) [ "${HEALTHY:-1}" = 1 ] ;;                    # a /health probe
esac
"""


# ---------------------------------------------------------------------------
# The local side: deployment/rehearse.py
# ---------------------------------------------------------------------------


class FakeSFTP:
    """The SFTP channel as a dict: what was put or written, by remote path."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.closed = False

    def put(self, local_path: str, remote_path: str) -> None:
        self.files[remote_path] = Path(local_path).read_bytes()

    def open(self, remote_path: str, mode: str):
        assert mode == "wb", "the script must be written in binary mode: no newline translation"
        return _FakeFile(self.files, remote_path)

    def close(self) -> None:
        self.closed = True


class _FakeFile:
    def __init__(self, files: dict[str, bytes], path: str):
        self._files = files
        self._path = path

    def __enter__(self) -> "_FakeFile":
        return self

    def write(self, data: bytes) -> None:
        self._files[self._path] = data

    def __exit__(self, *_exc: object) -> bool:
        return False


class FakeServer:
    """Stands in for the SSH session and ``deploy.remote``: one scripted answer, every command recorded."""

    def __init__(self, answer: tuple[int, str] | Exception = (0, "REHEARSAL OK\n")):
        self.answer = answer
        self.commands: list[str] = []
        self.sftp = FakeSFTP()
        self.closed = False

    def connect(self, _settings: object) -> "FakeServer":
        print(f"[now] Connecting to {SETTINGS.server_ip}...")  # like deploy.connect()
        print(f"warning: no known host key for {SETTINGS.server_ip}", file=sys.stderr)  # a library's logging handler writes here
        return self

    def remote(self, _ssh: object, command: str) -> tuple[int, str]:
        self.commands.append(command)
        if not command.startswith("bash "):
            return 0, ""  # the rm -f after the rehearsal: a quiet command
        if isinstance(self.answer, Exception):
            raise self.answer
        code, output = self.answer
        print(output, end="")  # like the real remote(): streamed as it arrives
        return code, output

    def open_sftp(self) -> FakeSFTP:
        return self.sftp

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeServer:
    """Point every step of ``rehearse.main()`` at doubles; the archive is built under ``tmp_path``, never in the repo."""
    fake = FakeServer()
    monkeypatch.setenv("TEMP", str(tmp_path))  # where main() builds the archive, as deploy.deploy() does
    monkeypatch.setattr(deploy, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(deploy, "connect", fake.connect)
    monkeypatch.setattr(deploy, "remote", fake.remote)
    monkeypatch.setattr(deploy, "create_archive", lambda path, **_kwargs: Path(path).write_bytes(b"fake archive"))
    return fake


def test_mask_rewrites_every_address_and_nothing_else():
    assert rehearse.mask("Connecting to 192.0.2.10...") == "Connecting to <ip>..."
    assert rehearse.mask("a 10.0.0.1 b 10.0.0.1") == "a <ip> b <ip>"
    assert rehearse.mask("version 1.2.3 and 3.11.5 stay") == "version 1.2.3 and 3.11.5 stay"
    assert rehearse.mask("<ip> already") == "<ip> already"


def test_main_builds_the_candidate_and_never_names_a_production_tag(server: FakeServer):
    stdout = sys.stdout

    assert rehearse.main() == 0

    sent_script = server.sftp.files[rehearse.REMOTE_SCRIPT].decode("utf-8")
    assert f"IMAGE={rehearse.IMAGE_TAG}\n" in sent_script
    assert "docker build --pull -t \"$IMAGE\"" in sent_script
    everything_sent = sent_script + "\n".join(server.commands) + server.sftp.files[rehearse.REMOTE_TARBALL].decode("utf-8")
    for tag in ("watchtower:latest", "watchtower:previous"):
        assert tag not in everything_sent
    assert sys.stdout is stdout  # the masking wrapper is removed again


def test_main_runs_the_script_with_the_data_volume_and_the_archive_then_removes_both(server: FakeServer):
    assert rehearse.main() == 0

    assert server.commands == [
        f"bash {rehearse.REMOTE_SCRIPT} {deploy.DATA_VOLUME} {rehearse.REMOTE_TARBALL}",
        f"rm -f {rehearse.REMOTE_SCRIPT} {rehearse.REMOTE_TARBALL}",
    ]


def test_the_script_travels_with_lf_endings_whatever_the_checkout_holds(server: FakeServer, tmp_path: Path):
    crlf_copy = tmp_path / "rehearse_remote.sh"
    crlf_copy.write_bytes(SCRIPT.replace("\n", "\r\n").encode("utf-8"))  # a checkout with core.autocrlf=true

    assert rehearse.read_remote_script(crlf_copy) == SCRIPT
    assert rehearse.main() == 0
    assert b"\r" not in server.sftp.files[rehearse.REMOTE_SCRIPT]
    assert server.sftp.files[rehearse.REMOTE_SCRIPT] == SCRIPT.encode("utf-8")


def test_a_stray_carriage_return_or_a_production_tag_refuses_the_run_before_anything_is_built_or_sent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    def refusing(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("nothing may be built or sent once the script is refused")

    monkeypatch.setattr(deploy, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(deploy, "create_archive", refusing)
    monkeypatch.setattr(deploy, "connect", refusing)
    bad = tmp_path / "bad.sh"
    monkeypatch.setattr(rehearse, "SCRIPT_PATH", bad)

    bad.write_bytes(SCRIPT.replace("STAGE=", "\rSTAGE=", 1).encode("utf-8"))  # a lone carriage return: not a line ending
    with pytest.raises(SystemExit, match="carriage return"):
        rehearse.main()

    bad.write_text(SCRIPT.replace(f"IMAGE={rehearse.IMAGE_TAG}", "IMAGE=watchtower:latest"), encoding="utf-8", newline="\n")
    with pytest.raises(SystemExit, match="watchtower:candidate"):
        rehearse.main()


def test_main_returns_the_remote_exit_code_and_cleans_up(server: FakeServer, tmp_path: Path):
    server.answer = (3, "REHEARSAL FAILED: route /api/v1/news answered 500\n")
    stdout = sys.stdout

    assert rehearse.main() == 3

    assert not (tmp_path / deploy.TAR_FILENAME).exists()  # the local archive
    assert not (Path.cwd() / deploy.TAR_FILENAME).exists()  # never in the checkout
    assert server.closed and server.sftp.closed
    assert sys.stdout is stdout


def test_a_dropped_session_removes_the_local_archive_and_closes_everything(server: FakeServer, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    server.answer = OSError("Socket is closed")
    stdout = sys.stdout

    assert rehearse.main() == 1

    assert "Error: OSError: Socket is closed" in capsys.readouterr().out
    assert not (tmp_path / deploy.TAR_FILENAME).exists()
    assert server.closed and server.sftp.closed
    assert sys.stdout is stdout
    assert len(server.commands) == 1  # nothing more is sent down a dead session


def test_what_the_run_prints_is_masked(server: FakeServer, capsys: pytest.CaptureFixture[str]):
    server.answer = (0, "routed from 10.1.2.3 via 172.16.0.1\nREHEARSAL OK\n")
    stdout, stderr = sys.stdout, sys.stderr

    assert rehearse.main() == 0

    captured = capsys.readouterr()
    assert "Connecting to <ip>..." in captured.out  # deploy.connect() prints the host before anything is streamed
    assert "routed from <ip> via <ip>" in captured.out
    assert "no known host key for <ip>" in captured.err  # stderr is wrapped as well
    for address in ("192.0.2.10", "10.1.2.3", "172.16.0.1"):
        assert address not in captured.out and address not in captured.err
    assert captured.out.count("<ip>") == 3
    assert sys.stdout is stdout and sys.stderr is stderr


def test_an_error_message_is_masked_too(server: FakeServer, capsys: pytest.CaptureFixture[str]):
    server.answer = OSError("Unable to connect to port 22 on 10.1.2.3")

    assert rehearse.main() == 1

    assert "Error: OSError: Unable to connect to port 22 on <ip>" in capsys.readouterr().out


def test_the_script_mounts_the_data_volume_read_only_and_no_logs_volume():
    mounts = re.findall(r'-v "[^"]+"', SCRIPT)
    assert mounts == ['-v "$DATA_VOLUME:/app/data:ro"', '-v "$ETL_DATA:/app/data"']  # production data read-only; the ETL container gets an empty directory
    assert "/app/logs" not in SCRIPT
    assert deploy.LOGS_VOLUME not in SCRIPT and deploy.BACKUP_VOLUME not in SCRIPT


# ---------------------------------------------------------------------------
# The server side: deployment/rehearse_remote.sh under bash, with a fake docker
# ---------------------------------------------------------------------------


def _bash() -> str | None:
    if os.name != "nt":
        return shutil.which("bash")
    git_bash = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Git" / "bin" / "bash.exe"
    return str(git_bash) if git_bash.is_file() else None


def _sandbox_path(path: Path) -> str:
    """A path as the sandbox's tools take it: GNU tar reads ``C:/x`` as the remote archive ``C``:/x."""
    posix = path.resolve().as_posix()
    return f"/{posix[0].lower()}{posix[2:]}" if os.name == "nt" else posix


WRAPPER = 'PATH="$1:$PATH"; exec bash "$2" "$3" "$4"'
# Git/bin/bash.exe puts /mingw64/bin and /usr/bin ahead of the PATH it is given (and sets MSYSTEM again)
# before it starts the real bash, so launched from Python the fakes of curl, sleep or tar would be
# shadowed by the real ones. The PATH is therefore set inside that bash, where it is left alone.


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the script and everything it started: a survivor would keep the output pipes open for ever."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)
    else:
        os.killpg(proc.pid, signal.SIGKILL)  # started in its own session: the pid is the group's


def _run_rehearsal(tmp_path: Path, **switches: str) -> tuple[int, str, list[str]]:
    """Run ``rehearse_remote.sh`` in bash with the fake ``docker``, ``curl`` and ``sleep``: (exit code, output, recorded calls)."""
    bash = _bash()
    if bash is None:
        pytest.skip("needs bash to execute the server script")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in (("docker", FAKE_DOCKER), ("curl", FAKE_CURL), ("sleep", "#!/usr/bin/env bash\n")):
        tool = bin_dir / name
        tool.write_text(text, encoding="utf-8", newline="\n")
        tool.chmod(0o755)
    calls_log = tmp_path / "calls.log"
    calls: list[str] = []
    # The archive the local side uploads: a real tar.gz with one member, unpacked by the real tar.
    payload = tmp_path / "payload" / "deployment" / "Dockerfile"
    payload.parent.mkdir(parents=True)
    payload.write_text("FROM scratch\n", encoding="utf-8")
    archive = tmp_path / "src.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(payload, arcname="deployment/Dockerfile")
    env = {**os.environ, "CALLS_LOG": calls_log.as_posix(), "STAGE_DIR": _sandbox_path(tmp_path / "stage"), **switches}
    script = _sandbox_path(Path(rehearse.SCRIPT_PATH))
    data_volume = _sandbox_path(tmp_path / "production-data")  # never created: the fake docker mounts nothing
    args = [bash, "-c", WRAPPER, "_", _sandbox_path(bin_dir), script, data_volume, _sandbox_path(archive)]
    proc = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=os.name != "nt")
    try:
        out, _err = proc.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)  # then read what was recorded before failing: a blocked sandbox must not block the suite
        proc.communicate(timeout=30)
        if calls_log.exists():
            calls = calls_log.read_text(encoding="utf-8").splitlines()
        pytest.fail(f"the server script did not finish in 120s; last recorded call: {calls[-1] if calls else '-'}")
    if calls_log.exists():
        calls = calls_log.read_text(encoding="utf-8").splitlines()
    return proc.returncode, out, calls


def test_server_script_all_green_ends_with_rehearsal_ok(tmp_path: Path):
    data_volume = _sandbox_path(tmp_path / "production-data")

    code, out, calls = _run_rehearsal(tmp_path)

    assert out.splitlines()[-1] == "REHEARSAL OK"
    assert code == 0
    assert "FAILED:" not in out
    builds = [call for call in calls if call.startswith("docker build")]
    assert builds == ["docker build --pull -t watchtower:candidate -f deployment/Dockerfile ."]
    runs = [call for call in calls if call.startswith("docker run")]
    # The candidate's port is bound on loopback only (T-314): it serves production data for the minutes of the rehearsal.
    assert runs == [
        f"docker run -d --name watchtower-candidate -p 127.0.0.1:45799:45714 -v {data_volume}:/app/data:ro --entrypoint uv watchtower:candidate run uvicorn src.api.main:app --host 0.0.0.0 --port 45714",
        f"docker run -d --name watchtower-candidate-etl -v {_sandbox_path(tmp_path / 'stage')}/data:/app/data --entrypoint sleep watchtower:candidate infinity",
    ]
    assert calls[-1] == CLEANUP  # the trap: both throwaway containers go, on every exit
    assert calls.count(CLEANUP) == 1
    # Nothing else the script runs changes a container or a tag.
    mutating = [call for call in calls if call.split()[1] in {"tag", "stop", "restart", "kill", "rename", "start"}]
    assert mutating == []
    removals = [call for call in calls if call.startswith("docker rm")]
    assert all("watchtower-candidate" in call for call in removals)
    assert "watchtower:latest" not in "\n".join(calls) and "watchtower:previous" not in "\n".join(calls)
    assert not (tmp_path / "stage").exists()  # and the staging tree is gone
    # The three ETLs run through uv, in the candidate, against the empty directory.
    etl_runs = [call for call in calls if "python src/etl/" in call]
    assert [call.split("python ")[1] for call in etl_runs] == ["src/etl/benchmarks/openrouter_models_etl.py", "src/etl/courses/udemy_spreadsheet_etl.py", "src/etl/benchmarks/livebench_etl.py"]
    assert all(call.startswith("docker exec -w /app watchtower-candidate-etl uv run python ") for call in etl_runs)
    assert "installed 2 distributions; the runtime closure of uv.lock has 2" in out  # the closure gate ran, on the candidate's own lock
    # The baked NLTK gate looks with HOME pointed at nothing: the data has to be where NLTK_DATA says (T-347).
    assert sum(call.startswith("docker exec -i -w /app -e HOME=/nonexistent ") for call in calls) == 1


def test_server_script_a_route_answering_500_fails_the_rehearsal(tmp_path: Path):
    code, out, calls = _run_rehearsal(tmp_path, ROUTE_STATUS="500")

    assert code == 1
    assert out.splitlines()[-1].startswith("REHEARSAL FAILED: route /health answered 500; route /api/v1/news answered 500; route /api/v1/sources answered 500")
    assert calls[-1] == CLEANUP


def test_server_script_an_unhealthy_api_fails_the_rehearsal_and_shows_its_logs(tmp_path: Path):
    code, out, calls = _run_rehearsal(tmp_path, HEALTHY="0")

    assert code == 1
    assert out.splitlines()[-1] == "REHEARSAL FAILED: the candidate API did not answer /health within 60s"
    assert "fake log line" in out
    assert calls.count("docker logs --tail 40 watchtower-candidate") == 1
    assert calls[-1] == CLEANUP


def test_server_script_a_failed_build_stops_before_any_container_runs(tmp_path: Path):
    code, out, calls = _run_rehearsal(tmp_path, FAILS="build")

    assert code == 1
    assert out.splitlines()[-1] == "REHEARSAL FAILED: the candidate image did not build (the running container was not touched)"
    assert [call for call in calls if call.startswith("docker run")] == []
    assert calls[-1] == CLEANUP  # the trap is armed before the build: nothing was started, and nothing is left


@pytest.mark.parametrize(
    ("switches", "reason"),
    [
        ({"GATE_EXIT": "1"}, "modules of src do not import in the candidate (see the lines above)"),
        ({"CHROMIUM_EXIT": "1"}, "the image's Chromium does not launch or render"),
        ({"NLTK_EXIT": "1"}, "nltk would refuse to download its data in this image (arxiv_etl fails at construction)"),
        ({"NLTK_DATA_EXIT": "1"}, "the image does not bake the NLTK data the arXiv ETL tokenizes with, or bakes it outside NLTK_DATA"),
        ({"DEV_IN_IMAGE": "1"}, "the image holds what the runtime closure of uv.lock does not give it: pytest, ruff"),  # the dev tools, named
        ({"CLOSURE_EXIT": "1"}, "the image holds what the runtime closure of uv.lock does not give it: see the lines above"),  # the gate itself broke
        ({"CARRIES": "1"}, "the image carries what the container cannot use: /app/Tests"),
        ({"ETL_EXIT": "1"}, "src/etl/benchmarks/openrouter_models_etl.py exited 1; src/etl/courses/udemy_spreadsheet_etl.py exited 1; src/etl/benchmarks/livebench_etl.py exited 1"),
    ],
    ids=["import-gate", "chromium", "nltk", "nltk-data", "dev-group", "gate-broken", "carries", "etl"],
)
def test_server_script_a_failing_gate_fails_the_rehearsal_and_still_cleans_up(tmp_path: Path, switches: dict[str, str], reason: str):
    code, out, calls = _run_rehearsal(tmp_path, **switches)

    assert code == 1
    assert f"FAILED: {reason}" in out  # said where it happens...
    assert out.splitlines()[-1] == f"REHEARSAL FAILED: {reason}"  # ...and once more as the verdict
    assert calls[-1] == CLEANUP
    assert not (tmp_path / "stage").exists()


# The baked NLTK gate itself: its program, taken out of the server script, against a fake nltk
# ------------------------------------------------------------------------------------------


BAKED_GATE = re.search(r"<<'PY'[^\n]*\n(# baked gate:.*?)\nPY\n", SCRIPT, re.S).group(1)
RESOURCES = ("corpora/stopwords", "tokenizers/punkt_tab", "taggers/averaged_perceptron_tagger_eng")
UNDER_NLTK_DATA = {resource: f"/usr/local/nltk_data/{resource}/" for resource in RESOURCES}


def _baked_gate(tmp_path: Path, found: dict[str, str], nltk_data: str | None = "/usr/local/nltk_data") -> tuple[int, str]:
    """Run the baked NLTK gate with an ``nltk`` whose ``data.find`` answers ``found`` (resource -> path) or nothing: exit code and output.

    ``nltk_data`` is what ``NLTK_DATA`` holds; ``None`` leaves it out. ``HOME`` is what the script passes on.
    """
    (tmp_path / "nltk.py").write_text(
        "import types\n"
        "\n"
        "__version__ = '0.0'\n"
        "found = " + repr(found) + "\n"
        "\n"
        "class _Pointer:\n"
        "    def __init__(self, path):\n"
        "        self.path = path\n"
        "\n"
        "def _find(resource):\n"
        "    if resource not in found:\n"
        "        raise LookupError(resource)\n"
        "    return _Pointer(found[resource])\n"
        "\n"
        "data = types.SimpleNamespace(find=_find)\n",
        encoding="utf-8",
    )
    environment = {**os.environ, "PYTHONPATH": str(tmp_path), "HOME": "/nonexistent"}
    if nltk_data is not None:
        environment["NLTK_DATA"] = nltk_data
    else:
        environment.pop("NLTK_DATA", None)
    done = subprocess.run([sys.executable, "-c", BAKED_GATE], env=environment, capture_output=True, text=True)
    return done.returncode, done.stdout + done.stderr


def test_the_baked_nltk_gate_passes_when_the_data_is_under_nltk_data(tmp_path: Path):
    """T-347: the three resources under the folder ``NLTK_DATA`` names."""
    assert _baked_gate(tmp_path, UNDER_NLTK_DATA) == (0, "ok: NLTK 0.0 data found by nltk.data.find with HOME=/nonexistent; missing: none; outside NLTK_DATA: none; NLTK_DATA=/usr/local/nltk_data\n")


def test_the_baked_nltk_gate_fails_on_data_baked_under_home(tmp_path: Path):
    """The defect of T-347: the data under ``/root/nltk_data``.

    In the image that lookup fails, because the script runs the gate with HOME
    pointed at nothing; and a lookup that still answers from outside
    ``NLTK_DATA`` fails the gate the same way.
    """
    under_home = {resource: path.replace("/usr/local", "/root") for resource, path in UNDER_NLTK_DATA.items()}

    code, out = _baked_gate(tmp_path, {})

    assert code == 1 and "missing: ['corpora/stopwords', 'tokenizers/punkt_tab', 'taggers/averaged_perceptron_tagger_eng']; outside NLTK_DATA: none" in out

    code, out = _baked_gate(tmp_path, under_home)

    assert code == 1 and "missing: none; outside NLTK_DATA: ['corpora/stopwords at /root/nltk_data/corpora/stopwords/', " in out

    code, out = _baked_gate(tmp_path, {**UNDER_NLTK_DATA, "tokenizers/punkt_tab": under_home["tokenizers/punkt_tab"]})  # one resource under HOME only

    assert code == 1 and "missing: none; outside NLTK_DATA: ['tokenizers/punkt_tab at /root/nltk_data/tokenizers/punkt_tab/']" in out


def test_the_baked_nltk_gate_fails_on_a_missing_resource_and_without_the_variable(tmp_path: Path):
    code, out = _baked_gate(tmp_path, {resource: path for resource, path in UNDER_NLTK_DATA.items() if resource != "tokenizers/punkt_tab"})
    assert code == 1 and "missing: ['tokenizers/punkt_tab']; outside NLTK_DATA: none" in out

    code, out = _baked_gate(tmp_path, UNDER_NLTK_DATA, nltk_data=None)  # an image that declares no NLTK_DATA cannot pass
    assert code == 1 and "KeyError: 'NLTK_DATA'" in out


# The closure gate itself: its program, taken out of the server script, against a small lock and fake distributions
# ---------------------------------------------------------------------------------------------------------


GATE = re.search(r"<<'PY'[^\n]*\n(# runtime closure gate:.*?)\nPY\n", SCRIPT, re.S).group(1)
LOCK = """
[[package]]
name = "watchtower"
version = "0"
dependencies = [
    { name = "filelock", specifier = ">=3.12" },
    { name = "carried" },
]

[package.metadata.requires-dev]
dev = [
    { name = "pre-commit", specifier = ">=3.0" },
]

[[package]]
name = "filelock"
version = "4.3.2"

[package.metadata.requires-dev]
dev = [
    { name = "pytest" },
]

[[package]]
name = "carried"
version = "1"
dependencies = [
    { name = "pyyaml" },
]

[[package]]
name = "pre-commit"
version = "4.0"
dependencies = [
    { name = "filelock" },
]

[[package]]
name = "pytest"
version = "9"
dependencies = [
    { name = "filelock" },
]

[[package]]
name = "pyyaml"
version = "6"
"""


def _run_gate(tmp_path: Path, installed: list[str]) -> tuple[int, str]:
    """Run the gate's own program on ``LOCK`` with ``installed`` as the distributions the candidate holds."""
    lock = tmp_path / "uv.lock"
    lock.write_text(LOCK, encoding="utf-8")
    for name in installed:
        metadata = tmp_path / "site" / f"{name}-1.0.dist-info"
        metadata.mkdir(parents=True)
        (metadata / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n", encoding="utf-8")
    # -S keeps the interpreter's own packages out: the fake ones arrive on PYTHONPATH, and nothing else is installed.
    env = {**os.environ, "PYTHONPATH": (tmp_path / "site").as_posix()}
    result = subprocess.run([sys.executable, "-S", "-X", "utf8", "-", lock.as_posix()], input=GATE, capture_output=True, text=True, env=env, encoding="utf-8", timeout=60, cwd=tmp_path)

    return result.returncode, result.stdout + result.stderr


def test_the_gate_accepts_the_runtime_closure_with_a_package_the_dev_group_also_brought(tmp_path: Path):
    """filelock reached the image through pre-commit until #82 declared it: in the runtime closure it is no residue."""
    code, out = _run_gate(tmp_path, ["watchtower", "filelock", "carried", "PyYAML"])  # the name as a dist-info spells it

    assert code == 0
    assert out == "installed 4 distributions; the runtime closure of uv.lock has 4\n"  # the project included


def test_the_gate_names_every_distribution_outside_the_closure(tmp_path: Path):
    code, out = _run_gate(tmp_path, ["watchtower", "filelock", "carried", "pytest", "pre-commit"])

    assert code == 1
    assert out.endswith("outside the runtime closure: pre-commit, pytest\n")


def test_the_gate_does_not_walk_the_extras_of_a_runtime_package(tmp_path: Path):
    """A dev group of a runtime package is not the runtime's: what it names stays outside the closure."""
    code, out = _run_gate(tmp_path, ["watchtower", "carried", "pytest"])

    assert code == 1
    assert out.endswith("outside the runtime closure: pytest\n")
