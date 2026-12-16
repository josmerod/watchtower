"""Hermetic unit tests for the read-only public API endpoints (T-056).

All tests point the endpoints at a ``tmp_path`` data directory via
monkeypatching ``src.api.public._get_data_dir`` — the real ``data/`` dir and
the network are never touched.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

import src.api.public as public_api
from src.api.main import app
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, BDNS_LEGAL_NOTICE_URL, AidKind, AidTerritory
from src.utils import datetime_utils
from src.utils.datetime_utils import read_stamp
from Tests.etl.clocks import madrid_clock, utc_clock

client = TestClient(app)

COINS = [
    {"id": "bitcoin", "name": "Bitcoin", "symbol": "BTC", "rank": 1, "price_usd": 79919, "fetched_at": "2026-08-27T14:36:42.567088+00:00"},
    {"id": "ethereum", "name": "Ethereum", "symbol": "ETH", "rank": 2, "price_usd": 3100, "fetched_at": "2026-08-27T14:37:42.567088+00:00"},
    {"id": "solana", "name": "Solana", "symbol": "SOL", "rank": 3, "price_usd": 210, "fetched_at": "2026-08-26T10:00:00+00:00"},
]


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect the public API data root to a temp directory."""
    monkeypatch.setattr(public_api, "_get_data_dir", lambda: tmp_path)
    return tmp_path


def _write(data_dir: Path, rel_path: str, payload) -> None:
    """Write a JSON payload under the temp data dir."""
    target = data_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload), encoding="utf-8")


# ---------------------------------------------------------------------------
# GET /api/v1/markets
# ---------------------------------------------------------------------------


def test_markets_ok(data_dir: Path):
    """200 with envelope shape, passthrough items, malformed entries skipped."""
    _write(data_dir, "markets/coingecko_latest.json", COINS + ["not-a-dict", {}])
    response = client.get("/api/v1/markets")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"generated_at", "count", "items"}
    assert body["count"] == 3
    assert len(body["items"]) == 3
    # Items are the stored coin dicts, unchanged.
    assert body["items"][0]["id"] == "bitcoin"
    assert body["items"][0]["price_usd"] == 79919
    # generated_at is the newest fetched_at across items.
    assert body["generated_at"] == "2026-08-27T14:37:42.567088+00:00"


def test_markets_limit(data_dir: Path):
    """?limit= truncates items; out-of-range limits are rejected with 422."""
    _write(data_dir, "markets/coingecko_latest.json", COINS)
    limited = client.get("/api/v1/markets", params={"limit": 2})
    assert limited.status_code == 200
    body = limited.json()
    assert body["count"] == 2
    assert [i["id"] for i in body["items"]] == ["bitcoin", "ethereum"]
    assert client.get("/api/v1/markets", params={"limit": 501}).status_code == 422
    assert client.get("/api/v1/markets", params={"limit": 0}).status_code == 422


def test_markets_missing(data_dir: Path):
    """404 with {"error": ...} when the file does not exist."""
    response = client.get("/api/v1/markets")
    assert response.status_code == 404
    assert "error" in response.json()
    assert response.headers["cache-control"] == "no-store"


# ---------------------------------------------------------------------------
# GET /api/v1/radar
# ---------------------------------------------------------------------------


def test_radar_ok(data_dir: Path):
    """200, newest-first merge, dedupe, normalization, exact item shape."""
    _write(
        data_dir,
        "news/google_ai_blog_latest.json",
        [
            {"title": "Older Google post", "link": "https://ai.google/older", "published": "2026-08-26T08:00:00Z"},
            {"title": "Google post via published_at", "link": "https://ai.google/newer", "published_at": "2026-08-27T08:00:00Z"},
            {"title": "Duplicate link", "link": "https://ai.google/older", "published": "2026-08-28T08:00:00Z"},
            "malformed-entry",
            {"link": "https://ai.google/no-title", "published": "2026-08-28T08:00:00Z"},  # no title -> skipped
        ],
    )
    _write(
        data_dir,
        "news/hn_frontpage_latest.json",
        [
            {"title": "Newest HN story", "url": "https://news.ycombinator.com/item?id=1", "published": "2026-08-28T09:30:00Z"},
            {"title": "Undated story", "url": "https://news.ycombinator.com/item?id=2"},
        ],
    )
    response = client.get("/api/v1/radar")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"generated_at", "count", "items"}
    items = body["items"]
    # 2 valid Google articles (dedupe drops the repeated link; the titleless
    # and non-dict entries are skipped) + 2 HN stories = 4, newest first with
    # the undated story last.
    assert body["count"] == 4
    assert [i["title"] for i in items] == ["Newest HN story", "Google post via published_at", "Older Google post", "Undated story"]
    # Exact shape and normalization checks.
    for item in items:
        assert set(item) == {"title", "link", "source", "published", "category"}
    assert items[0]["source"] == "hn_frontpage"
    assert items[0]["link"] == "https://news.ycombinator.com/item?id=1"
    assert items[0]["category"] == "Discussion"
    by_title = {i["title"]: i for i in items}
    assert by_title["Google post via published_at"]["published"] == "2026-08-27T08:00:00Z"
    assert by_title["Google post via published_at"]["source"] == "google_ai"
    assert by_title["Google post via published_at"]["category"] == "AI"
    assert by_title["Undated story"]["published"] == ""


def test_radar_limit(data_dir: Path):
    """?limit= caps the merged feed and count reflects the truncation."""
    _write(data_dir, "news/wired_latest.json", [{"title": f"Article {i}", "published": f"2026-08-{20 + i:02d}T00:00:00Z"} for i in range(4)])
    response = client.get("/api/v1/radar", params={"limit": 2})
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2
    assert body["items"][0]["title"] == "Article 3"
    assert client.get("/api/v1/radar", params={"limit": 501}).status_code == 422


def test_radar_missing_all_files(data_dir: Path):
    """404 with {"error": ...} when no radar source file exists at all."""
    response = client.get("/api/v1/radar")
    assert response.status_code == 404
    assert "error" in response.json()
    assert response.headers["cache-control"] == "no-store"


def test_radar_multi_file_source_dedupe(data_dir: Path, monkeypatch):
    """A source reading several files dedupes across them. No source of the table reads several today (the community pulse of Reddit, which did, left with T-260): a made-up one stands in."""
    monkeypatch.setattr(public_api, "RADAR_SOURCES", [{"key": "made_up", "files": ["made_up/first_latest.json", "made_up/second_latest.json"], "category": "Made up"}])
    _write(data_dir, "made_up/first_latest.json", [{"title": "Shared entry", "link": "https://example.invalid/1", "published": "2026-08-27T00:00:00Z"}])
    _write(
        data_dir,
        "made_up/second_latest.json",
        [{"title": "Shared entry", "link": "https://example.invalid/1", "published": "2026-08-28T00:00:00Z"}, {"title": "Second only", "url": "https://example.invalid/2", "published": "2026-08-26T00:00:00Z"}],
    )
    body = client.get("/api/v1/radar").json()
    assert body["count"] == 2
    assert {i["title"] for i in body["items"]} == {"Shared entry", "Second only"}
    assert all(i["category"] == "Made up" for i in body["items"])


def test_radar_reads_a_date_without_a_zone_as_utc_whatever_the_zone_of_the_machine(data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    """T-390: a stamp without a zone is the same instant here as in the dashboard and in the freshness watcher.

    The process reads its clock in Madrid's hour, as the production container does: read as the local time, the
    post without a zone would be half an hour older than the one written in UTC. A month is its first day, and what
    has no date comes last.
    """
    _write(
        data_dir,
        "news/google_ai_blog_latest.json",
        [
            {"title": "A month", "link": "https://ai.google/month", "published": "2026-11"},
            {"title": "Undated", "link": "https://ai.google/none"},
            {"title": "Without a zone", "link": "https://ai.google/zone-less", "published": "2026-12-05T12:00:00"},
            {"title": "In UTC", "link": "https://ai.google/utc", "published": "2026-12-05T11:30:00+00:00"},
        ],
    )
    for module in (public_api, datetime_utils):
        monkeypatch.setattr(module, "datetime", madrid_clock(datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)))

    response = client.get("/api/v1/radar")

    assert response.status_code == 200
    assert [item["title"] for item in response.json()["items"]] == ["Without a zone", "In UTC", "A month", "Undated"]


WAYS = ["all with a zone", "all without", "MIXED"]
SUFFIXES = {"all with a zone": ["+00:00"] * 3, "all without": [""] * 3, "MIXED": ["+00:00", "Z", ""]}  # MIXED: each item its own way


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("clock", [madrid_clock, utc_clock], ids=["Madrid's clock", "UTC's clock"])
def test_radar_orders_the_feed_by_the_instants_whichever_way_each_date_is_said(data_dir: Path, monkeypatch: pytest.MonkeyPatch, way: str, clock) -> None:
    """T-409: a feed mixes the dates written with their zone and the ones written without; the order is the order of the instants."""
    posts = [{"title": title, "link": f"https://example.invalid/{hour}", "published": f"2026-12-05T{hour}:20:00{suffix}"} for (title, hour), suffix in zip((("Newest", 13), ("Middle", 12), ("Oldest", 11)), SUFFIXES[way])]
    _write(data_dir, "news/google_ai_blog_latest.json", posts)
    for module in (public_api, datetime_utils):
        monkeypatch.setattr(module, "datetime", clock(datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)))

    response = client.get("/api/v1/radar")

    assert response.status_code == 200
    assert [item["title"] for item in response.json()["items"]] == ["Newest", "Middle", "Oldest"]


@pytest.mark.parametrize("way", WAYS)
def test_markets_say_when_the_quotes_were_read_by_the_newest_instant(data_dir: Path, way: str) -> None:
    """T-409: ``generated_at`` is the newest ``fetched_at`` as its coin says it: one instant whichever way each coin writes it."""
    coins = [{"id": f"coin{index}", "fetched_at": f"2026-08-27T{hour}:36:42.567088{suffix}"} for index, (hour, suffix) in enumerate(zip((15, 17, 16), SUFFIXES[way]))]
    _write(data_dir, "markets/coingecko_latest.json", coins)

    generated_at = client.get("/api/v1/markets").json()["generated_at"]

    assert read_stamp(generated_at) == datetime(2026, 8, 27, 17, 36, 42, 567088)


# ---------------------------------------------------------------------------
# GET /api/v1/freshness
# ---------------------------------------------------------------------------

FRESHNESS = {
    "checked_at": "2026-08-28T07:15:21.034170+00:00",
    "counts": {"fresh": 1, "stale": 1, "critical": 1},
    "sources": [
        {"key": "google_ai", "label": "Google AI Blog", "path": "news/google_ai_blog_latest.json", "exists": True, "age_hours": 1.0, "status": "fresh"},
        {"key": "infoq", "label": "InfoQ", "path": "infoq/infoq_news.json", "exists": True, "age_hours": 100.0, "status": "stale"},
        {"key": "kdnuggets", "label": "KDnuggets", "path": "kdnuggets/kdnuggets.json", "exists": False, "age_hours": None, "status": "critical"},
        "malformed-entry",
    ],
}


def test_freshness_ok(data_dir: Path):
    """200, summary preserved as stored, stale_sources lists non-fresh records."""
    _write(data_dir, "watchers/data_freshness/freshness_latest.json", FRESHNESS)
    response = client.get("/api/v1/freshness")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["checked_at"] == FRESHNESS["checked_at"]
    assert body["counts"] == FRESHNESS["counts"]
    assert len(body["sources"]) == 4  # stored list untouched (incl. malformed)
    assert [s["key"] for s in body["stale_sources"]] == ["infoq", "kdnuggets"]
    assert body["stale_sources"][1]["status"] == "critical"


def test_freshness_missing(data_dir: Path):
    """404 with {"error": ...} when the freshness file does not exist."""
    response = client.get("/api/v1/freshness")
    assert response.status_code == 404
    assert "error" in response.json()
    assert response.headers["cache-control"] == "no-store"


# ---------------------------------------------------------------------------
# GET /api/v1/digest (T-084)
# ---------------------------------------------------------------------------

DIGEST = {
    "generated_at": "2026-09-10T08:00:00+00:00",
    "hot_terms": [{"term": "agent", "mentions": 68, "sources": 12}],
    "missing_inputs": [],
}


def test_digest_ok(data_dir: Path):
    """200, digest payload returned as stored."""
    _write(data_dir, "insights/digest_latest.json", DIGEST)
    response = client.get("/api/v1/digest")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["generated_at"] == DIGEST["generated_at"]
    assert body["hot_terms"][0]["term"] == "agent"


def test_digest_missing(data_dir: Path):
    """404 when the digest file does not exist."""
    response = client.get("/api/v1/digest")
    assert response.status_code == 404
    assert "error" in response.json()


# ---------------------------------------------------------------------------
# GET /api/v1/security/kev (T-084)
# ---------------------------------------------------------------------------

SECURITY = {
    "generated_at": "2026-09-10T06:00:00+00:00",
    "items": [
        {"cve": "CVE-2026-0001", "vendor": "acme", "product": "widget"},
        {"cve": "CVE-2026-0002", "vendor": "n8n", "product": "n8n"},
        {"cve": "CVE-2026-0003", "vendor": "other", "product": "thing"},
    ],
    "stack_matches": [{"repo": "n8n-io/n8n", "service_label": "n8n", "cves": [{"cve": "CVE-2026-0002"}]}],
}


def test_security_kev_ok(data_dir: Path):
    """200, KEV items + stack_matches cross-reference served."""
    _write(data_dir, "security/security_latest.json", SECURITY)
    response = client.get("/api/v1/security/kev")
    assert response.status_code == 200
    body = response.json()
    assert body["kev_count"] == 3
    assert len(body["items"]) == 3
    assert body["stack_matches"][0]["repo"] == "n8n-io/n8n"


def test_security_kev_limit(data_dir: Path):
    """?limit caps the returned KEV items without touching the count."""
    _write(data_dir, "security/security_latest.json", SECURITY)
    response = client.get("/api/v1/security/kev?limit=2")
    assert response.status_code == 200
    body = response.json()
    assert body["kev_count"] == 3
    assert len(body["items"]) == 2


def test_security_kev_missing(data_dir: Path):
    """404 when the security file does not exist."""
    response = client.get("/api/v1/security/kev")
    assert response.status_code == 404
    assert "error" in response.json()


# ---------------------------------------------------------------------------
# GET /api/v1/valencia/events (T-084)
# ---------------------------------------------------------------------------


def _valencia_payload() -> dict:
    """Valencia events with dates relative to now — hardcoded dates rot (this is the second time)."""

    def _iso(days: int, hour: int) -> str:
        return (datetime.now(timezone.utc) + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0).isoformat()

    # «Today» is València's: the window of `days` counts the days there (T-390), and the machine may keep another zone.
    today = datetime.now(ZoneInfo("Europe/Madrid")).date()

    return {
        "events": [
            {"title": "Past conference", "start_date": _iso(-30, 10)},
            # The ETL writes calendar dates without a time: these used to drop out of the
            # filtered view at 00:01 of their own day (T-160)
            {"title": "Yesterday, date only", "start_date": (today - timedelta(days=1)).isoformat()},
            {"title": "Today, date only", "start_date": today.isoformat()},
            {"title": "Soon meetup", "start_date": _iso(3, 20)},
            {"title": "Next month gig", "start_date": _iso(35, 21)},
            {"title": "Undated thing"},
        ]
    }


def test_valencia_events_all(data_dir: Path):
    """200, full list as stored (undated events included when unfiltered)."""
    _write(data_dir, "valencia_events/valencia_events.json", _valencia_payload())
    response = client.get("/api/v1/valencia/events")
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 6
    assert body["items"][0]["title"] == "Past conference"


def test_valencia_events_limit_reaches_a_file_larger_than_500(data_dir: Path):
    """The file held 564 events on 2026-11-30 and the cap of 500, with no offset, made 64 unreachable (T-219)."""
    today = datetime.now().strftime("%Y-%m-%d")
    events = [{"title": f"Evento {index}", "start_date": today, "is_permanent": index % 2 == 0} for index in range(560)]
    _write(data_dir, "valencia_events/valencia_events.json", events)

    body = client.get("/api/v1/valencia/events", params={"limit": 1000}).json()
    assert body["count"] == 560 and len(body["items"]) == 560
    # The permanent flag travels with the record: the API serves every event, offers included.
    assert [item["is_permanent"] for item in body["items"][:3]] == [True, False, True]
    assert client.get("/api/v1/valencia/events", params={"limit": 1001}).status_code == 422
    assert len(client.get("/api/v1/valencia/events").json()["items"]) == 200  # the default page did not change


def test_valencia_events_days_filter(data_dir: Path):
    """?days=N keeps only events starting inside [today, now+N] — past and undated excluded, today kept."""
    _write(data_dir, "valencia_events/valencia_events.json", _valencia_payload())
    response = client.get("/api/v1/valencia/events?days=30")
    assert response.status_code == 200
    assert [e["title"] for e in response.json()["items"]] == ["Today, date only", "Soon meetup"]

    response = client.get("/api/v1/valencia/events?days=40")
    assert [e["title"] for e in response.json()["items"]] == ["Today, date only", "Soon meetup", "Next month gig"]


def test_valencia_events_days_window_counts_the_days_of_valencia_whatever_the_zone_of_the_machine(data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    """T-390: «today» and the dates of the file are València's, not the machine's.

    Half past midnight on the 6th of December in València, still the 5th in UTC: the day is the 6th there, so an
    event dated the 5th is past. An event dated seven days ahead starts at the midnight of the 13th, inside a window
    that ends at half past midnight that day; at half past eleven that night it is outside. A timestamp without a
    zone is València's wall clock, and a date with a zone is the instant it names.
    """
    _write(
        data_dir,
        "valencia_events/valencia_events.json",
        {
            "events": [
                {"title": "Ayer", "start_date": "2026-12-05"},
                {"title": "De madrugada en siete días", "start_date": "2026-12-13T23:30:00"},
                {"title": "En ocho días", "start_date": "2026-12-14"},
                {"title": "Sin fecha"},
                {"title": "Hoy", "start_date": "2026-12-06"},
                {"title": "En siete días", "start_date": "2026-12-13"},
                {"title": "Con zona", "start_date": "2026-12-12T20:00:00+00:00"},
            ]
        },
    )
    monkeypatch.setattr(public_api, "datetime", utc_clock(datetime(2026, 12, 5, 23, 30, tzinfo=timezone.utc)))

    response = client.get("/api/v1/valencia/events", params={"days": 7})

    assert response.status_code == 200
    assert [item["title"] for item in response.json()["items"]] == ["Hoy", "En siete días", "Con zona"]


def test_the_moment_of_an_event_is_read_on_the_clock_its_text_says():
    """T-428: ``_valencia_moment`` reads the date of an event by hand on purpose, and stays so.

    A timestamp without a zone is the wall clock of València: ``read_stamp()`` would take it for UTC, an hour or two off.
    One with its zone is the instant it names, whatever the zone; ``_valencia_start`` takes the epoch of that aware moment.
    """
    valencia = ZoneInfo("Europe/Madrid")

    assert public_api._valencia_moment("2026-11-28T19:30:00") == datetime(2026, 11, 28, 19, 30, tzinfo=valencia)
    assert public_api._valencia_moment("2026-11-28") == datetime(2026, 11, 28, tzinfo=valencia)
    assert public_api._valencia_moment("2026-11-28T20:30:00+01:00") == public_api._valencia_moment("2026-11-28T14:30:00-05:00") == public_api._valencia_moment("2026-11-28T19:30:00Z")
    assert public_api._valencia_moment("") is None and public_api._valencia_moment("2026-13-01") is None
    assert public_api._valencia_start({"start_date": "2026-11-28T19:30:00"}) == datetime(2026, 11, 28, 19, 30, tzinfo=valencia).timestamp()


def test_valencia_events_missing(data_dir: Path):
    """404 when the Valencia events file does not exist."""
    response = client.get("/api/v1/valencia/events")
    assert response.status_code == 404
    assert "error" in response.json()


# The optional filters of T-143. Fixed dates: a window of days does not depend on today.


def _valencia_record(title: str, start_at: str, category: str | None = "otro") -> dict:
    """An event as the ETL stores it since T-143: the aware moment, and the calendar date next to it."""
    return {"title": title, "category": category, "start_date": start_at[:10], "start_at": start_at}


VALENCIA_RANGE = [
    _valencia_record("Teatro ayer", "2026-11-27T20:00:00+01:00", "teatro"),
    _valencia_record("Música hoy", "2026-11-28T23:00:00+01:00", "música"),
    # Half past midnight in València, still the 28th in UTC: the day of the event is the 29th.
    _valencia_record("Noche en UTC", "2026-11-29T00:30:00+01:00", "música"),
    _valencia_record("Charla tech", "2026-11-29T19:00:00+01:00", "tech"),
    _valencia_record("Feria lejana", "2026-12-20T00:00:00+01:00", "ferias"),
    {"title": "Sin categoría", "start_date": "2026-11-28"},  # an older file: the date only
    {"title": "Sin zona horaria", "start_date": "2026-11-28T19:30:00", "category": "teatro"},  # an older file: a bare timestamp
    {"title": "Sin fecha", "category": "tech"},
]


def _valencia_titles(params: dict) -> list[str]:
    response = client.get("/api/v1/valencia/events", params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"generated_at", "count", "items"} and body["count"] == len(body["items"])  # the envelope does not change
    assert response.headers["cache-control"] == "no-store"
    return [item["title"] for item in body["items"]]


def test_valencia_events_category_filter(data_dir: Path):
    """?category= keeps one category; case and accents do not count, and a record without one is "otro"."""
    _write(data_dir, "valencia_events/valencia_events.json", VALENCIA_RANGE)

    assert _valencia_titles({"category": "musica"}) == ["Música hoy", "Noche en UTC"]
    assert _valencia_titles({"category": "  MÚSICA "}) == ["Música hoy", "Noche en UTC"]
    assert _valencia_titles({"category": "otro"}) == ["Sin categoría"]
    assert _valencia_titles({"category": "tech"}) == ["Charla tech", "Sin fecha"]  # no window: the undated one stays
    assert _valencia_titles({"category": "no-existe"}) == []


def test_valencia_events_from_and_to(data_dir: Path):
    """?from= and ?to= bound the days an event starts on, in València's time, both ends inclusive."""
    _write(data_dir, "valencia_events/valencia_events.json", VALENCIA_RANGE)

    assert _valencia_titles({"from": "2026-11-29"}) == ["Noche en UTC", "Charla tech", "Feria lejana"]
    assert _valencia_titles({"to": "2026-11-28"}) == ["Teatro ayer", "Música hoy", "Sin categoría", "Sin zona horaria"]
    assert _valencia_titles({"from": "2026-11-28", "to": "2026-11-29"}) == ["Música hoy", "Noche en UTC", "Charla tech", "Sin categoría", "Sin zona horaria"]
    assert _valencia_titles({"from": "2026-11-29", "to": "2026-11-28"}) == []  # a reversed range is empty, not swapped
    assert "Sin fecha" not in _valencia_titles({"to": "2027-01-01"})  # a window never lists what has no date


def test_valencia_events_filters_combine_and_from_replaces_days(data_dir: Path):
    _write(data_dir, "valencia_events/valencia_events.json", VALENCIA_RANGE)

    assert _valencia_titles({"from": "2026-11-29", "category": "tech"}) == ["Charla tech"]
    assert _valencia_titles({"from": "2026-11-29", "category": "teatro"}) == []
    # A range of days is the window: `days` no longer cuts it.
    assert _valencia_titles({"days": 1, "from": "2026-12-01"}) == ["Feria lejana"]


def test_valencia_events_a_date_that_is_not_one_is_refused(data_dir: Path):
    _write(data_dir, "valencia_events/valencia_events.json", VALENCIA_RANGE)

    for params in ({"from": "ayer"}, {"to": "2026-13-40"}, {"from": "29/11/2026"}):
        assert client.get("/api/v1/valencia/events", params=params).status_code == 422


def test_valencia_events_filters_keep_the_envelope_and_the_records(data_dir: Path):
    """A filtered answer is the same envelope, with the records as stored."""
    _write(data_dir, "valencia_events/valencia_events.json", VALENCIA_RANGE)

    everything = client.get("/api/v1/valencia/events").json()
    filtered = client.get("/api/v1/valencia/events", params={"category": "ferias"}).json()
    assert filtered["items"] == everything["items"][4:5]
    assert filtered["generated_at"] == everything["generated_at"]


# ---------------------------------------------------------------------------
# GET /api/v1/spanish-aid/records (T-142, T-216)
# ---------------------------------------------------------------------------

AID_DIR = "spanish_public_aid/output"


def _aid(title: str, *, kind: str = "convocatoria", territory: str = "espana", published: str | None = "2026-11-20", **extra) -> dict:
    """A record as the portal ETLs store it (PortalAidModel serialized)."""
    base = {"id": f"x:{title}", "kind": kind, "territory": territory, "title": title, "source_name": "BDNS · Administración del Estado", "url": f"https://example.test/{title}", "published_date": published}
    return {**base, **extra}


def _envelope(*items) -> dict:
    """A portal file as the ETLs write it."""
    return {"metadata": {}, "items": list(items)}


def _write_aid_files(data_dir: Path) -> None:
    """Four of the seven portal files: state calls and grants, a GVA grant file and LABORA."""
    justicia = _aid("Justicia", published="2026-11-30", open_for_applications=True, deadline_date="2026-12-03", bdns_id="945631")
    cerrada = _aid("Cerrada", published="2026-11-02", open_for_applications=False, deadline_date="2026-11-10", bdns_id="945600")
    _write(data_dir, f"{AID_DIR}/bdns_convocatorias_latest.json", _envelope(justicia, cerrada))
    interior = _aid("Guardia Civil", kind="concesion", published="2026-11-28", amount=200000, beneficiary="Ministerio del Interior", bdns_id="945600")
    _write(data_dir, f"{AID_DIR}/bdns_concesiones_latest.json", _envelope(interior))
    gva = _aid("Fomento GVA", kind="concesion", territory="comunidad_valenciana", published="2026-10-30", amount=None, beneficiary="Ayuntamiento de Aldaia", source_name="GVA Oberta · Subvenciones concedidas")
    undated = _aid("Sin fecha", kind="concesion", territory="comunidad_valenciana", published=None, amount=1500.5, beneficiary="Associació de Veïns de Godella")
    _write(data_dir, f"{AID_DIR}/spanish_public_aid_comunidad_valenciana_latest.json", _envelope(gva, undated, "not a record"))
    _write(data_dir, f"{AID_DIR}/spanish_public_aid_labora_latest.json", _envelope(_aid("Hogar LABORA", territory="comunidad_valenciana", published="2026-11-25", open_for_applications=True)))


def _titles(**params) -> list[str]:
    return [item["title"] for item in client.get("/api/v1/spanish-aid/records", params=params).json()["items"]]


def test_spanish_aid_records_all(data_dir: Path):
    """200, every record of every file newest first by the day it entered its source, with the portal key and the BDNS attribution."""
    _write_aid_files(data_dir)

    response = client.get("/api/v1/spanish-aid/records")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"generated_at", "count", "items", "attribution", "legal_notice"}
    assert body["count"] == 6
    assert [item["title"] for item in body["items"]] == ["Justicia", "Guardia Civil", "Hogar LABORA", "Cerrada", "Fomento GVA", "Sin fecha"]
    assert body["items"][0]["source"] == "espana_convocatorias" and body["items"][0]["deadline_date"] == "2026-12-03" and body["items"][0]["open_for_applications"] is True
    assert body["items"][1]["amount"] == 200000 and body["items"][1]["beneficiary"] == "Ministerio del Interior" and body["items"][1]["source"] == "espana_concesiones"
    assert body["items"][2]["source"] == "labora"
    assert body["attribution"] == BDNS_ATTRIBUTION and body["legal_notice"] == BDNS_LEGAL_NOTICE_URL
    assert body["generated_at"] is not None


def test_spanish_aid_records_serve_an_upcoming_call_as_stored_and_never_as_open(data_dir: Path):
    """A call whose application period has not started is «Próxima»: served as stored, and left out by open_only (T-305)."""
    _write(
        data_dir,
        f"{AID_DIR}/bdns_convocatorias_latest.json",
        _envelope(_aid("Fomento GVA", published="2026-11-30", status="Próxima", open_for_applications=False, opening_date="2027-01-19", deadline_date="2027-02-09", bdns_id="945700")),
    )

    (item,) = client.get("/api/v1/spanish-aid/records").json()["items"]
    assert item["status"] == "Próxima" and item["open_for_applications"] is False
    assert item["opening_date"] == "2027-01-19" and item["deadline_date"] == "2027-02-09"
    assert _titles(open_only="true") == []


def test_spanish_aid_records_filters(data_dir: Path):
    """Territory, kind, source, open-only and free text narrow the list; a value outside the vocabulary is a 422."""
    _write_aid_files(data_dir)

    assert _titles(territory="comunidad_valenciana") == ["Hogar LABORA", "Fomento GVA", "Sin fecha"]
    assert _titles(kind="concesion") == ["Guardia Civil", "Fomento GVA", "Sin fecha"]
    assert _titles(source="labora") == ["Hogar LABORA"]
    assert _titles(open_only="true") == ["Justicia", "Hogar LABORA"]
    assert _titles(q="SUBVENCION aldAia") == ["Fomento GVA"]  # accents do not count; every word must appear
    assert _titles(territory="valencia") == []
    assert _titles(territory="godella", kind="concesion", q="nada") == []
    for params in ({"territory": "madrid"}, {"kind": "grant"}, {"source": "nope"}, {"limit": 0}, {"limit": 5001}):
        assert client.get("/api/v1/spanish-aid/records", params=params).status_code == 422, params


def test_spanish_aid_records_order_a_call_the_portal_dates_in_no_way_by_the_day_it_was_first_seen(data_dir: Path):
    """València's «en tramitación» calls carry no date of the portal: ``first_seen_date`` orders them, under every dated record (T-307)."""
    older = _aid("Vista en noviembre", territory="valencia", published=None, first_seen_date="2026-11-19", status="En tramitación")
    newer = _aid("Vista ayer", territory="valencia", published=None, first_seen_date="2026-12-01", status="En tramitación")
    state = _aid("Justicia", published="2026-11-30")
    _write(data_dir, f"{AID_DIR}/spanish_public_aid_valencia_latest.json", _envelope(older, newer))
    _write(data_dir, f"{AID_DIR}/bdns_convocatorias_latest.json", _envelope(state))

    assert _titles() == ["Vista ayer", "Justicia", "Vista en noviembre"]  # by the day alone, like every other record
    assert _titles(source="valencia") == ["Vista ayer", "Vista en noviembre"]


def test_spanish_aid_records_limit(data_dir: Path):
    _write_aid_files(data_dir)

    assert _titles(limit=2) == ["Justicia", "Guardia Civil"]
    assert client.get("/api/v1/spanish-aid/records", params={"limit": 2}).json()["count"] == 2


def test_spanish_aid_records_skip_an_unreadable_file_and_say_nothing_of_bdns_without_it(data_dir: Path):
    _write_aid_files(data_dir)
    (data_dir / AID_DIR / "bdns_convocatorias_latest.json").write_text("{not json", encoding="utf-8")
    (data_dir / AID_DIR / "bdns_concesiones_latest.json").unlink()

    body = client.get("/api/v1/spanish-aid/records").json()

    assert [item["title"] for item in body["items"]] == ["Hogar LABORA", "Fomento GVA", "Sin fecha"]
    assert set(body) == {"generated_at", "count", "items"}


def test_spanish_aid_records_read_the_calls_file_the_etl_of_t076_left(data_dir: Path):
    """A bare list of calls without kind or territory: those of the portal that wrote the file."""
    _write(data_dir, f"{AID_DIR}/bdns_convocatorias_latest.json", [{"bdns_id": "926783", "title": "Antigua", "amounts": {"total_budget": 2400.76}}, {"title": "sin número"}])

    body = client.get("/api/v1/spanish-aid/records").json()

    assert [(item["title"], item["kind"], item["territory"], item["source"]) for item in body["items"]] == [("Antigua", "convocatoria", "espana", "espana_convocatorias")]
    assert body["attribution"] == BDNS_ATTRIBUTION
    assert _titles(territory="espana", kind="convocatoria") == ["Antigua"] and _titles(kind="concesion") == []


def test_spanish_aid_records_missing(data_dir: Path):
    """404 when no portal has written a file yet."""
    response = client.get("/api/v1/spanish-aid/records")

    assert response.status_code == 404
    assert "error" in response.json()


def test_spanish_aid_records_document_their_vocabularies():
    schema = client.get("/openapi.json").json()
    parameters = {parameter["name"]: parameter for parameter in schema["paths"]["/api/v1/spanish-aid/records"]["get"]["parameters"]}

    def vocabulary(name: str) -> list[str]:
        """The values a query parameter accepts: the enum behind its ``$ref``."""
        return schema["components"]["schemas"][parameters[name]["schema"]["anyOf"][0]["$ref"].rsplit("/", 1)[-1]]["enum"]

    assert vocabulary("territory") == [territory.value for territory in AidTerritory]
    assert vocabulary("kind") == [kind.value for kind in AidKind]
    assert parameters["open_only"]["schema"]["default"] is False and parameters["limit"]["schema"]["maximum"] == 5000


# ---------------------------------------------------------------------------
# OpenAPI wiring
# ---------------------------------------------------------------------------


def test_openapi_includes_public_endpoints():
    """The new endpoints show up in the generated OpenAPI schema."""
    schema = client.get("/openapi.json").json()
    for path in ("/api/v1/markets", "/api/v1/radar", "/api/v1/freshness", "/api/v1/digest", "/api/v1/security/kev", "/api/v1/valencia/events", "/api/v1/spanish-aid/records"):
        assert path in schema["paths"]
        assert "get" in schema["paths"][path]
