"""Base models for Watchtower with common functionality."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel as PydanticBaseModel
from pydantic import BeforeValidator, Field, PlainSerializer, field_validator

from src.utils.datetime_utils import naive_utc, read_stamp, utc_now, utc_stamp


def _stamp_in(value: object) -> object:
    """A stamp as it comes: text or a moment leaves here without its zone, in UTC; anything else goes on to pydantic."""
    if isinstance(value, str) and value.strip():
        return read_stamp(value)
    if isinstance(value, datetime):
        return naive_utc(value)
    return value


# A stamp of Watchtower's own (``scraped_at``, ``created_at``, ``first_seen``...): in memory it is the naive UTC clock
# of the models, and a dump writes it naming its zone, in the JSON mode and in the Python mode alike, because the ETLs
# write ``model_dump()`` through ``json.dump(default=str)`` as often as ``model_dump(mode="json")`` (T-409). A stamp
# read from a file comes in without its zone whichever way the file says it.
Stamp = Annotated[datetime, BeforeValidator(_stamp_in), PlainSerializer(utc_stamp, when_used="unless-none", return_type=str)]


class BaseModel(PydanticBaseModel):
    """Base model with common configuration and methods."""

    model_config = {
        # Allow field population by name and alias
        "populate_by_name": True,
        # Validate assignment (validate on attribute assignment)
        "validate_assignment": True,
        # Use enum values instead of enum names
        "use_enum_values": True,
        # Generate schema with examples
        "json_schema_extra": {"examples": []},
    }

    def dict_without_none(self, **kwargs) -> dict[str, Any]:
        """Return dictionary representation excluding None values.

        Args:
            **kwargs: Additional arguments for model_dump().

        Returns:
            Dictionary without None values.
        """
        return {k: v for k, v in self.model_dump(**kwargs).items() if v is not None}

    def update_from_dict(self, data: dict[str, Any]) -> BaseModel:
        """Update model from dictionary, returning new instance.

        Args:
            data: Dictionary with updated values.

        Returns:
            New model instance with updated values.
        """
        current_data = self.model_dump()
        current_data.update(data)
        return self.__class__(**current_data)


class TimestampedModel(BaseModel):
    """Base model with automatic timestamp fields."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), description="Unique identifier")
    created_at: Stamp = Field(default_factory=utc_now, description="Creation timestamp")
    updated_at: Stamp | None = Field(default=None, description="Last update timestamp")

    # Deduplication fields
    duplicate_group_id: str | None = Field(default=None, description="ID of duplicate group if item is a duplicate")
    is_duplicate: bool = Field(default=False, description="Whether this item is marked as a duplicate")
    quality_score: float | None = Field(default=None, description="Quality score (0.0-100.0) for prioritization")

    @field_validator("updated_at", mode="before")
    @classmethod
    def set_updated_at(cls, v: datetime | None) -> datetime:
        """Fill ``updated_at`` with the clock when the build hands it an empty value.

        A validator runs on a value that is handed over, not on a default: a record built without ``updated_at`` keeps
        ``None``, and one built with ``updated_at=None``, ``""`` or ``0`` gets the clock of the models, whether or not
        anything was updated. The same on a later assignment of ``None``, the model validating on assignment. A model
        whose ``updated_at`` is a date of the source and not a stamp of ours declares a validator of this name that
        returns the value as it came.

        Args:
            v: The value the build or the assignment hands over.

        Returns:
            The value as it came, or the clock when it is empty.
        """
        return v or utc_now()


class StatusModel(BaseModel):
    """Model for status information."""

    status: str = Field(description="Status value")
    message: str | None = Field(default=None, description="Status message")
    details: dict[str, Any] | None = Field(default=None, description="Additional status details")
    timestamp: Stamp = Field(default_factory=utc_now, description="Status timestamp")


class ErrorModel(BaseModel):
    """Model for error information."""

    error_code: str = Field(description="Error code")
    error_message: str = Field(description="Error message")
    error_type: str = Field(description="Error type/class")
    traceback: str | None = Field(default=None, description="Error traceback")
    context: dict[str, Any] | None = Field(default=None, description="Additional error context")
    timestamp: Stamp = Field(default_factory=utc_now, description="Error timestamp")


class PaginationModel(BaseModel):
    """Model for pagination information."""

    page: int = Field(ge=1, description="Current page number")
    page_size: int = Field(ge=1, le=1000, description="Items per page")
    total_items: int = Field(ge=0, description="Total number of items")
    total_pages: int = Field(ge=0, description="Total number of pages")
    has_next: bool = Field(description="Whether next page exists")
    has_previous: bool = Field(description="Whether previous page exists")

    @field_validator("total_pages", mode="before")
    @classmethod
    def calculate_total_pages(cls, v: int, info) -> int:
        """Calculate total pages from total items and page size.

        Args:
            v: Current total_pages value.
            info: Validation info with other field values.

        Returns:
            Calculated total pages.
        """
        data = info.data if hasattr(info, "data") else {}
        if "total_items" in data and "page_size" in data:
            total_items = data["total_items"]
            page_size = data["page_size"]
            return (total_items + page_size - 1) // page_size
        return v

    @field_validator("has_next", mode="before")
    @classmethod
    def calculate_has_next(cls, v: bool, info) -> bool:
        """Calculate if next page exists.

        Args:
            v: Current has_next value.
            info: Validation info with other field values.

        Returns:
            Whether next page exists.
        """
        data = info.data if hasattr(info, "data") else {}
        if "page" in data and "total_pages" in data:
            return data["page"] < data["total_pages"]
        return v

    @field_validator("has_previous", mode="before")
    @classmethod
    def calculate_has_previous(cls, v: bool, info) -> bool:
        """Calculate if previous page exists.

        Args:
            v: Current has_previous value.
            info: Validation info with other field values.

        Returns:
            Whether previous page exists.
        """
        data = info.data if hasattr(info, "data") else {}
        if "page" in data:
            return data["page"] > 1
        return v


class PaginatedResponse(BaseModel):
    """Generic paginated response model."""

    items: list = Field(description="List of items")
    pagination: PaginationModel = Field(description="Pagination information")
    metadata: dict[str, Any] | None = Field(default=None, description="Additional response metadata")


class AIEnhancedModel(BaseModel):
    """Mixin for models that support AI enrichment."""

    ai_summary: str | None = Field(default=None, description="AI-generated summary")
    ai_tags: list[str] | None = Field(default=None, description="AI-generated tags")
    ai_insight: str | None = Field(default=None, description="AI-generated key insight or 'why it matters'")
    ai_enriched_at: Stamp | None = Field(default=None, description="Timestamp of enrichment")
