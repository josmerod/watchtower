# Watchtower Data Models Documentation

> Checked against the code on 2026-12-01 (T-158). "Domain-Specific Models" now lists what `src/models/` contains, read from the classes themselves: seven sections described modules that do not exist (`arxiv.py`, `anime.py`, `games.py`, `giveaways.py`, `security.py`, `technology.py`, `events.py`), and four others named a primary class its module does not define. The storage tree, the counts and a link to an API reference that was never written were corrected the same way. The general Pydantic sections ("Common Patterns" onward) stay, with one sentence fixed.

## Overview

Watchtower uses **Pydantic 2.x** for all data models, providing runtime validation, type safety, and automatic serialization/deserialization. All models follow a consistent hierarchy and pattern.

Each module is imported straight from the package, because `src/models/__init__.py` exports nothing (`__all__` is empty):

```python
from src.models.course import CourseModel
```

Using the models is a convention, not something the framework enforces: `BaseETL.validate_data()` validates a list against a model class, but nothing forces an ETL to call it, and today only its own test does (`Tests/etl/test_base_etl.py`). The ETLs that use a model build and validate the instances themselves (see "Domain-Specific Models").

**Checked against the code:** 2026-12-01
**Project Type:** Data Processing & ETL Platform
**Models Location:** `src/models/` (23 modules: `base.py` and 22 others, holding 72 classes that derive from a base model or from another model)

---

## Base Model Hierarchy

### BaseModel (`src/models/base.py`)

Core Pydantic model with common configuration:

```python
from pydantic import BaseModel as PydanticBaseModel

class BaseModel(PydanticBaseModel):
    """Base model with common configuration and methods."""
```

**Features:**
- Field population by name and alias
- Validate on assignment
- Use enum values instead of enum names
- Custom methods: `dict_without_none()`, `update_from_dict()`

### TimestampedModel

Adds automatic timestamp tracking:

| Field | Type | Description | Default |
|-------|------|-------------|---------|
| `id` | `str` | Unique identifier (UUID4) | Auto-generated |
| `created_at` | `datetime` | Creation timestamp (a naive UTC datetime, from `datetime.utcnow`) | Auto-set to UTC now |
| `updated_at` | `datetime \| None` | Last update timestamp | Set to the current time by a validator when no value is given |
| `duplicate_group_id` | `str \| None` | ID of the duplicate group when the item is a duplicate | `None` |
| `is_duplicate` | `bool` | Whether the item is marked as a duplicate | `False` |
| `quality_score` | `float \| None` | Quality score (0.0-100.0) for prioritization | `None` |

The three last fields serve the deduplication of `BaseETL`, which only deduplicates the items that are `TimestampedModel` instances (`src/etl/base.py`, `_apply_deduplication`).

### StatusModel

Status tracking for operations:

| Field | Type | Description |
|-------|------|-------------|
| `status` | `str` | Status value |
| `message` | `str \| None` | Status message |
| `details` | `dict[str, Any] \| None` | Additional status details |
| `timestamp` | `datetime` | Status timestamp |

### ErrorModel

Structured error information:

| Field | Type | Description |
|-------|------|-------------|
| `error_code` | `str` | Error code |
| `error_message` | `str` | Error message |
| `error_type` | `str` | Error type/class |
| `traceback` | `str \| None` | Error traceback |
| `context` | `dict[str, Any] \| None` | Additional error context |
| `timestamp` | `datetime` | Error timestamp |

### PaginationModel

Pagination support with automatic calculations:

| Field | Type | Constraints | Description |
|-------|------|-------------|-------------|
| `page` | `int` | ≥1 | Current page number |
| `page_size` | `int` | 1-1000 | Items per page |
| `total_items` | `int` | ≥0 | Total number of items |
| `total_pages` | `int` | ≥0 | Auto-calculated |
| `has_next` | `bool` | - | Auto-calculated |
| `has_previous` | `bool` | - | Auto-calculated |

### PaginatedResponse

Generic paginated response wrapper:

| Field | Type | Description |
|-------|------|-------------|
| `items` | `list` | List of items |
| `pagination` | `PaginationModel` | Pagination information |
| `metadata` | `dict[str, Any] \| None` | Additional response metadata |

### AIEnhancedModel

Mixin for models that accept AI enrichment:

| Field | Type | Description |
|-------|------|-------------|
| `ai_summary` | `str \| None` | AI-generated summary |
| `ai_tags` | `list[str] \| None` | AI-generated tags |
| `ai_insight` | `str \| None` | AI-generated key insight or "why it matters" |
| `ai_enriched_at` | `datetime \| None` | Timestamp of enrichment |

`GitHubRepositoryModel` and `OpenSourceProjectItem` inherit it together with `TimestampedModel`; `src/intelligence/enrichment.py` is the module that fills the fields.

`StatusModel`, `ErrorModel`, `PaginationModel` and `PaginatedResponse` are defined and tested, but nothing under `src/` outside `src/models/` uses them.

---

## Domain-Specific Models

The 22 modules below `base.py` and what each one defines, read from the code on 2026-12-01. A class without a base in parentheses derives from `TimestampedModel`. The last column lists the modules under `src/` that import from it and, where they use only some of its names, those names.

| Module | Classes | Imported by |
| :-- | :-- | :-- |
| `adhd.py` | `ADHDPublication(BaseModel)`: a publication with its title, authors, dates, abstract, DOI, URL and source | `etl/adhd/adhd_publications_etl.py` |
| `ai_research_model.py` | `AIResearchPaper`; the enums `ImplementationComplexity` and `ResearchDomain` | `intelligence/ai_engines.py`, `intelligence/recommendation_engine.py` |
| `cinema.py` | `CinemaSession`: one screening, a film at a cinema on a day at a time; the helpers `session_key()`, `session_id()` and `sessions_key_of()` | `etl/cinema/cinema_sessions_etl.py` |
| `course.py` | `CourseModel` and five subclasses, one per platform: `PluralsightCourseModel`, `MsAppliedSkillModel`, `AwsSkillBuilderModel`, `GcpSkillsBoostModel`, `LinkedInLearningCourseModel` | Five ETLs under `etl/courses/` and `etl/goldigging/goldigging_pluralsight_courses.py` |
| `ecommerce.py` | Seven classes on `BaseModel`: `GumroadProduct` with `GumroadRawData`, `TravelDeal` with `TravelDealRawData`, `LifetimeDeal`, and `ShoppyProduct` with `ShoppyRawData` | `etl/goldigging/gumroad_scraper_etl.py`, `etl/goldigging/viajeros_piratas_etl.py`, `etl/deals/lifetimo_etl.py`; the two Shoppy classes by nothing |
| `github.py` | `GitHubRepositoryModel(TimestampedModel, AIEnhancedModel)` with `GitHubRepositoryOwner(BaseModel)`, `GitHubTrendingFeed(BaseModel)` and `TrendshiftRepoModel(BaseModel)`; the enums `TrendingPeriod` and `RepositoryLanguage` | `etl/github/trendshift_etl.py` (`TrendshiftRepoModel` and `TrendingPeriod` only) |
| `github_analytics.py` | `GithubRepoModel`, `GithubAnalyticsMetricsModel`; the enum `TrendDirection` | `etl/expanded/github_analytics_etl.py` |
| `hashnode.py` | `HashnodePostModel`, `HashnodePublicationModel`, `HashnodeAuthorModel`, `HashnodeMetricsModel`; the enum `HashnodePublicationType` | `etl/expanded/hashnode_etl.py` |
| `kaggle.py` | `KaggleDatasetModel`, `KaggleCompetitionModel`, `KaggleMetricsModel`; the enums `KaggleCompetitionStatus` and `KaggleContentType` | `etl/expanded/kaggle_etl.py` |
| `museums.py` | `VirtualMuseumModel`: a museum with its coordinates, labels and Wikidata link | Nothing |
| `news.py` | `FeedSourceModel`, `NewsArticleModel` (title, `HttpUrl` URL, publication date, source, category, language, status) and `ProductHuntModel(BaseModel)`; the enums `FeedType`, `ArticleStatus` and `ContentLanguage` | `etl/news/news_get_newsapi.py` (`NewsArticleModel` and `ContentLanguage` only) |
| `newsapi.py` | `NewsArticleSourceModel`, `NewsApiArticleModel`, `NewsApiMetricsModel` | `etl/expanded/newsapi_etl.py` |
| `openalex.py` | `OpenAlexWorkModel`, `OpenAlexAuthorModel`, `OpenAlexVenueModel`, `OpenAlexMetricsModel`; the enum `WorkType` | `etl/expanded/openalex_etl.py` |
| `opensource_model.py` | `OpenSourceProjectItem(TimestampedModel, AIEnhancedModel)` | `etl/opensource/opensource_projects_etl.py` |
| `package_registry.py` | `PackageModel`, `PackageMetricsModel`; the enums `PackageRegistry` and `PackageTrendDirection` | `etl/expanded/package_registry_etl.py` |
| `price_tracker.py` | `ExchangeRate(BaseModel)` and `KeyShopDeal(BaseModel)` | `etl/games/exchange_rates.py`, `etl/games/games_get_eshop_jp.py`, `etl/games/games_tracker_common.py` |
| `price_watch.py` | `WatchProduct(BaseModel)` and `PriceRow(BaseModel)`; the enum `Condition`; the helpers `rows_by_product()` and `best_offer()` | `etl/price_watch/price_watch_etl.py` and its four adapters |
| `skills_mcp.py` | `RankedItemModel(BaseModel)` and seven subclasses, one per ranking: `SkillsShSkillModel`, `SmitheryServerModel`, `McpSoServerModel`, `GithubMcpServerModel`, `ArtifactaServerModel`, `LinklySkillModel`, `LinklyRepoModel` | The six ETLs under `etl/skills_mcp/` |
| `spanish_public_aid.py` | `PortalAidModel(BaseModel)`: one call or grant exactly as a public portal publishes it. `SpanishPublicAidModel` with `RequirementModel`, `DocumentModel`, `ContactInfoModel`, `AmountModel`, `GeographicScopeModel`, `AidStatisticsModel` and `AidSearchFilter`. The enums `AidKind`, `AidTerritory`, `AidType`, `AidCategory`, `AidScope`, `AidStatus`, `BeneficiaryType` and `PaymentType`, and the constants `BDNS_ATTRIBUTION` and `BDNS_LEGAL_NOTICE_URL` | The eight modules under `etl/spanish_public_aid/`, `api/public.py` and `web/dashboard/components/spanish_public_aid_tab.py` (`PortalAidModel`, `AidKind`, `AidTerritory` and the two constants only) |
| `stackexchange.py` | `StackExchangeQuestionModel`, `StackExchangeAnswerModel`, `StackExchangeTagModel`, `StackExchangeMetricsModel`; the enums `QuestionType` and `StackExchangeSite` | `etl/expanded/stackexchange_etl.py` |
| `stl.py` | `StlModel(BaseModel)`: one printable model of a Printables or MakerWorld listing; the type aliases `StlSite` and `StlList` | `etl/stl/common.py`, `etl/stl/makerworld_etl.py`, `etl/stl/printables_etl.py` |
| `user_profile_model.py` | `UserProfile` with `LearningGoal` and `ContentPreferences`; the enum `SkillLevel` | `intelligence/recommendation_engine.py` |

Paths in the last column are relative to `src/`.

Three things the table shows:

- **Not every class is named `*Model`.** `ADHDPublication`, `CinemaSession`, `ExchangeRate`, `KeyShopDeal`, `WatchProduct` and `PriceRow` are models too; search by the module name when in doubt.
- **Some classes have no consumer under `src/`.** `museums.py` is imported by nothing; neither are `ShoppyProduct`, `ShoppyRawData`, `GitHubRepositoryModel`, `GitHubRepositoryOwner`, `GitHubTrendingFeed`, `FeedSourceModel` and `ProductHuntModel`. `SpanishPublicAidModel` and its seven helper models are exercised by `Tests/models/test_spanish_public_aid_models.py` alone; the portal ETLs and the Ayudas tab work with `PortalAidModel`.
- **An ETL that uses a model does so at both ends.** It builds instances and writes `[item.model_dump() for item in items]`, with `mode="json"` where a datetime must become a string (`etl/cinema/cinema_sessions_etl.py`, `etl/expanded/hashnode_etl.py`, `etl/skills_mcp/mcpso_etl.py`), and it reads back with `Model.model_validate(entry)`, skipping with a warning an entry that fails (`etl/price_watch/price_watch_etl.py`).

---

## Common Patterns

### 1. Inheritance Pattern

Most domain models extend `TimestampedModel`. A class with nothing of its own to timestamp or to deduplicate (an exchange rate, a row of a price snapshot, a page before parsing) extends `BaseModel` directly; the table under "Domain-Specific Models" says which.

```python
class DomainModel(TimestampedModel):
    # Automatic fields from TimestampedModel:
    # - id: str (UUID4)
    # - created_at: datetime
    # - updated_at: datetime | None
    # - duplicate_group_id, is_duplicate, quality_score

    # Domain-specific fields
    field1: str = Field(description="...")
    field2: int | None = Field(default=None, description="...")
```

### 2. Enum Usage

Enumerations for controlled vocabularies:

```python
class StatusEnum(str, Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"
    PENDING = "pending"

class DomainModel(TimestampedModel):
    status: StatusEnum = Field(description="Status")
```

### 3. Optional Fields

Use `| None` with defaults for optional fields:

```python
optional_field: str | None = Field(default=None, description="...")
```

### 4. URL Validation

Use Pydantic's `HttpUrl` for URL fields:

```python
from pydantic import HttpUrl

url: HttpUrl | None = Field(default=None, description="...")
```

### 5. Computed Fields

Use `@computed_field` for derived values:

```python
from pydantic import computed_field

@computed_field
@property
def full_name(self) -> str:
    return f"{self.first_name} {self.last_name}"
```

### 6. Field Validators

Use `@field_validator` for custom validation:

```python
from pydantic import field_validator

@field_validator("email")
@classmethod
def validate_email(cls, v: str) -> str:
    if "@" not in v:
        raise ValueError("Invalid email")
    return v.lower()
```

---

## Data Storage Pattern

The ETLs write JSON under `data/`, following the layout `AGENTS.md` describes ("Data storage layout"): most scripts write one file per source, `<name>_latest.json` holds the newest run, and the ETLs built on `BaseETL` add `data/<name>/output/`. Two files that hold model records: `data/price_watch/products.json` (`WatchProduct`, written by `src/etl/price_watch/price_watch_etl.py`) and the cinema sessions file, `cinema_sessions_latest.json` in the data directory of `src/etl/cinema/cinema_sessions_etl.py` (`CinemaSession`).

**Serialization:**
```python
# Writing (src/etl/cinema/cinema_sessions_etl.py): mode="json" turns datetimes into strings
records = [session.model_dump(mode="json") for session in data]

# Reading (src/etl/price_watch/price_watch_etl.py): an entry that does not validate is skipped with a warning
products.append(WatchProduct.model_validate(entry))
```

---

## Validation & Type Safety

### Runtime Validation

Pydantic validates all data at runtime:

```python
# Valid
model = DomainModel(field1="value", field2=123)

# Raises ValidationError
model = DomainModel(field1="value", field2="not_a_number")
```

### Type Hints

All models use Python 3.11+ type hints:

```python
from typing import Any

field: str                        # Required string
field: str | None                 # Optional string
field: list[str]                  # List of strings
field: dict[str, Any]             # Dictionary
field: list[NestedModel]          # List of nested models
```

### Constraints

Use Field constraints for validation:

```python
from pydantic import Field

# Number constraints
age: int = Field(ge=0, le=150)              # 0 ≤ age ≤ 150
score: float = Field(gt=0.0, lt=1.0)        # 0.0 < score < 1.0

# String constraints
name: str = Field(min_length=1, max_length=100)
email: str = Field(pattern=r"^[\w\.-]+@[\w\.-]+\.\w+$")

# Collection constraints
tags: list[str] = Field(min_length=1, max_length=10)
```

---

## Model Registry

**Counted on 2026-12-01:** 23 modules under `src/models/`: `base.py` with its 7 classes (`BaseModel` and the 6 that derive from it), and 22 modules with 72 classes that derive from a base model or from another model. The table under "Domain-Specific Models" is the registry; `AGENTS.md` keeps the module count.

---

## Best Practices

### 1. Always Inherit from TimestampedModel

```python
class MyModel(TimestampedModel):  # ✓ Correct
    ...

class MyModel(BaseModel):         # ✗ Avoid (unless no timestamps needed)
    ...
```

### 2. Use Descriptive Field Descriptions

```python
title: str = Field(description="Article title")  # ✓ Helpful
title: str                                        # ✗ No context
```

### 3. Provide Defaults for Optional Fields

```python
field: str | None = Field(default=None)  # ✓ Explicit
field: str | None                         # ✗ Ambiguous
```

### 4. Use Enums for Controlled Values

```python
class Status(str, Enum):                 # ✓ Type-safe
    ACTIVE = "active"
    INACTIVE = "inactive"

status: Status

status: str  # Could be any string       # ✗ Not validated
```

### 5. Validate Complex Fields

```python
@field_validator("url")
@classmethod
def validate_url(cls, v: str) -> str:
    if not v.startswith(("http://", "https://")):
        raise ValueError("URL must start with http:// or https://")
    return v
```

---

## Migration Strategy

Watchtower does not use traditional database migrations. Instead:

1. **Schema Evolution:** Models evolve with optional fields and defaults
2. **Backward Compatibility:** New fields added as optional
3. **Data Validation:** Pydantic validates on read/write
4. **No Database:** File-based JSON storage (no SQL migrations needed)

**Adding New Fields:**
```python
# Old model
class Model(TimestampedModel):
    field1: str

# New model (backward compatible)
class Model(TimestampedModel):
    field1: str
    field2: str | None = Field(default=None)  # New optional field
```

**Reading Old Data:**
```python
# Old JSON: {"id": "...", "field1": "value"}
model = Model(**old_data)  # field2 will be None (default)
```

---

## Related Documentation

- [ETL Development Guide](./technical/ETL_DEVELOPMENT_GUIDE.md) - Using models in ETL pipelines
- [Architecture Overview](./technical/ARCHITECTURE_OVERVIEW.md) - Data flow architecture
- [Repository Pattern](./REPOSITORY_PATTERN.md) - How the dashboard reads the JSON the ETLs write

---

**Last Updated:** 2026-12-01
**Model Count:** 23 modules: `base.py` (7 classes) and 22 modules (72 classes)
**Framework:** Pydantic 2.x (`pydantic>=2.11.5` in `pyproject.toml`)
**Python Version:** 3.11.5+
