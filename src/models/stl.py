"""Printable models of Printables and MakerWorld (T-152): what the two STL ETLs store."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from .base import BaseModel

# The two sites the STL trackers read, and the two listings each of them gives.
StlSite = Literal["printables", "makerworld"]
StlList = Literal["popular", "newest"]


class StlModel(BaseModel):
    """One printable model of a listing of Printables or MakerWorld, as the STL ETLs store it (T-152).

    Every field is what the site says about the model, except the two Watchtower
    dates: ``snapshot_at`` is when the listing was read, and ``first_seen`` is
    the first run that saw the model on a listing of its site (kept from the
    previous files, the oldest sighting of the two listings; named as the date
    chains of the dashboard read it). The day the model was published is kept
    apart, in ``model_published_at``: a name no date chain of the dashboard
    reads, so the garden orders a listing by when Watchtower met each model
    (the order of the site among the models of one run) and badges the
    newcomers, not by a publication date that would scatter a popularity
    ranking.

    Built on ``BaseModel``, not ``TimestampedModel``: the automatic
    ``created_at`` of the latter is a date Knowledge Garden reads as the date
    of the item.
    """

    source: str = Field(description="Name the dashboard shows for the site: Printables or MakerWorld")
    site: StlSite = Field(description="Site the model is on")
    listing: StlList = Field(description="Listing the model was read from: the most popular or the newest")
    title: str = Field(description="Name of the model: what Knowledge Garden titles, saves and searches")
    url: str = Field(description="Page of the model on its site")
    summary: str = Field(default="", description="What the author says of the model, plain text; empty when the site gives none")
    author: str = Field(default="", description="Display name of the author; empty when the site gives none")
    author_handle: str = Field(default="", description="Handle of the author on the site; empty when the site gives none")
    likes_count: int | None = Field(default=None, description="Likes; empty when the site gives none")
    downloads_count: int | None = Field(default=None, description="Downloads; empty when the site gives none")
    makes_count: int | None = Field(default=None, description="Makes: prints the users reported; empty when the site gives none")
    remixes_count: int | None = Field(default=None, description="Remixes; empty when the site publishes none")
    collections_count: int | None = Field(default=None, description="Collections the model was added to; empty when the site gives none")
    rank: int = Field(ge=1, description="Position on the listing as the site ordered it, excluded models included")
    license: str = Field(default="", description="License of the model as the site names it; empty when it gives none")
    tags: list[str] = Field(default_factory=list, description="Tags of the model")
    model_published_at: datetime | None = Field(default=None, description="When the model was published on the site; empty when it gives none")
    model_id: str = Field(default="", description="Id of the model at the site; empty when the site gives none")
    snapshot_at: datetime = Field(description="When Watchtower read the listing")
    first_seen: datetime = Field(description="First run that saw the model on a listing of its site")
    content_type: str = Field(default="stl_model", description="Kind of item")
