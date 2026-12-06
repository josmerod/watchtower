"""Data models for news articles."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any
from urllib.parse import urlparse

from pydantic import ConfigDict, Field, HttpUrl, ValidationInfo, field_validator

from src.models.base import Stamp, TimestampedModel
from src.utils.datetime_utils import naive_utc, utc_now


class ArticleStatus(StrEnum):
    """Article status enumeration."""

    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"
    DELETED = "deleted"


class ContentLanguage(StrEnum):
    """Content language enumeration."""

    EN = "en"
    ES = "es"
    FR = "fr"
    DE = "de"
    IT = "it"
    PT = "pt"
    RU = "ru"
    ZH = "zh"
    JA = "ja"
    KO = "ko"


class NewsArticleModel(TimestampedModel):
    """Model for news articles."""

    # Core content
    title: str = Field(description="Article title")
    url: HttpUrl = Field(description="Article URL")
    content: str | None = Field(default=None, description="Article content/summary")
    excerpt: str | None = Field(default=None, description="Article excerpt")

    # Publication info
    published_at: datetime | None = Field(default=None, description="Original publication timestamp")
    author: str | None = Field(default=None, description="Article author")
    source_name: str = Field(description="Source name")
    source_id: str | None = Field(default=None, description="Source feed ID")

    # Categorization
    category: str | None = Field(default=None, description="Article category")
    tags: list[str] = Field(default=[], description="Article tags")
    language: ContentLanguage = Field(default=ContentLanguage.EN, description="Article language")

    # Metadata
    status: ArticleStatus = Field(default=ArticleStatus.PUBLISHED, description="Article status")
    word_count: int | None = Field(default=None, ge=0, description="Word count", validate_default=True)
    reading_time_minutes: int | None = Field(default=None, ge=0, description="Estimated reading time in minutes", validate_default=True)

    # Social/engagement metrics
    comments_count: int | None = Field(default=None, ge=0, description="Number of comments")
    likes_count: int | None = Field(default=None, ge=0, description="Number of likes/upvotes")
    shares_count: int | None = Field(default=None, ge=0, description="Number of shares")

    # Technical metadata
    original_id: str | None = Field(default=None, description="Original ID from source")
    checksum: str | None = Field(default=None, description="Content checksum for deduplication")
    scraped_at: Stamp = Field(default_factory=utc_now, description="When article was scraped")

    # Processing metadata
    processed: bool = Field(default=False, description="Whether article has been processed")
    processing_notes: str | None = Field(default=None, description="Processing notes or errors")

    # Additional data
    metadata: dict[str, Any] | None = Field(default=None, description="Additional metadata from source")

    @field_validator("title")
    @classmethod
    def validate_title(cls, v: str) -> str:
        """Validate and clean title.

        Args:
            v: Title to validate.

        Returns:
            Cleaned title.
        """
        if not v or not v.strip():
            raise ValueError("Title cannot be empty")
        return v.strip()

    @field_validator("content")
    @classmethod
    def validate_content(cls, v: str | None) -> str | None:
        """Validate and clean content.

        Args:
            v: Content to validate.

        Returns:
            Cleaned content.
        """
        if v:
            return v.strip()
        return v

    @field_validator("word_count", mode="before")
    @classmethod
    def calculate_word_count(cls, v: int | None, info: ValidationInfo) -> int | None:
        """Calculate word count from content if not provided.

        Args:
            v: Current word count value.
            info: Validation context holding the sibling field values.

        Returns:
            Word count.
        """
        if v is not None:
            return v

        content = info.data.get("content")
        if content:
            return len(content.split())
        return None

    @field_validator("reading_time_minutes", mode="before")
    @classmethod
    def calculate_reading_time(cls, v: int | None, info: ValidationInfo) -> int | None:
        """Calculate reading time based on word count.

        Args:
            v: Current reading time value.
            info: Validation context holding the sibling field values.

        Returns:
            Estimated reading time in minutes.
        """
        if v is not None:
            return v

        word_count = info.data.get("word_count")
        if word_count:
            # Average reading speed: 200 words per minute
            return max(1, word_count // 200)
        return None

    def is_recent(self, hours: int = 24) -> bool:
        """Check if article was published recently.

        The publication date is the source's and names its zone or not (T-409): both give the same answer.

        Args:
            hours: Number of hours to consider as recent.

        Returns:
            True if article is recent.
        """
        if not self.published_at:
            return False

        delta = utc_now() - naive_utc(self.published_at)
        return delta.total_seconds() < (hours * 3600)

    def get_domain(self) -> str:
        """Get the domain from the article URL.

        Returns:
            Domain name.
        """
        parsed = urlparse(str(self.url))
        return parsed.netloc

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "title": "New AI Model Achieves Breakthrough in Natural Language",
                    "url": "https://example.com/ai-breakthrough",
                    "content": "Researchers have developed a new AI model...",
                    "published_at": "2024-01-15T10:30:00Z",
                    "author": "Jane Doe",
                    "source_name": "Tech News",
                    "category": "artificial-intelligence",
                    "tags": ["ai", "machine-learning", "nlp"],
                    "language": "en",
                    "word_count": 500,
                    "comments_count": 42,
                }
            ]
        }
    )
