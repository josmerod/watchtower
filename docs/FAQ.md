# Watchtower FAQ

Frequently Asked Questions about the Watchtower platform.

## General Questions

### What is Watchtower?

Watchtower is a data intelligence and monitoring platform that aggregates, processes, and monitors information from 50+ data sources including research papers, news feeds, courses, games, and more. It provides automated ETL pipelines, watchers that record when a source changes, and an interactive dashboard for data visualization.

### What can I use Watchtower for?

- Monitor research papers from ArXiv
- Track technology news from multiple sources
- Find free games and deals
- Discover online courses and learning resources
- Monitor GitHub trending repositories
- Track AI platform updates (OpenAI, Anthropic, HuggingFace)
- Get local event information
- Collect ADHD research papers
- Monitor 4chan boards
- Track Spanish public aid programs
- And much more!

### Is Watchtower free?

Yes. Watchtower is free to use, modify and redistribute under the Anti 996 License (version 1.0, draft), in [`LICENSE`](../LICENSE): keep its notice when you redistribute, and meet its labour-law conditions. It is not an OSI-approved license.

### What are the system requirements?

- **Python**: 3.11.5 or higher (the container and CI run 3.13)
- **RAM**: 4GB minimum, 8GB recommended
- **Disk Space**: 5-10GB for data storage
- **OS**: Windows, macOS, or Linux
- **Network**: Internet connection for data collection

## Installation & Setup

### How do I install Watchtower?

See the [Quickstart Guide](QUICKSTART.md) for step-by-step installation instructions. The fastest method uses UV package manager:

```bash
git clone https://github.com/josmerod/watchtower.git
cd watchtower
uv sync
uv run playwright install
```

### Do I need API keys?

No. Every source runs without one, and the few that need a key are skipped, or fall back to a keyless mode, when it is unset. `.env.example` lists the optional keys the ETLs can use (a GitHub token, a NewsAPI key, a Stack Exchange key and about a dozen source-specific ones); nothing in it is required for a keyless run. A new source gets a key only when the maintainer opts in.

### Why UV instead of pip?

Because the repository runs Python through uv: `uv sync` creates the virtual environment from `uv.lock`, and `uv run` is how every script, the dashboard, the API and the tests are started. There is no `requirements.txt`, so pip has nothing to install from. uv is also much faster than pip.

### How do I upgrade to the latest version?

```bash
cd watchtower
git pull origin main
uv sync  # Update dependencies
```

## Usage Questions

### How do I run ETL pipelines?

```bash
# Run single ETL
uv run python src/etl/news/news_get_ycombinator.py

# Run all ETLs
uv run python run_all_etl_orchestrator.py --workers 5  # Windows (what run_all_etl.sh runs)
bash run_all_etl.sh  # Linux/macOS
```

### How do I start the dashboard?

```bash
uv run python run_watchtower_dashboard.py
# Open browser to http://localhost:7780
```

### How often should I run ETL pipelines?

As often as you like: the whole list runs each time, and there is no per-source schedule. In production the container's scheduler runs the cycle when it starts and then every 2 hours (`WATCHTOWER_ETL_INTERVAL`, in seconds). A cycle takes about 15–17 minutes in production with 5 workers (about 21 minutes on the day the daily YouTube themes are due).

### Where is collected data stored?

All data is stored in the `data/` directory as JSON files, one directory per source:
- `data/hackernews/`, `data/meneame/`, `data/tldr/` - one directory per news source
- `data/arxiv/` - Research papers
- `data/games/` - Game deals and releases
- `data/youtube/` - YouTube videos
- `data/watchers/` - Watcher states and events
- `data/<name>/output/` - Run summaries of the ETLs built on `BaseETL`

### Can I customize which data sources to use?

Yes! You can:
- Comment out sources in `ETL_SCRIPTS` (`run_all_etl_orchestrator.py`, which `./run_all_etl.sh` runs), or skip some for one run with `--exclude <script>` (repeatable)
- Edit individual ETL scripts in `src/etl/`
- Create custom ETL pipelines (see [ETL Development Guide](technical/ETL_DEVELOPMENT_GUIDE.md))

## Watchers

### What are watchers?

Watchers are monitoring components that continuously check data sources for changes and log events when changes occur. They're useful for tracking updates to specific websites or APIs.

### How do I run watchers?

You normally don't: the watchers are steps of the ETL cycle. `src/watchers/courses_watcher.py` is one of the scripts the orchestrator runs, `src/watchers/data_freshness_watcher.py` runs once after the pool, and the ArXiv ETL runs `ArxivWatcher` itself. To run one by hand, outside the cycle:

```bash
uv run python src/watchers/courses_watcher.py
uv run python src/watchers/data_freshness_watcher.py
```

Each runs one check and exits. There is no continuous mode and no manual runner.

### Can I create custom watchers?

Yes! See the [Watchers Guide](technical/WATCHERS_GUIDE.md) for comprehensive documentation on creating custom watchers.

## Dashboard

### Why isn't the dashboard showing any data?

You need to run ETL pipelines first to collect data:

```bash
uv run python run_all_etl_orchestrator.py --workers 5  # Windows (what run_all_etl.sh runs)
bash run_all_etl.sh  # Linux/macOS
```

Then start the dashboard:

```bash
uv run python run_watchtower_dashboard.py
```

### Can I customize the dashboard?

Yes! The dashboard is built with Dash and Bootstrap. See the [Dashboard Development Guide](technical/DASHBOARD_DEVELOPMENT_GUIDE.md) for customization instructions.

### What port does the dashboard use?

Default port is **7780**. The script takes no command-line flags; set the `WATCHTOWER_DASHBOARD_PORT` environment variable to change it:

```bash
WATCHTOWER_DASHBOARD_PORT=8888 uv run python run_watchtower_dashboard.py
```

### Can I access the dashboard remotely?

Yes. The dashboard already listens on all network interfaces (the host is fixed in `run_watchtower_dashboard.py`), so other machines can reach it on port 7780; there is no `--host` flag.

**Security Warning**: Only do this on trusted networks or behind a firewall.

## Automation & Scheduling

### How do I schedule automatic data collection?

**Linux/macOS** (using cron):
```bash
# Edit crontab
crontab -e

# Add line for daily execution at 8 AM
0 8 * * * cd /path/to/watchtower && bash run_all_etl.sh
```

**Windows** (using Task Scheduler):
1. Open Task Scheduler
2. Create Basic Task
3. Set trigger (e.g., Daily at 8:00 AM)
4. Set action to run `uv run python run_all_etl_orchestrator.py --workers 4` (the command `./run_all_etl.sh` executes)

See the [Quickstart Guide](QUICKSTART.md) for scheduling instructions.

### Can watchers run continuously?

They already do, in production: the watchers are part of the ETL cycle the scheduler runs every 2 hours, so there is no service to set up. Outside the container they run as often as you run the cycle (`bash run_all_etl.sh`); there is no separate loop.

## Performance & Optimization

### Watchtower is using too much disk space

Data accumulates over time. To manage:
- Delete old timestamped files in `data/` directories; the `*_latest.json` files are the ones the dashboard reads
- Let the built-in cleanup work: an ETL built on `BaseETL` purges its own timestamped artifacts older than `WATCHTOWER_ETL__CLEANUP_OLD_DATA_DAYS` (90 by default), and the container keeps seven daily backups
- Check `logs/` too: the log file rotates at 10 MB with five backups

### ETL pipelines are slow

Things to check:
- The orchestrator already runs the scripts in parallel: raise `--workers` on a machine with more cores
- Skip what you do not read with `--exclude <script>`
- Most ETLs wait between requests on purpose, to be polite to the source; a cycle is not CPU-bound
- Check network connection speed

### Dashboard is slow to load

Performance improvements:
- Reduce the size of the files under `data/`
- Implement pagination for large datasets
- Clear browser cache
- Use data filtering

## Troubleshooting

### "UV command not found"

UV not in PATH. Restart terminal or add UV to PATH manually:

```bash
# Linux/macOS
export PATH="$HOME/.local/bin:$PATH"

# Windows
# Add %USERPROFILE%\.local\bin to System PATH
```

### "Playwright browsers not found"

Install Playwright browsers:

```bash
uv run playwright install

# Or install system dependencies (Linux)
sudo apt-get install -y libgbm1 libnss3 libnspr4 libatk1.0-0
```

### "Permission denied" errors

Fix permissions:

```bash
# Linux/macOS
chmod -R u+rwX data/ logs/

# Windows (run as Administrator): give your own user full control
icacls data /grant "%USERNAME%:(OI)(CI)F" /T
```

### ETL script fails with import errors

The virtual environment is missing or out of date. `uv run` uses it, and `uv sync` repairs it:

```bash
uv sync
uv run python src/etl/script.py
```

### Dashboard shows "No data available"

1. Check data directory has files: `ls data/`
2. Run ETL pipelines: `bash run_all_etl.sh`
3. Check logs for errors: `cat logs/*.log`
4. Restart dashboard

### "Port already in use" error

Another process is using port 7780. Either:
- Stop the other process
- Use a different port: set `WATCHTOWER_DASHBOARD_PORT=8888`

```bash
# Find process using port (Linux/macOS)
lsof -i :7780

# Find process using port (Windows)
netstat -ano | findstr :7780
```

## Development

### How do I contribute?

See the [Contributing Guide](CONTRIBUTING.md) for comprehensive contribution instructions.

### How do I create custom ETL pipelines?

See the [ETL Development Guide](technical/ETL_DEVELOPMENT_GUIDE.md) for step-by-step instructions on creating custom pipelines.

### What's the best way to test my changes?

```bash
# Run tests
uv run pytest

# Run with coverage
uv run pytest --cov=src --cov-report=html

# Run specific test
uv run pytest Tests/etl/test_my_feature.py
```

### How do I report bugs?

Open an issue on [GitHub Issues](https://github.com/josmerod/watchtower/issues) with:
- Clear description of the problem
- Steps to reproduce
- Expected vs actual behavior
- System information (OS, Python version)
- Relevant log files

## Data Privacy & Security

### What data does Watchtower collect?

Watchtower only collects publicly available data from the sources you configure. It doesn't collect personal data or telemetry.

### Is my data secure?

- All data is stored locally on your machine
- No data is sent to external servers (except to fetch public data)
- API keys are stored in `.env` files (never committed to version control)

### Can I use Watchtower commercially?

Yes. The Anti 996 License permits commercial use, as long as you keep its notice and meet its labour-law conditions. See [`LICENSE`](../LICENSE).

## Advanced Questions

### Can I deploy Watchtower to a server?

Yes! See the [Deployment Guide](technical/DEPLOYMENT_GUIDE.md) and [Advanced Deployment Guide](technical/ADVANCED_DEPLOYMENT_GUIDE.md) for:
- Docker deployment
- Systemd services
- Cloud deployment
- Unraid server setup

### Does Watchtower support databases?

No. Watchtower stores JSON files under `data/`, and the dashboard and the API read them directly. Nothing on the [roadmap](ROADMAP.md) adds a database.

### Can I integrate Watchtower with other tools?

Yes! Integration options:
- Read the JSON files under `data/` directly
- Call the read-only API: 21 GET routes (20 under `/api/v1`, plus `/health`), with interactive documentation at `/docs` on the API's own port (see [API Documentation](../API_DOCS.md))
- Use it as a data source for analytics tools

There are no webhooks and no write endpoints.

### How do I backup my data?

- On your own machine: copy the `data/` directory regularly (it is gitignored, so git does not back it up)
- In the container: `run_backup.py` makes a verified archive of `data/` and `logs/` after each ETL cycle, at most once a day, and keeps seven. The archives live in a `backups` volume on the same disk as the data, so copy one off the machine for an off-site copy.
- Optional: `run_backup.py` can upload to Google Drive when `WATCHTOWER_GOOGLE_DRIVE__CREDENTIALS_FILE` and `WATCHTOWER_GOOGLE_DRIVE__BACKUP_FOLDER_ID` are set

### Can I run multiple instances?

Yes, one per clone. The ETLs and the dashboard locate `data/` from the location of their own files, so two instances cannot share a clone with different data directories. Give each its own ports: `WATCHTOWER_DASHBOARD_PORT` for the dashboard, and `--port` for the API.

## Still Have Questions?

- **Documentation**: Check [full documentation](INDEX.md)
- **GitHub Issues**: [Report bugs or request features](https://github.com/josmerod/watchtower/issues)
- **Contributing**: [Help improve Watchtower](CONTRIBUTING.md)
- **Code of Conduct**: [How contributors are expected to behave](../CODE_OF_CONDUCT.md)

---

**FAQ Last Updated**: December 1, 2026
