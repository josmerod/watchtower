#!/usr/bin/env bash
# Server side of the Watchtower deploy rehearsal; deployment/rehearse.py uploads and runs it.
#
# Builds the shipped archive under the tag watchtower:candidate, boots ONLY the API of that image
# in a throwaway container on a temporary port (production data read-only, no logs volume), checks
# /health and the main routes and reports what the image contains. A second throwaway container
# with an EMPTY data directory then imports every module of src, proves the image's own Chromium
# runs, and runs three real ETLs. Both containers and the staging files are removed on every
# exit; the image tag stays, because it warms the cache of the real deploy. The running
# "watchtower" container and the "latest" / "previous" tags are never touched.
#
# Usage: bash rehearse_remote.sh <data volume to mount read-only in the API container> <archive>
#
# The last line is REHEARSAL OK, or REHEARSAL FAILED: <reason; reason>. Exit 0 only for the first.
set -u

DATA_VOLUME=${1:?usage: rehearse_remote.sh <data volume> <archive>}
ARCHIVE=${2:?usage: rehearse_remote.sh <data volume> <archive>}
STAGE=${STAGE_DIR:-/tmp/watchtower_rehearse}  # STAGE_DIR: the hermetic test (Tests/unit/test_rehearse.py) points it at a temporary directory
IMAGE=watchtower:candidate
NAME=watchtower-candidate
ETL_NAME=watchtower-candidate-etl
ETL_DATA=$STAGE/data
LOG=$STAGE/etl.log
PORT=45799
ROUTES=(/health /api/v1/news /api/v1/sources /api/v1/freshness /api/v1/markets /api/v1/security/kev /api/v1/valencia/events "/api/v1/search?q=a&limit=1")
# Keyless, fast and polite, each in ETL_SCRIPTS: a plain module, a BaseETL, one that drives Playwright.
ETLS=(src/etl/benchmarks/openrouter_models_etl.py src/etl/courses/udemy_spreadsheet_etl.py src/etl/benchmarks/livebench_etl.py)
FAILED=()

# The one cleanup: armed as the EXIT trap below, so it runs on every exit, a dropped connection included.
# shellcheck disable=SC2317,SC2329  # invoked by the trap alone (0.10 names it SC2317)
cleanup() {
    { docker rm -f "$NAME" "$ETL_NAME" >/dev/null 2>&1 || true; }
    rm -rf "$STAGE"
}
trap cleanup EXIT

fail() {
    # Print what went wrong at once; the last line repeats all of it.
    echo "FAILED: $*"
    FAILED+=("$*")
}

echo "== disk before =="
df -h /tmp /var/lib/docker 2>/dev/null

echo "== build the candidate ($IMAGE; --pull: on a stale base the rehearsal would prove nothing) =="
rm -rf "$STAGE"
if ! mkdir -p "$STAGE"; then
    echo "REHEARSAL FAILED: cannot create $STAGE"
    exit 1
fi
tar -xzf "$ARCHIVE" -C "$STAGE" || { echo "REHEARSAL FAILED: cannot unpack $ARCHIVE"; exit 1; }
if ! (cd "$STAGE" && docker build --pull -t "$IMAGE" -f deployment/Dockerfile .); then
    echo "REHEARSAL FAILED: the candidate image did not build (the running container was not touched)"
    exit 1
fi

echo "== boot only the API of the candidate (production data read-only; no logs volume) =="
# The port is published on loopback only (T-314): for the minutes of the rehearsal the candidate serves
# production data, and without the address it answered on every interface of the server.
{ docker rm -f "$NAME" >/dev/null 2>&1 || true; }
if ! docker run -d --name "$NAME" -p "127.0.0.1:$PORT:45714" -v "$DATA_VOLUME:/app/data:ro" --entrypoint uv "$IMAGE" \
    run uvicorn src.api.main:app --host 0.0.0.0 --port 45714; then
    echo "REHEARSAL FAILED: the candidate API container did not start"
    exit 1
fi
healthy=0
for _ in $(seq 1 30); do
    if curl -fsS -m 3 "http://localhost:$PORT/health" >/dev/null 2>&1; then
        healthy=1
        break
    fi
    sleep 2
done
if [ "$healthy" != 1 ]; then
    echo "the candidate API did not answer /health within 60s; last 40 log lines:"
    docker logs --tail 40 "$NAME"
    fail "the candidate API did not answer /health within 60s"
fi

if [ "$healthy" = 1 ]; then
    echo "== HTTP status of the main routes on the candidate API =="
    for route in "${ROUTES[@]}"; do
        status=$(curl -s -m 30 -o /dev/null -w '%{http_code}' "http://localhost:$PORT$route")
        printf '%-36s %s\n' "$route" "$status"
        case $status in
            5*) fail "route $route answered $status" ;;
        esac
    done
fi

echo "== what the candidate image contains =="
docker images "$IMAGE" --format 'image size: {{.Size}}'
docker history "$IMAGE" --format '{{.Size}}\t{{.CreatedBy}}' --no-trunc | awk -F'\t' '$1 != "0B"' | cut -c1-104 | sed 's/ # buildkit$//' | head -8
docker exec "$NAME" sh -c 'grep ^PRETTY_NAME= /etc/os-release'
docker exec "$NAME" python --version
docker exec "$NAME" uv --version
docker exec "$NAME" playwright --version
docker exec "$NAME" supervisord -v
echo "files the container runs (run_backup.py ships since T-106):"
docker exec "$NAME" bash -c 'cd /app && ls -1 run_all_etl.sh run_all_etl_orchestrator.py run_watchtower_dashboard.py run_backup.py deployment/supervisord.conf /etc/supervisor/conf.d/supervisord.conf'
docker exec "$NAME" bash -c 'printf "tools: "; command -v dos2unix pkill curl git timeout | tr "\n" " "; echo'
docker exec "$NAME" bash -c 'cd /app && bash -n run_all_etl.sh && echo "ok: run_all_etl.sh parses"'
docker exec "$NAME" bash -c 'cd /app && uv run python run_all_etl_orchestrator.py --help | head -4'
echo "packages the ETLs lean on, and the two nothing imports (absent too: T-302; the dev group is the next gate):"
docker exec "$NAME" uv pip list --format freeze 2>/dev/null | grep -iE '^(playwright|fastapi|uvicorn|dash|pydantic|beautifulsoup4|soupsieve|nltk|aiohttp|urllib3|anyio)=='
echo "what the image may hold: the runtime closure of uv.lock and nothing else (the dev group in particular: T-109)"
# The closure is walked from the lock inside the candidate itself, so the gate cannot go stale: not when a package
# moves from the dev group to the runtime ones (filelock did, #82), and not for a dev tool no fixed list names.
closure_status=0
closure_report=$(docker exec -i "$NAME" uv run --no-sync python - /app/uv.lock <<'PY' 2>&1
# runtime closure gate: the installed distributions against the runtime closure of uv.lock
import importlib.metadata
import sys
import tomllib


def canonical(name: str) -> str:
    return name.lower().replace("_", "-")


with open(sys.argv[1], "rb") as handle:
    by_name = {canonical(package["name"]): package for package in tomllib.load(handle)["package"]}
closure, pending = {"watchtower"}, [by_name["watchtower"]]  # the project itself is installed, and so is what it reaches
while pending:
    for dependency in pending.pop().get("dependencies", []):  # the runtime edges alone: dev groups and extras are not walked
        name = canonical(dependency["name"])
        if name not in closure:
            closure.add(name)
            pending.append(by_name[name])
installed = {canonical(name) for dist in importlib.metadata.distributions() if (name := dist.metadata["Name"])}
print(f"installed {len(installed)} distributions; the runtime closure of uv.lock has {len(closure)}")
extra = sorted(installed - closure)
if extra:
    print(f"outside the runtime closure: {', '.join(extra)}")
    raise SystemExit(1)
PY
) || closure_status=$?
echo "$closure_report"
outside=$(printf '%s\n' "$closure_report" | sed -n 's/^outside the runtime closure: //p')
if [ "$closure_status" != 0 ] || [ -n "$outside" ]; then
    fail "the image holds what the runtime closure of uv.lock does not give it: ${outside:-see the lines above}"
fi
unused=$(docker exec "$NAME" uv pip list --format freeze 2>/dev/null | grep -ciE '^(pillow|pytesseract)==' || true)
echo "distributions nothing imports (pillow, pytesseract): $unused"
if [ "$unused" != 0 ]; then
    fail "pillow or pytesseract is in the image ($unused distributions)"
fi
# Tests/ needs pytest, which the image does not install, and the Udemy miner was vendored and never run (T-317).
carried=$(docker exec "$NAME" sh -c 'ls -d /app/Tests /app/src/miners/udemy-universal 2>/dev/null' || true)
echo "paths the image must not carry (Tests/, the Udemy miner): '${carried}'"
if [ -n "$carried" ]; then
    fail "the image carries what the container cannot use: $carried"
fi

echo "== candidate container with an EMPTY data directory (production data is not mounted) =="
mkdir -p "$ETL_DATA" || { echo "REHEARSAL FAILED: cannot create $ETL_DATA"; exit 1; }
if ! docker run -d --name "$ETL_NAME" -v "$ETL_DATA:/app/data" --entrypoint sleep "$IMAGE" infinity; then
    echo "REHEARSAL FAILED: the candidate ETL container did not start"
    exit 1
fi

echo "== import every module of src in the candidate (imported, not run) =="
if docker exec -i -w /app "$ETL_NAME" python - <<'PY'
import contextlib
import importlib
import io
import logging
import os
import pkgutil
import sys
import time

logging.disable(logging.CRITICAL)  # what the modules log at import is noise here; a failure is its exception
import src  # noqa: E402

# pkgutil.walk_packages skips directories without __init__.py (namespace packages), and src has
# twelve: the file system completes the list.
listed = sorted(name for _, name, _ in pkgutil.walk_packages(src.__path__, "src."))
on_disk = set()
for directory, subdirs, files in os.walk("src"):
    subdirs[:] = [name for name in subdirs if name != "__pycache__"]
    for name in files:
        if name.endswith(".py"):
            relative = os.path.relpath(os.path.join(directory, name), "src").replace(os.sep, ".")[: -len(".py")]
            on_disk.add("src" if relative == "__init__" else "src." + relative.removesuffix(".__init__"))
unlisted = sorted(on_disk - set(listed))
modules = listed + unlisted
print(f"modules under src: {len(modules)} ({len(listed)} from pkgutil.walk_packages, {len(unlisted)} more in directories without __init__.py)")
failed = []
started = time.time()
noise = io.StringIO()
with contextlib.redirect_stdout(noise), contextlib.redirect_stderr(noise):
    for name in modules:
        try:
            importlib.import_module(name)
        except KeyboardInterrupt:
            raise
        except BaseException as error:  # SystemExit too: a module must not exit the interpreter at import
            lines = str(error).strip().splitlines()
            failed.append(f"{name}: {type(error).__name__}: {lines[-1][:170] if lines else ''}")
print(f"imported {len(modules) - len(failed)} of {len(modules)} in {time.time() - started:.1f}s")
for line in failed:
    print("  FAIL", line)
print(f"import gate: {len(failed)} failure(s)")
sys.exit(1 if failed else 0)
PY
then
    :
else
    fail "modules of src do not import in the candidate (see the lines above)"
fi

echo "== import in script mode (how every ETL is started), with a probe file outside /app =="
if docker exec "$ETL_NAME" bash -c 'd=$(mktemp -d) && printf "import src.utils.file_system as fs\nprint(\"ok: script-mode import\", fs.__file__)\n" > "$d/probe.py" && cd /app && uv run python "$d/probe.py"; rc=$?; rm -rf "$d"; exit "$rc"'; then
    :
else
    fail "src does not import in script mode (every ETL would fail)"
fi

echo "== the image's own Chromium: launch and render (the browser moved into the dependency layer: T-123) =="
if docker exec -i -w /app "$ETL_NAME" python - <<'PY'
from playwright.sync_api import sync_playwright

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content("<title>candidate</title><h1 id='probe'>chromium renders</h1>")
    print(f"ok: chromium {browser.version} -> {page.inner_text('#probe')} | {page.title()}")
    browser.close()
PY
then
    :
else
    fail "the image's Chromium does not launch or render"
fi

echo "== nltk data directory (3.10.4 downloads into a private directory only: arxiv_etl needs it) =="
if docker exec -i -w /app "$ETL_NAME" python - <<'PY'
import os
import sys

import nltk
from nltk import pathsec

target = nltk.downloader.Downloader().default_download_dir()
probe = target
while not os.path.exists(probe) and os.path.dirname(probe) != probe:
    probe = os.path.dirname(probe)
proxied = sorted(name for name in os.environ if name.lower() in {"http_proxy", "https_proxy", "all_proxy"})
print(f"ok: nltk {nltk.__version__} downloads into {target}; nearest existing directory {probe} is private: {pathsec.is_private_dir(probe)}; proxy variables: {proxied or 'none'}")
sys.exit(0 if pathsec.is_private_dir(probe) and not proxied else 1)
PY
then
    :
else
    fail "nltk would refuse to download its data in this image (arxiv_etl fails at construction)"
fi

echo "== the NLTK data baked into the image (T-301: the arXiv ETL must not ask the index at run time; T-347: found through NLTK_DATA) =="
# HOME names a folder that does not exist, so a lookup cannot succeed through ~/nltk_data: the data has to be where NLTK_DATA points
if docker exec -i -w /app -e HOME=/nonexistent "$ETL_NAME" python - <<'PY'
# baked gate: the three packages NLTK_RESOURCES of src/utils/nlp_classifier.py names, found where nltk.data looks
import os
import sys

import nltk

root = os.environ["NLTK_DATA"]
missing = []
elsewhere = []
for path in ("corpora/stopwords", "tokenizers/punkt_tab", "taggers/averaged_perceptron_tagger_eng"):
    try:
        found = nltk.data.find(path)
    except LookupError:
        missing.append(path)
        continue
    if not str(getattr(found, "path", "")).startswith(root.rstrip("/") + "/"):  # the container's paths are POSIX, on any machine the gate is tested
        elsewhere.append(f"{path} at {getattr(found, 'path', found)}")
print(f"ok: NLTK {nltk.__version__} data found by nltk.data.find with HOME={os.environ.get('HOME')}; missing: {missing or 'none'}; outside NLTK_DATA: {elsewhere or 'none'}; NLTK_DATA={root}")
sys.exit(1 if missing or elsewhere else 0)
PY
then
    :
else
    fail "the image does not bake the NLTK data the arXiv ETL tokenizes with, or bakes it outside NLTK_DATA"
fi

echo "== three real ETLs in the candidate image =="
echo "(a plain module, a BaseETL, one that drives Playwright; empty throwaway data directory)"
for script in "${ETLS[@]}"; do
    echo "--- $script"
    timeout 240 docker exec -w /app "$ETL_NAME" uv run python "$script" > "$LOG" 2>&1
    code=$?
    echo "exit $code"
    tail -n 4 "$LOG"
    if [ "$code" != 0 ]; then
        fail "$script exited $code"
    fi
done
echo "--- files written by the three runs"
find "$ETL_DATA" -type f | sed "s|$ETL_DATA|<data>|" | sort | head -20

echo "== cleanup: the EXIT trap now removes the throwaway containers and the staging tree (the image tag stays: it warms the cache of the real deploy) =="
if [ "${#FAILED[@]}" -gt 0 ]; then
    reasons=$(printf '%s; ' "${FAILED[@]}")
    echo "REHEARSAL FAILED: ${reasons%; }"
    exit 1
fi
echo "REHEARSAL OK"
exit 0
