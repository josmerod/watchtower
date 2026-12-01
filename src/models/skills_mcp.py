"""Models of the Skills & MCPs tab (T-141): what each ranking says about one skill, server or repository.

Six public rankings feed the tab, read without a key: skills.sh (three periods), the Smithery registry, the mcp.so
Top 100, the GitHub MCP Registry, the artifacta Top 100 and two lists of Linkly "Best Skills". Each has a model
built on :class:`RankedItemModel`, which holds the columns the table shows whichever the source.

Every model is built on ``BaseModel``, not ``TimestampedModel``: the automatic ``created_at`` of the latter is a date
the dashboard reads as the date of the item, and a ranking has no publication date. What dates a record is
``snapshot_at``, when Watchtower read the ranking, and ``first_seen``, the first run that listed the item (kept from
the previous file).

Field names avoid the ones the dashboard reads as dates of an item (``created_at``, ``updated_at``): a date of the
source is stored under a name of its own (``registered_at``, ``repo_updated_at``, ``pushed_at``).
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class RankedItemModel(BaseModel):
    """What every ranking of the tab says of one item: the columns the table shows, whichever the source.

    ``url`` is what identifies an item from one run to the next (``first_seen``), what the star saves and what
    the loader deduplicates on, so each model fills it with the steadiest address the source gives.
    """

    source: str = Field(description="Name the dashboard shows for the ranking")
    title: str = Field(description="What the table titles, saves and searches")
    url: str = Field(description="Where the item lives: its page at the source, or its repository")
    author: str = Field(default="", description="Who publishes it: owner, organization or vendor; empty when the source gives none")
    description: str = Field(default="", description="Short description; empty when the source gives none")
    platform: str = Field(default="", description="Registry or platform the item comes from, when a ranking mixes several; else the source itself")
    rank: int | None = Field(default=None, ge=1, description="Position in the ranking; empty when the source gives none")
    snapshot_at: datetime = Field(description="When Watchtower read the ranking")
    first_seen: datetime = Field(description="First run that listed the item on this ranking")


# --- skills.sh ----------------------------------------------------------------------------------------------
# The three rankings skills.sh publishes: installs of the last 24 hours ("trending", the site's "Trending (24h)"),
# installs of the last hour ("hot": "compare the last hour to the same hour yesterday") and installs since the
# beginning ("all_time").
SkillsShPeriod = Literal["trending", "hot", "all_time"]


class SkillsShSkillModel(RankedItemModel):
    """One skill of a skills.sh ranking.

    ``installs`` is what that ranking counts: 24-hour installs on Trending, installs of the last hour on Hot and
    total installs on All time. A ranking has no description and no date, so the record has neither.
    """

    skill_id: str = Field(description="Name of the skill at its source, with which its page is reached")
    repository: str = Field(default="", description="owner/repo the skill is published from; empty when the source is a domain")
    period: SkillsShPeriod = Field(description="Ranking the skill is on")
    installs: int | None = Field(default=None, description="Installs the ranking counts (see the class docstring)")
    installs_yesterday: int | None = Field(default=None, description="Installs in the same hour of the day before; Hot only")
    change: int | None = Field(default=None, description="Installs of the last hour minus those of the same hour yesterday: the figure Hot ranks by")
    weekly_installs: list[int] = Field(default_factory=list, description="Installs per week, oldest first; All time only")
    is_official: bool = Field(default=False, description="Whether skills.sh marks the skill as official")


# --- Smithery -----------------------------------------------------------------------------------------------


class SmitheryServerModel(RankedItemModel):
    """One server of the Smithery registry.

    The registry answers its own ranking (verified servers first, then the rest by an internal popularity); the
    ETL re-sorts the rows it answers by ``use_count``, which is the figure the tab shows, and keeps the registry's
    position in ``registry_rank``.
    """

    qualified_name: str = Field(description="Name of the server at the registry, with which its page is reached")
    use_count: int | None = Field(default=None, description="Times the server was used, as the registry counts")
    registry_rank: int | None = Field(default=None, ge=1, description="Position the registry answered the server at")
    verified: bool = Field(default=False, description="Whether the registry marks the server as verified")
    by_smithery: bool = Field(default=False, description="Whether Smithery itself maintains the server")
    homepage: str = Field(default="", description="Site the registry names for the server; empty when it gives none")
    registered_at: datetime | None = Field(default=None, description="When the server entered the registry")


# --- mcp.so -------------------------------------------------------------------------------------------------


class McpSoServerModel(RankedItemModel):
    """One server of the mcp.so Top 100: a composite rank (search demand 50 %, GitHub stars 35 %, quality checks 15 %)."""

    slug: str = Field(description="Name of the server's page at mcp.so")
    searches_per_month: int | None = Field(default=None, description="Searches on mcp.so per month, as the page rounds them")
    stars: int | None = Field(default=None, description="GitHub stars, as the page rounds them")
    score: int | None = Field(default=None, description="The composite score of the ranking")
    data_as_of: str = Field(default="", description="Day the page says its figures are of (YYYY-MM-DD)")


# --- GitHub MCP Registry ------------------------------------------------------------------------------------


class GithubMcpServerModel(RankedItemModel):
    """One server of the MCP Registry of GitHub (github.com/mcp), ranked by stars.

    The source stores the server's version in a field it calls ``created_at``; it is kept as ``version``.
    """

    registry_name: str = Field(description="Name of the server in the registry (io.github.<owner>/<repo>)")
    repository: str = Field(description="owner/repo of the repository the server lives in")
    version: str = Field(default="", description="Server version as the registry lists it; empty when it gives none")
    stars: int | None = Field(default=None, description="GitHub stars")
    language: str = Field(default="", description="Primary language of the repository; empty when it gives none")
    license: str = Field(default="", description="License of the repository, as GitHub names it; empty when it gives none")
    topics: list[str] = Field(default_factory=list, description="Repository topics")
    pushed_at: datetime | None = Field(default=None, description="Last push to the repository")
    repo_updated_at: datetime | None = Field(default=None, description="Last update of the repository, as GitHub dates it")
    listed_total: int | None = Field(default=None, description="Servers the registry lists in all (the page shows the first 30)")


# --- artifacta ----------------------------------------------------------------------------------------------


class ArtifactaServerModel(RankedItemModel):
    """One server of the artifacta Top 100, built from the official MCP registry and ranked by stars, npm downloads and recency."""

    registry_name: str = Field(description="Name of the server in the official registry")
    repository: str = Field(description="owner/repo of the repository the server lives in")
    stars: int | None = Field(default=None, description="GitHub stars")
    npm_package: str = Field(default="", description="npm package of the server; empty when it has none")
    weekly_downloads: int | None = Field(default=None, description="npm downloads per week; empty when it has no package")
    pushed_at: datetime | None = Field(default=None, description="Last push to the repository")
    score: float | None = Field(default=None, description="Score of the ranking (0 to 100)")
    generated_at: datetime | None = Field(default=None, description="When artifacta generated the ranking; it does every other day")


# --- Linkly "Best Skills" -----------------------------------------------------------------------------------

LinklyList = Literal["best_100", "top_repos"]


class LinklySkillModel(RankedItemModel):
    """One skill of Linkly's Best 100, ranked by its ``wis`` score across skills.sh, ClawHub and skillhub.cn."""

    skill_key: str = Field(description="Key Linkly gives the skill (ss:, ch: or sh: plus its name at the platform)")
    listing: LinklyList = Field(default="best_100", description="Linkly list the record comes from")
    skill: str = Field(description="Name of the skill")
    vendor: str = Field(default="", description="Publisher as Linkly names it")
    repository: str = Field(default="", description="owner/repo the skill is published from; empty when Linkly gives none")
    repo_url: str = Field(default="", description="Repository on GitHub; empty when Linkly gives none")
    installs: int | None = Field(default=None, description="Installs on skills.sh; empty when not measured")
    downloads_clawhub: int | None = Field(default=None, description="Downloads on ClawHub; empty when not measured")
    downloads_skillhub: int | None = Field(default=None, description="Downloads on skillhub.cn; empty when not measured")
    score: float | None = Field(default=None, description="wis score of the ranking (0 to 100)")
    category: str = Field(default="", description="Category Linkly files the skill under")
    rank_change_7d: int | None = Field(default=None, description="Positions gained (negative) or lost (positive) in seven days; empty when not measured")


class LinklyRepoModel(RankedItemModel):
    """One repository of Linkly's list of skill repositories, ranked by stars."""

    repository: str = Field(description="owner/repo")
    stars: int | None = Field(default=None, description="GitHub stars")
    stars_1d: int | None = Field(default=None, description="Stars gained in a day; empty for a repository new on the list")
    pushed_at: datetime | None = Field(default=None, description="Last push to the repository (the day)")
    skills_tracked: int | None = Field(default=None, description="Skills Linkly tracks in the repository; empty when it gives none")
    topics: list[str] = Field(default_factory=list, description="Repository topics")
    rank_change_7d: int | None = Field(default=None, description="Positions gained (negative) or lost (positive) in seven days; empty when not measured")
