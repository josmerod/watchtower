# Watchtower

**Self-hosted dashboard that gathers news, research papers, courses, game deals, security advisories and Spanish public-aid calls from across the web into one place — and tells you what's new.**

[![CI](https://github.com/josmerod/watchtower/actions/workflows/ci.yml/badge.svg)](https://github.com/josmerod/watchtower/actions/workflows/ci.yml)
[![Docker Build](https://github.com/josmerod/watchtower/actions/workflows/docker-build.yml/badge.svg)](https://github.com/josmerod/watchtower/actions/workflows/docker-build.yml)
[![Release](https://img.shields.io/github/v/release/josmerod/watchtower)](https://github.com/josmerod/watchtower/releases)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![License](https://img.shields.io/badge/license-Anti%20996-blue)](LICENSE)

There is a public instance at **[watchtower.josmerod.es](https://watchtower.josmerod.es)**. The dashboard is in Spanish.

![Watchtower dashboard, News tab](docs/assets/dashboard-news.png)

## What it does

-   **Collects from across the web.** 123 ETL scripts in 26 packages under `src/etl/`: news feeds, ArXiv and Hugging Face papers, LLM leaderboards, GitHub trending, course platforms, game stores and bundles, crypto quotes, security advisories, Spanish public-aid calls, Valencia events and cinema listings, and more. See [Sources](#sources).
-   **Puts it in one dashboard.** 21 tabs built with Dash and Bootstrap, with search, filters, CSV export, read tracking and saved items.
-   **Serves it as JSON.** A read-only FastAPI with 21 GET endpoints (20 under `/api/v1`, plus `/health`) and interactive docs at `/docs`.
-   **Watches for changes.** Three watchers compare what a source gives with the previous run and log the events.
-   **Keeps going when a source fails.** A script that fails never stops the rest of the cycle; the scripts built on `BaseETL` also get retries, a circuit breaker and per-run summaries.

Numbers measured on 2026-12-15.

## Quick start

You need Docker with Compose v2.24 or later.

```bash
git clone https://github.com/josmerod/watchtower.git
cd watchtower
docker compose up -d --build
```

-   Dashboard: <http://localhost:7777>
-   API and its interactive docs: <http://localhost:45714/docs>

No API key is needed. The first ETL cycle starts with the container and the tabs fill in as it goes; the cycle then repeats every 2 hours by default.

Prefer to run it from a checkout with `uv`? Follow the [Quickstart](docs/QUICKSTART.md).

## How it works

| Layer | What it does | Where |
| :-- | :-- | :-- |
| ETL | Each script fetches one source, normalizes it and writes JSON under `data/`. `run_all_etl_orchestrator.py` runs its list of 124 entries (the 123 ETLs and the courses watcher) with 5 workers, then the data-freshness watcher. | `src/etl/` |
| Watchers | `ArxivWatcher`, `CoursesWatcher` and `DataFreshnessWatcher` keep their state under `data/watchers/` and log each change. | `src/watchers/` |
| Dashboard | One Dash app with 21 tabs. It listens on port 7780; the container publishes it as 7777. | `src/web/dashboard/` |
| API | FastAPI, read-only, on port 45714. | `src/api/` |

No database: everything is timestamped JSON under `data/`. The API sits behind Cloudflare, which answers 403 to Python's default `urllib` User-Agent (browsers and `curl` pass): a script that reads it sends a `User-Agent` that says what it is.

The [Architecture Overview](docs/technical/ARCHITECTURE_OVERVIEW.md) has the patterns and the data layout.

## Sources

| Category | What you get |
| :-- | :-- |
| News and tech media | Hacker News, Lobsters, TechCrunch, Ars Technica, The Verge, Wired, MIT Technology Review, The New Stack, InfoQ, Dev.to, TLDR, Lemmy, Product Hunt, Meneame, Microsiervos, Xataka, the Azure and Google AI blogs, cloud provider updates, and about 20 more feeds |
| Research and AI | ArXiv, Hugging Face daily papers, alphaXiv, LessWrong, NVD CVEs, OpenAlex, Kaggle, Stack Exchange, package registries, Replicate and Ollama models, BridgeBench, LiveBench, OpenRouter models, ADHD publications |
| Courses | Coursera, Pluralsight, DeepLearning.AI, Udemy, AWS Skill Builder, GCP Skills Boost, Microsoft Applied Skills, LinkedIn Learning, YouTube channels |
| Games and deals | Game deals, Humble Bundles, itch.io, IsThereAnyDeal, Fanatical, gg.deals, key shops, gift cards, the Japanese eShop; Epic free games, Lifetimo, Gumroad, Audible releases, Humble Books, Viajeros Piratas, ABTorrents |
| Markets and security | CoinGecko quotes, CISA KEV, security news feeds, OSV advisories |
| Open source and self-hosting | GitHub trending, releases and end-of-life dates, Trendshift, open-source projects, Xteink firmware |
| Agent skills and MCP | Registries such as skills.sh, Smithery, MCP.so and the GitHub MCP registry |
| Spain and Valencia | Public-aid calls and grants: eight feeds from six portals (state, regional and local: BDNS, GVA, LABORA, València, Burjassot, Godella), Valencia events and local news, Spanish tech news, cinema listings |
| Everything else | 4chan generals, Substack, RSS feeds, price tracking, Printables and MakerWorld models, YouTube Shorts, podcasts, a weekly digest |

## Configure

Nothing is required. Copy `.env.example` to `.env` and add the keys you have: each one is optional, and the file says what a source does without its key. Everything else is a `WATCHTOWER_<COMPONENT>__<SETTING>` environment variable.

See the [Configuration Guide](docs/technical/CONFIGURATION_GUIDE.md) and the [environment section of the Deployment Guide](docs/technical/DEPLOYMENT_GUIDE.md#environment-configuration).

## Run it your way

| Your setup | Command | Guide |
| :-- | :-- | :-- |
| Docker | `docker compose up -d --build` (dashboard on 7777, API on 45714) | [Deployment Guide](docs/technical/DEPLOYMENT_GUIDE.md) |
| Unraid | `uv run --with paramiko python deployment/deploy.py` | [Deployment Guide](docs/technical/DEPLOYMENT_GUIDE.md) |
| A checkout with `uv` | `uv sync`, then `uv run python run_watchtower_dashboard.py` (dashboard on 7780) | [Quickstart](docs/QUICKSTART.md) |
| One process tree for the dashboard and the ETL cycle | `uv run python src/launcher/cli.py dev` | [Advanced Deployment Guide](docs/technical/ADVANCED_DEPLOYMENT_GUIDE.md) |
| A systemd service | see the guide | [Advanced Deployment Guide](docs/technical/ADVANCED_DEPLOYMENT_GUIDE.md) |

## Documentation

| Document | What it covers |
| :-- | :-- |
| [Quickstart](docs/QUICKSTART.md) | Install and run in 10 minutes |
| [FAQ](docs/FAQ.md) | Questions and troubleshooting |
| [API reference](API_DOCS.md) | Every route and its parameters |
| [Architecture Overview](docs/technical/ARCHITECTURE_OVERVIEW.md) | The three layers and their patterns |
| [ETL Development Guide](docs/technical/ETL_DEVELOPMENT_GUIDE.md) | How to add a source |
| [Dashboard Development Guide](docs/technical/DASHBOARD_DEVELOPMENT_GUIDE.md) | How to add a tab |
| [Watchers Guide](docs/technical/WATCHERS_GUIDE.md) | How the watchers work |
| [Configuration Guide](docs/technical/CONFIGURATION_GUIDE.md) | Every setting |
| [Deployment Guide](docs/technical/DEPLOYMENT_GUIDE.md) | Docker and Unraid |
| [Advanced Deployment Guide](docs/technical/ADVANCED_DEPLOYMENT_GUIDE.md) | Launcher, systemd and scheduling |
| [Contributing](docs/CONTRIBUTING.md) | Workflow, standards and pull requests |
| [Full index](docs/INDEX.md) | Every document in the repository |

## Contributing

Bug reports, feature requests and questions go through the [issue forms](https://github.com/josmerod/watchtower/issues/new/choose). Pull requests follow [CONTRIBUTING.md](docs/CONTRIBUTING.md). Please report a vulnerability privately, as [SECURITY.md](SECURITY.md) says.

## License

The Anti 996 License, version 1.0 (draft), in [`LICENSE`](LICENSE). You may use, modify and redistribute the software, commercially too, as long as you keep its notice and meet its labour-law conditions. It is not an OSI-approved license.
