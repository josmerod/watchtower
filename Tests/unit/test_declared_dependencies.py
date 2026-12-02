"""Every third-party module ``src`` imports arrives through the runtime dependencies, never through the dev group.

CI and the hooks install the dev group; the image does not (``uv sync --no-dev``). A module that only the dev group
brings is green everywhere except in production: ``filelock`` came with ``pre-commit`` (virtualenv →
python-discovery), ``src/utils/etl_runs.py`` imported it, and 47 modules of the candidate image failed to import (the
rehearsal of the 2026-12-02). ``httpx`` was the one before (T-325). A module imported only inside a ``try`` is an
optional dependency and is left alone: the code around it says what happens without it.
"""

import ast
import re
import sys
import tomllib
from collections import defaultdict
from importlib import metadata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src"


def _normalize(name: str) -> str:
    """A requirement, a lock entry or a distribution as the lock spells names: the name alone, lower case."""
    return re.sub(r"[-_.]+", "-", re.match(r"\s*([A-Za-z0-9_.-]+)", name).group(1)).lower()


def _dependency_graph() -> tuple[dict[str, list[str]], list[str], list[str]]:
    """The edges of ``uv.lock`` (runtime first), the root's runtime dependencies and the packages of the dev group."""
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    runtime: dict[str, list[str]] = {}
    everything: dict[str, list[str]] = defaultdict(list)

    def names(entries: list) -> list[str]:
        return [_normalize(entry["name"] if isinstance(entry, dict) else entry) for entry in entries]

    for package in lock["package"]:
        name = _normalize(package["name"])
        runtime[name] = names(package.get("dependencies", []))
        everything[name].extend(runtime[name])
        for group in package.get("dev-dependencies", {}).values():
            everything[name].extend(names(group))
    root = _normalize(pyproject["project"]["name"])
    dev_group = names(pyproject["dependency-groups"]["dev"])
    return (runtime, everything), runtime.get(root, []), dev_group


def _reachable(edges: dict[str, list[str]], roots: list[str]) -> set[str]:
    seen: set[str] = set()
    frontier = list(roots)
    while frontier:
        name = frontier.pop()
        if name not in seen:
            seen.add(name)
            frontier.extend(edges.get(name, []))
    return seen


def _imports() -> dict[str, tuple[list[str], bool]]:
    """Third-party top-level modules under ``src``: the files that import each, and whether every import is guarded."""
    local = {path.stem for path in REPO_ROOT.glob("*.py")} | {path.name for path in REPO_ROOT.iterdir() if path.is_dir()} | {path.stem for path in SRC.glob("*.py")}
    found: dict[str, tuple[list[str], bool]] = {}

    def visit(node: ast.AST, path: Path, guarded: bool) -> None:
        for child in ast.iter_child_nodes(node):
            inside = guarded or isinstance(node, ast.Try) and child in node.body
            modules: list[str] = []
            if isinstance(child, ast.Import):
                modules = [alias.name for alias in child.names]
            elif isinstance(child, ast.ImportFrom) and child.level == 0 and child.module:
                modules = [child.module]
            for module in modules:
                top = module.split(".")[0]
                if top in sys.stdlib_module_names or top in local or top == "src":
                    continue
                files, was_guarded = found.setdefault(top, ([], True))
                files.append(path.relative_to(REPO_ROOT).as_posix())
                found[top] = (files, was_guarded and inside)
            visit(child, path, inside)

    for path in sorted(SRC.rglob("*.py")):
        visit(ast.parse(path.read_text(encoding="utf-8")), path, False)
    return found


def test_every_third_party_import_of_src_comes_with_the_runtime_dependencies() -> None:
    """Fails as soon as ``src`` imports a module that only the dev group brings: green in CI, missing in the image."""
    edges, runtime_roots, dev_group = _dependency_graph()
    runtime = _reachable(edges[0], runtime_roots)
    providers = {module: {_normalize(name) for name in names} for module, names in metadata.packages_distributions().items()}
    undeclared = []
    for module, (files, guarded) in sorted(_imports().items()):
        if guarded:
            continue  # an optional dependency: the import says what happens without it
        if providers.get(module, set()) & runtime:
            continue
        carriers = [root for root in dev_group if root not in runtime and providers.get(module, set()) & _reachable(edges[1], [root])]
        undeclared.append(f"  {module}: imported by {', '.join(sorted(set(files)))}; " + (f"it arrives through the dev group (with {', '.join(carriers)})" if carriers else "no runtime dependency provides it"))

    assert not undeclared, "third-party modules that src imports without declaring them:\n" + "\n".join(undeclared)
