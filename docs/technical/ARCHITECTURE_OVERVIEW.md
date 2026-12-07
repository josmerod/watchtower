# Watchtower Architecture Overview

## System Architecture

Watchtower (MEGALITH) is a sophisticated data intelligence platform built around a three-tier architecture that prioritizes scalability, maintainability, and performance.

```mermaid
graph TB
    subgraph "Data Sources Layer"
        A[ArXiv RSS] --> D[ETL Framework]
        B[GitHub API] --> D
        C[Reddit JSON] --> D
        E[News Feeds] --> D
        F[Game APIs] --> D
        G[Course APIs] --> D
    end

    subgraph "Processing Layer"
        D --> H[BaseETL Template]
        H --> I[Extract Phase]
        H --> J[Transform Phase]
        H --> K[Load Phase]
        L[BaseWatcher] --> M[Change Detection]
        L --> N[Event Logging]
        L --> O[State Management]
    end

    subgraph "Storage Layer"
        P[JSON Files]
        Q[Checkpoints]
        R[Event Logs]
        S[Metrics]
    end

    subgraph "Presentation Layer"
        T[Dash Dashboard]
        U[Health APIs]
    end

    K --> P
    M --> R
    H --> Q
    H --> S
    P --> T
    S --> U
```

## Core Design Principles

### 1. Template Method Pattern
The `BaseETL` class implements a template method pattern that standardizes the ETL workflow while allowing customization of each phase:

```python
class BaseETL(ABC, Generic[InputType, OutputType]):
    def run(self) -> ETLMetrics:
        extracted = self.extract()      # Customizable
        transformed = self.transform(extracted)  # Customizable
        self.load(transformed)          # Customizable
        return self.metrics
```

`run()` adds retries, checkpointing, deduplication, a circuit breaker and the run summaries around these three calls. Two styles coexist under `src/etl/`: scripts that inherit `BaseETL`, directly or through an intermediate base such as `RSSFeedETL` or `PortalAidETL`, and plain modules with a `main()` that fetch, transform and write JSON with the helpers of `src/utils/file_system.py`. Only the scripts listed in `ETL_SCRIPTS` in `run_all_etl_orchestrator.py` run in production.

### 2. Event-Driven Architecture
Watchers implement an event-driven pattern for continuous monitoring:

- **State Persistence**: JSON-based checkpoints for resumable operations
- **Event Logging**: Timestamped change records for audit trails
- **Configurable Triggers**: Custom logic for determining significant changes

### 3. File-Based Storage Strategy
JSON files provide optimal performance for read-heavy dashboard operations:

- **Fast Read Access**: No database overhead for dashboard queries
- **Timestamped Archives**: Historical data preservation with automatic cleanup
- **Latest File Pattern**: Always-current `*_latest.json` files for dashboards
- **Cross-platform Compatibility**: Works identically on Windows/Linux/MacOS

## Component Architecture

### ETL Framework (`src/etl/`)

The ETL framework is built around the `BaseETL` abstract base class with the following features:

#### Core Features
- **Metrics Collection**: Built-in performance tracking with `ETLMetrics`
- **Checkpointing**: Resumable operations for long-running processes
- **Retry Logic**: Exponential backoff for transient failures
- **Run Summaries**: Every run leaves its record under `data/<name>/output/` (`run_summary_latest.json` and a dated copy), which the Metrics tab reads
- **Circuit Breaker**: A source that keeps failing opens its circuit, and the next runs skip it silently until it closes
- **Validation**: The base class validates nothing (`validate_data()` went on 2026-12-02); an ETL that uses the models of `src/models/` builds and validates the instances itself

#### Specializations
- **SimpleETL**: Basic ETL for straightforward data processing
- **DataFrameETL**: Pandas-based ETL for complex data transformations
- **Custom ETLs**: Domain-specific implementations for each data source

### Watcher System (`src/watchers/`)

Watchers provide continuous monitoring capabilities:

#### Features
- **Abstract Base**: `BaseWatcher` defines the monitoring interface
- **State Management**: Persistent state in `data/watchers/{name}/state.json`
- **Event Recording**: Change events in `data/watchers/{name}/events/`
- **Configurable Intervals**: Flexible polling frequencies
- **Error Resilience**: Continues operation despite individual failures

#### Implementation Pattern
```python
class CustomWatcher(BaseWatcher):
    def extract_value(self, content: str) -> Any:
        # Extract the value to monitor
        return parsed_value

    def has_changed(self, old_value: Any, new_value: Any) -> bool:
        # Determine if change is significant
        return significant_change_detected
```

### Dashboard Architecture (`src/web/dashboard/`)

The dashboard uses a modern tab-based architecture with Bootstrap styling:

#### Key Components
- **Main App** (`app.py`): Tab container and global configuration
- **Tab Components** (`components/`): Modular UI components with individual callbacks
- **Health APIs**: The dashboard's own server answers `/health`, `/metrics`, `/docs`, `/api-docs` and `/layout-build`; the API has `/health` and `/api/v1/health`
- **Reading the API from a script**: behind its public name the API sits behind Cloudflare, which answers 403 to Python's default `urllib` User-Agent; browsers and `curl` pass. A script sends a `User-Agent` that says what it is (the API's own `/docs` page says so too)
- **Asset Management**: CSS and static files in `assets/`

#### Performance Patterns
- **Single Callback Pattern**: One callback per output prevents conflicts
- **Lazy Loading**: Data loaded on-demand for better performance
- **Error Boundaries**: Graceful degradation with user-friendly messages
- **Caching Strategies**: Multiple levels of data caching

### Configuration System (`src/config/`)

Centralized configuration using Pydantic Settings:

#### Features
- **Nested Configuration**: Seven component models under one `Settings` class
- **Environment Variables**: `WATCHTOWER_<SETTING>` for a top-level value, `WATCHTOWER_<COMPONENT>__<SETTING>` for one inside a component
- **Auto-discovery**: Automatic project root detection
- **Type Validation**: Pydantic validation, with a range on every bounded value
- **Path Management**: Automatic conversion to absolute paths

#### Configuration Hierarchy
```python
Settings
├── LoggingConfig
├── ScrapingConfig
├── APIConfig
├── ETLConfig
├── GoogleDriveConfig
├── SpanishPublicAidConfig
└── LLMConfig
```

The [Configuration Guide](CONFIGURATION_GUIDE.md) lists every field with its default and the code that reads it.

### Data Models (`src/models/`)

Pydantic-based models provide type safety and validation:

#### Base Models
- **TimestampedModel**: Automatic ID, created_at, updated_at fields
- **StatusModel**: Status tracking with contextual information
- **ErrorModel**: Comprehensive error context and tracebacks
- **PaginationModel**: Automatic pagination calculations
- **PaginatedResponse**: A page of items with its pagination

#### Domain Models
Each data domain has specialized models:
- **AIResearchPaper** (`ai_research_model.py`): Research papers
- **NewsArticleModel** (`news.py`): News articles with source attribution
- **TrendshiftRepoModel** (`github.py`): Repositories of the Trendshift rankings
- **SpanishPublicAidModel** (`spanish_public_aid.py`): Spanish public aid
- **CourseModel** (`course.py`): Educational content

## Data Flow Architecture

### ETL Data Flow
```
1. Data Source → 2. Extract → 3. Transform → 4. Load → 5. Storage
                     ↓            ↓           ↓         ↓
                  Raw Data → Processed → Validated → JSON Files
                     ↓            ↓           ↓         ↓
                 Checkpoints → Metrics → Events → Dashboard
```

### Watcher Data Flow
```
1. Monitor → 2. Extract Value → 3. Compare → 4. Event → 5. State Update
     ↓             ↓              ↓          ↓           ↓
  Scheduled →   Current Value → Changed? → Log Event → Persist
```

### Dashboard Data Flow
```
1. User Request → 2. Load Data → 3. Process → 4. Render → 5. Display
       ↓             ↓            ↓          ↓           ↓
   Tab Selection → JSON Files → Filter/Sort → HTML → Browser
```

## Performance Architecture

### Optimization Strategies

#### 1. Storage Optimization
- **JSON Storage**: One file per source, read directly by the dashboard and the API
- **File Structure**: Predictable paths for efficient data location
- **Latest File Pattern**: `*_latest.json` for the consumers, timestamped files for the history
- **Cleanup**: `BaseETL` purges its timestamped artifacts older than `etl.cleanup_old_data_days` (90 by default); `run_backup.py` keeps seven daily archives of `data/` and `logs/`

#### 2. Processing Optimization
- **Parallel Execution**: The orchestrator runs the ETL scripts in a pool of 5 workers
- **Lazy Rendering**: A tab is rendered when it is selected, not at start-up
- **Caching**: Each `BaseRepository` subclass serves its source from a cache for an hour; some tabs use `TTLDataCache` with a shorter TTL
- **Politeness**: Most ETLs wait between requests (a `time.sleep` in 49 modules under `src/etl/`)

#### 3. Memory Management
- **Whole Lists, No Slices**: `BaseETL` slices no records (`process_in_batches` was removed on 2026-12-06 with T-423; nothing called it); the two ETLs that page, Gumroad and Viajeros, keep every page in memory and save a checkpoint after each
- **HTTP Sessions**: Twelve modules under `src/` (five ETL scripts, the two base classes, two watchers, a miner and two helpers) create or take a `requests.Session` and reuse it across their requests

### What Sets the Limits

- One machine, one pool: the cycle is a process pool of 5 workers started by the container's scheduler, and a cycle takes about 15 to 17 minutes (21 on the day the daily YouTube themes are due, and up to 46 on the first cycle after a deploy that changes the YouTube groups). A longer `ETL_SCRIPTS` list is a longer cycle.
- Local JSON: there is no database and no queue, so the dashboard and the API read the files the ETLs wrote.
- `--workers`: the orchestrator's only scaling knob. The production scripts pass 5.
- Keys: a source that needs an API key runs keyless, or not at all, until the maintainer opts in.

## Security Architecture

### Data Protection
- **Input Validation**: The Pydantic models of `src/models/` validate the records of the ETLs that use them; each ETL builds the instances itself, since the framework enforces nothing (`BaseETL.validate_data()` was removed on 2026-12-02).
- **XSS Prevention**: No component injects raw HTML (`dangerously_setInnerHTML` appears nowhere under `src/web/dashboard/`), so Dash escapes every value it renders.

### Secrets
- **API Keys**: Keys come from the environment or from `.env` (gitignored), and the container receives only the names on `CONTAINER_ENV_KEYS` in `deployment/deploy.py`.
- **Public Repository**: No address, private hostname or credential goes into a tracked file, a commit, a PR or an issue; `detect-secrets` runs on every commit.
- **No Login**: Neither the dashboard nor the API authenticates its readers. Do not put either in front of a network you do not trust.

### Error Handling
- **Exception Hierarchy**: `src/exceptions/` defines `WatchtowerError` and its subclasses, each carrying an error code and a context dictionary.
- **Recovery**: `BaseETL` retries (`max_retries`, `retry_delay`) and opens a circuit breaker after failures; `BaseWatcher.fetch_page` retries before it raises.
- **Audit Trail**: At the end of a run `BaseETL` writes `run_summary_<timestamp>.json` and `run_summary_latest.json` under `data/<name>/output/`, then merges the run into `data/metrics/etl_runs_latest.json`; a watcher writes one file per event.

## Monitoring & Observability

### Health Monitoring
- **`/health`**: The API answers it at `/health` and `/api/v1/health`. The dashboard's own server answers it with a status, an uptime and the details behind them, cached for five minutes.
- **`/metrics`**: Served by the dashboard's server: per-source ETL health, error rates, last run times and totals, cached for five minutes. The Metrics tab reads the same aggregate.
- **ETL Metrics**: Each run ends with an `ETLMetrics` record: records extracted, transformed, loaded and failed, errors, warnings and duration.
- **Data Freshness**: After every cycle `DataFreshnessWatcher` flags the sources that failed to refresh.
- **Backups**: After each cycle `run_backup.py` archives `data/` and `logs/`, at most once a day.

### Logging Architecture
- **Structured Logging**: `WATCHTOWER_LOGGING__STRUCTURED=true` logs JSON
- **Component Loggers**: `get_logger(name)` per module, and `get_performance_logger` to time an operation
- **Log Level**: One level for the whole process (`WATCHTOWER_LOGGING__LEVEL`)
- **Log Rotation**: `logs/watchtower.log`, 10 MB per file, five backups

### Limits Worth Knowing
- The health routes describe the ETLs, not the machine: memory, CPU and disk are not watched by anything the container runs.
- A `BaseETL` whose circuit breaker is open skips the run and exits with code 0, before any run summary is written: the trace is the warning `ETL <name> skipped due to open circuit breaker.` in the log and the `CircuitBreakerOpen` error in the metrics `run()` returns.

This architecture provides a robust foundation for a scalable data intelligence platform while maintaining simplicity and developer productivity.
