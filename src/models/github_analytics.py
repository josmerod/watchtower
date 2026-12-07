"""Models for GitHub Analytics data sources.

Part of Phase 1 ETL implementation for GitHub repositories analytics.
Includes: Trendshift.io, Ossinsight, LibHunt, BestOfJS, Python Package Explorer.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field, field_validator

from src.models.base import Stamp, TimestampedModel
from src.utils.datetime_utils import naive_utc, utc_now


class TrendDirection(StrEnum):
    """Trend direction for repositories."""

    RISING = "rising"
    STABLE = "stable"
    DECLINING = "declining"
    UNKNOWN = "unknown"


class GithubRepoModel(TimestampedModel):
    """Enhanced model for GitHub repository analytics data.

    Aggregates data from multiple GitHub analytics platforms.
    """

    # Core repository fields
    repo_id: str = Field(description="Repository unique ID")
    name: str = Field(description="Repository name")
    full_name: str = Field(description="Full repository name (owner/repo)")
    url: str = Field(description="Repository URL")
    description: str | None = Field(default=None, description="Repository description")

    # Owner information
    owner_id: str = Field(description="Repository owner ID")
    owner_name: str = Field(description="Repository owner name")
    owner_type: str = Field(description="Owner type (user, organization)")

    # Statistics
    stars_count: int = Field(default=0, ge=0, description="GitHub stars")
    forks_count: int = Field(default=0, ge=0, description="GitHub forks")
    watchers_count: int = Field(default=0, ge=0, description="GitHub watchers")
    open_issues_count: int = Field(default=0, ge=0, description="Open GitHub issues")

    # Language and topics
    primary_language: str | None = Field(default=None, description="Primary programming language")
    languages: dict[str, int] = Field(default_factory=dict, description="Language usage bytes")
    topics: list[str] = Field(default_factory=list, description="Repository topics")

    # Trending metrics
    trend_direction: TrendDirection = Field(default=TrendDirection.UNKNOWN, description="Trend direction")
    trend_score: float | None = Field(default=None, ge=0, le=100, description="Trend score")
    position: int | None = Field(default=None, ge=1, description="Trending position")
    daily_stars: int | None = Field(default=None, ge=0, description="Stars gained today")

    # Activity metrics
    commits_count: int | None = Field(default=None, ge=0, description="Total commits")
    contributors_count: int | None = Field(default=None, ge=0, description="Number of contributors")
    releases_count: int | None = Field(default=None, ge=0, description="Number of releases")
    last_commit_at: datetime | None = Field(default=None, description="Last commit timestamp")
    last_release_at: datetime | None = Field(default=None, description="Last release timestamp")

    # Creation, update and push: the dates of the source as the ETL read them, or nothing. No validator fills them: the clock of the run is in ``scraped_at``.
    created_at: datetime | None = Field(default=None, description="Repository creation date")  # type: ignore[assignment]  # pydantic permits narrowing the base's datetime
    updated_at: datetime | None = Field(default=None, description="Last update date")
    pushed_at: datetime | None = Field(default=None, description="Last push date")
    scraped_at: Stamp = Field(default_factory=utc_now, description="When data was scraped")

    # License
    license_key: str | None = Field(default=None, description="License SPDX key")
    license_name: str | None = Field(default=None, description="License name")

    # Size metrics
    size: int | None = Field(default=None, ge=0, description="Repository size in KB")

    # Source platform
    data_source: str = Field(description="Data source platform (trendshift, ossinsight, etc.)")

    # Identifiers
    original_id: str = Field(description="Original unique identifier")

    # Extended metadata
    metadata: dict[str, Any] | None = Field(default=None, description="Additional platform-specific data")

    @field_validator("updated_at", mode="before")
    @classmethod
    def set_updated_at(cls, v: datetime | None) -> datetime | None:  # type: ignore[override]  # the field is a date of the source here, so None is a valid answer, unlike in the base
        """Keep ``updated_at`` as it came: the date of GitHub, or nothing.

        A validator is bound by the name of its function, so this model inherited the one of ``TimestampedModel``, which
        fills an empty ``updated_at`` with the clock. Here the field is a date of the source, typed ``datetime``: the
        clock landed in it naive, and a dump wrote it without its zone. Declared again under the same name, this one
        takes the place of the base's for this model (``Tests/unit/test_retyped_stamps.py``).

        Args:
            v: The date as the ETL read it, or ``None`` when the answer carries none.

        Returns:
            The value as it came.
        """
        return v

    @property
    def is_trending(self) -> bool:
        """Check if repository is trending.

        Returns:
            True if repository is trending.
        """
        return self.trend_direction == TrendDirection.RISING

    @property
    def age_days(self) -> int | None:
        """Calculate repository age in days.

        The creation date is the source's and names its zone or not (T-409): both give the same age.

        Returns:
            Age in days or None.
        """
        if self.created_at:
            delta = utc_now() - naive_utc(self.created_at)
            return delta.days
        return None


class GithubAnalyticsMetricsModel(TimestampedModel):
    """Model for GitHub analytics ETL metrics."""

    # Discovery metrics
    total_repos_discovered: int = Field(default=0, description="Total repositories discovered")
    new_repos_this_run: int = Field(default=0, description="New repositories this run")
    trending_repos: int = Field(default=0, description="Number of trending repos")

    # Language breakdown
    language_distribution: dict[str, int] = Field(default_factory=dict, description="Repos by language")
    topic_distribution: dict[str, int] = Field(default_factory=dict, description="Repos by topic")

    # Statistics
    total_stars: int = Field(default=0, description="Total stars across all repos")
    total_forks: int = Field(default=0, description="Total forks across all repos")
    avg_stars: float | None = Field(default=None, description="Average stars per repo")

    # Platform source
    platform_counts: dict[str, int] = Field(default_factory=dict, description="Repos by data source platform")

    # Extended metadata
    metadata: dict[str, Any] | None = Field(default=None, description="Additional metrics")
