"""The Epic free-games ETL over the saved answer of Free To Keep's API (T-157).

Epic's own storefront answers a Cloudflare challenge to any client without a browser (three endpoints tried on
2026-12-01, and ``graphql.epicgames.com`` answers "Gone"), so the ETL reads the open JSON API of Free To Keep, a
community mirror of the free-to-keep offers. The fixture is the real answer of 2026-12-01 to the query the ETL
makes (``store=epic-pc``): three PC offers with their start and end dates. Fixtures and stubs only: no request
leaves these tests, and nothing is read from or written to the real ``data/``.

An offer the mirror does not date is saved without a date (T-390): until that change it was dated with the time
of the run.
"""

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
import requests

import src.etl.goldigging.epic_free_games_etl as etl
from src.services.data_loader import format_article_date, get_sortable_date
from src.watchers.data_freshness_watcher import SOURCE_FILES, assess_freshness, newest_item_epoch

FIXTURE = Path(__file__).parent / "fixtures" / "freetokeep_epic_pc_offers.json"
NOW_ISO = "2026-12-01T03:00:00+00:00"
OUTPUT = Path("data") / "epic_free_games" / "output" / "epic_free_games_latest.json"


def _payload() -> dict:
    """The saved answer, as the ETL receives it."""
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class _Response:
    """What ``requests.get`` answers in a test: a status and a body."""

    def __init__(self, status: int, body: bytes = b"", json_data=None) -> None:
        self.status_code = status
        self.content = body
        self._json = json_data

    def json(self):
        if self._json is None:
            raise ValueError("No JSON object could be decoded")
        return self._json


class _Get:
    """A stand-in for ``requests.get`` that answers in turn, and remembers what it was asked."""

    def __init__(self, *answers: _Response | Exception) -> None:
        self.answers = list(answers)
        self.calls: list[dict] = []

    def __call__(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        answer = self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _ok() -> _Response:
    return _Response(200, json_data=_payload())


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    """The project root is tmp_path: the file goes there, the real data/ is never touched."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl.time, "sleep", lambda seconds: None)  # no retry waits
    return tmp_path


def _previous_file(root: Path) -> Path:
    """A file of the previous run, to prove that a failed run leaves it alone."""
    path = root / OUTPUT
    path.parent.mkdir(parents=True)
    path.write_text('[{"title": "Last week\'s game"}]', encoding="utf-8")
    return path


# --- The records of the saved answer ---------------------------------------------------------


def test_the_saved_answer_gives_one_record_per_offer_soonest_expiry_first():
    records = etl.build_records(_payload(), now_iso=NOW_ISO)

    assert [record["title"] for record in records] == ["Contractor: The Clean Up Part II", "Bread and Fred", "Firestone – Idle Clicker Online RPG"]


def test_a_record_carries_the_dates_the_offer_is_claimable_between():
    bread = next(record for record in etl.build_records(_payload(), now_iso=NOW_ISO) if record["title"] == "Bread and Fred")

    assert bread["published"] == "2026-11-26T16:00:00+00:00"  # startsAt: when it became free, in UTC whatever the machine's zone
    assert bread["expires_at"] == "2026-12-03T16:00:00+00:00"  # endsAt: when it is paid again
    assert bread["status"] == "active" and bread["fetched_at"] == NOW_ISO


def test_the_summary_says_in_spanish_until_when_it_is_free_and_what_it_is_about():
    records = {record["title"]: record for record in etl.build_records(_payload(), now_iso=NOW_ISO)}

    # The generic tags of the mirror (Epic Games, PC, Game) say nothing about the game and are left out.
    assert records["Bread and Fred"]["summary"] == "Epic Games Store: gratis hasta 2026-12-03 16:00 UTC · Etiquetas: Adventure, Indie, RPG, Simulation"
    # An offer the mirror dates with a habitual price names it; the weekly ones have none.
    assert records["Contractor: The Clean Up Part II"]["summary"] == "Epic Games Store: gratis hasta 2026-12-02 10:00 UTC · Precio habitual: $3.99 · Etiquetas: Casual, Simulation, First Run, Single Player, Indie"
    assert records["Firestone – Idle Clicker Online RPG"]["summary"] == "Epic Games Store: gratis hasta 2026-12-03 16:00 UTC · Etiquetas: Casual, Indie, RPG, Free To Play"


def test_a_record_has_the_display_shape_of_the_tab_and_links_to_the_page_that_claims():
    (bread,) = [record for record in etl.build_records(_payload(), now_iso=NOW_ISO) if record["title"] == "Bread and Fred"]

    assert bread["link"] == "https://freetokeep.gg/game/bread-and-fred"  # the mirror's page: the feed has no Epic product address to invent
    assert bread["category"] == "epic_free"
    assert bread["source"] == "Epic Games Store (vía Free To Keep)"  # where the game is from, and the credit the mirror asks for
    assert bread["price"] == "Gratis" and bread["deal_type"] == "Juego"
    assert bread["image"] == "https://cdn1.epicgames.com/spt-assets/545b4dd8bb364c12b719268198a93ef3/bread-and-fred-3jnwn.jpg"
    assert bread["offer_id"] == "epic_pc:70beb4010fb349e8" and bread["original_price"] is None


def test_an_answer_with_no_live_offer_gives_no_record():
    assert etl.build_records({"generatedAt": NOW_ISO, "count": 0, "items": []}, now_iso=NOW_ISO) == []


def test_an_item_without_a_title_or_without_dates_is_left_out():
    payload = _payload()
    payload["items"].extend([{"id": "epic_pc:0", "title": "", "url": "https://freetokeep.gg/game/x"}, {"id": "epic_pc:1", "title": "Undated", "url": "https://freetokeep.gg/game/y"}, "not even a mapping"])

    records = etl.build_records(payload, now_iso=NOW_ISO)

    assert [record["offer_id"] for record in records] == ["epic_pc:983fd49335aa2533", "epic_pc:70beb4010fb349e8", "epic_pc:6233f659ca89c53f"]


# --- The date of an offer the mirror does not date ------------------------------------------------


def _without_the_dates_of_the_offers(payload: dict) -> dict:
    """The answer without the two dates the ETL dates an offer by: no ``startsAt``, no ``publishedAt``."""
    for item in payload["items"]:
        item.pop("startsAt", None)
        item.pop("publishedAt", None)
    return payload


def test_an_offer_is_dated_by_when_it_became_free_and_by_nothing_else():
    """``published`` is ``startsAt``, or ``publishedAt`` when the mirror gives no start: never the clock of the run, which goes to
    ``fetched_at`` and stays there (T-390).
    """
    (bread,) = [item for item in _payload()["items"] if item["title"] == "Bread and Fred"]
    bread.pop("startsAt")

    (dated,) = etl.build_records({"items": [bread]}, now_iso=NOW_ISO)
    (undated,) = etl.build_records(_without_the_dates_of_the_offers({"items": [dict(bread)]}), now_iso=NOW_ISO)

    assert datetime.fromisoformat(dated["published"]) == datetime(2026, 11, 26, 16, 5, 5, 649000, tzinfo=UTC)  # publishedAt, in UTC
    assert undated["published"] == "" and undated["fetched_at"] == NOW_ISO


def test_an_offer_the_mirror_does_not_date_sorts_and_shows_by_the_time_it_was_read_as_before():
    """The Scavenging tab sorts each record by the first date field it finds and shows that one: for a record without a ``published`` it is
    ``fetched_at``, the same instant the invented date held, so the offer sits and reads where it did (T-390).
    """
    (undated, *rest) = etl.build_records(_without_the_dates_of_the_offers(_payload()), now_iso=NOW_ISO)

    assert [record["published"] for record in rest] == ["", ""] and all(record["fetched_at"] == NOW_ISO for record in rest + [undated])
    assert get_sortable_date(undated) == datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
    assert format_article_date(undated) == "2026-12-01 03:00 UTC"


def test_the_freshness_watcher_does_not_read_the_clock_of_the_run_as_a_publication_date(root, monkeypatch):
    """``epic_free`` is watched by the age of its newest ``published``: a rotation the ETL missed shows as an offer a week old. Until the
    change an offer without a start date was dated with the clock of the run, so every run made the file look published then and no
    rotation could look missed (T-390). Now such an offer dates nothing: the file is judged by its age alone.
    """
    path = root / OUTPUT
    monkeypatch.setattr(etl.requests, "get", _Get(_Response(200, json_data=_without_the_dates_of_the_offers(_payload()))))

    etl.main()

    assert [record["published"] for record in json.loads(path.read_text(encoding="utf-8"))] == ["", "", ""]
    assert newest_item_epoch(path, "published") is None
    (entry,) = [source for source in SOURCE_FILES if source["key"] == "epic_free"]
    (record,) = assess_freshness([entry], data_dir=root / "data", now=time.time() + 10 * 86400)["sources"]
    assert "content_age_hours" not in record


# --- The request ------------------------------------------------------------------------------


def test_the_run_asks_the_mirror_once_for_the_pc_offers(root, monkeypatch):
    get = _Get(_ok())
    monkeypatch.setattr(etl.requests, "get", get)

    records = etl.fetch_free_games()

    assert len(get.calls) == 1
    (call,) = get.calls
    assert call["url"] == "https://freetokeep.gg/api/v1/offers" and call["params"] == {"store": "epic-pc", "limit": 50}
    assert "Watchtower" in call["headers"]["User-Agent"] and call["timeout"] <= 60
    assert len(records) == 3


# --- A failed run says why, exits 1 and leaves the previous file alone -----------------------


@pytest.mark.parametrize("status", [403, 404, 429])
def test_a_refusal_is_not_retried_and_fails_the_run(root, monkeypatch, caplog, status):
    previous = _previous_file(root)
    get = _Get(_Response(status, b"<html>no</html>"))
    monkeypatch.setattr(etl.requests, "get", get)

    with pytest.raises(SystemExit) as stopped:
        etl.main()

    assert stopped.value.code == 1
    assert len(get.calls) == 1
    assert previous.read_text(encoding="utf-8") == '[{"title": "Last week\'s game"}]'
    assert f"HTTP {status}" in caplog.text and "failed" in caplog.text


def test_a_server_error_is_asked_again_a_few_times_and_then_fails_the_run(root, monkeypatch):
    previous = _previous_file(root)
    get = _Get(*[_Response(503, b"later") for _ in range(5)])
    monkeypatch.setattr(etl.requests, "get", get)

    with pytest.raises(SystemExit) as stopped:
        etl.main()

    assert stopped.value.code == 1 and len(get.calls) == 3
    assert previous.read_text(encoding="utf-8") == '[{"title": "Last week\'s game"}]'


def test_a_lost_connection_is_asked_again_a_few_times_and_then_fails_the_run(root, monkeypatch, caplog):
    get = _Get(*[requests.ConnectionError("connection refused") for _ in range(5)])
    monkeypatch.setattr(etl.requests, "get", get)

    with pytest.raises(SystemExit) as stopped:
        etl.main()

    assert stopped.value.code == 1 and len(get.calls) == 3
    assert "ConnectionError" in caplog.text


def test_a_hiccup_then_an_answer_is_a_good_run(root, monkeypatch):
    monkeypatch.setattr(etl.requests, "get", _Get(_Response(502, b"bad gateway"), _ok()))

    etl.main()

    assert len(json.loads((root / OUTPUT).read_text(encoding="utf-8"))) == 3


def test_an_answer_that_is_not_json_fails_the_run(root, monkeypatch):
    monkeypatch.setattr(etl.requests, "get", _Get(_Response(200, b"<!doctype html><title>Maintenance</title>")))

    with pytest.raises(SystemExit) as stopped:
        etl.main()

    assert stopped.value.code == 1 and not (root / OUTPUT).exists()


def test_an_answer_without_the_list_of_items_fails_the_run(root, monkeypatch):
    monkeypatch.setattr(etl.requests, "get", _Get(_Response(200, json_data={"error": "unknown store"})))

    with pytest.raises(SystemExit) as stopped:
        etl.main()

    assert stopped.value.code == 1 and not (root / OUTPUT).exists()


# --- A good run writes the file the tab reads --------------------------------------------------


def test_a_good_run_writes_the_records_to_the_canonical_file_only(root, monkeypatch):
    monkeypatch.setattr(etl.requests, "get", _Get(_ok()))

    etl.main()

    records = json.loads((root / OUTPUT).read_text(encoding="utf-8"))
    assert [record["title"] for record in records] == ["Contractor: The Clean Up Part II", "Bread and Fred", "Firestone – Idle Clicker Online RPG"]
    assert all(record["category"] == "epic_free" for record in records)
    assert not (root / "data" / "scavenging").exists()  # the legacy copy is history


def test_no_live_offer_writes_an_empty_list_so_the_tab_does_not_show_a_game_that_expired(root, monkeypatch):
    _previous_file(root)
    monkeypatch.setattr(etl.requests, "get", _Get(_Response(200, json_data={"generatedAt": NOW_ISO, "count": 0, "items": []})))

    etl.main()

    assert json.loads((root / OUTPUT).read_text(encoding="utf-8")) == []


def test_a_file_that_cannot_be_written_fails_the_run(root, monkeypatch, caplog):
    (root / OUTPUT).parent.mkdir(parents=True)
    (root / OUTPUT).mkdir()  # a folder where the file should go: the write cannot succeed
    monkeypatch.setattr(etl.requests, "get", _Get(_ok()))

    with pytest.raises(SystemExit) as stopped:
        etl.main()

    assert stopped.value.code == 1 and "failed" in caplog.text
