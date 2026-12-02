# Watchtower Advanced Deployment Guide

> **What this guide covers:** the launcher CLI, `uv run python src/launcher/cli.py`, which runs Watchtower on a developer machine or on a plain host with Podman or a systemd service. Production on Unraid is deployed with `deployment/deploy.py` instead — see `docs/technical/DEPLOYMENT_GUIDE.md` and the `unraid-deploy` skill.

This guide covers the new unified deployment system that provides system-independent, auto-starting, and robust execution of the Watchtower intelligence platform.

## 🚀 Quick Start

### Option 1: Simple CLI (Recommended for Development)

```bash
# Development mode with hot reload
uv run python src/launcher/cli.py dev

# Production mode
uv run python src/launcher/cli.py prod

# ETL only mode
uv run python src/launcher/cli.py etl

# Dashboard only mode
uv run python src/launcher/cli.py dashboard
```

### Option 2: Podman Compose (the production container, on this machine)

```bash
# Build the one image from the checkout and start the container
uv run python src/launcher/cli.py podman-prod --build

# Dashboard at http://localhost:7777, API health at http://localhost:45714/health
# `docker compose up -d --build` does the same without podman-compose

# Stop containers
uv run python src/launcher/cli.py podman-stop
```

### Option 3: System Service (For Production Servers)

```bash
# Install as system service
uv run python src/launcher/cli.py service install

# Start the service
uv run python src/launcher/cli.py service start

# Check status
uv run python src/launcher/cli.py service status
```

The deployment the repository maintains for its server is `deployment/deploy.py`, run from the project root:

```bash
# Connection settings come from .env: UNRAID_HOST, UNRAID_USER and UNRAID_PASSWORD, or the SSH key ~/.ssh/id_ed25519
uv run --with paramiko python deployment/deploy.py
```

`deployment/deploy.py` archives the working tree (only the paths in its `INCLUDE_PATHS` list; uncommitted changes are deployed too), uploads the archive over SSH and builds `deployment/Dockerfile` on the server, after tagging the running image as `watchtower:previous`. It then swaps the container for the new image, polls the container health every 5 seconds for up to 240 seconds (the `HEALTHCHECK` in `deployment/Dockerfile` calls the API's `/health` on port 45714) and, if the new container does not become healthy, puts `watchtower:previous` back when there is one. It exits with 0 only when the container is healthy. `deployment/deploy.ps1` is deprecated; its header says not to deploy with it.

In the container, `deployment/supervisord.conf` starts three programs with `autorestart`: `dashboard` (`uv run python run_watchtower_dashboard.py`, port 7780), `api` (`uv run uvicorn src.api.main:app --port 45714`, listening on all interfaces) and `etl_scheduler` (`uv run python deployment/etl_scheduler.py`). The scheduler runs `./run_all_etl.sh` when it starts and then every 2 hours, and restarts the API after each cycle.

## 📋 Deployment Options Overview

| Method | Best For | Auto-start | Change watcher | Resource Usage | Setup Complexity |
|--------|----------|------------|----------------|----------------|------------------|
| **CLI** | Development | ❌ Manual | ✅ `dev` only, logs changes | Low | Very Low |
| **Podman** | The production container, on this machine | ✅ Containers | ❌ No | Medium | Medium |
| **Service** | Servers | ✅ System | ❌ No | Low | High |

## 🔧 Detailed Setup Instructions

### Prerequisites

1. **Python 3.11.5 or later** (`requires-python` in `pyproject.toml`) with the uv package manager
2. **Dependencies installed**: `uv sync`
3. **Optional**: Podman and podman-compose for containerized deployment

### CLI Deployment (Development)

The CLI deployment is perfect for development with hot reload capabilities:

```bash
# Start in development mode
uv run python src/launcher/cli.py dev

# Start in background (for servers)
uv run python src/launcher/cli.py dev --background

# Check status
uv run python src/launcher/cli.py status
```

**What the launcher does:**

- Dashboard and ETLs in one process tree: `dev` and `prod` start both, `etl` and `dashboard` one of the two. `data/` and `logs/` are those of the repository root, whatever the working directory.
- The ETL step runs exactly `ETL_SCRIPTS` from `run_all_etl_orchestrator.py`, the list production runs. It is imported at each cycle, never copied, so a script registered later runs at the next cycle. The scripts start four at a time, each with its own log under `logs/launcher/`.
- A first cycle runs at start; the next one starts `WATCHTOWER_ETL_INTERVAL` seconds after the previous one ends.
- A script that exits with an error is started again when the rest of its batch is over, three times at most per cycle; one that runs past 30 minutes is stopped, to run again at the next cycle.
- `dev` watches `src/` and logs every change to `logs/launcher.log` when `WATCHTOWER_HOT_RELOAD` is true (the default in `dev`). Nothing is restarted: restart the launcher to apply a change.
- A health check every 30 seconds writes `logs/health_metrics.jsonl` and logs what is wrong (see "Monitoring and Health Checks").

### Podman Compose (the production container, on this machine)

`docker-compose.yml` builds `deployment/Dockerfile` from the checkout: the one recipe, the one `deployment/deploy.py` builds on the server and CI builds from the deploy archive. `.dockerignore` reduces the build context to what the deploy archive carries, so a build from a checkout gets the same files. The container is the production one, with its ports and volumes:

```bash
# Build the image and start the container
uv run python src/launcher/cli.py podman-prod --build

# Dashboard at http://localhost:7777 (the app listens on 7780), API health at http://localhost:45714/health
# Check container status: podman-compose ps
# View logs: podman-compose logs -f
```

Without `--build` the command starts the image already built. A `.env` next to the compose file, when there is one, is passed to the container whole, `UNRAID_*` included: on a machine that runs compose, use a `.env` without them. Inside, `deployment/supervisord.conf` starts the dashboard, the API and the ETL scheduler as on the server; the scheduler runs the whole cycle when it starts and then every `WATCHTOWER_ETL_INTERVAL` seconds.

### System Service Deployment (Production Servers)

For production servers, install Watchtower as a system service:

#### Linux (systemd)

```bash
# Install service
sudo uv run python src/launcher/cli.py service install

# Start service
sudo uv run python src/launcher/cli.py service start

# Check status
sudo uv run python src/launcher/cli.py service status

# View logs
sudo journalctl -u watchtower -f
```

#### macOS (launchd)

```bash
# Install service
uv run python src/launcher/cli.py service install

# Start service
uv run python src/launcher/cli.py service start

# Check status
uv run python src/launcher/cli.py service status

# View logs
tail -f /opt/watchtower/logs/launchd.out.log /opt/watchtower/logs/launchd.err.log
```

#### Windows (Service)

```powershell
# Install service (requires NSSM or administrator privileges)
uv run python src/launcher/cli.py service install

# Start service
uv run python src/launcher/cli.py service start

# Check status
uv run python src/launcher/cli.py service status

# View logs (the launcher's own log, wherever it runs from)
Get-Content -Wait -Tail 50 logs\launcher.log
```

## ⚙️ Configuration

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `WATCHTOWER_MODE` | development | Execution mode (development/production/etl_only/dashboard_only); each CLI command sets it, the default applies when the launcher is run directly |
| `WATCHTOWER_ETL_INTERVAL` | 7200 | Pause in seconds between the end of one ETL cycle and the start of the next (`deployment/etl_scheduler.py`); a cycle takes about 47 minutes |
| `WATCHTOWER_DASHBOARD_PORT` | 7780 | Dashboard port |
| `WATCHTOWER_LOG_LEVEL` | INFO | Logging level (DEBUG/INFO/WARNING/ERROR) |
| `WATCHTOWER_HOT_RELOAD` | false | Watch `src/` and log changes (development mode only; `dev` sets it to `true`) |
| `WATCHTOWER_NETWORK_CHECK` | false | Turn on the health monitor's network probe, which resolves a name and fetches a URL from a third party every 30 seconds; off by default, and not probing is not a failure |

### Custom Configuration

The launcher reads these variables as the caller sets them, and a command only fills what is relevant to it and unset (`dev` sets `WATCHTOWER_HOT_RELOAD=true` and `WATCHTOWER_LOG_LEVEL=DEBUG`). A flag on the command line (`--interval`, `--port`, `--log-level`) wins over the variable:

```bash
# Custom ETL interval (30 minutes)
WATCHTOWER_ETL_INTERVAL=1800 uv run python src/launcher/cli.py prod
# or
uv run python src/launcher/cli.py etl --interval 1800

# Debug logging
WATCHTOWER_LOG_LEVEL=DEBUG uv run python src/launcher/cli.py prod

# Custom dashboard port
WATCHTOWER_DASHBOARD_PORT=8080 uv run python src/launcher/cli.py dashboard
# or
uv run python src/launcher/cli.py dashboard --port 8080
```

## 🔍 Monitoring and Health Checks

### Health Monitoring Features

Every 30 seconds the launcher checks:

- **Dashboard**: answers on its port, when the launcher runs one
- **ETL processes**: whether a script of the cycle ended with an error
- **System resources**: CPU under 90 %, memory under 85 %, and the disk that holds the repository under 90 %
- **Data directory**: that `data/` has files (it is read, never written)
- **Network**: that `google.com` resolves and `https://httpbin.org/get` answers

The result goes to `logs/health_metrics.jsonl`, and what is wrong to `logs/launcher.log`. In `etl` and `dashboard` mode, the half that is not running is not checked.

### Automatic Recovery

The launcher does two things on its own:

1. **Starts again** a script that exited with an error, three times at most per cycle
2. **Deletes logs** under `logs/` that are older than a week, when the disk is above 85 % full; nothing under `data/` is ever deleted

A dashboard that does not answer is logged, not restarted. When the checks keep failing, `logs/launcher.log` asks for a restart of the launcher: with a service, `uv run python src/launcher/cli.py service stop` and `service start`.

### Status Checking

```bash
# Check overall status
uv run python src/launcher/cli.py status

# Dashboard health (the launcher's port, 7780 by default)
curl http://localhost:7780/health

# Container status, with compose
podman-compose ps
```

## 🚨 Troubleshooting

### Common Issues

#### 1. Service Won't Start

```bash
# Check logs for errors
uv run python src/launcher/cli.py service status

# View detailed logs
tail -f logs/launcher.log

# Check system resources
uv run python src/launcher/cli.py status
```

#### 2. Podman Issues

```bash
# Check container status
podman-compose ps

# View container logs
podman-compose logs

# Rebuild containers
uv run python src/launcher/cli.py podman-prod --build
```

#### 3. High Resource Usage

```bash
# Check system resources
uv run python src/launcher/cli.py status
```

Above 85 % disk the launcher deletes the logs under `logs/` that are older than a week, and nothing else. `data/` is the platform's history: the launcher never deletes from it, and do not do it by hand to gain space.

#### 4. ETL Processes Failing

```bash
# Check which processes are running
uv run python src/launcher/cli.py status

# View ETL logs: one file per script under logs/launcher/
tail -f logs/launcher/<script>.log

# Run the ETL cycle alone
uv run python src/launcher/cli.py etl
```

### Log Files

- **Main logs**: `logs/launcher.log`
- **Health metrics**: `logs/health_metrics.jsonl`
- **Dashboard log**: `logs/launcher/dashboard.log`
- **ETL process logs**: `logs/launcher/<script>.log`, one per script of the cycle
- **System service**: `journalctl -u watchtower` (systemd); `/opt/watchtower/logs/launchd.out.log` and `launchd.err.log` (launchd)

## 🔄 Migration from Old System

### From Batch Files/Windows Task Scheduler

1. **Stop existing processes**: Close any running batch files or scheduled tasks
2. **Install new system**: Choose Docker or Service deployment method
3. **Verify functionality**: Check status with `uv run python src/launcher/cli.py status`
4. **Remove old files**: Delete old `.bat` files and scheduled tasks

### Environment Migration

The new system uses the same data directories and configuration, so your existing data will be preserved.

## 📈 Performance Improvements

The new deployment system provides significant improvements over the old batch file approach:

| Aspect | Old System | New System | Improvement |
|--------|------------|------------|-------------|
| **Startup Time** | Manual execution | Auto-start on boot | ✅ System service |
| **Error Handling** | Basic | Comprehensive recovery | ✅ Health monitoring |
| **Resource Management** | Uncontrolled | Intelligent scheduling | ✅ Parallel execution |
| **Monitoring** | Manual | Automatic | ✅ Real-time health checks |
| **Hot Reload** | None | Development mode | ✅ Code change detection |
| **Cross-platform** | Windows only | All platforms | ✅ Podman + Services |

## 🔒 Security Considerations

### Production Deployment

1. **Use Podman containers** for production to isolate the application
2. **Run as non-root user** in containers
3. **Limit resource usage** with container limits
4. **Use secrets management** for API keys and credentials
5. **Enable health checks** for load balancer integration

### Service Security

1. **System services run as dedicated user** (not root)
2. **Resource limits** prevent system overload
3. **Private temporary directories** for security
4. **No new privileges** escalation

## 📚 Advanced Usage

### Custom ETL Scheduling

```bash
# Run ETL every 30 minutes
WATCHTOWER_ETL_INTERVAL=1800 uv run python src/launcher/cli.py prod
# or
uv run python src/launcher/cli.py etl --interval 1800
```

The launcher runs the whole `ETL_SCRIPTS` list; there is no category to choose from. To run one script: `uv run python <script>`, as in the README.

### Multiple Instances

```bash
# Run dashboard on a different port
WATCHTOWER_DASHBOARD_PORT=8080 uv run python src/launcher/cli.py dashboard

# Run ETL with a different interval
WATCHTOWER_ETL_INTERVAL=3600 uv run python src/launcher/cli.py etl
```

### Development Workflow

```bash
# Start development environment
uv run python src/launcher/cli.py dev

# Make code changes: the watcher logs them, nothing restarts
# Restart the launcher to apply them, then check status
uv run python src/launcher/cli.py status

# View logs
tail -f logs/launcher.log
```

This advanced deployment system provides a robust, scalable, and maintainable foundation for the Watchtower intelligence platform, addressing all the limitations of the previous batch file approach while adding powerful new capabilities for monitoring and automatic recovery.
