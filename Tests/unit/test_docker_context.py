"""The compose build ships what ``deployment/deploy.py`` ships, and nothing else.

No Docker runs here. ``docker-compose.yml`` is parsed as YAML and read against
the command lines ``deploy.py`` produces, and ``.dockerignore`` is evaluated by
a port of ``MatchesOrParentMatches`` (``moby/patternmatcher``), the function
Docker's context walker calls, written for the kinds of pattern the file uses.
Line endings are not compared: the archive normalises them to LF and a build
from a checkout cannot.
"""

import posixpath
import re
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
# `deployment/` is a plain directory at the repo root, not an installed package.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from deployment import deploy

COMPOSE = REPO_ROOT / "docker-compose.yml"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
SERVICE = "watchtower"
# Environment names docker run hands the container besides the ones the env file carries.
RUN_TIME_NAMES = {"TZ", "BROWSERLESS_ENDPOINT"}
# Read by the scheduler the container starts; any other name travels through .env, as with deploy.py.
CONTAINER_READS = {"WATCHTOWER_ETL_INTERVAL"}


# ---------------------------------------------------------------------------
# .dockerignore, the way Docker reads it
# ---------------------------------------------------------------------------


class DockerIgnore:
    """``moby/patternmatcher`` for the patterns ``.dockerignore`` uses: literals, ``*``, ``?`` and ``**``.

    A port of ``PatternMatcher.MatchesOrParentMatches``: a path is matched
    from the root of the context, each pattern is tried against the path and
    then against every ancestor directory, inclusion patterns apply while
    nothing is excluded and ``!`` patterns while something is, so the last
    matching line wins. Anything the port does not model fails loudly instead
    of guessing.
    """

    def __init__(self, text: str):
        self.patterns = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            negated = line.startswith("!")
            pattern = posixpath.normpath(line[1:] if negated else line)
            self.patterns.append((negated, self._regex(pattern)))

    @staticmethod
    def _regex(pattern: str) -> re.Pattern[str]:
        """The pattern as Go's ``compile`` builds it: ``*`` stops at a slash, ``**/`` covers any depth."""
        if re.search(r"[\[\]\\]", pattern):
            raise AssertionError(f"the port does not model this pattern: {pattern}")
        out = "^"
        index = 0
        while index < len(pattern):
            char = pattern[index]
            if char == "*":
                if pattern[index + 1 : index + 2] == "*":
                    index += 2
                    if pattern[index : index + 1] == "/":
                        index += 1
                    out += "(?:.*/)?" if index < len(pattern) else ".*"
                    continue
                out += "[^/]*"
            elif char == "?":
                out += "[^/]"
            elif char in ".$()|+^{}":
                out += "\\" + char
            else:
                out += char
            index += 1
        return re.compile(out + "$")

    def excluded(self, path: str) -> bool:
        """Whether the context walker drops ``path`` (slash-separated, relative to the context root)."""
        ancestors = []
        parts = path.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            ancestors.append("/".join(parts[:depth]))
        matched = False
        for negated, regex in self.patterns:
            if negated != matched:
                continue  # an inclusion pattern waits until nothing is excluded; a `!` pattern until something is
            hit = regex.match(path) or any(regex.match(ancestor) for ancestor in ancestors)
            if hit:
                matched = not negated
        return matched


def _dockerignore() -> DockerIgnore:
    return DockerIgnore(DOCKERIGNORE.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("patterns", "path", "excluded"),
    [
        # Rows of patternmatcher_test.go and of Docker's documentation, as the upstream tests expect them.
        (["**/__pycache__"], "src/__pycache__", True),
        (["**/__pycache__"], "src/etl/__pycache__/a.cpython-311.pyc", True),
        (["**/__pycache__"], "__pycache__", True),
        (["**/*.pyc"], "x.pyc", True),
        (["**/*.pyc"], "src/a/x.pyc", True),
        (["**/*.pyc"], "src/a/x.py", False),
        (["*.md"], "README.md", True),
        (["*.md"], "docs/README.md", False),  # a bare * covers one segment: patterns are anchored at the root
        (["*.md", "!README*.md", "README-secret.md"], "README.md", False),
        (["*.md", "!README*.md", "README-secret.md"], "README-other.md", False),
        (["*.md", "!README*.md", "README-secret.md"], "README-secret.md", True),
        (["**", "!dir/file", "dir/file"], "dir/file", True),  # the last matching pattern wins
        (["secrets/"], "secrets", True),  # a trailing slash names the directory
        (["secrets/"], "secrets/token.txt", True),  # and everything under it
        (["**/.env.*"], "src/.env.example", True),  # the template goes with the rest
        (["**/.env.*"], "src/.env.production", True),
        (["**/*.env"], "src/keys/prod.env", True),
        (["**/secrets"], "secrets/keys.json", True),  # without the slash: the ancestors are tried too
    ],
)
def test_the_port_follows_docker_rules(patterns: list[str], path: str, excluded: bool):
    """Guards the guard: the port agrees with the upstream tests and the documentation."""
    matcher = DockerIgnore("\n".join(patterns))
    assert matcher.excluded(path) is excluded


def _context_files(root: Path, matcher: DockerIgnore) -> set[str]:
    """The files Docker would send from ``root``: the tree walked, an excluded directory skipped whole."""
    kept: set[str] = set()
    visited = 0

    def walk(folder: Path, relative: str) -> None:
        nonlocal visited
        for child in sorted(folder.iterdir()):
            rel = f"{relative}/{child.name}" if relative else child.name
            if matcher.excluded(rel):
                continue  # what the walker does: SkipDir for a directory, nothing for a file
            visited += 1
            if child.is_dir():
                walk(child, rel)
            else:
                kept.add(rel)

    walk(root, "")
    tracked = _git("ls-files", "src", "deployment", "config").splitlines()
    assert visited > len(tracked), (visited, len(tracked))  # the walk really went into src: every tracked file under it, its folders on top
    return kept


def _archive_files(folder: Path) -> set[str]:
    """The files of the archive deploy.py builds from the checkout."""
    archive = folder / "watchtower_context.tar.gz"
    deploy.create_archive(str(archive), root=str(REPO_ROOT))
    with tarfile.open(archive) as tar:
        return {member.name for member in tar.getmembers() if member.isfile()}


def test_dockerignore_keeps_the_env_file_and_secrets_out():
    """A compose build from a checkout never bakes ``.env`` or ``secrets/`` into the image — nor an environment file, an IDE's folder or git's own under a shipped path."""
    matcher = _dockerignore()
    for path in (".env", "secrets", "secrets/keys.json", ".env.local", "config/.env", "deployment/.env.local", "src/keys/prod.env", "src/.env.example", "src/.vscode/settings.json", "src/.git/config"):
        assert matcher.excluded(path), path
    lines = [line.strip() for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()]
    assert ".env" in lines and "secrets/" in lines  # named, and not only left out by a star
    assert lines.index(".env") > max(i for i, line in enumerate(lines) if line.startswith("!")), "re-includes must not follow the explicit .env line"
    assert lines.index("secrets/") > max(i for i, line in enumerate(lines) if line.startswith("!")), "re-includes must not follow the explicit secrets line"


def test_dockerignore_drops_what_the_archive_drops_by_name():
    """Every name rule of ``archive_filter`` has its line here: the two filters are read side by side (T-350)."""
    lines = {line.strip() for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()}
    rules = [*(f"**/{name}" for name in deploy.EXCLUDED_DIR_NAMES), *(f"**/*{suffix}" for suffix in deploy.EXCLUDED_SUFFIXES)]
    missing = [rule for rule in rules if rule not in lines]
    assert not missing, f"add these lines to .dockerignore: {missing}"
    assert {"**/.env", "**/.env.*", "**/*.env"} <= lines


def test_dockerignore_leaves_every_shipped_path_in():
    """Nothing ``deploy.py`` ships may be excluded from the build context.

    The container only finds a file that is in ``INCLUDE_PATHS``; a compose
    image built without one boots to silence (a skipped script, an empty tab).
    """
    matcher = _dockerignore()
    excluded = [path for path in deploy.INCLUDE_PATHS if matcher.excluded(path)]
    assert not excluded, f".dockerignore excludes what the container runs: {excluded}"


def test_dockerignore_names_nothing_outside_the_shipped_paths():
    """Every re-include is a shipped path: the context cannot grow beyond the archive one line at a time."""
    re_included = {line.strip()[1:] for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines() if line.strip().startswith("!")}
    assert re_included == set(deploy.INCLUDE_PATHS), re_included ^ set(deploy.INCLUDE_PATHS)


def test_checkout_context_equals_the_deploy_archive(tmp_path: Path):
    """``COPY . .`` from the checkout sees the same files the deploy archive carries.

    The archive is what deploy.py, CI and the rehearsal build from. The compose
    build packs the checkout instead, so ``.dockerignore`` has to reduce it to
    the same file set: the shipped paths, without bytecode or tool caches, and
    without ``.env``, ``secrets/``, ``data/`` or any other folder of the tree.
    """
    matcher = _dockerignore()
    context = _context_files(REPO_ROOT, matcher)
    archive = _archive_files(tmp_path)
    assert archive, "the archive was empty: create_archive saw nothing"
    assert context == archive, f"only in the context: {sorted(context - archive)[:20]} · only in the archive: {sorted(archive - context)[:20]}"


def test_the_dockerfile_has_no_private_dockerignore():
    """BuildKit prefers ``<Dockerfile>.dockerignore`` over the root file: a second ignore file would bypass these tests."""
    assert not (REPO_ROOT / "deployment" / "Dockerfile.dockerignore").exists()


# ---------------------------------------------------------------------------
# docker-compose.yml against the command lines of deploy.py
# ---------------------------------------------------------------------------


def _service() -> dict:
    document = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert "version" not in document, "the version key is obsolete: the Compose specification ignores it and warns"
    assert set(document) == {"services"}, document.keys()
    assert set(document["services"]) == {SERVICE}
    return document["services"][SERVICE]


def _docker_run(image: str = "watchtower") -> dict:
    """``docker_run_command`` as a dict: what deploy.py gives the server's container."""
    tokens = iter(shlex.split(deploy.docker_run_command(image, "ws://browser.invalid:3000")))
    parsed: dict = {"ports": set(), "volumes": [], "env": {}}
    for token in tokens:
        if token in {"-p", "--publish"}:
            parsed["ports"].add(next(tokens))
        elif token in {"-v", "--volume"}:
            parsed["volumes"].append(next(tokens))
        elif token in {"-e", "--env"}:
            name, _, value = next(tokens).partition("=")
            parsed["env"][name] = value
        elif token in {"--name", "--restart"}:
            parsed[token.lstrip("-")] = next(tokens)
    return parsed


def test_compose_builds_the_one_recipe():
    """Same recipe as deploy.py, CI and the rehearsal: ``deployment/Dockerfile`` from the root of the checkout."""
    service = _service()
    assert service["build"] == {"context": ".", "dockerfile": "deployment/Dockerfile"}
    assert (REPO_ROOT / service["build"]["dockerfile"]).is_file()
    assert "-f deployment/Dockerfile ." in deploy.build_command()
    assert service["image"] == deploy.DOCKER_IMAGE  # the tag deploy.py builds and the skill's commands name
    assert service["container_name"] == deploy.DOCKER_IMAGE


def test_compose_publishes_what_deploy_py_publishes():
    """Ports, volumes, name and restart policy: the container the user gets is the server's, modulo the host paths."""
    service = _service()
    run = _docker_run()
    assert set(service["ports"]) == run["ports"]
    assert service["restart"] == run["restart"] == "unless-stopped"
    compose_volumes = {}
    for volume in service["volumes"]:
        host, container = volume.split(":")[0:2]
        compose_volumes[host] = container
    # Same container paths, bound to the checkout's folders instead of the server's volumes.
    assert list(compose_volumes.values()) == [volume.split(":")[1] for volume in run["volumes"]]
    assert list(compose_volumes) == ["./" + Path(deploy.DATA_VOLUME).name, "./" + Path(deploy.LOGS_VOLUME).name, "./" + Path(deploy.BACKUP_VOLUME).name]
    assert "- ./backups:/app/backups" in COMPOSE.read_text(encoding="utf-8")  # the line test_deploy.py reads


def test_compose_healthcheck_is_the_one_the_image_declares():
    """Compose repeats the image's HEALTHCHECK: the API on 45714, the same timings deploy.py waits on."""
    service = _service()
    dockerfile = (REPO_ROOT / "deployment" / "Dockerfile").read_text(encoding="utf-8").replace("\\\n", " ")
    line = next(line for line in dockerfile.splitlines() if line.startswith("HEALTHCHECK"))
    flags = {flag.replace("-", "_"): value for flag, value in re.findall(r"--(interval|timeout|start-period|retries)=(\S+)", line)}
    command = line.split("CMD", 1)[1].split("||")[0].split()
    assert service["healthcheck"]["test"] == ["CMD", *command]
    for flag, value in flags.items():
        assert str(service["healthcheck"][flag]) == value, flag


def test_compose_environment_is_what_the_container_reads():
    """Every variable is one deploy.py passes or one a program in the container reads; nothing else.

    ``WATCHTOWER_MODE``, ``WATCHTOWER_DASHBOARD_PORT`` and ``WATCHTOWER_LOG_LEVEL``
    are read by ``src/launcher/main.py``, which the container never starts
    (supervisord runs three other programs). Setting the port there broke the
    mapping: the dashboard listened on 7777 while compose published 7780.
    """
    service = _service()
    run = _docker_run()
    names = set(service["environment"])
    assert names <= RUN_TIME_NAMES | CONTAINER_READS, names - RUN_TIME_NAMES - CONTAINER_READS
    for name in names & RUN_TIME_NAMES:
        assert str(service["environment"][name]) == run["env"][name], name
    supervisor = (REPO_ROOT / "deployment" / "supervisord.conf").read_text(encoding="utf-8")
    assert "src/launcher" not in supervisor  # the claim the waived names rest on
    for name in ("WATCHTOWER_MODE", "WATCHTOWER_DASHBOARD_PORT", "WATCHTOWER_LOG_LEVEL", "WATCHTOWER_HOT_RELOAD", "WATCHTOWER_NETWORK_CHECK"):
        assert name not in names, name


def test_compose_env_file_is_optional_and_names_the_env():
    """``.env`` reaches the container when it exists; a clone without one still builds and runs."""
    service = _service()
    assert service["env_file"] == [{"path": ".env", "required": False}]


def test_compose_sets_no_secrets_mount_and_no_dead_network():
    service = _service()
    assert all("secrets" not in volume for volume in service["volumes"])
    assert "networks" not in service, "deploy.py starts the container on the default bridge"


# ---------------------------------------------------------------------------
# One recipe: the unused ones are gone, and nothing that runs names them
# ---------------------------------------------------------------------------

# The recipes deleted with the root Dockerfile. Each built a different image
# from a different file list; the root Dockerfile copied secrets/ into the image.
DELETED_RECIPES = ("Dockerfile.dev", "docker-compose.dev.yml", "docker-compose.enhanced.yml")
# Where a deleted recipe would still be read: code, CI and tests. History and
# the task documents (docs/archive, the board, the feedback notebook) may name it.
CODE_PATHS = ("src", "services", "deployment", ".github", "Tests")
# The tests that name a deleted recipe only to assert that it is gone.
ABSENCE_TESTS = ("Tests/unit/test_docker_context.py", "Tests/unit/test_launcher_cli.py")


def _git(*args: str) -> str:
    """``git`` in the checkout; ``git grep`` finding nothing is not an error."""
    result = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8")
    assert result.returncode in (0, 1), result.stderr
    return result.stdout


def test_only_the_one_recipe_is_tracked():
    """``deployment/Dockerfile`` and ``docker-compose.yml`` are the only image recipes in the tree."""
    tracked = _git("ls-files").splitlines()
    names = {path: path.rsplit("/", 1)[-1] for path in tracked}
    dockerfiles = [path for path, name in names.items() if name.startswith("Dockerfile") and not name.endswith(".dockerignore")]
    compose = [path for path, name in names.items() if name.startswith(("docker-compose", "compose.")) and name.endswith((".yml", ".yaml"))]
    assert dockerfiles == ["deployment/Dockerfile"], dockerfiles
    assert compose == ["docker-compose.yml"], compose


def test_no_code_names_a_deleted_recipe():
    """No script, CI job or test still points at a recipe that was deleted."""
    found = _git("grep", "-l", *(f"-e{name}" for name in DELETED_RECIPES), "--", *CODE_PATHS, *(f":(exclude){path}" for path in ABSENCE_TESTS))
    assert found.strip() == "", f"these files still name a deleted recipe:\n{found}"
