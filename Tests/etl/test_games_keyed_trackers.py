"""The key-shop trackers that need a key the user opts into: Fanatical (``games_get_fanatical``) and
IsThereAnyDeal (``games_get_isthereanydeal_api``).

Each module skips with one line when its key is absent and writes nothing; with it, it reads the documented
address once per run and writes records in the shape every key-shop deal shares (``KeyShopDeal``), which is also
the shape Instant Gaming writes.

Nothing here reaches the network: ``requests.get`` is replaced by a function that answers from a fixture. Both
answers under fixtures/ were written by hand from what each API documents (Fanatical: its Swagger;
IsThereAnyDeal: the response example of its OpenAPI document): no key exists with which to capture a real one.
Fanatical's product ids are words rather than the API's 24-character hex (a run of hex that long reads as a key
to detect-secrets). Every file goes to tmp_path, never data/.
"""

import json
import logging
from pathlib import Path

import pytest
import requests

from src.etl.games import games_get_fanatical as fanatical
from src.etl.games import games_get_isthereanydeal_api as itad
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
    """What requests.get returns, reduced to what the ETLs read."""

    def __init__(self, status: int, body: str) -> None:
        self.status_code = status
        self._body = body

    def json(self):
        return json.loads(self._body)


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A temp project root without either key: every file the ETLs read or write goes under it, and no test inherits one."""
    monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(common, "ensure_directories", lambda dirs: None)
    (tmp_path / "data" / "games").mkdir(parents=True)
    for module in (fanatical, itad):
        monkeypatch.delenv(module.ENV_KEY, raising=False)
    return tmp_path


def answer(monkeypatch: pytest.MonkeyPatch, body: str, status: int = 200) -> list[tuple]:
    """Replace requests.get: every call is recorded, and answered with ``body``."""
    calls: list[tuple] = []

    def get(url, params=None, headers=None, timeout=None) -> Answer:
        calls.append((url, params, headers, timeout))
        return Answer(status, body)

    monkeypatch.setattr(requests, "get", get)
    return calls


def records_of(root: Path, output_name: str = fanatical.OUTPUT_NAME) -> list[dict]:
    return json.loads((root / "data" / "games" / f"{output_name}.json").read_text(encoding="utf-8"))


def run(monkeypatch: pytest.MonkeyPatch, now: str = NOW) -> None:
    monkeypatch.setenv(fanatical.ENV_KEY, KEY)
    monkeypatch.setattr(fanatical, "utc_now_iso", lambda: now)
    fanatical.main()


def run_itad(monkeypatch: pytest.MonkeyPatch, now: str = NOW) -> None:
    monkeypatch.setenv(itad.ENV_KEY, KEY)
    monkeypatch.setattr(itad, "utc_now_iso", lambda: now)
    itad.main()


# --- Without the key ---
def test_without_the_key_the_run_skips_with_one_line_and_writes_nothing(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answer(monkeypatch, fixture("fanatical_products.json"))

    with caplog.at_level(logging.INFO):
        fanatical.main()

    assert calls == []  # not one request: there is no key to send
    assert [record.getMessage() for record in caplog.records] == ["Fanatical deals ETL skipped: FANATICAL_API_KEY is not set"]
    assert not list((root / "data" / "games").iterdir())


def test_without_the_key_and_with_the_file_of_an_earlier_run_the_line_warns_that_the_file_outlived_its_key(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key is gone and ``fanatical_deals.json`` is still there (T-394).

    Nothing rewrites that file and no freshness alert names it, so the run says in one WARNING what the situation is:
    the file has outlived its key. One line, the exit code 0 all the same (a user who took the key out has no failed
    run to look at), the file untouched, and no address in the line: the file is named by its name, not by its path.
    """
    calls = answer(monkeypatch, fixture("fanatical_products.json"))
    previous = root / "data" / "games" / f"{fanatical.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"deal_id": "fanatical:football-manager-2023", "title": "the file of an earlier run"}]')

    with caplog.at_level(logging.INFO):
        fanatical.main()  # no SystemExit

    assert calls == []  # there is no key to send
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", f"Fanatical deals ETL skipped: FANATICAL_API_KEY is not set, and the file an earlier run wrote with it ({fanatical.OUTPUT_NAME}.json) is still on disk: the file has outlived its key and nothing renews it")
    ]
    assert all(record.exc_info is None for record in caplog.records)  # one line: nothing is printed as a traceback
    line = caplog.records[0].getMessage()
    assert str(root) not in line and "/" not in line and "\\" not in line and "http" not in line  # no path, no address
    assert previous.read_bytes() == b'[{"deal_id": "fanatical:football-manager-2023", "title": "the file of an earlier run"}]'  # nothing is deleted in production
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{fanatical.OUTPUT_NAME}.json"]  # and nothing is added next to it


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
    """One line each that names the product and what the shape refused in it (T-394): not pydantic's message, which runs over several lines, repeats the refused value and ends with the address of its documentation."""
    product = json.loads(fixture("fanatical_products.json"))[0]

    with caplog.at_level(logging.WARNING):
        without_link = fanatical.build_record({**product, "href": None})
        without_name = fanatical.build_record({**product, "name": None})

    assert without_link is None and without_name is None
    assert [record.getMessage() for record in caplog.records if "is not recorded" in record.getMessage()] == [
        "Fanatical: Football Manager 2023 is not recorded: url: Input should be a valid string",
        "Fanatical: football-manager-2023 is not recorded: title: String should have at least 1 character",
    ]
    assert all("\n" not in record.getMessage() and "http" not in record.getMessage() for record in caplog.records)


# --- The run and its exit code ---
def test_a_refused_key_fails_the_run_and_keeps_the_last_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answer(monkeypatch, '{"error":"Unauthorized"}', status=401)
    previous = root / "data" / "games" / f"{fanatical.OUTPUT_NAME}.json"
    previous.write_text('[{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts a key the API does not take as a failed run
    assert len(calls) == 1  # no retry
    assert "Fanatical deals ETL failed: SourceError: HTTP 401, the key was not accepted" in caplog.text  # the class and what happened (T-410)
    assert KEY not in caplog.text
    assert fanatical.API_URL not in caplog.text  # the address, whose query string carries the key, is not written either
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]


def test_no_answer_fails_the_run_and_never_names_the_key(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(url, params=None, headers=None, timeout=None) -> None:
        # The message a real requests exception carries: the path with its query string, the key in it
        raise requests.exceptions.ConnectionError(f"HTTPSConnectionPool(host='da.fanatical.com', port=443): Max retries exceeded with url: /api/v1/products?apiKey={KEY}&sort=trending-deals")

    monkeypatch.setattr(requests, "get", down)

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1
    assert "Fanatical deals ETL failed: SourceError: no answer (ConnectionError)" in caplog.text  # the class of the error, never its message (T-410)
    assert KEY not in caplog.text


def _as_printed(record: logging.LogRecord) -> str:
    """What a handler writes for a record: its message and, when it carries an exception, the traceback under it."""
    return logging.Formatter().format(record)


def test_an_error_the_module_does_not_expect_fails_the_run_with_its_type_alone(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """An exception that is no SourceError (T-397, its point 2): one line with its type, and neither its message nor a traceback.

    The wrapper quoted the message with the key replaced by hand, and printed the traceback, whose last line is the message as it
    was: a key or an address in it reached the common log. Now the type alone is written, the exit code is 1 and the previous file stays.
    """
    address = f"https://example.test/products?apiKey={KEY}"

    def down(url, params=None, headers=None, timeout=None) -> None:
        raise OSError(f"cannot read {address}")

    monkeypatch.setattr(requests, "get", down)
    previous = root / "data" / "games" / f"{fanatical.OUTPUT_NAME}.json"
    previous.write_text('[{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts it as a failed run
    printed = [_as_printed(record) for record in caplog.records]
    assert not any(KEY in text for text in printed), "the key reached the common log"  # the traceback printed the message as it was
    assert not any("example.test" in text for text in printed), "an address reached the common log"
    assert [record.getMessage() for record in caplog.records if record.levelname == "ERROR"] == ["Fanatical deals ETL failed: OSError"]  # the type, alone
    assert all(record.exc_info is None for record in caplog.records)  # no traceback in the common log
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{fanatical.OUTPUT_NAME}.json"]  # nothing half is left next to it


CUT = '[{"title": "Kept from the run bef'  # the file of the run before, cut where a run died while writing: not JSON
HOW_IT_IS_READ = "The file of the run before could not be read whole (JSONDecodeError: "  # how the helper of the trackers says it, up to what the decoder says
ENDS_HERE = "the run ends here and leaves the file as it is"


@pytest.mark.parametrize(
    ("etl", "run_it", "label", "names_why"),
    [(fanatical, run, "Fanatical deals", False), (itad, run_itad, "IsThereAnyDeal", True)],
    ids=["Fanatical", "IsThereAnyDeal"],
)
def test_a_file_of_the_run_before_that_cannot_be_read_fails_the_run_before_any_request_and_leaves_the_file(
    root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, etl, run_it, label: str, names_why: bool
) -> None:
    """T-496. ``first_detected_at`` is what only the file of the run before holds. Until 2026-12-09 a file that could not be read gave no record, with no line,
    and the run wrote the file again from what it read: every deal only the file held was lost with its date, and the run ended well.

    The file is read before anything is asked or written: the run ends with the exit code 1, the helper of the trackers says how in one line at
    ERROR, and the file stays as it was. The wrapper of Fanatical logs the type of such an error alone and the one of IsThereAnyDeal says what
    happened, as each does for every error of its own (T-410). Each way a file cannot be read whole is proven once for every tracker in
    ``Tests/etl/test_unreadable_previous_file.py``."""
    calls = answer(monkeypatch, "[]")
    previous = root / "data" / "games" / f"{etl.OUTPUT_NAME}.json"
    previous.write_text(CUT, encoding="utf-8")

    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as excinfo:
        run_it(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts it as a failed run
    assert calls == []  # nothing is asked: the file is read first
    lines = [record.getMessage() for record in caplog.records if record.levelname == "ERROR"]
    assert len(lines) == 2 and lines[0].startswith(HOW_IT_IS_READ) and lines[0].endswith(ENDS_HERE), lines
    assert (lines[1] == f"{label} ETL failed: ETLError") if not names_why else lines[1].startswith(f"{label} ETL failed: ETLError: {HOW_IT_IS_READ}"), lines
    assert previous.read_text(encoding="utf-8") == CUT
    assert sorted(path.name for path in previous.parent.iterdir()) == [previous.name]  # nothing half is left next to it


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


def test_products_that_none_is_a_deal_fail_the_run_and_keep_the_last_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Products that match the request are listed and not one is a game at a discount: nothing was read (T-394).

    The run used to keep the previous file with the exit code 0 and the line "No Fanatical deals to record", and
    the cycle said SUCCESS over a file nothing had renewed.
    """
    answer(monkeypatch, json.dumps([{**product, "price": product["fullPrice"]} for product in json.loads(fixture("fanatical_products.json"))]))  # every product at full price
    previous = root / "data" / "games" / f"{fanatical.OUTPUT_NAME}.json"
    previous.write_text('[{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts an answer from which nothing could be read as failed
    assert "Fanatical deals ETL failed: SourceError: 6 products match the request and none is a game at a discount" in caplog.text  # 7 listed: one is padding
    assert "to record" not in caplog.text  # the line that said nothing about which way it failed
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]
    assert not list(previous.parent.glob("*.partial"))


def test_a_list_of_padding_alone_keeps_the_last_file_and_is_not_a_failure(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The API pads a list that came short with products that match no filter: a list of padding alone is its empty answer."""
    answer(monkeypatch, json.dumps(json.loads(fixture("fanatical_products.json"))[4:5]))  # the filler at full price
    previous = root / "data" / "games" / f"{fanatical.OUTPUT_NAME}.json"
    previous.write_text('[{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        run(monkeypatch)  # not a failed run: the exit code is 0

    assert "No Fanatical deals to record" in caplog.text
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]
    assert not list(previous.parent.glob("*.partial"))


def test_a_list_whose_entries_are_no_objects_fails_the_run_and_keeps_the_last_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The API answered a list in which not one entry is a product: nothing was read. ``[]`` used to end the run with exit 0."""
    answer(monkeypatch, '[1, "two", null]')
    previous = root / "data" / "games" / f"{fanatical.OUTPUT_NAME}.json"
    previous.write_text('[{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        run(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts an answer that holds no product as a failed run
    assert "Fanatical deals ETL failed: SourceError: the list holds 3 entries and none is an object" in caplog.text
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"deal_id": "fanatical:football-manager-2023", "title": "the previous file"}]
    assert not list(previous.parent.glob("*.partial"))


def test_the_products_of_a_mixed_list_are_read_and_what_is_no_object_costs_its_entry_alone(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An entry that is no object among real products is skipped, and the run is not a failure for it."""
    products = json.loads(fixture("fanatical_products.json"))
    answer(monkeypatch, json.dumps([products[0], "not a product", None, *products[1:]]))

    run(monkeypatch)

    assert [record["title"] for record in records_of(root)] == ["Cosmic Voyager Bundle", "Train Sim World 4: Special Edition", "Puzzle Quest Collection", "Open Roads", "Football Manager 2023"]


def test_first_detected_at_of_a_deal_survives_the_next_run(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    products = json.loads(fixture("fanatical_products.json"))
    answer(monkeypatch, fixture("fanatical_products.json"))
    run(monkeypatch)
    answer(monkeypatch, json.dumps(products[:1]))  # next day: only Football Manager is still at a discount
    monkeypatch.setattr(fanatical, "utc_now_iso", lambda: LATER)

    fanatical.main()

    records = records_of(root)
    assert [(r["title"], r["first_detected_at"], r["last_seen_at"]) for r in records] == [("Football Manager 2023", NOW, LATER)]


# ======================================================================
# IsThereAnyDeal: the deals of its list, at the stores asked for
# ======================================================================
ITAD_FIXTURE = "isthereanydeal_deals.json"


def listed(position: int) -> dict:
    return json.loads(fixture(ITAD_FIXTURE))["list"][position]


# --- Without the key ---
def test_itad_without_the_key_the_run_skips_with_one_line_and_writes_nothing(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answer(monkeypatch, fixture(ITAD_FIXTURE))

    with caplog.at_level(logging.INFO):
        itad.main()

    assert calls == []
    assert [record.getMessage() for record in caplog.records] == ["IsThereAnyDeal ETL skipped: API_ITAD_KEY is not set"]
    assert not list((root / "data" / "games").iterdir())


def test_itad_without_the_key_and_with_the_file_of_an_earlier_run_the_line_warns_that_the_file_outlived_its_key(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """As for Fanatical (T-394): the file of a run that had the key stays, and the run without it says so in one WARNING."""
    calls = answer(monkeypatch, fixture(ITAD_FIXTURE))
    previous = root / "data" / "games" / f"{itad.OUTPUT_NAME}.json"
    previous.write_bytes(b'[{"deal_id": "isthereanydeal:x:61", "title": "the file of an earlier run"}]')

    with caplog.at_level(logging.INFO):
        itad.main()  # no SystemExit

    assert calls == []
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", f"IsThereAnyDeal ETL skipped: API_ITAD_KEY is not set, and the file an earlier run wrote with it ({itad.OUTPUT_NAME}.json) is still on disk: the file has outlived its key and nothing renews it")
    ]
    assert all(record.exc_info is None for record in caplog.records)
    line = caplog.records[0].getMessage()
    assert str(root) not in line and "/" not in line and "\\" not in line and "http" not in line
    assert previous.read_bytes() == b'[{"deal_id": "isthereanydeal:x:61", "title": "the file of an earlier run"}]'
    assert sorted(path.name for path in previous.parent.iterdir()) == [f"{itad.OUTPUT_NAME}.json"]


# --- With the key ---
def test_itad_asks_the_documented_address_once_with_the_key_in_its_header_and_writes_key_shop_deals(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answer(monkeypatch, fixture(ITAD_FIXTURE))

    with caplog.at_level(logging.INFO):
        run_itad(monkeypatch)

    assert len(calls) == 1  # one request a run: the 200 deepest discounts come in one page
    url, params, headers, timeout = calls[0]
    assert url == "https://api.isthereanydeal.com/deals/v2"
    assert params == {"country": "ES", "limit": 200, "sort": "-cut", "shops": "61,16,35,37,36,6"}  # Steam, Epic, GOG, Humble Store, GreenManGaming, Fanatical
    assert headers == {**common.HEADERS, "ITAD-API-Key": KEY} and timeout == common.REQUEST_TIMEOUT
    records = records_of(root, itad.OUTPUT_NAME)
    assert [(r["title"], r["shop"], r["discount_pct"]) for r in records] == [  # the best discount first
        ("Shadow of the Tomb Raider: Definitive Edition", "GOG", 90),
        ("EA Sports FC 25", "GreenManGaming", 87),
        ("Celeste", "Steam", 80),
        ("Stardew Valley", "Humble Store", 42),
        ("Cyberpunk 2077: Phantom Liberty", "Epic Game Store", 33),
    ]
    celeste = records[2]
    assert (celeste["deal_id"], celeste["deal_type"], celeste["platform"], celeste["store"]) == ("isthereanydeal:018d937e-e9ce-718b-9715-0000000000a1:61", "best_price", "PC & Mac", "Steam")
    assert (celeste["base_price"], celeste["sale_price"], celeste["currency"], celeste["source_discount_label"]) == (19.99, 3.99, "EUR", "-80%")
    assert (celeste["sale_end"], celeste["in_stock"], celeste["url"]) == ("2026-12-05T02:59:59+01:00", True, "https://itad.link/018d9386-0000-7319-8ecc-0000000000b1/")  # the link as the API gives it
    assert (celeste["region"], celeste["region_scope"]) == (None, "unknown")
    assert records[0]["sale_end"] is None  # no end stated: the API answered null
    assert records[1]["store"] == "Steam, EA App"  # a key that redeems at either
    assert all(r["first_detected_at"] == NOW == r["last_seen_at"] for r in records)
    assert "IsThereAnyDeal: 5 deals among 8 listed, 3 left out" in caplog.text


def test_itad_records_carry_no_price_history_and_no_flag(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The API states the lowest price it has ever seen and flags the deals at one: none of it is recorded."""
    answer(monkeypatch, fixture(ITAD_FIXTURE))

    run_itad(monkeypatch)

    for record in records_of(root, itad.OUTPUT_NAME):
        assert set(record) == set(KeyShopDeal.model_fields) | {"first_detected_at", "last_seen_at"}
        KeyShopDeal.model_validate(record)
    historic_low = records_of(root, itad.OUTPUT_NAME)[0]  # the API flags this deal "H", at its lowest price ever
    assert not {"flag", "historyLow", "historyLow_1y", "historyLow_3m", "storeLow", "assets", "slug"} & set(historic_low)


def test_itad_the_key_reaches_the_header_and_nothing_else(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = answer(monkeypatch, fixture(ITAD_FIXTURE))

    with caplog.at_level(logging.DEBUG):
        run_itad(monkeypatch)

    url, params, _headers, _timeout = calls[0]
    assert KEY not in url and KEY not in json.dumps(params)  # never in the address: an address ends up in logs
    written = [path for path in (root / "data" / "games").iterdir()]
    assert written and all(KEY not in path.read_text(encoding="utf-8") for path in written)
    assert KEY not in caplog.text


# --- What is a deal ---
def test_itad_the_platform_comes_from_the_platforms_named() -> None:
    def platform(*names: str) -> str:
        return itad.platform_of({"platforms": [{"id": 1, "name": name} for name in names]})

    assert platform("Windows") == "PC"
    assert platform("Windows", "Mac", "Linux") == "PC & Mac"  # the same label Instant Gaming and Fanatical give a computer with Mac among its systems
    assert platform("Mac") == "Mac"
    assert platform("Linux") == "Linux"
    assert itad.platform_of({"platforms": []}) == "Unknown" and itad.platform_of({}) == "Unknown"


def test_itad_a_voucher_price_or_a_full_price_one_is_no_deal(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        voucher = itad.build_record(listed(1))
        full_price = itad.build_record(listed(6))

    assert voucher is None  # 51% off with a code the record cannot carry: not a price the user can pay by clicking
    assert full_price is None
    assert caplog.text == ""  # neither is a surprise worth a line


def test_itad_a_cut_that_disagrees_by_more_than_a_point_is_logged_and_the_two_prices_win(caplog: pytest.LogCaptureFixture) -> None:
    item = {**listed(7), "deal": {**listed(7)["deal"], "url": "https://itad.link/018d9386-0000-7319-8ecc-0000000000b8/"}}  # 2.49 out of 9.99 is 75% off; the API says 70%

    with caplog.at_level(logging.WARNING):
        record = itad.build_record(item)

    assert record is not None and record["discount_pct"] == 75 and record["source_discount_label"] == "-70%"
    assert "computed 75% off, IsThereAnyDeal says 70% off" in caplog.text


def test_itad_a_deal_without_a_link_or_a_name_is_left_out_with_a_line(caplog: pytest.LogCaptureFixture) -> None:
    """As for Fanatical (T-394): one line each, the field and what it asks, and nothing of pydantic's framing."""
    item = listed(0)

    with caplog.at_level(logging.WARNING):
        without_link = itad.build_record(listed(7))
        without_name = itad.build_record({**item, "title": None})

    assert without_link is None and without_name is None
    assert [record.getMessage() for record in caplog.records if "is not recorded" in record.getMessage()] == [
        "IsThereAnyDeal: Terraria is not recorded: url: Input should be a valid string",
        f"IsThereAnyDeal: {item['id']} is not recorded: title: String should have at least 1 character",
    ]
    assert all("\n" not in record.getMessage() and "http" not in record.getMessage() for record in caplog.records)


def test_itad_the_link_is_kept_as_the_api_gives_it() -> None:
    """The terms of the API forbid changing the data: the affiliate tag of the link stays."""
    item = listed(0)
    item["deal"]["url"] = "https://itad.link/018d9386-0000-7319-8ecc-0000000000b1/?deal=abc123"

    assert itad.build_record(item)["url"] == "https://itad.link/018d9386-0000-7319-8ecc-0000000000b1/?deal=abc123"  # type: ignore[index]


# --- The run and its exit code ---
@pytest.mark.parametrize(("status", "line"), [(403, "HTTP 403, the key was not accepted"), (429, "HTTP 429, the API is limiting this key"), (500, "HTTP 500")])
def test_itad_a_refused_request_fails_the_run_and_keeps_the_last_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, status: int, line: str) -> None:
    calls = answer(monkeypatch, '{"error":"Missing api key"}', status=status)
    previous = root / "data" / "games" / f"{itad.OUTPUT_NAME}.json"
    previous.write_text('[{"deal_id": "isthereanydeal:x:61", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as excinfo:
        run_itad(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts a key the API does not take as a failed run
    assert len(calls) == 1  # no retry
    assert f"IsThereAnyDeal ETL failed: SourceError: {line}" in caplog.text  # the API by the line itself: never its address (T-410)
    assert KEY not in caplog.text
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"deal_id": "isthereanydeal:x:61", "title": "the previous file"}]


def test_itad_no_answer_fails_the_run_and_never_names_the_key(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(url, params=None, headers=None, timeout=None) -> None:
        raise requests.exceptions.ConnectionError("HTTPSConnectionPool(host='api.isthereanydeal.com', port=443): Max retries exceeded")

    monkeypatch.setattr(requests, "get", down)

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as excinfo:
        run_itad(monkeypatch)

    assert excinfo.value.code == 1
    assert "IsThereAnyDeal ETL failed: SourceError: no answer (ConnectionError)" in caplog.text  # the class of the request error, and no address (T-410)
    assert KEY not in caplog.text


def test_itad_the_exception_of_the_request_is_not_kept_as_the_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_args, **_kw) -> None:
        raise requests.exceptions.InvalidHeader(f"the header ITAD-API-Key holds {KEY}")

    monkeypatch.setattr(requests, "get", down)

    with pytest.raises(common.SourceError, match="no answer \\(InvalidHeader\\)") as excinfo:
        itad.fetch_deals(KEY)

    assert excinfo.value.__cause__ is None and excinfo.value.__suppress_context__  # a traceback of it could quote the key


@pytest.mark.parametrize("body", ['{"error":"SomethingElse"}', '{"list": "not a list"}', '{"list": null}', "<html>a captcha page</html>"])
def test_itad_an_answer_that_is_no_list_of_deals_fails_the_run(root: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    answer(monkeypatch, body)

    with pytest.raises(SystemExit) as excinfo:
        run_itad(monkeypatch)

    assert excinfo.value.code == 1


def test_itad_an_empty_list_keeps_the_last_file_and_is_not_a_failure(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, '{"nextOffset": null, "hasMore": false, "list": []}')
    previous = root / "data" / "games" / f"{itad.OUTPUT_NAME}.json"
    previous.write_text('[{"deal_id": "isthereanydeal:x:61", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        run_itad(monkeypatch)

    assert "No IsThereAnyDeal deals to record" in caplog.text  # the exit code is 0
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"deal_id": "isthereanydeal:x:61", "title": "the previous file"}]
    assert not list(previous.parent.glob("*.partial"))


def test_itad_a_list_whose_deals_none_could_be_recorded_fails_the_run_and_keeps_the_last_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its list holds deals and not one could be recorded: nothing was read, the way it is the day the API stops naming the link of a deal (T-394).

    The run used to keep the previous file with the exit code 0, and the cycle said SUCCESS over a file nothing had renewed.
    """
    items = [listed(0), listed(2)]
    for item in items:
        item["deal"]["url"] = None
    answer(monkeypatch, json.dumps({"nextOffset": None, "hasMore": False, "list": items}))
    previous = root / "data" / "games" / f"{itad.OUTPUT_NAME}.json"
    previous.write_text('[{"deal_id": "isthereanydeal:x:61", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        run_itad(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts an answer from which nothing could be read as failed
    assert "IsThereAnyDeal ETL failed: SourceError: the list holds 2 deals and none could be recorded" in caplog.text  # never the address of the API (T-410)
    assert sum("is not recorded" in record.getMessage() for record in caplog.records) == 2  # each deal says why, in its own line
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"deal_id": "isthereanydeal:x:61", "title": "the previous file"}]
    assert not list(previous.parent.glob("*.partial"))


def test_itad_a_list_whose_entries_are_no_objects_fails_the_run_and_keeps_the_last_file(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its list holds entries and not one is a deal object: nothing was read. ``[]`` used to end the run with exit 0."""
    answer(monkeypatch, '{"nextOffset": null, "hasMore": false, "list": [1, "two", null]}')
    previous = root / "data" / "games" / f"{itad.OUTPUT_NAME}.json"
    previous.write_text('[{"deal_id": "isthereanydeal:x:61", "title": "the previous file"}]', encoding="utf-8")

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as excinfo:
        run_itad(monkeypatch)

    assert excinfo.value.code == 1  # the scheduler counts an answer that holds no deal as a failed run
    assert "IsThereAnyDeal ETL failed: SourceError: the list holds 3 entries and none is an object" in caplog.text  # never the address of the API (T-410)
    assert json.loads(previous.read_text(encoding="utf-8")) == [{"deal_id": "isthereanydeal:x:61", "title": "the previous file"}]
    assert not list(previous.parent.glob("*.partial"))


def test_itad_the_objects_of_a_mixed_list_are_read_and_what_is_no_object_costs_its_entry_alone(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An entry that is no object among real deals is skipped, and the run is not a failure for it."""
    items = json.loads(fixture(ITAD_FIXTURE))["list"]
    answer(monkeypatch, json.dumps({"nextOffset": None, "hasMore": False, "list": [items[0], "not a deal", None, *items[1:]]}))

    run_itad(monkeypatch)

    assert [record["title"] for record in records_of(root, itad.OUTPUT_NAME)] == ["Shadow of the Tomb Raider: Definitive Edition", "EA Sports FC 25", "Celeste", "Stardew Valley", "Cyberpunk 2077: Phantom Liberty"]


def test_itad_a_list_that_goes_on_says_so_in_the_log(root: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.loads(fixture(ITAD_FIXTURE))
    body["hasMore"] = True
    answer(monkeypatch, json.dumps(body))

    with caplog.at_level(logging.INFO):
        run_itad(monkeypatch)

    assert "IsThereAnyDeal: its list goes on past these 200; the deepest discounts come first" in caplog.text
    assert len(records_of(root, itad.OUTPUT_NAME)) == 5  # one request all the same


def test_itad_first_detected_at_of_a_deal_survives_the_next_run(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    items = json.loads(fixture(ITAD_FIXTURE))["list"]
    answer(monkeypatch, fixture(ITAD_FIXTURE))
    run_itad(monkeypatch)
    answer(monkeypatch, json.dumps({"nextOffset": 200, "hasMore": False, "list": items[2:3]}))  # next day: only Shadow of the Tomb Raider is left
    monkeypatch.setattr(itad, "utc_now_iso", lambda: LATER)

    itad.main()

    records = records_of(root, itad.OUTPUT_NAME)
    assert [(r["title"], r["first_detected_at"], r["last_seen_at"]) for r in records] == [("Shadow of the Tomb Raider: Definitive Edition", NOW, LATER)]


# --- The shape every key-shop source writes ---
def test_instant_gaming_writes_the_same_shape_as_fanatical_and_itad() -> None:
    tile = common.parse_ig_tiles(fixture("instant_gaming_daily_deals.html"))[0]
    product = common.parse_ig_product(fixture("instant_gaming_daily_deal_product.html"))
    fanatical_record = fanatical.build_record(json.loads(fixture("fanatical_products.json"))[0])
    itad_record = itad.build_record(listed(0))

    record = instant_gaming.build_record(tile, product)

    assert record is not None and fanatical_record is not None and itad_record is not None
    assert list(record) == list(fanatical_record) == list(itad_record)  # the same keys, in the same order
    KeyShopDeal.model_validate(record)
    assert (record["shop"], record["deal_type"], record["region_scope"]) == ("Instant Gaming", "daily_deal", "unknown")
    assert (itad_record["shop"], itad_record["deal_type"], itad_record["region_scope"]) == ("Steam", "best_price", "unknown")


def test_a_record_that_is_no_deal_is_refused_by_the_shape_in_one_line() -> None:
    """The refusal is a ValueError of one line: the field and what it asks (T-394).

    Pydantic's message is left out of it: the count of errors, every refused value repeated after ``input_value=``,
    and the address of its documentation. What a validator of the model says stays: it is the reason.
    """
    deal = instant_gaming.build_record(common.parse_ig_tiles(fixture("instant_gaming_daily_deals.html"))[0], common.parse_ig_product(fixture("instant_gaming_daily_deal_product.html")))
    refused: dict[str, str] = {}

    for field, value in (("sale_price", deal["base_price"]), ("currency", "euros"), ("title", "")):
        with pytest.raises(ValueError) as excinfo:
            common.key_shop_record(**{**deal, field: value})
        assert type(excinfo.value) is ValueError  # what the sources catch, never pydantic's own class
        assert excinfo.value.__cause__ is None and excinfo.value.__suppress_context__  # a traceback of it would print pydantic's message
        refused[field] = str(excinfo.value)

    assert refused == {
        "sale_price": f"not a deal: {deal['base_price']} is not below the base price {deal['base_price']}",
        "currency": "currency: not an ISO 4217 currency code: euros",
        "title": "title: String should have at least 1 character",
    }
    assert all("\n" not in line and "http" not in line and "validation error" not in line for line in refused.values())
