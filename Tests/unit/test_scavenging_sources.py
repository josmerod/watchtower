"""Unit tests for the config-driven Scavenging tab sources (T-067).

Covers: canonical-path reads via SCAVENGING_SOURCES, the deprecated
data/scavenging/ legacy fallback when a canonical is missing, adapter
normalization of canonical model dumps, empty-state rendering, and
multi-source rendering. All paths point at tmp_path fixtures — no real
data/ files are touched.

Viajeros Piratas is the one source without a fallback (T-417): its entry
names the file its ETL writes alone, and the old file under data/scavenging/,
which nothing has rewritten since 2026-08-28, no longer reaches the tab.
"""

import json
from pathlib import Path

import pytest

import src.web.dashboard.components.scavenging_tab as scavenging_tab
from src.web.dashboard.components.scavenging_tab import (
    _adapt_gumroad_product,
    _adapt_travel_deal,
    discover_categories,
    get_scavenging_data,
    render_scavenging_tab,
)

# --- Fixture payloads ---------------------------------------------------------

# Scavenging display shape (what legacy files and the RSS/audible/humble/epic
# canonical files contain).
RSS_RECORD = {"title": "Course item", "link": "https://example.com/t/1", "published": "2026-08-20T10:00:00+00:00", "summary": "A torrent", "category": "courses", "source": "ipt"}

# Canonical GumroadProduct dump (data/gumroad_scraper/output/ shape).
GUMROAD_DUMP = {
    "product_id": "p1",
    "name": "Free Ebook",
    "price": "Free",
    "seller": "Seller Co",
    "description": "A free ebook",
    "url": "https://gumroad.com/l/p1",
    "fetched_at": "2026-08-21T09:00:00",
    "parsed_at": "2026-08-21T09:00:05",
}

# Canonical TravelDeal dump (data/viajeros_piratas/output/ shape).
VIAJEROS_DUMP = {
    "deal_id": "vp_1_1",
    "title": "Hotel Maldivas",
    "description": "Viaje a Maldivas",
    "price": 199.0,
    "currency": "EUR",
    "raw_price": "Desde 199€",
    "category": "hotel",
    "url": "https://www.viajerospiratas.es/oferta/1",
    "published_at": "2026-08-19T08:00:00",
    "fetched_at": "2026-08-20T08:00:00",
    "parsed_at": "2026-08-20T08:01:00",
    "page_number": 1,
    "position": 1,
    "source": "viajeros_piratas",
}


def _write_json(path, payload) -> str:
    """Write a JSON list payload and return the string path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def _patch_sources(monkeypatch, sources) -> None:
    """Replace the module-level SCAVENGING_SOURCES with test entries."""
    monkeypatch.setattr(scavenging_tab, "SCAVENGING_SOURCES", sources)


# --- Discovery + fallback -----------------------------------------------------


def test_discover_prefers_canonical_over_legacy_fallback(tmp_path, monkeypatch):
    """Canonical wins when both canonical and legacy files exist."""
    canonical = _write_json(tmp_path / "gumroad_scraper" / "output" / "gumroad_free_products.json", [GUMROAD_DUMP])
    legacy = _write_json(
        tmp_path / "scavenging" / "gumroad_free_products.json",
        [{"title": "legacy", "link": "https://old", "published": "2026-01-01T00:00:00", "summary": "old", "category": "gumroad_free", "source": "gumroad_scraper"}],
    )
    _patch_sources(monkeypatch, [{"key": "gumroad_free", "label": "Gumroad free", "category": "gumroad_free", "adapter": _adapt_gumroad_product, "paths": [canonical, legacy]}])

    categories = discover_categories()
    assert categories == {"gumroad_free": Path(canonical)}
    # The adapted canonical content (not the legacy copy) is served.
    data = get_scavenging_data("gumroad_free")
    assert data[0]["title"] == "Free Ebook"


def test_legacy_fallback_used_when_canonical_missing(tmp_path, monkeypatch):
    """Historical data/scavenging/ files still render when no canonical exists yet."""
    legacy = _write_json(
        tmp_path / "scavenging" / "humble_books.json",
        [{"title": "Legacy book", "link": "https://humble", "published": "2026-02-01T00:00:00", "summary": "b", "category": "humble_books", "source": "humble_scraper"}],
    )
    _patch_sources(monkeypatch, [{"key": "humble_books", "label": "Humble books", "category": "humble_books", "paths": [str(tmp_path / "humble_books" / "output" / "humble_books_latest.json"), legacy]}])

    categories = discover_categories()
    assert "humble_books" in categories
    # Legacy records are already display-shaped: adapter-less passthrough.
    data = get_scavenging_data("humble_books")
    assert data[0]["title"] == "Legacy book"
    assert data[0]["category"] == "humble_books"


def test_source_without_any_file_is_absent(tmp_path, monkeypatch):
    """A source whose files do not exist does not appear as a category."""
    _patch_sources(
        monkeypatch,
        [
            {
                "key": "epic_free",
                "label": "Epic free",
                "category": "epic_free",
                "paths": [str(tmp_path / "epic_free_games" / "output" / "epic_free_games_latest.json"), str(tmp_path / "scavenging" / "epic_free_games.json")],
            }
        ],
    )
    assert discover_categories() == {}
    assert get_scavenging_data("epic_free") == []


# --- Adapters -----------------------------------------------------------------


def test_travel_deal_adapter_maps_canonical_model_dump():
    adapted = _adapt_travel_deal(dict(VIAJEROS_DUMP))
    assert adapted["title"] == "Hotel Maldivas"
    assert adapted["link"] == "https://www.viajerospiratas.es/oferta/1"
    assert adapted["published"] == "2026-08-19T08:00:00"
    assert adapted["summary"] == "Viaje a Maldivas"
    assert adapted["category"] == "viajeros_piratas"
    assert adapted["deal_type"] == "hotel"
    assert adapted["price"] == "199.0€"
    assert adapted["currency"] == "EUR"


# --- Viajeros Piratas: its file alone (T-417) --------------------------------------

# What data/scavenging/viajeros_piratas_deals.json holds: the display shape of before, ``published`` where the deals of
# today carry ``published_at``. Its addresses are made up.
OLD_VIAJEROS_OFFERS = [
    {"title": "Hotel en la playa de antes", "link": "https://example.invalid/oferta/antigua/1", "published": "2026-08-28T10:00:00", "summary": "Una oferta de agosto", "category": "viajeros_piratas", "source": "viajeros_piratas_etl", "price": "99€", "deal_type": "hotel"},
    {"title": "Vuelo a Roma de antes", "link": "https://example.invalid/oferta/antigua/2", "published": "2026-08-27T10:00:00", "summary": "Otra de agosto", "category": "viajeros_piratas", "source": "viajeros_piratas_etl", "price": "39€", "deal_type": "flight"},
]


def _below_data(path: str) -> Path:
    """The part of a path the configuration declares that comes below ``data/``."""
    parts = Path(path).parts
    return Path(*parts[len(parts) - parts[::-1].index("data") :])


def _viajeros_entry_under(root: Path) -> dict:
    """The entry of Viajeros Piratas as the configuration declares it, with what its paths name below ``data/`` under ``root``: the real data/ is never read."""
    (source,) = [source for source in scavenging_tab.SCAVENGING_SOURCES if source["key"] == "viajeros_piratas"]
    return {**source, "paths": [str(root / _below_data(path)) for path in source["paths"]]}


def test_the_viajeros_entry_names_its_file_alone():
    """One path, the file its ETL writes, and none under scavenging/. Paths by name only: the real data/ is never read here."""
    paths = _viajeros_entry_under(Path("nowhere"))["paths"]

    assert [Path(path).relative_to("nowhere").as_posix() for path in paths] == ["viajeros_piratas/output/viajeros_piratas_deals.json"]


def test_without_its_file_viajeros_is_a_source_without_data_even_where_the_old_scavenging_file_is(tmp_path, monkeypatch):
    """T-417. The old file under scavenging/ was the fallback of the entry: whenever the canonical file was missing, the subtab showed
    the offers of August. As any other source without its file, Viajeros now has no records and no subtab. The old file stays on disk:
    deleting it is the user's decision (T-379)."""
    old_file = tmp_path / "scavenging" / "viajeros_piratas_deals.json"
    _write_json(old_file, OLD_VIAJEROS_OFFERS)  # where it has been since August; the canonical file is missing
    monkeypatch.setattr(scavenging_tab, "SCAVENGING_SOURCES", [_viajeros_entry_under(tmp_path)])

    assert get_scavenging_data("viajeros_piratas") == []  # the empty state, not the old offers
    assert discover_categories() == {}
    rendered = str(render_scavenging_tab())
    assert "Viajeros piratas" not in rendered and "No hay datos de ofertas" in rendered
    assert json.loads(old_file.read_text(encoding="utf-8")) == OLD_VIAJEROS_OFFERS  # historical: nothing of the tab touches it

    _write_json(tmp_path / "viajeros_piratas" / "output" / "viajeros_piratas_deals.json", [VIAJEROS_DUMP])  # the file of today, where its ETL writes it
    assert [record["title"] for record in get_scavenging_data("viajeros_piratas")] == ["Hotel Maldivas"]
    assert "Viajeros piratas" in str(render_scavenging_tab())


def test_gumroad_adapter_maps_canonical_model_dump():
    adapted = _adapt_gumroad_product(dict(GUMROAD_DUMP))
    assert adapted["title"] == "Free Ebook"
    assert adapted["link"] == "https://gumroad.com/l/p1"
    assert adapted["published"] == "2026-08-21T09:00:00"
    assert adapted["summary"] == "A free ebook"
    assert adapted["category"] == "gumroad_free"
    assert adapted["source"] == "gumroad_scraper"
    assert adapted["price"] == "Free"
    assert adapted["seller"] == "Seller Co"


def test_gumroad_adapter_passes_legacy_shape_through():
    legacy = {"title": "T", "link": "l", "published": "p", "summary": "s", "category": "gumroad_free", "source": "gumroad_scraper"}
    assert _adapt_gumroad_product(dict(legacy)) == legacy


# --- Rendering ----------------------------------------------------------------


@pytest.fixture
def two_source_config(tmp_path, monkeypatch):
    """Config with one scavenging-shaped canonical and one model-dump canonical."""
    courses = _write_json(tmp_path / "goldigging_scavenging" / "output" / "courses_rss_entries.json", [RSS_RECORD])
    gumroad = _write_json(tmp_path / "gumroad_scraper" / "output" / "gumroad_free_products.json", [GUMROAD_DUMP, {**GUMROAD_DUMP, "product_id": "p2", "name": "Second"}])
    sources = [
        {"key": "courses", "label": "Courses", "category": "courses", "paths": [courses, str(tmp_path / "scavenging" / "courses_rss_entries.json")]},
        {"key": "gumroad_free", "label": "Gumroad free", "category": "gumroad_free", "adapter": _adapt_gumroad_product, "paths": [gumroad, str(tmp_path / "scavenging" / "gumroad_free_products.json")]},
    ]
    _patch_sources(monkeypatch, sources)
    return tmp_path


def test_tab_renders_from_canonical_paths(two_source_config):
    """Both canonical files get a subtab with their config label; the rows are built when the subtab is opened (T-170)."""
    layout = render_scavenging_tab()
    rendered = str(layout)
    assert "Courses" in rendered
    assert "Gumroad free" in rendered
    assert "Course item" not in rendered and "Free Ebook" not in rendered
    # One search id per discovered category.
    assert "scavenging-search-courses" in rendered
    assert "scavenging-search-gumroad_free" in rendered


def test_tab_empty_state_preserved(tmp_path, monkeypatch):
    """No resolvable files at all -> the tab keeps its title above the historical warning alert (T-148)."""
    _patch_sources(monkeypatch, [{"key": "courses", "label": "Courses", "category": "courses", "paths": [str(tmp_path / "nope" / "courses_rss_entries.json")]}])
    rendered = str(render_scavenging_tab())
    assert "No hay datos de ofertas" in rendered and "🛒 Shopping + Scavenging" in rendered


def test_get_scavenging_data_unknown_key_returns_empty(tmp_path, monkeypatch, two_source_config):
    """Unknown keys (no config entry) return an empty list, as before."""
    assert get_scavenging_data("does_not_exist") == []


def test_category_injected_for_sparse_records(tmp_path, monkeypatch):
    """Records lacking a category get the config category as display fallback."""
    sparse = _write_json(tmp_path / "epic_free_games" / "output" / "epic_free_games_latest.json", [{"title": "Game", "link": "https://epic", "published": "2026-08-01T00:00:00", "summary": "s"}])
    _patch_sources(monkeypatch, [{"key": "epic_free", "label": "Epic free", "category": "epic_free", "paths": [sparse]}])
    data = get_scavenging_data("epic_free")
    assert data[0]["category"] == "epic_free"


# --- Shopping: Lifetimo and Product Hunt (T-148, T-132) ------------------------

# Lifetimo deal as data/deals/lifetimo_deals.json holds it (the file of the old Deals tab).
LIFETIMO_DUMP = {
    "deal_id": "lt_1",
    "title": "Recipe box — lifetime plan",
    "description": "A recipe manager",
    "url": "https://example.com/deals/1",
    "categories": ["Software", "Productivity", "AI", "Fourth one"],
    "published_at": "2026-11-20T08:00:00",
    "last_checked_at": "2026-11-28T08:00:00",
    "source": "lifetimo",
}

# A launch of the keyless Product Hunt feed (data/news/producthunt_radar_latest.json).
PRODUCT_HUNT_LAUNCH = {
    "title": "Launchy",
    "link": "https://example.com/products/launchy",
    "published": "2026-11-29T10:00:00+00:00",
    "summary": "A launcher",
    "categories": ["Productivity", "Developer Tools", "AI", "Extra"],
    "platform": "product_hunt",
}


def _source(key: str, label: str, path: str, adapter) -> dict:
    return {"key": key, "label": label, "category": key, "adapter": adapter, "paths": [path]}


def test_lifetimo_adapter_maps_a_deal():
    adapted = scavenging_tab._adapt_lifetimo_deal(dict(LIFETIMO_DUMP))
    assert adapted["title"] == "Recipe box — lifetime plan"
    assert adapted["link"] == "https://example.com/deals/1"
    assert adapted["published"] == "2026-11-20T08:00:00"
    assert adapted["summary"] == "A recipe manager"
    assert adapted["category"] == "Software, Productivity, AI…"  # three tags, and that there are more
    assert adapted["source"] == "lifetimo"
    assert adapted["deal_type"] == "Lifetime deal"
    assert "last_checked_at" not in adapted and "deal_id" not in adapted


def test_lifetimo_adapter_passes_other_shapes_through():
    legacy = {"title": "T", "link": "l", "published": "p", "summary": "s", "category": "lifetimo", "source": "lifetimo"}
    assert scavenging_tab._adapt_lifetimo_deal(dict(legacy)) == legacy


def test_lifetimo_adapter_tolerates_a_deal_without_tags_or_date():
    adapted = scavenging_tab._adapt_lifetimo_deal({"deal_id": "lt_2", "title": "No tags", "url": None, "categories": None})
    assert adapted == {"title": "No tags", "link": "", "published": "", "summary": "", "category": "", "source": "lifetimo", "deal_type": "Lifetime deal"}


def test_product_hunt_adapter_maps_a_launch():
    adapted = scavenging_tab._adapt_product_hunt(dict(PRODUCT_HUNT_LAUNCH))
    assert adapted["title"] == "Launchy"
    assert adapted["link"] == "https://example.com/products/launchy"
    assert adapted["published"] == "2026-11-29T10:00:00+00:00"
    assert adapted["summary"] == "A launcher"
    assert adapted["category"] == "Productivity, Developer Tools, AI…"
    assert adapted["source"] == "Product Hunt"  # not the raw key the other feeds carry
    assert adapted["deal_type"] == "Launch"


def test_product_hunt_adapter_leaves_other_records_alone():
    """The Tech Radar reads other platforms from the same file: those keep their shape."""
    other = {"title": "T", "url": "https://example.com/t", "platform": "other", "categories": ["a"]}
    assert scavenging_tab._adapt_product_hunt(dict(other)) == other


def test_the_shopping_sources_read_the_files_the_etls_write():
    """Paths by name only: the real data/ is never read here."""
    by_key = {source["key"]: source for source in scavenging_tab.SCAVENGING_SOURCES}

    assert [source["key"] for source in scavenging_tab.SCAVENGING_SOURCES][-3:] == ["lifetimo", "product_hunt", "uneed"]  # the shopping ones, last (uneed since T-362)
    assert [Path(p).as_posix().endswith("/deals/lifetimo_deals.json") for p in by_key["lifetimo"]["paths"]] == [True]
    assert [Path(p).as_posix().endswith("/news/producthunt_radar_latest.json") for p in by_key["product_hunt"]["paths"]] == [True]
    assert (by_key["lifetimo"]["label"], by_key["product_hunt"]["label"]) == ("Lifetimo", "Product Hunt")
    assert by_key["lifetimo"]["adapter"] is scavenging_tab._adapt_lifetimo_deal and by_key["product_hunt"]["adapter"] is scavenging_tab._adapt_product_hunt
    assert not any("product_hunt_latest" in p or "producthunt_latest" in p for source in scavenging_tab.SCAVENGING_SOURCES for p in source["paths"])  # not the file of the dead ETL


def test_shopping_sources_get_their_subtabs_and_serve_adapted_records(tmp_path, monkeypatch):
    lifetimo = _write_json(tmp_path / "deals" / "lifetimo_deals.json", [LIFETIMO_DUMP])
    launches = _write_json(tmp_path / "news" / "producthunt_radar_latest.json", [PRODUCT_HUNT_LAUNCH])
    courses = _write_json(tmp_path / "goldigging_scavenging" / "output" / "courses_rss_entries.json", [RSS_RECORD])
    _patch_sources(
        monkeypatch,
        [
            {"key": "courses", "label": "Courses", "category": "courses", "paths": [courses]},
            _source("lifetimo", "Lifetimo", lifetimo, scavenging_tab._adapt_lifetimo_deal),
            _source("product_hunt", "Product Hunt", launches, scavenging_tab._adapt_product_hunt),
        ],
    )

    rendered = str(render_scavenging_tab())
    assert "🛒 Shopping + Scavenging" in rendered
    assert "Lifetimo" in rendered and "Product Hunt" in rendered and "scavenging-search-lifetimo" in rendered and "scavenging-search-product_hunt" in rendered
    assert "Recipe box" not in rendered and "Launchy" not in rendered  # built when the subtab is opened (T-170)
    (deal,) = get_scavenging_data("lifetimo")
    assert deal["category"] == "Software, Productivity, AI…" and deal["deal_type"] == "Lifetime deal"
    (launch,) = get_scavenging_data("product_hunt")
    assert launch["source"] == "Product Hunt" and launch["deal_type"] == "Launch" and launch["link"] == PRODUCT_HUNT_LAUNCH["link"]


# --- Shopping: Uneed (T-362) ------------------------------------------------------

# A launch as data/uneed/uneed_latest.json holds it: the record news_get_uneed.py writes. "created_at" is the time of the
# run that read the page, the same for every record of a file: the day a launch was read, not the day it went live.
UNEED_LAUNCH = {
    "id": "uneed_product_0",
    "name": "Notely",
    "tagline": "Notes that sort themselves",
    "description": "Notes that sort themselves, with a review of the day",
    "url": "https://www.uneed.best/tool/notely",
    "website": "https://www.uneed.best/tool/notely",
    "votes_count": 0,
    "featured_at": "2026-12-05T09:30:00+00:00",
    "created_at": "2026-12-05T09:30:00+00:00",
    "platform": "uneed.best",
    "data_source": "uneed_scrape_playwright",
    "topics": ["tech", "tools"],
}

# What a row of the subtab is built from: seven fields, and none of the id, the votes or the stamps of the run.
UNEED_DISPLAY = {
    "title": "Notely",
    "link": "https://www.uneed.best/tool/notely",
    "published": "2026-12-05T09:30:00+00:00",
    "summary": "Notes that sort themselves",
    "category": "tech, tools",
    "source": "Uneed",
    "deal_type": "Launch",
}


def test_uneed_adapter_maps_a_launch():
    """The name as the title, the tagline as the summary, the topics as the category; "Uneed" as the source, not the raw platform."""
    assert scavenging_tab._adapt_uneed_product(dict(UNEED_LAUNCH)) == UNEED_DISPLAY


def test_uneed_adapter_falls_back_to_the_description_and_survives_a_sparse_record():
    """The ETL writes one text as tagline and as description; without a tagline the description is the summary, and a record without link, date or topics still renders."""
    sparse = {**UNEED_LAUNCH, "tagline": "", "url": None, "created_at": None, "topics": None}
    assert scavenging_tab._adapt_uneed_product(sparse) == {**UNEED_DISPLAY, "link": "", "published": "", "summary": "Notes that sort themselves, with a review of the day", "category": ""}


def test_uneed_adapter_shows_three_topics_and_says_when_there_are_more():
    """Like Product Hunt with its categories: three, an ellipsis when some are left out, and nothing that is not a word."""
    four = {**UNEED_LAUNCH, "topics": ["tech", "saas", "marketing", "no-code"]}
    assert scavenging_tab._adapt_uneed_product(four)["category"] == "tech, saas, marketing…"
    mixed = {**UNEED_LAUNCH, "topics": [1, " tech ", None, ""]}
    assert scavenging_tab._adapt_uneed_product(mixed)["category"] == "tech"


def test_uneed_adapter_leaves_other_records_alone():
    """Only a record of uneed.best is reshaped: one of another platform, or of none, keeps its shape."""
    other = {"title": "T", "url": "https://example.com/t", "platform": "product_hunt", "topics": ["a"]}
    assert scavenging_tab._adapt_uneed_product(dict(other)) == other
    no_platform = {"title": "T", "link": "l"}
    assert scavenging_tab._adapt_uneed_product(dict(no_platform)) == no_platform


def test_uneed_entry_reads_the_file_its_etl_writes_and_sorts_between_product_hunt_and_viajeros():
    """T-362. One path, the file ``news_get_uneed.py`` writes; the bar sorts by key, so the subtab follows «Product Hunt»."""
    (source,) = [source for source in scavenging_tab.SCAVENGING_SOURCES if source["key"] == "uneed"]

    assert (source["label"], source["category"]) == ("Uneed", "uneed") and source["adapter"] is scavenging_tab._adapt_uneed_product
    assert [Path(p).as_posix().endswith("/uneed/uneed_latest.json") for p in source["paths"]] == [True]  # the latest file, never one of the dated copies
    order = sorted(entry["key"] for entry in scavenging_tab.SCAVENGING_SOURCES)
    assert order[order.index("uneed") - 1 : order.index("uneed") + 2] == ["product_hunt", "uneed", "viajeros_piratas"]


def test_uneed_gets_its_subtab_after_product_hunt_and_serves_adapted_records(tmp_path, monkeypatch):
    """Drawn from the file of the ETL, where its key sorts whatever the order of the list, and its rows are built when it is opened (T-170)."""
    deals = _write_json(tmp_path / "viajeros_piratas" / "output" / "viajeros_piratas_deals.json", [VIAJEROS_DUMP])
    tools = _write_json(tmp_path / "uneed" / "uneed_latest.json", [UNEED_LAUNCH])
    launches = _write_json(tmp_path / "news" / "producthunt_radar_latest.json", [PRODUCT_HUNT_LAUNCH])
    _patch_sources(
        monkeypatch,
        [
            _source("viajeros_piratas", "Viajeros piratas", deals, _adapt_travel_deal),
            _source("uneed", "Uneed", tools, scavenging_tab._adapt_uneed_product),
            _source("product_hunt", "Product Hunt", launches, scavenging_tab._adapt_product_hunt),
        ],
    )

    layout = render_scavenging_tab()
    rendered = str(layout)
    assert "🛒 Shopping + Scavenging" in rendered and "Uneed" in rendered and "scavenging-search-uneed" in rendered
    assert "Notely" not in rendered  # built when the subtab is opened (T-170)
    (bar,) = [node for node in layout.children if getattr(node, "id", None) == scavenging_tab.TABS_ID]
    assert [subtab.label for subtab in bar.children] == ["Product Hunt", "Uneed", "Viajeros piratas"]
    assert bar.active_tab == "tab-scavenging-product_hunt"  # the first in key order stays the subtab in view
    (tool,) = get_scavenging_data("uneed")
    assert tool == UNEED_DISPLAY


# --- The real configuration (T-157) ---------------------------------------------


def test_every_category_the_rss_etl_fetches_has_its_subtab_and_anime_is_gone():
    """The tab and the feed configuration name the same categories: ``anime`` left both, and no source is paused."""
    from src.etl.goldigging import goldigging_scavenging_etl as rss_etl

    categories = set(json.loads(rss_etl.CONFIG_FILE.read_text(encoding="utf-8")))
    sources = scavenging_tab.SCAVENGING_SOURCES
    keys = [source["key"] for source in sources]

    assert "anime" not in categories and "anime" not in keys
    assert categories <= set(keys)  # audiobooks and courses: fetched every cycle, and listed here
    for category in categories:
        (source,) = [source for source in sources if source["key"] == category]
        assert Path(source["paths"][0]).as_posix().endswith(f"/goldigging_scavenging/output/{category}_rss_entries.json"), category
    assert not any("paused" in source for source in sources)


def test_the_abtorrents_entry_reads_the_file_its_etl_writes_and_sorts_next_to_audiobooks():
    """T-135: one path, the file of the ETL; a key chosen so that the bar, which sorts by key, keeps it right after «Audiobooks»."""
    (source,) = [source for source in scavenging_tab.SCAVENGING_SOURCES if source["label"] == "ABTorrents"]

    assert source["category"] == "abtorrents" and source["key"] == "audiobooks_abtorrents" and source["dedupe"] is False
    assert [Path(path).as_posix().endswith("/goldigging_scavenging/output/abtorrents_rss_entries.json") for path in source["paths"]] == [True]
    assert [entry["key"] for entry in scavenging_tab.SCAVENGING_SOURCES if entry.get("dedupe") is False] == ["audiobooks_abtorrents"]  # the only source read without the shared deduplication
    order = sorted(entry["key"] for entry in scavenging_tab.SCAVENGING_SOURCES)
    assert order[order.index("audiobooks") + 1] == "audiobooks_abtorrents" and order[0] == "audible"  # «Audible» stays the subtab in view when the tab opens


def test_a_tracker_whose_links_differ_only_by_query_is_read_without_the_shared_deduplication(tmp_path, monkeypatch):
    """Regression (T-135). The shared loader tells records apart by their link without ``?…``: it kept one torrent out of a feed."""
    path = _write_json(
        tmp_path / "goldigging_scavenging" / "output" / "abtorrents_rss_entries.json",
        [{"title": f"Book {n}", "link": f"https://example.com/torrents.php?action=download&id={n}", "published": "2026-11-30T09:12:00+00:00"} for n in (1, 2, 3)],
    )
    entry = {"key": "abtorrents", "label": "ABTorrents", "category": "abtorrents", "paths": [path]}

    _patch_sources(monkeypatch, [entry])
    assert [record["title"] for record in get_scavenging_data("abtorrents")] == ["Book 1"]  # what every other source gets from the loader

    _patch_sources(monkeypatch, [{**entry, "dedupe": False}])
    assert [record["title"] for record in get_scavenging_data("abtorrents")] == ["Book 1", "Book 2", "Book 3"]


def test_a_source_read_without_deduplication_takes_the_shapes_the_loader_takes_and_nothing_from_a_broken_file(tmp_path, monkeypatch):
    directory = tmp_path / "goldigging_scavenging" / "output"
    (directory).mkdir(parents=True)
    entry = {"key": "abtorrents", "label": "ABTorrents", "category": "abtorrents", "dedupe": False, "paths": [str(directory / "entries.json")]}
    _patch_sources(monkeypatch, [entry])
    path = Path(entry["paths"][0])

    path.write_text('{"items": [{"title": "A"}, {"title": "B"}, "not a record"]}', encoding="utf-8")
    assert [record["title"] for record in get_scavenging_data("abtorrents")] == ["A", "B"]
    path.write_text('{"title": "x", "url": "y"}', encoding="utf-8")  # a single record as a dict: the loader keeps it, this reader has no use for it
    assert get_scavenging_data("abtorrents") == []
    path.write_text("{not json", encoding="utf-8")
    assert get_scavenging_data("abtorrents") == []
