"""Models of the model leaderboard (T-038): one row per text model OpenRouter routes, and the two Arena boards.

``model_leaderboard_etl`` validates every file against these models before writing it, so what the Benchmarks tab
reads has the shape described here. Three files, three envelopes:

- ``model_leaderboard_latest.json``: :class:`ModelLeaderboardEnvelopeModel`, one :class:`ModelLeaderboardRowModel` per
  text-to-text model OpenRouter routes: the prices, limits and knowledge cutoff of OpenRouter, the Intelligence Index
  OpenRouter republishes (Artificial Analysis), the release date and the open-weights flag of models.dev and the rating
  of LMArena. :class:`ModelProvenanceModel` says which source gave each field.
- ``llm_leaderboard.json``: :class:`LlmLeaderboardEnvelopeModel`, the text board of LMArena, one
  :class:`ArenaTextEntryModel` per model.
- ``arena_image_latest.json``: :class:`ArenaImageEnvelopeModel`, the ``text_to_image`` board of LMArena, one
  :class:`ArenaImageEntryModel` per model.

Every model is built on ``BaseModel``, not ``TimestampedModel``: the automatic ``created_at`` of the latter is a date
the dashboard reads as the date of the item. ``fetched_at`` is when Watchtower read the sources; a date of a source is
stored under a name of its own (``release_date``, ``leaderboard_publish_date``).

In every envelope the first list-valued key is the one that holds the rows: the data-freshness watcher dates a file
by the first list it holds, so ``sources``, a dictionary, comes before it and no other list is written ahead of it.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field, model_validator

from src.models.base import BaseModel

# A date of a source: the day, or only the month when the source gives no day.
_DATE_PATTERN = r"^\d{4}(-\d{2}(-\d{2})?)?$"


class SourceModel(BaseModel):
    """One source of a file: what the credits line under the table says."""

    name: str = Field(description="Name the dashboard shows for the source")
    url: str = Field(description="Address of the data")
    licence: str = Field(default="", description="Licence of the data as the source states it; empty when it states none")


class ArenaCategoryModel(BaseModel):
    """The rating of one model in one category of an Arena board."""

    rating: float = Field(description="Elo rating of the model in the category")
    votes: int = Field(description="Votes the rating rests on")
    rank: int = Field(description="Position of the model in the category")
    model_name: str = Field(description="Name of the model on the board, as published")


class ArenaRatingModel(BaseModel):
    """The ratings a model of the leaderboard holds on the text board of LMArena; a category is empty when the model is not on that board."""

    overall: ArenaCategoryModel | None = None
    coding: ArenaCategoryModel | None = None
    math: ArenaCategoryModel | None = None


class ModelProvenanceModel(BaseModel):
    """Which source gave each field of a row of the leaderboard: keys of the envelope's ``sources``.

    A field nobody gave has an empty list. ``open_weights`` lists the sources that gave a flag, whether True or False:
    the row is open when any of them says so.
    """

    price: list[str] = Field(default_factory=list, description="Source of the prices")
    intelligence_index: list[str] = Field(default_factory=list, description="Source of the Intelligence Index")
    arena: list[str] = Field(default_factory=list, description="Source of the Arena rating")
    release_date: list[str] = Field(default_factory=list, description="Source of the release date")
    knowledge_cutoff: list[str] = Field(default_factory=list, description="Source of the knowledge cutoff")
    open_weights: list[str] = Field(default_factory=list, description="Sources that gave an open-weights flag")
    context_length: list[str] = Field(default_factory=list, description="Source of the context window")
    max_output_tokens: list[str] = Field(default_factory=list, description="Source of the output limit")


class ModelLeaderboardRowModel(BaseModel):
    """One text-to-text model OpenRouter routes, with what the three sources say of it."""

    id: str = Field(description="Id of the model at OpenRouter")
    name: str = Field(description="Name OpenRouter shows")
    creator: str = Field(description="Vendor prefix of the id, without the ``~`` of an alias")
    open_weights: bool = Field(description="True when models.dev flags the model as open or OpenRouter lists a Hugging Face repository for it")
    release_date: str | None = Field(default=None, pattern=_DATE_PATTERN, description="Release date at models.dev: ``YYYY-MM-DD``, or ``YYYY-MM`` when it gives no day")
    knowledge_cutoff: str | None = Field(default=None, description="Knowledge cutoff as the source writes it (a date or a month)")
    context_length: int | None = Field(default=None, gt=0, description="Context window in tokens")
    max_output_tokens: int | None = Field(default=None, gt=0, description="Greatest output in tokens")
    price_input_per_1m: float | None = Field(default=None, ge=0, description="USD per million input tokens")
    price_output_per_1m: float | None = Field(default=None, ge=0, description="USD per million output tokens")
    price_cache_read_per_1m: float | None = Field(default=None, ge=0, description="USD per million cached input tokens read")
    price_blended_3_to_1: float | None = Field(default=None, ge=0, description="USD per million tokens at three input tokens per output token")
    intelligence_index: float | None = Field(default=None, ge=0, le=100, description="Intelligence Index (0-100) that OpenRouter republishes")
    aa_sub_indexes: dict[str, float] = Field(default_factory=dict, description="The other indexes published next to the Intelligence Index, under the names of the source")
    price_per_image: float | None = Field(default=None, gt=0, description="USD per image, when OpenRouter bills the model per image")
    arena: ArenaRatingModel | None = Field(default=None, description="Ratings on the text board of LMArena; empty when the model is on none of its categories")
    provenance: ModelProvenanceModel = Field(default_factory=ModelProvenanceModel, description="Which source gave each field")


class ModelLeaderboardEnvelopeModel(BaseModel):
    """``model_leaderboard_latest.json``: every text-to-text model OpenRouter routes."""

    source: str = Field(default="model_leaderboard", description="Name of the dataset")
    sources: dict[str, SourceModel] = Field(description="Sources that gave something to the file, by key; the values of ``provenance`` are its keys")
    fetched_at: str = Field(description="When Watchtower read the sources (ISO 8601, UTC)")
    count: int = Field(description="Rows in ``models``")
    stats: dict[str, int] = Field(default_factory=dict, description="Counts of the run: rows kept and dropped per source, and how each join went")
    models: list[ModelLeaderboardRowModel] = Field(description="One row per model, in the order of OpenRouter")

    @model_validator(mode="after")
    def _check_rows(self) -> ModelLeaderboardEnvelopeModel:
        if self.count != len(self.models):
            raise ValueError(f"count is {self.count} but the file holds {len(self.models)} models")
        known = set(self.sources)
        seen: set[str] = set()
        for row in self.models:
            if row.id in seen:
                raise ValueError(f"model {row.id} appears twice")
            seen.add(row.id)
            for field, keys in row.provenance.model_dump().items():
                unknown = sorted(set(keys) - known)
                if unknown:
                    raise ValueError(f"provenance of {row.id} names sources the envelope does not list: {field}={unknown}")
        return self


class ArenaTextEntryModel(BaseModel):
    """One model of the text board of LMArena, with its rating in each category it is on."""

    model: str = Field(description="Name of the model on the board, as published")
    organization: str | None = Field(default=None, description="Organization as the board writes it")
    license: str | None = Field(default=None, description="Licence as the board writes it")
    rating: float | None = Field(default=None, description="Rating in the overall category; empty when the model is not on it")
    votes: int | None = Field(default=None, description="Votes behind the overall rating")
    rank: int | None = Field(default=None, description="Position in the overall category")
    categories: dict[str, ArenaCategoryModel] = Field(default_factory=dict, description="One entry per category the model is on: ``overall``, ``coding``, ``math``")
    leaderboard_publish_date: str | None = Field(default=None, pattern=_DATE_PATTERN, description="Date the board was published, as the row says; empty when the row says none")
    openrouter_id: str | None = Field(default=None, description="Id of the model at OpenRouter when the names matched; empty otherwise")

    @model_validator(mode="after")
    def _check_overall(self) -> ArenaTextEntryModel:
        overall = self.categories.get("overall")
        if overall is not None and (self.rating, self.votes, self.rank) != (overall.rating, overall.votes, overall.rank):
            raise ValueError("rating, votes and rank must repeat the overall category")
        return self


class ArenaImageEntryModel(BaseModel):
    """One model of the ``text_to_image`` board of LMArena."""

    model_name: str = Field(description="Name of the model on the board, as published")
    organization: str | None = Field(default=None, description="Organization as the board writes it")
    license: str | None = Field(default=None, description="Licence as the board writes it")
    rating: float = Field(description="Elo rating in the overall category")
    votes: int = Field(description="Votes the rating rests on")
    rank: int = Field(description="Position in the overall category")
    price_per_image: float | None = Field(default=None, gt=0, description="USD per image when OpenRouter bills the model per image")
    openrouter_id: str | None = Field(default=None, description="Id of the model at OpenRouter when the names matched; empty otherwise")
    leaderboard_publish_date: str | None = Field(default=None, pattern=_DATE_PATTERN, description="Date the board was published, as the row says; empty when the row says none")


class ArenaBoardEnvelopeModel(BaseModel):
    """What the two Arena files share: the board, its date and who gave what."""

    source: str = Field(description="Name of the dataset")
    sources: dict[str, SourceModel] = Field(description="Sources that gave something to the file, by key")
    fetched_at: str = Field(description="When Watchtower read the sources (ISO 8601, UTC)")
    category: str = Field(description="Config of the dataset the board comes from: ``text`` or ``text_to_image``")
    leaderboard_publish_date: str | None = Field(default=None, pattern=_DATE_PATTERN, description="Publication date of the board: the newest of its rows; empty when no row says one")
    board_size: int | None = Field(default=None, description="Rows the source says the category has; the file holds its first page")
    count: int = Field(description="Rows the file holds")
    field_sources: dict[str, str] = Field(default_factory=dict, description="Which source gave each field outside the board, e.g. ``price_per_image``")

    def _check_count(self, rows: list[Any]) -> None:
        if self.count != len(rows):
            raise ValueError(f"count is {self.count} but the file holds {len(rows)} rows")
        for field, key in self.field_sources.items():
            if key not in self.sources:
                raise ValueError(f"field_sources names a source the envelope does not list: {field}={key}")


class LlmLeaderboardEnvelopeModel(ArenaBoardEnvelopeModel):
    """``llm_leaderboard.json``: the text board of LMArena (overall, coding and math)."""

    scores: list[ArenaTextEntryModel] = Field(description="One entry per model, by position in the overall category")

    @model_validator(mode="after")
    def _check_scores(self) -> LlmLeaderboardEnvelopeModel:
        self._check_count(self.scores)
        names = [entry.model for entry in self.scores]
        if len(set(names)) != len(names):
            raise ValueError("a model appears twice in scores")
        return self


class ArenaImageEnvelopeModel(ArenaBoardEnvelopeModel):
    """``arena_image_latest.json``: the ``text_to_image`` board of LMArena."""

    models: list[ArenaImageEntryModel] = Field(description="One entry per model, by position in the overall category")

    @model_validator(mode="after")
    def _check_models(self) -> ArenaImageEnvelopeModel:
        self._check_count(self.models)
        names = [entry.model_name for entry in self.models]
        if len(set(names)) != len(names):
            raise ValueError("a model appears twice in models")
        return self
