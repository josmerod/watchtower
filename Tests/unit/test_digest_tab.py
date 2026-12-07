"""Render smoke tests for the 📅 Digest tab (T-054), and its «Hoy en València» block (T-219)."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from src.web.dashboard.components import digest_tab
from src.web.dashboard.components import valencia_events_new_tab as valencia_tab


def _digest_payload():
    return {
        "generated_at": "2026-08-28T10:00:00",
        "date": "2026-08-28",
        "period": {"start": "2026-08-21T10:00:00", "end": "2026-08-28T10:00:00", "days": 7},
        "top_terms": [{"term": "docker", "mentions": 12, "sources": 4}],
        "radar_best": [{"title": "Docker ships a big release", "url": "https://x/1", "source": "Hacker News", "source_key": "hn_frontpage", "published": "2026-08-27", "trending_terms": ["docker"]}],
        "market_movers": {"gainers": [{"name": "Bitcoin", "symbol": "BTC", "change_24h_pct": 5.0}], "losers": [{"name": "Doge", "symbol": "DOGE", "change_24h_pct": -9.9}]},
        "courses_watcher": {"events_last_week": 2, "total_events": 5, "last_check": "2026-08-28T09:00:00"},
        "freshness": {"checked_at": "2026-08-28T09:00:00", "counts": {"fresh": 8, "stale": 2, "critical": 1}},
    }


def _write_digest(tmp_path, payload):
    data_dir = tmp_path / "data" / "insights"
    data_dir.mkdir(parents=True)
    (data_dir / "digest_latest.json").write_text(json.dumps(payload), encoding="utf-8")


def test_tab_renders_with_data(tmp_path, monkeypatch):
    _write_digest(tmp_path, _digest_payload())
    monkeypatch.setattr(digest_tab, "get_project_root", lambda: str(tmp_path))
    layout = digest_tab.render_digest_tab()
    text = str(layout)
    assert "digest-content" in text
    for needle in ("Términos 🔥", "Mejores del Radar", "Movers 📈", "docker", "Docker ships a big release", "Bitcoin", "Doge", "Cursos", "Frescura", "Generado"):
        assert needle in text


def test_tab_renders_empty_state_without_file(tmp_path, monkeypatch):
    monkeypatch.setattr(digest_tab, "get_project_root", lambda: str(tmp_path))
    layout = digest_tab.render_digest_tab()
    text = str(layout)
    assert "digest-content" in text
    assert "Aún no hay digest" in text


def test_partial_digest_renders_without_crash(tmp_path, monkeypatch):
    payload = _digest_payload()
    payload["courses_watcher"] = None
    payload["freshness"] = None
    _write_digest(tmp_path, payload)
    monkeypatch.setattr(digest_tab, "get_project_root", lambda: str(tmp_path))
    text = str(digest_tab.render_digest_tab())
    assert "Bitcoin" in text
    assert "sin datos" in text


def test_refresh_content_rebuilds_from_disk(tmp_path, monkeypatch):
    _write_digest(tmp_path, _digest_payload())
    monkeypatch.setattr(digest_tab, "get_project_root", lambda: str(tmp_path))
    children = digest_tab._render_content(digest_tab._load_digest())
    assert "docker" in str(children)


def test_tab_registered_in_app():
    from src.web.dashboard.app import _TAB_RENDERERS

    assert _TAB_RENDERERS.get("tab-digest") is digest_tab.render_digest_tab


# --- «Hoy en València», the daily summary of the Valencia Events tab (T-219) --------------------------------

MADRID = ZoneInfo("Europe/Madrid")
NOW = datetime(2026, 11, 28, 9, 0, tzinfo=MADRID)  # a Saturday, as the tab's own tests


def _write_valencia(tmp_path, events):
    folder = tmp_path / "data" / "valencia_events"
    folder.mkdir(parents=True)
    (folder / "valencia_events.json").write_text(json.dumps(events), encoding="utf-8")


def _event(title, day_offset, *, hour="", last_day=None, category="música", venue="", price=None, detected_hours_ago=None, permanent=False):
    """An event as the ETL stores it, dated from ``NOW``; a bare date is an all-day event."""
    day = (NOW + timedelta(days=day_offset)).date()
    end = (NOW + timedelta(days=last_day)).date() if last_day is not None else day
    event = {
        "title": title,
        "url": f"https://example.invalid/{title.lower().replace(' ', '-')}",
        "source": "fixture",
        "category": category,
        "start_date": day.isoformat(),
        "end_date": end.isoformat(),
        "start_at": f"{day}T{hour}:00" if hour else f"{day}T00:00:00",
        "end_at": f"{end + timedelta(days=1)}T00:00:00",
        "all_day": not hour,
        "venue": venue,
        "price": price,
        "is_permanent": permanent,
    }
    if detected_hours_ago is not None:
        event["first_detected_at"] = (NOW - timedelta(hours=detected_hours_ago)).isoformat()
    return event


def _props(node) -> dict:
    return node.to_plotly_json()["props"]


def _walk(node):
    """Every props dict of a component tree, in document order."""
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk(item)
    elif hasattr(node, "to_plotly_json"):
        yield _props(node)
        yield from _walk(_props(node).get("children"))
    elif isinstance(node, dict) and "props" in node:
        yield from _walk(node["props"])
    elif isinstance(node, dict):
        yield from _walk(node.get("children"))


def _flat(node) -> list[str]:
    """Every text a component tree shows, in document order."""
    if hasattr(node, "to_plotly_json"):
        return _flat(_props(node))
    if isinstance(node, dict):
        return [text for key in ("props", "children", "label") for text in _flat(node.get(key))]
    if isinstance(node, (list, tuple)):
        return [text for item in node for text in _flat(item)]
    if isinstance(node, bool) or node is None:
        return []
    return [str(node)]


def _text(node) -> str:
    return " | ".join(_flat(node))


def _plain(node) -> str:
    return "".join(_flat(node))


@pytest.fixture
def valencia_clock(monkeypatch):
    monkeypatch.setattr(valencia_tab, "_now", lambda: NOW)


def test_the_valencia_block_shows_the_daily_summary_and_links_to_the_tab(tmp_path, monkeypatch, valencia_clock):
    _write_digest(tmp_path, _digest_payload())
    _write_valencia(
        tmp_path,
        [
            _event("Concierto de hoy", 0, hour="20:00", venue="Sala Nova", price=0, detected_hours_ago=2),
            _event("Taller de hoy", 0, category="infantil", detected_hours_ago=70),
            _event("Cine mañana", 1, hour="19:00", category="cine"),
            _event("Exposición de la semana", 6, last_day=30, category="arte"),
            _event("Teatro del mes que viene", 9),
            _event("Museo permanente", 0, last_day=300, category="arte", permanent=True),
        ],
    )
    monkeypatch.setattr(digest_tab, "get_project_root", lambda: str(tmp_path))

    layout = digest_tab.render_digest_tab()
    text = _text(layout)

    assert "Hoy en València" in text
    assert [_plain(props) for props in _walk(layout) if props.get("className") == "valencia-figure"] == ["2 eventos hoy", "4 en los próximos 7 días"]
    assert "música 1" in text and "infantil 1" in text and "cine 1" in text and "arte 1" in text
    assert "1 nuevo desde ayer" in text
    assert [_plain(props["children"]) for props in _walk(layout) if props.get("className") == "valencia-today-item"] == ["todo el día · Taller de hoy", "20:00 · NUEVO · Concierto de hoy · Sala Nova · Gratis"]
    assert "Cine mañana" not in _text(_card_of(layout, "Hoy en València"))  # the block lists what starts today
    assert "Museo permanente" not in text and "Teatro del mes que viene" not in text  # the offers are shown only by the switch of the tab; the week ends on the seventh day
    link = next(props for props in _walk(layout) if props.get("data-wt-open-tab") == "tab-valencia")
    assert _plain(link) == "Abrir Valencia Events "


def _card_of(layout, title: str):
    """The card whose header shows ``title``."""
    return next(props for props in _walk(layout) if isinstance(props.get("className"), str) and props["className"] == "h-100 shadow-sm" and title in _text(props))


def test_the_valencia_block_is_there_without_a_digest_and_says_so_without_events(tmp_path, monkeypatch):
    monkeypatch.setattr(digest_tab, "get_project_root", lambda: str(tmp_path))
    layout = digest_tab.render_digest_tab()
    text = _text(layout)

    assert "Aún no hay digest" in text  # the block does not depend on the digest file
    assert "Todavía no hay eventos de València" in text and "Abrir Valencia Events" in text
    assert any(props.get("data-wt-open-tab") == "tab-valencia" for props in _walk(layout))
    assert not [props for props in _walk(layout) if props.get("className") == "valencia-figure"]


@pytest.mark.parametrize(
    ("raw", "printed"),
    [
        ("2026-12-06T03:30:00+00:00", "6 dic 2026 04:30"),  # winter: one hour
        ("2026-12-06T03:30:00Z", "6 dic 2026 04:30"),
        ("2026-07-01T09:00:00+00:00", "1 jul 2026 11:00"),  # summer: two
        ("2026-08-28T11:56:43.193774", "28 ago 2026 13:56"),  # a stamp without its zone is UTC, and prints like the two above it (T-409)
        ("", ""),
        ("ayer", "ayer"),
    ],
)
def test_an_instant_with_its_zone_is_printed_in_valencias_time(raw, printed):
    """The digest is written with its instants in UTC, and every one of them is printed in the time of València.

    Cinema and Valencia do the same. Before, an aware stamp printed the hour of UTC: the tab said «Generado: … 03:30» at
    half past four in the container. A stamp without its zone is read as UTC since T-409, like every stamp of ours: the
    digests written before 2026-12-02 dated themselves with the time of the container, and one of them would read an hour
    or two late now; the tab reads ``digest_latest.json`` alone, which every cycle writes again.
    """
    assert digest_tab._fmt_dt(raw) == printed


SPANISH_MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


@pytest.mark.parametrize("month", range(1, 13))
def test_every_month_is_named_in_spanish_and_the_day_carries_no_zero(month):
    """The page speaks Spanish, and Metrics, Notifications and Security name a moment «6 dic 2026 04:30».

    The digest asked ``strftime`` for ``%b``, which answers in the locale of the process: its header said
    «Semana del 29 Nov … al 06 Dec …» inside a sentence in Spanish, with a zero in front of the day. The month is read
    from a table now, so the locale of the machine no longer has a say.
    """
    at_ten = datetime(2026, month, 6, 10, 6, tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo("Europe/Madrid"))
    assert digest_tab._fmt_dt(f"2026-{month:02d}-06T10:06:00+00:00") == f"6 {SPANISH_MONTHS[month - 1]} 2026 {at_ten:%H:%M}"


def test_the_digest_prints_its_moments_in_valencias_time(tmp_path, monkeypatch):
    """The footer and the subtitle read the instants of the file, with their zone or without it (T-409)."""
    payload = _digest_payload()
    payload.update({"generated_at": "2026-12-06T03:30:00+00:00", "period": {"start": "2026-11-29T03:30:00+00:00", "end": "2026-12-06T03:30:00+00:00", "days": 7}})
    payload["freshness"]["checked_at"] = "2026-12-06T03:15:00+00:00"
    _write_digest(tmp_path, payload)
    monkeypatch.setattr(digest_tab, "get_project_root", lambda: str(tmp_path))

    content = _text(digest_tab._render_content(digest_tab._load_digest()))
    layout = _text(digest_tab.render_digest_tab())

    assert "Generado: 6 dic 2026 04:30" in content
    assert "Comprobado: 6 dic 2026 04:15" in content
    assert "Semana del 29 nov 2026 04:30 al 6 dic 2026 04:30" in layout

    (tmp_path / "data" / "insights" / "digest_latest.json").write_text(json.dumps(_digest_payload()), encoding="utf-8")  # stamps without their zone: UTC
    assert "Generado: 28 ago 2026 12:00" in _text(digest_tab._render_content(digest_tab._load_digest()))
