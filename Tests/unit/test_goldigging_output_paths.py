"""Unit tests for goldigging ETL save paths (T-067).

Every test monkeypatches the project root to a tmp_path fixture and asserts
each ETL writes ONLY its canonical output — and never creates the legacy
data/scavenging/ directory. No network, no real data/ files touched.
"""

import json
import logging
from datetime import datetime
from types import SimpleNamespace

import pytest

import src.etl.base as etl_base
import src.etl.goldigging.epic_free_games_etl as epic_etl
import src.etl.goldigging.goldigging_scavenging_etl as rss_etl
from src.etl.goldigging.audible_releases_etl import AudibleReleasesETL
from src.etl.goldigging.gumroad_scraper_etl import GumroadScraperETL
from src.etl.goldigging.humble_books_etl import HumbleBook, HumbleBooksETL, HumbleBundle, HumbleBundlePage, HumbleOffer
from src.etl.goldigging.viajeros_piratas_etl import ViajerosPrivatasETL
from src.models.ecommerce import GumroadProduct, TravelDeal


class _FakeSettings:
    """Minimal settings stand-in redirecting BaseETL dirs under tmp_path.

    ``cleanup_old_data_days`` is 0: by the rule of the base class itself, 0 purges nothing, so the step of the retention runs and takes no file (T-443).
    """

    def __init__(self, project_root):
        self.project_root = str(project_root)
        self.etl = SimpleNamespace(batch_size=100, cleanup_old_data_days=0)


@pytest.fixture
def fake_root(tmp_path, monkeypatch):
    """Point BaseETL's project root (and thus data dirs) at tmp_path."""
    monkeypatch.setattr(etl_base, "get_settings", lambda: _FakeSettings(tmp_path))
    return tmp_path


# --- humble_books --------------------------------------------------------------


def test_humble_books_writes_canonical_only(fake_root):
    etl = HumbleBooksETL()
    starts = datetime(2026, 11, 10, 21, 0)
    books = [
        HumbleBook(title="Book A", url="https://humble.dadand.dev/books/1", authors="Author A", rating=None, rating_count=0, formats=["ebook"], offers=[HumbleOffer(bundle="Bundle", humble_url="https://www.humblebundle.com/books/bundle", starts_at=starts, ends_at=None)]),
        HumbleBook(title="Book B", url="https://humble.dadand.dev/books/2", authors="Author B", rating=4.5, rating_count=9, formats=["ebook"], offers=[HumbleOffer(bundle="Bundle", humble_url="https://www.humblebundle.com/books/bundle", starts_at=starts, ends_at=None)]),
    ]

    etl.load(books)

    canonical = fake_root / "data" / "humble_books" / "output" / "humble_books_latest.json"
    assert canonical.is_file()
    records = json.loads(canonical.read_text(encoding="utf-8"))
    assert records[0]["category"] == "humble_books"
    assert records[0]["title"] == "Book A"
    # Legacy location must not be created anymore.
    assert not (fake_root / "data" / "scavenging").exists()


# --- audible_releases ----------------------------------------------------------


def test_audible_releases_writes_canonical_only(fake_root):
    etl = AudibleReleasesETL()
    entries = [
        {
            "title": "Audiobook",
            "link": "https://audible.es/pd/1",
            "published": "2026-08-28T00:00:00+00:00",
            "summary": "s",
            "category": "audible",
            "source": "audible_releases_etl",
            "deal_type": "Audiobook",
            "price": "Included",
        }
    ]

    etl.load(entries)

    out_dir = fake_root / "data" / "audible_releases" / "output"
    assert (out_dir / "audible_releases_latest.json").is_file()
    assert (out_dir / "audible_releases_latest.csv").is_file()
    records = json.loads((out_dir / "audible_releases_latest.json").read_text(encoding="utf-8"))
    assert records[0]["title"] == "Audiobook"
    assert not (fake_root / "data" / "scavenging").exists()


# --- viajeros_piratas ----------------------------------------------------------


def _travel_deal() -> TravelDeal:
    now = datetime(2026, 8, 28, 10, 0)
    return TravelDeal(
        deal_id="vp_1_1",
        title="Hotel Maldivas",
        description="Viaje",
        price=199.0,
        currency="EUR",
        raw_price="Desde 199€",
        category="hotel",
        url="https://www.viajerospiratas.es/oferta/1",
        published_at=now,
        fetched_at=now,
        parsed_at=now,
        page_number=1,
        position=1,
    )


def test_viajeros_piratas_writes_canonical_only(fake_root):
    etl = ViajerosPrivatasETL(max_pages=1)
    etl.load([_travel_deal()])

    out_dir = fake_root / "data" / "viajeros_piratas" / "output"
    assert (out_dir / "viajeros_piratas_deals.json").is_file()
    assert (out_dir / "viajeros_piratas_deals.csv").is_file()
    records = json.loads((out_dir / "viajeros_piratas_deals.json").read_text(encoding="utf-8"))
    assert records[0]["title"] == "Hotel Maldivas"
    # No scavenging-format copy anymore.
    assert not (fake_root / "data" / "scavenging").exists()


# --- gumroad_scraper -----------------------------------------------------------


def _gumroad_product() -> GumroadProduct:
    now = datetime(2026, 8, 28, 10, 0)
    return GumroadProduct(product_id="p1", name="Free Ebook", price="Free", seller="Seller", description="D", url="https://gumroad.com/l/p1", fetched_at=now, parsed_at=now)


def test_gumroad_writes_canonical_only(fake_root):
    etl = GumroadScraperETL(first_run=True)
    etl.load([_gumroad_product()])

    out_dir = fake_root / "data" / "gumroad_scraper" / "output"
    assert (out_dir / "gumroad_free_products.json").is_file()
    assert (out_dir / "gumroad_free_products.csv").is_file()
    records = json.loads((out_dir / "gumroad_free_products.json").read_text(encoding="utf-8"))
    assert records[0]["name"] == "Free Ebook"
    assert not (fake_root / "data" / "scavenging").exists()


# --- epic_free_games -----------------------------------------------------------


def test_epic_free_games_writes_canonical_only(tmp_path, monkeypatch):
    monkeypatch.setattr(epic_etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(
        epic_etl,
        "fetch_free_games",
        lambda: [{"title": "Game — Free now (Epic)", "link": "https://store.epicgames.com/p/g", "published": "2026-08-28T00:00", "summary": "s", "category": "epic_free", "source": "epic_games"}],
    )

    epic_etl.main()

    canonical = tmp_path / "data" / "epic_free_games" / "output" / "epic_free_games_latest.json"
    assert canonical.is_file()
    records = json.loads(canonical.read_text(encoding="utf-8"))
    assert records[0]["category"] == "epic_free"
    assert not (tmp_path / "data" / "scavenging").exists()


# --- goldigging_scavenging (RSS aggregator) ------------------------------------


def test_rss_aggregator_writes_canonical_only(tmp_path, monkeypatch):
    monkeypatch.setattr(rss_etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(rss_etl, "fetch_rss_entries", lambda url: [{"title": "Entry", "link": "https://example.com/t/1", "published": "2026-08-28T00:00:00+00:00", "summary": "s"}])

    rss_etl.process_category("courses", {"ipt": {"type": "rss", "url": "https://example.com/t.rss"}})

    out_dir = tmp_path / "data" / "goldigging_scavenging" / "output"
    aggregated = out_dir / "courses_rss_entries.json"
    assert aggregated.is_file()
    assert (out_dir / "courses_rss_entries.csv").is_file()
    records = json.loads(aggregated.read_text(encoding="utf-8"))
    assert records[0]["category"] == "courses"
    assert records[0]["source"] == "ipt"
    # Per-source debug output also lives under the canonical dir now.
    assert (out_dir / "courses" / "ipt_entries.json").is_file()
    assert not (tmp_path / "data" / "scavenging").exists()


# --- A whole run: the retention of the base class runs under the double of the settings (T-443) ---


def test_a_run_reaches_the_retention_and_no_line_of_it_is_written(fake_root, monkeypatch, caplog):
    """The double of the settings carries for how many days the files of the runs are kept (T-443). The purge of the base class reads it: without it the step failed inside its own handler, where no test of this file saw it. With 0 nothing is purged, and the run ends well."""
    etl = HumbleBooksETL()
    # A made-up address, in the shape of a bundle of the index site: no site is asked.
    bundle = HumbleBundle(title="Tech Bundle A", url="https://example.invalid/bundles/356", humble_url="", formats=["ebook"], starts_at=None, ends_at=None)
    page = HumbleBundlePage(bundle=bundle, html='<div class="book-list-item"><h4 class="book-title"><a href="/books/9">One book</a></h4></div>')
    monkeypatch.setattr(etl, "extract", lambda: [page])  # read from no site: the run goes on to its load

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        metrics = etl.run()

    assert metrics.records_loaded == 1 and metrics.is_successful
    assert (fake_root / "data" / "humble_books" / "output" / "humble_books_latest.json").is_file()
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Retention")] == []  # the step ran, and nothing in it failed
