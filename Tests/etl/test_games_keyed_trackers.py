"""The key-shop trackers that need a key the user opts into: Fanatical (``games_get_fanatical``).

The module skips with one line when ``FANATICAL_API_KEY`` is absent and writes nothing; with it, it reads the
documented Products API once per run and writes records in the shape every key-shop deal shares
(``KeyShopDeal``), which is also the shape Instant Gaming writes.

Nothing here reaches the network: ``requests.get`` is replaced by a function that answers from a fixture. The
Fanatical answer under fixtures/ was written by hand from the API's own Swagger: no key exists with which to
capture a real one, and its product ids are words rather than the API's 24-character hex (a run of hex that long
reads as a key to detect-secrets). Every file goes to tmp_path, never data/.
"""

import json
import logging
from pathlib import Path

import pytest
import requests

from src.etl.games import games_get_fanatical as fanatical
from src.etl.games import games_get_key_shops as instant_gaming
from src.etl.games import games_tracker_common as common
from src.models.price_tracker import KeyShopDeal

FIXTURES = Path(__file__).parent / "fixtures"
NOW = "2026-11-28T06:00:00+00:00"
LATER = "2026-11-28T08:00:00+00:00"
KEY = "a-key-written-for-this-test-only"  # never a real one; the tests check it stays out of every file and log


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class Answer:
    """What requests.get returns, reduced to what the ETL reads."""

    def __init__(self, status: int, body: str) -> None:
        self.status_code = status
        self._body = body

    def json(self):
        return json.loads(self._body)


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A temp project root without the key: every file the ETL reads or writes goes under it, and no test inherits one."""
    monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(common, "ensure_directories", lambda dirs: None)
    (tmp_path / "data" / "games").mkdir(parents=True)
    monkeypatch.delenv(fanatical.ENV_KEY, raising=False)
    return tmp_path


def answer(monkeypatch: pytest.MonkeyPatch, body: str, status: int = 200) -> list[tuple]:
    """Replace requests.get: every call is recorded, and answered with ``body``."""
    calls: list[tuple] = []

    def get(url, params=None, headers=None, timeout=None) -> Answer:
        calls.append((url, params, headers, timeout))
        return Answer(status, body)

    monkeypatch.setattr(requests, "get", get)
    return calls


def records_of(root: Path) -> list[dict]:
    return json.loads((root / "data" / "games" / f"{fanatical.OUTPUT_NAME}.json").read_text(encoding="utf-8"))


def run(monkeypatch: pytest.MonkeyPatch, now: str = NOW) -> None:
    monkeypatch.setenv(fanatical.ENV_KEY, KEY)
    monkeypatch.setattr(fanatical, "utc_now_iso", lambda: now)
    fanatical.main()


# --- Without the key ---
def test_without_the_key_the_run_skips_with_one_line_and_writes_nothing(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answer(monkeypatch, fixture("fanatical_products.json"))

    with caplog.at_level(logging.INFO):
        fanatical.main()

    assert calls == []  # not one request: there is no key to send
    assert [record.getMessage() for record in caplog.records] == ["Fanatical deals ETL skipped: FANATICAL_API_KEY is not set"]
    assert not list((root / "data" / "games").iterdir())


# --- With the key ---
def test_the_run_asks_the_documented_address_once_and_writes_key_shop_deals(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answer(monkeypatch, fixture("fanatical_products.json"))

    with caplog.at_level(logging.INFO):
        run(monkeypatch)

    assert len(calls) == 1  # one request per run: the whole answer comes in one page of at most 50 products
    url, params, headers, timeout = calls[0]
    assert url == "https://da.fanatical.com/api/v1/products"
    assert params == {"apiKey": KEY, "sort": "trending-deals", "limit": 50, "type": "game,dlc,game-bundle", "cc": "ES", "lc": "es"}
    assert headers == common.HEADERS and headers["User-Agent"].startswith("Watchtower/") and timeout == common.REQUEST_TIMEOUT
    records = records_of(root)
    assert [(r["title"], r["shop"], r["discount_pct"]) for r in records] == [  # the best discount first
        ("Cosmic Voyager Bundle", "Fanatical", 93),
        ("Train Sim World 4: Special Edition", "Fanatical", 75),
        ("Puzzle Quest Collection", "Fanatical", 70),
        ("Open Roads", "Fanatical", 60),
        ("Football Manager 2023", "Fanatical", 12),
    ]
    football = records[-1]
    assert (football["deal_id"], football["deal_type"], football["platform"], football["store"]) == ("fanatical:football-manager-2023", "trending_deal", "PC", "Steam")
    assert (football["base_price"], football["sale_price"], football["currency"], football["source_discount_label"]) == (44.99, 39.59, "EUR", "-12%")
    assert (football["sale_end"], football["in_stock"], football["url"]) == (
        "2026-12-08T08:00:00.000Z",
        True,
        "https://www.fanatical.com/en/game/football-manager-2023?utm_medium=partner&utm_campaign=DynamicAdAPI",  # the partner link, as the API gives it
    )
    assert (football["region"], football["region_scope"]) == (None, "unknown")  # the API does not say which region a key is sold for
    assert all(r["first_detected_at"] == NOW == r["last_seen_at"] for r in records)


def test_every_record_has_the_shape_of_a_key_shop_deal_and_no_history_label(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, fixture("fanatical_products.json"))

    run(monkeypatch)

    for record in records_of(root):
        assert set(record) == set(KeyShopDeal.model_fields) | {"first_detected_at", "last_seen_at"}  # neither more nor fewer keys than Instant Gaming writes
        KeyShopDeal.model_validate(record)
    best_ever = records_of(root)[0]  # the API labels this bundle "best-ever"; the label is not repeated
    assert "label" not in best_ever and "labelText" not in best_ever and best_ever["deal_type"] == "trending_deal"


def test_the_key_reaches_the_request_and_nothing_else(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, fixture("fanatical_products.json"))

    with caplog.at_level(logging.DEBUG):
        run(monkeypatch)

    written = [path for path in (root / "data" / "games").iterdir()]
    assert written and all(KEY not in path.read_text(encoding="utf-8") for path in written)
    assert KEY not in caplog.text


# --- What is a deal ---
@pytest.mark.parametrize(
    ("position", "platform"),
    [(0, "PC"), (1, "PC & Mac"), (2, "PC"), (5, "Nintendo Switch"), (6, "PC & Mac")],
)
def test_the_platform_comes_from_the_drm_and_the_operating_systems(position: int, platform: str) -> None:
    product = json.loads(fixture("fanatical_products.json"))[position]

    assert fanatical.platform_of(product) == platform
    assert fanatical.platform_of({"operatingSystems": ["Mac"]}) == "Mac"
    assert fanatical.platform_of({"operatingSystems": ["Linux"]}) == "Linux"
    assert fanatical.platform_of({"drmString": "Epicgames"}) == "Unknown"  # a computer without an operating system named


def test_a_book_a_padding_product_or_a_full_price_one_is_no_deal(caplog: pytest.LogCaptureFixture) -> None:
    products = json.loads(fixture("fanatical_products.json"))

    with caplog.at_level(logging.WARNING):
        built = [fanatical.build_record(product) for product in products]

    assert built[3] is None  # a book at half price is no game
    assert built[4] is None  # padding the API adds to a short list, at full price
    assert fanatical.build_record({**products[0], "price": 44.99}) is None  # no discount
    assert caplog.text == ""


def test_a_label_that_disagrees_by_more_than_a_point_is_logged_and_the_two_prices_win(caplog: pytest.LogCaptureFixture) -> None:
    product = {**json.loads(fixture("fanatical_products.json"))[0], "discountPercent": 20, "discountPercentString": "-20%"}

    with caplog.at_level(logging.WARNING):
        record = fanatical.build_record(product)

    assert record["discount_pct"] == 12
    assert "computed 12% off, Fanatical says 20% off" in caplog.text


def test_a_product_without_a_link_or_a_price_is_left_out_with_a_line(caplog: pytest.LogCaptureFixture) -> None:
    product = json.loads(fixture("fanatical_products.json"))[0]

    with caplog.at_level(logging.WARNING):
        without_link = fanatical.build_record({**product, "href": None})
        without_name = fanatical.build_record({**product, "name": None})

    assert without_link is None and without_name is None
    assert "Football Manager 2023 is not recorded" in caplog.text and "football-manager-2023 is not recorded" in caplog.text


# --- The run and its exit code ---
def test_a_refused_key_fails_the_run_and_keeps_the_last_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answer(monkeypatch, '{"error":"Unauthorized"}', status=401)
    previous = root / "data" / "games" / f"{fanatical.OUTPUT_NAME}.json"
    previous.write_text('[{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts a key the API does not take as a failed run
    assert len(calls) == 1  # no retry
    assert f"Fanatical deals ETL failed: {fanatical.products_url()}: HTTP 401, the key was not accepted" in caplog.text
    assert KEY not in caplog.text
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]


def test_no_answer_fails_the_run_and_never_names_the_key(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(url, params=None, headers=None, timeout=None) -> None:
        # The message a real requests exception carries: the path with its query string, the key in it
        raise requests.exceptions.ConnectionError(f"HTTPSConnectionPool(host='da.fanatical.com', port=443): Max retries exceeded with url: /api/v1/products?apiKey={KEY}&sort=trending-deals")

    monkeypatch.setattr(requests, "get", down)

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1
    assert f"Fanatical deals ETL failed: {fanatical.products_url()}: no answer (ConnectionError)" in caplog.text
    assert KEY not in caplog.text


def test_the_exception_that_carried_the_key_is_not_kept_as_the_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_args, **_kw) -> None:
        raise requests.exceptions.Timeout(f"timed out on /api/v1/products?apiKey={KEY}")

    monkeypatch.setattr(requests, "get", down)

    with pytest.raises(common.SourceError, match="no answer \\(Timeout\\)") as excinfo:
        fanatical.fetch_products(KEY)

    assert excinfo.value.__cause__ is None and excinfo.value.__suppress_context__  # a traceback of it would print the key


def test_an_answer_that_is_no_list_of_products_fails_the_run(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, '{"error":"SomethingElse"}')

    with pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1


def test_an_answer_that_is_not_json_fails_the_run(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, "<html>a captcha page</html>")

    with pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1


def test_an_empty_answer_keeps_the_last_file_and_is_not_a_failure(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, "[]")
    previous = root / "data" / "games" / f"{fanatical.OUTPUT_NAME}.json"
    previous.write_text('[{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        run(monkeypatch)

    assert "No Fanatical deals to record" in caplog.text  # the exit code is 0
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]
    assert not list(previous.parent.glob("*.partial"))


def test_first_detected_at_of_a_deal_survives_the_next_run(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    products = json.loads(fixture("fanatical_products.json"))
    answer(monkeypatch, fixture("fanatical_products.json"))
    run(monkeypatch)
    answer(monkeypatch, json.dumps(products[:1]))  # next day: only Football Manager is still at a discount
    monkeypatch.setattr(fanatical, "utc_now_iso", lambda: LATER)

    fanatical.main()

    records = records_of(root)
    assert [(r["title"], r["first_detected_at"], r["last_seen_at"]) for r in records] == [("Football Manager 2023", NOW, LATER)]


# --- The shape every key-shop source writes ---
def test_instant_gaming_writes_the_same_shape_as_fanatical() -> None:
    tile = common.parse_ig_tiles(fixture("instant_gaming_daily_deals.html"))[0]
    product = common.parse_ig_product(fixture("instant_gaming_daily_deal_product.html"))
    fanatical_record = fanatical.build_record(json.loads(fixture("fanatical_products.json"))[0])

    record = instant_gaming.build_record(tile, product)

    assert record is not None and fanatical_record is not None
    assert list(record) == list(fanatical_record)  # the same keys, in the same order
    KeyShopDeal.model_validate(record)
    assert (record["shop"], record["deal_type"], record["region_scope"]) == ("Instant Gaming", "daily_deal", "unknown")


def test_a_record_that_is_no_deal_is_refused_by_the_shape() -> None:
    deal = instant_gaming.build_record(common.parse_ig_tiles(fixture("instant_gaming_daily_deals.html"))[0], common.parse_ig_product(fixture("instant_gaming_daily_deal_product.html")))

    with pytest.raises(ValueError, match="not a deal"):
        common.key_shop_record(**{**deal, "sale_price": deal["base_price"]})
    with pytest.raises(ValueError, match="not an ISO 4217"):
        common.key_shop_record(**{**deal, "currency": "euros"})
    with pytest.raises(ValueError, match="at least 1 character"):
        common.key_shop_record(**{**deal, "title": ""})
