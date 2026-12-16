# The official Python image, not the one uv ships: uv's are not rebuilt for
# every Python release (on 2026-11-24 the 3.11 one held 3.11.14, three patch
# releases behind the image then running in production).
# 3.13 since T-515 (2026-12-16): the interpreter of CI's main job and of the
# developer's machine, so what is tested is what runs. 3.11.5 stays the
# declared floor of pyproject.toml, which the second job of CI runs.
# Tests/unit/test_python_versions.py keeps the three in step.
FROM python:3.13-slim

# uv, pinned: it changes only when this line does.
COPY --from=ghcr.io/astral-sh/uv:0.12.3 /uv /uvx /bin/

# Install system dependencies
# supervisor: to manage multiple processes
# curl, git: standard utilities often needed
# libatomic1: the node binary bundled with Playwright (>= 1.65) needs it, and
# the slim base image does not ship it — `playwright install` cannot even start
RUN apt-get update && apt-get install -y \
    supervisor \
    curl \
    git \
    dos2unix \
    procps \
    libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /app

# Copy dependency files first to leverage cache
COPY pyproject.toml uv.lock ./

# uv's contract for the build and for every `uv run` at run time — the three
# supervisord programs and the orchestrator, which starts each ETL, the backup
# and the retention step with `uv run python`. uv syncs the project before each
# command it runs, so without the first variable every `uv run` would install
# the dev tools into the running container again; the second keeps uv.lock as
# shipped instead of re-resolving it.
ENV UV_NO_DEV=1
ENV UV_FROZEN=1

# Install dependencies, without the dev group (pytest, ruff, mypy, pre-commit
# and their trees: nothing the container runs imports them). The flags repeat
# the two variables on purpose, so each step reads on its own.
# --no-cache: uv would leave its cache (about 700 MB) in the image next to
# the virtual environment it installs from it
RUN uv sync --frozen --no-install-project --no-dev --no-cache

# Install the browser for the Playwright-backed ETLs (chromium only to save space).
# It belongs to the dependency layer: the browser build is fixed by the playwright
# version in uv.lock, so it changes exactly when the dependencies above do, and
# a code-only change no longer downloads it again. It is the virtual environment's
# own binary and not `uv run`, which would sync the project that is not copied
# yet. --with-deps installs the system libraries Chromium needs (apt-get, as root),
# and its package lists go the way of the ones above (T-317).
RUN .venv/bin/playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# The NLTK data the arXiv ETL tokenizes with, baked in (T-301): at run time the
# container has no reason to reach NLTK's index, and until now every run of the
# ETL asked it for resources its own check never found. The names are the ones
# NLTK_RESOURCES of src/utils/nlp_classifier.py lists; a test keeps the two
# equal. NLTK_DATA names the folder, so nltk.data.find looks there first. A
# resource the index does not serve fails the build: the image is not shipped
# with the ETL about to fail on it.
# The folder is created and handed to the download as its destination (T-347):
# the downloader writes only into a folder that already exists, and with this
# one missing it fell back to ~/nltk_data — NLTK_DATA named an empty path, and
# the data was found only because the container runs as root.
ENV NLTK_DATA=/usr/local/nltk_data
RUN mkdir -p "$NLTK_DATA" && .venv/bin/python -c "import os, sys, nltk; target = os.environ['NLTK_DATA']; missing = [name for name in ('stopwords', 'punkt_tab', 'averaged_perceptron_tagger_eng') if not nltk.download(name, quiet=True, download_dir=target)]; sys.exit(f'NLTK did not serve {missing}' if missing else None)"

# Copy the rest of the application
COPY . .

# Install the project itself, against the same dependency set. uv sync is exact
# and its default selection includes the dev group: without --no-dev this step
# would install the group again, one layer further down.
RUN uv sync --frozen --no-dev --no-cache

# Convert line endings for shell script
RUN dos2unix run_all_etl.sh && chmod +x run_all_etl.sh

# Create directory for supervisor logs
RUN mkdir -p /app/logs

# Copy configuration files
COPY deployment/supervisord.conf /etc/supervisor/conf.d/supervisord.conf

# Environment variables
ENV PYTHONUNBUFFERED=1
ENV PATH="/app/.venv/bin:$PATH"

# deploy.py waits on this status after `docker run`: the API is the deploy gate.
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD curl -f http://localhost:45714/health || exit 1

# Expose Dashboard port
EXPOSE 7780
# Expose API port
EXPOSE 45714

# Verify uv installation and python path
RUN uv --version && python --version

# Start supervisord
CMD ["/usr/bin/supervisord", "-c", "/etc/supervisor/conf.d/supervisord.conf"]
