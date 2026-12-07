"""The Humble ETL reads what the listing page states instead of inventing it (T-193).

Every bundle came out with "now + 14 days" as its end date and no item: the tiles alone state neither. The page
embeds an object per bundle with the end date, the item count and the first titles. Fixtures only: the pages are
strings built here in the page's shape, and the scraper's files go to tmp_path, never data/.

The last section is the run (the T-362 rule): a run that reads no bundle fails instead of saving a record that
says so. No test launches a browser there: ``async_playwright()`` answers fakes.
"""

import asyncio
import json
import logging
import os
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from playwright.async_api import Error as PlaywrightError

from Tests.conftest import run_coroutine
from src.etl.games import games_get_humblebundles as etl

HUMBLE = "https://www.humblebundle.com"


def _bundle(slug: str, titles: list[str], items_count=11, end_date="2026-12-08T05:00:00.000Z", category="games", title=None) -> dict:
    """An object in the shape the page embeds, trimmed to what the ETL reads plus two keys it ignores."""
    return {
        "category": category,
        "endDate": end_date,
        "id": "e8ee7155-838e-4290-83b2-6d9acd69815e",
        "includedItemTitles": titles,
        "itemsCount": str(items_count),
        "platforms": ["windows", "mac"],
        "displayPrice": {"currentPrice": {"centAmount": "1367", "currencyCode": "EUR"}},
        "productKey": slug.replace("-", ""),
        "productType": "humble-bundle",
        "slug": slug,
        "title": slug.replace("-", " ").title() if title is None else title,
        "url": f"/{category}/{slug}",
    }


def _page(*lines: str) -> str:
    """A page in the shape Next.js ships: its data as an escaped string inside a push call, among other lines."""
    chunk = json.dumps("\n".join(lines))  # the JS string literal
    return f'<!DOCTYPE html><html><head></head><body><script>self.__next_f.push([1,{chunk}])</script><div id="__next"></div></body></html>'


def _line(*objects: dict) -> str:
    return "b:" + json.dumps(["$", "div", None, {"bundles": list(objects)}])


class _FakePage:
    """What the scraper asks of a Playwright page: it loads one content and answers one script."""

    def __init__(self, content: str, scripts: list | None = None):
        self._content = content
        self._scripts = scripts or []
        self.goto_calls = 0
        self.screenshots: list[str | None] = []  # the path of every screenshot asked

    async def goto(self, url, timeout=None):
        self.goto_calls += 1

    async def wait_for_timeout(self, ms):
        pass

    async def content(self):
        return self._content

    async def screenshot(self, path=None):
        self.screenshots.append(path)

    async def evaluate(self, script):
        return self._scripts.pop(0) if self._scripts else []


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path``: the scraper's paths and folders land there, never under data/."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "ensure_directories", lambda dirs: None)
    (tmp_path / "data" / "games" / "debug").mkdir(parents=True)  # the JS fallback writes a debug dump there
    return tmp_path


@pytest.fixture
def scraper(root: Path) -> etl.HumbleBundleScraper:
    return etl.HumbleBundleScraper()


@pytest.fixture
def fresh_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Like ``root``, but data/games/debug is never made beforehand: it appears only if the scraper asks for it."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "ensure_directories", lambda dirs: [(tmp_path / name).mkdir(parents=True, exist_ok=True) for name in dirs])
    (tmp_path / "data" / "games").mkdir(parents=True)
    return tmp_path


def test_each_embedded_bundle_becomes_a_record_with_what_the_page_states() -> None:
    first = _bundle("survival-fittest", ["Palworld", "V Rising", "Subnautica: Below Zero"], items_count=12, title="Humble 15th Anniversary - Survival of the Fittest")
    second = _bundle("ai-agents-manning", ["Build a Large Language Model (From Scratch)"], items_count=35, end_date="2026-12-15T19:00:00.000Z", category="books")
    page = _page('a:["$","$L1",null,{"children":"$L2"}]', _line(first, second))

    records = etl.embedded_bundles(page)

    assert [(r["title"], r["link"], r["end_date"], r["items_count"], r["games"], r["type"], r["price"]) for r in records] == [
        (
            "Humble 15th Anniversary - Survival of the Fittest",
            f"{HUMBLE}/games/survival-fittest",
            "2026-12-08T05:00:00+00:00",
            12,
            ["Palworld", "V Rising", "Subnautica: Below Zero"],
            "games",
            "Pay what you want",
        ),
        ("Ai Agents Manning", f"{HUMBLE}/books/ai-agents-manning", "2026-12-15T19:00:00+00:00", 35, ["Build a Large Language Model (From Scratch)"], "books", "Pay what you want"),
    ]


def test_what_the_page_does_not_state_stays_empty() -> None:
    undated = _bundle("undated", ["A", "B"], items_count="lots", end_date=None)
    unreadable = _bundle("unreadable", [], end_date="soon", title="")
    page = _page(_line(undated, unreadable))

    records = etl.embedded_bundles(page)

    assert [(r["title"], r["end_date"], r["items_count"]) for r in records] == [("Undated", None, None), ("Unreadable", None, 11)]


def test_braces_and_quotes_inside_titles_lose_no_bundle() -> None:
    """A brace inside a string, before or after the key, must not read as structure."""
    odd = _bundle("odd-one", ["Close } brace", 'Open { and "quote"'], title='Odd {Bundle} "Edition"} and more')
    plain = _bundle("plain-one", ["B"])
    page = _page(_line(odd, plain))

    assert [(r["title"], r["games"]) for r in etl.embedded_bundles(page)] == [('Odd {Bundle} "Edition"} and more', ["Close } brace", 'Open { and "quote"']), ("Plain One", ["B"])]


def test_an_object_cut_short_is_dropped_not_malformed() -> None:
    whole = _bundle("whole-one", ["A"])
    page = _page('b:["$","div",null,{"bundles":[' + json.dumps(whole) + ',"productType":"humble-bundle","title":"cut here}')

    assert [r["title"] for r in etl.embedded_bundles(page)] == ["Whole One"]


def test_a_bundle_listed_twice_is_kept_once_and_other_products_are_skipped() -> None:
    bundle = _bundle("listed-twice", ["A"])
    other_product = {"productType": "humble-choice", "title": "Choice", "url": "/subscription/choice", "endDate": "2026-12-01T05:00:00.000Z"}
    page = _page(_line(bundle, other_product), _line(bundle))

    assert [r["title"] for r in etl.embedded_bundles(page)] == ["Listed Twice"]


def test_a_page_without_embedded_data_gives_no_bundle() -> None:
    assert etl.embedded_bundles("<html><body><div>the tiles alone</div></body></html>") == []


def test_a_listing_page_is_read_from_its_embedded_data(scraper) -> None:
    page = _FakePage(_page(_line(_bundle("from-data", ["A", "B"], items_count=2))))

    bundles: list[dict] = []
    run_coroutine(scraper._process_single_bundle_url(page, f"{HUMBLE}/games", "games", bundles))

    assert [(b["title"], b["end_date"], b["items_count"]) for b in bundles] == [("From Data", "2026-12-08T05:00:00+00:00", 2)]


def test_a_page_that_embeds_nothing_falls_back_to_its_markup_and_states_no_date(scraper) -> None:
    page = _FakePage('<html><body><div class="tile"><a href="/games/other-bundle">Other Bundle</a></div></body></html>')

    bundles: list[dict] = []
    run_coroutine(scraper._process_single_bundle_url(page, f"{HUMBLE}/games", "games", bundles))

    # the markup fallback titles a bundle from its URL ("Other Bundle" minus the word Bundle), as it always did
    assert [(b["title"], b["link"], b["end_date"], b["games"]) for b in bundles] == [("Other", f"{HUMBLE}/games/other-bundle", None, [])]


def test_the_markup_fallback_states_no_date_it_was_not_given(scraper) -> None:
    soup = BeautifulSoup('<div class="tile"><a href="/games/some-bundle"><span class="title">Some Bundle</span></a><span class="price">Pay What You Want</span></div>', "html.parser")

    record = scraper._extract_bundle_info(soup.select_one("a"), "games")

    assert (record["title"], record["link"], record["end_date"], record["games"]) == ("Some Bundle", f"{HUMBLE}/games/some-bundle", None, [])


def test_the_link_fallback_states_no_date_either(scraper) -> None:
    page = _FakePage("", scripts=[[{"source": "bundleUrls", "data": [{"url": f"{HUMBLE}/games/x-bundle", "title": "X Bundle"}]}]])

    bundles: list[dict] = []
    run_coroutine(scraper._extract_bundles_from_js(page, "all", bundles))

    assert [(b["title"], b["end_date"], b["type"]) for b in bundles] == [("X Bundle", None, "games")]


# --- The run: a run that reads no bundle fails instead of saving a placeholder (the T-362 rule) ---
#
# Until now such a run saved one record saying the scraping failed, stamped with the time of the run, and exited 0,
# so the cycle printed SUCCESS over the previous bundles.

HOME = f"{HUMBLE}/"
LISTINGS = (f"{HUMBLE}/games", f"{HUMBLE}/books", f"{HUMBLE}/software", f"{HUMBLE}/bundles")
CHALLENGE = "<html><body>Just a moment...</body></html>"  # a page the site serves that embeds no bundle
TIMEOUT = PlaywrightError("Page.goto: Timeout 60000ms exceeded.")
LAUNCH_ERROR = PlaywrightError("Executable doesn't exist at /nowhere/chrome.exe")
SAVED = "data/games/humblebundles.json"

# What a good run left: a failed run must leave both files as they are, and add nothing next to them.
PREVIOUS_JSON = b'[{"title": "yesterday", "link": "https://www.humblebundle.com/games/yesterday", "end_date": "2026-12-10T05:00:00+00:00", "price": "Pay what you want", "games": ["A"], "type": "games"}]'
PREVIOUS_CSV = b"title,link,end_date,price,games,type\nyesterday,https://www.humblebundle.com/games/yesterday,2026-12-10T05:00:00+00:00,Pay what you want,A,games\n"


class _FakeSite(_FakePage):
    """What the site answers address by address: its content, or an error, which the navigation raises.

    ``scripts`` holds, per address, what the page's scripts hold: each ``evaluate`` of a page takes the first entry of its own list.
    """

    def __init__(self, answers: dict[str, str | Exception]) -> None:
        super().__init__("")
        self.answers, self.visited, self.scripts = answers, [], {}
        self._scripts = []  # the scripts of the page that was opened last

    async def goto(self, url, timeout=None):
        self.visited.append(url)
        answer = self.answers.get(url, CHALLENGE)
        if isinstance(answer, Exception):
            raise answer
        self._content = answer
        self._scripts = self.scripts.get(url, [])


class _FakeContext:
    def __init__(self, page: _FakeSite) -> None:
        self.page = page

    async def add_init_script(self, script) -> None:
        pass

    async def new_page(self) -> _FakeSite:
        return self.page


class _FakeBrowser:
    def __init__(self, page: _FakeSite) -> None:
        self.page, self.closed = page, False

    async def new_context(self, **options) -> _FakeContext:
        return _FakeContext(self.page)

    async def close(self) -> None:
        self.closed = True


class _FakeChromium:
    """``p_manager.chromium``: it launches the browser unless ``launch_error`` is set."""

    def __init__(self, page: _FakeSite, launch_error: Exception | None = None) -> None:
        self.page, self.launch_error = page, launch_error

    async def launch(self, **options) -> _FakeBrowser:
        if self.launch_error is not None:
            raise self.launch_error
        return _FakeBrowser(self.page)


class _FakeManager:
    def __init__(self, chromium: _FakeChromium) -> None:
        self.chromium = chromium


class _FakePlaywright:
    """``async_playwright()`` as the scraper uses it."""

    def __init__(self, manager: _FakeManager) -> None:
        self.manager = manager

    async def __aenter__(self) -> _FakeManager:
        return self.manager

    async def __aexit__(self, *exc) -> None:
        return None


def _site(monkeypatch: pytest.MonkeyPatch, answers: dict[str, str | Exception], launch_error: Exception | None = None) -> _FakeSite:
    """Make ``async_playwright()`` answer a browser that serves ``answers`` address by address (any other: a challenge page)."""
    site = _FakeSite(answers)
    manager = _FakeManager(_FakeChromium(site, launch_error))
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: _FakePlaywright(manager))
    return site


def _saved(root: Path) -> dict[str, bytes]:
    """The files directly under data/games (its debug folder aside), by name and byte for byte."""
    return {path.name: path.read_bytes() for path in (root / "data" / "games").iterdir() if path.is_file()}


def _previous_run(root: Path) -> dict[str, bytes]:
    """The two files a good run left under data/games; the same dictionary is what a failed run must leave."""
    (root / SAVED).write_bytes(PREVIOUS_JSON)
    (root / "data/games/humblebundles.csv").write_bytes(PREVIOUS_CSV)
    return _saved(root)


def test_a_run_that_reads_bundles_saves_them_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """Every listing is asked in turn; the run ends, and the JSON holds the bundles of those that gave some."""
    books = _page(_line(_bundle("learn-rust", ["The Rust Programming Language"], category="books")))
    site = _site(monkeypatch, {LISTINGS[0]: _page(_line(_bundle("survival-fittest", ["Palworld", "V Rising"]))), LISTINGS[1]: books})

    run_coroutine(etl.main_async())

    records = json.loads((root / SAVED).read_text(encoding="utf-8"))
    assert [(record["title"], record["link"], record["games"], record["type"]) for record in records] == [
        ("Survival Fittest", f"{HUMBLE}/games/survival-fittest", ["Palworld", "V Rising"], "games"),
        ("Learn Rust", f"{HUMBLE}/books/learn-rust", ["The Rust Programming Language"], "books"),
    ]
    assert site.visited == [HOME, *LISTINGS]  # the cookie visit, then every listing
    assert set(_saved(root)) == {"humblebundles.json", "humblebundles.csv"}


@pytest.mark.parametrize(
    ("answers", "launch_error", "visits"),
    [
        (dict.fromkeys(LISTINGS, TIMEOUT), None, [HOME, *LISTINGS]),
        ({}, LAUNCH_ERROR, []),
        ({HOME: TIMEOUT}, None, [HOME, *LISTINGS]),  # the cookie visit failed and every listing failed after it: nothing was read
    ],
    ids=["every listing times out", "the browser cannot launch", "the home page times out, then every listing"],
)
def test_a_run_that_fails_everywhere_ends_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, answers: dict, launch_error: Exception | None, visits: list[str]) -> None:
    """A failed request of every listing ends the run: no record takes the place of the last good bundles."""
    previous = _previous_run(root)
    site = _site(monkeypatch, answers, launch_error)

    with pytest.raises(RuntimeError, match="read nothing"):
        run_coroutine(etl.get_humblebundle_data_async())

    assert site.visited == visits  # a listing that fails does not stop the next
    assert _saved(root) == previous


@pytest.mark.parametrize("page", [CHALLENGE, "<html><body><div id='__next'></div></body></html>"], ids=["a challenge page", "an empty shell"])
def test_a_run_where_no_page_holds_a_bundle_ends_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, root: Path, page: str) -> None:
    """Every listing answered a page in order that embeds no bundle: nothing was read, and the run says so."""
    previous = _previous_run(root)
    site = _site(monkeypatch, dict.fromkeys(LISTINGS, page))

    with pytest.raises(RuntimeError, match="read nothing"):
        run_coroutine(etl.get_humblebundle_data_async())

    assert site.visited == [HOME, *LISTINGS]
    assert _saved(root) == previous
    assert (root / "data" / "games" / "debug" / "humble_games_page.html").read_text(encoding="utf-8") == page  # what the browser got, for a look


def test_one_failed_listing_costs_only_that_listing(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """One listing of four fails: it is logged and skipped, the others are saved, and the run ends normally."""
    caplog.set_level(logging.ERROR, logger="HumbleBundleETL")
    _previous_run(root)
    books = _page(_line(_bundle("learn-rust", ["The Rust Programming Language"], category="books")))
    site = _site(monkeypatch, {LISTINGS[0]: TIMEOUT, LISTINGS[1]: books})

    run_coroutine(etl.main_async())  # ends normally, as it always did: exit 0

    assert [record["title"] for record in json.loads((root / SAVED).read_text(encoding="utf-8"))] == ["Learn Rust"]
    assert site.visited == [HOME, *LISTINGS]
    # The line names the listing by its type and says the class of the error, with its message when it is a local one: no address (T-410)
    assert "Error scraping games bundles: Error: Page.goto: Timeout 60000ms exceeded." in [record.getMessage() for record in caplog.records if record.name == "HumbleBundleETL"]


def test_the_script_exits_1_and_saves_nothing_when_no_bundle_was_read(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The orchestrator runs the script as a process: a run that read nothing ends with code 1, not with a placeholder on disk."""
    previous = _previous_run(root)
    _site(monkeypatch, dict.fromkeys(LISTINGS, TIMEOUT))
    monkeypatch.setattr(asyncio, "run", run_coroutine)  # main() runs its loop through the helper, in a thread

    with pytest.raises(SystemExit) as stopped:
        etl.main()

    assert stopped.value.code == 1
    assert _saved(root) == previous


def test_the_sync_entry_raises_too_instead_of_returning_a_placeholder(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """``get_humblebundle_data`` used to answer the placeholder record itself; it ends the run like the async one."""
    _site(monkeypatch, dict.fromkeys(LISTINGS, TIMEOUT))
    monkeypatch.setattr(asyncio, "run", run_coroutine)

    with pytest.raises(RuntimeError, match="read nothing"):
        etl.get_humblebundle_data()


# --- T-377: the start of the run is logged once, the cookie visit is one read among the others, debug files are for a failed read ---

# Until now the script logged "Starting Humble Bundle ETL process" twice per run; a failed visit of the home page (which only
# establishes cookies) ended the crawl before any listing; and every run, healthy or not, wrote nine files under
# data/games/debug (four pages as text, four screenshots, one dump of the "all" page's script data).

DEBUG = "data/games/debug"


def _debug_files(root: Path) -> list[str]:
    """The names under data/games/debug, sorted: an empty list when the folder was never made."""
    debug = root / DEBUG
    return sorted(path.name for path in debug.iterdir()) if debug.exists() else []


def _screenshot(root: Path, kind: str) -> str:
    """The path the scraper asks for the screenshot of a listing, built as the scraper builds it."""
    return os.path.join(str(root), DEBUG, f"humble_{kind}_page.png")


def test_the_start_of_the_run_is_logged_once(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The script's entry point logged the start of the run twice: once per run now."""
    caplog.set_level(logging.INFO, logger="HumbleBundleETL")
    _site(monkeypatch, {LISTINGS[0]: _page(_line(_bundle("survival-fittest", ["Palworld"])))})
    monkeypatch.setattr(asyncio, "run", run_coroutine)

    etl.main()

    starts = [record.getMessage() for record in caplog.records if record.getMessage() == "Starting Humble Bundle ETL process"]
    assert starts == ["Starting Humble Bundle ETL process"]


def test_a_failed_cookie_visit_costs_no_listing(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The visit that establishes cookies was the run's single point of failure: it is logged and the listings are read without them."""
    caplog.set_level(logging.ERROR, logger="HumbleBundleETL")
    _previous_run(root)
    site = _site(monkeypatch, {HOME: TIMEOUT, LISTINGS[0]: _page(_line(_bundle("survival-fittest", ["Palworld"])))})

    run_coroutine(etl.main_async())  # ends normally: exit 0, one listing gave its bundles

    assert [record["title"] for record in json.loads((root / SAVED).read_text(encoding="utf-8"))] == ["Survival Fittest"]
    assert site.visited == [HOME, *LISTINGS]
    assert f"Could not open the home page to establish cookies ({type(TIMEOUT).__name__}); reading the listings without them" in [record.getMessage() for record in caplog.records if record.name == "HumbleBundleETL"]


def test_a_run_that_reads_every_listing_leaves_no_debug_file_behind(monkeypatch: pytest.MonkeyPatch, fresh_root: Path) -> None:
    """Debug files are for a listing that could not be read: a healthy run writes none, not even the folder.

    The "all" page is the case of every healthy run: it embeds a bundle that an earlier listing gave, so the run looks at its markup and its script data too, and finds nothing new.
    """
    games, books, software = (_bundle("survival-fittest", ["Palworld"]), _bundle("learn-rust", ["The Rust Programming Language"], category="books"), _bundle("a-tool", ["A tool"], category="software"))
    site = _site(monkeypatch, {LISTINGS[0]: _page(_line(games)), LISTINGS[1]: _page(_line(books)), LISTINGS[2]: _page(_line(software)), LISTINGS[3]: _page(_line(games))})
    site.scripts[LISTINGS[3]] = [[{"source": "products", "data": []}]]  # the "all" page's script data: something to look at, no bundle

    run_coroutine(etl.main_async())

    assert site.visited == [HOME, *LISTINGS]
    assert site.screenshots == []  # nothing was wrong: nothing was photographed
    assert not (fresh_root / DEBUG).exists()  # no file, and no folder: the run never asked for one
    assert set(_saved(fresh_root)) == {"humblebundles.json", "humblebundles.csv"}


def test_only_the_listing_that_could_not_be_read_is_kept_for_a_look(monkeypatch: pytest.MonkeyPatch, fresh_root: Path) -> None:
    """One listing of four answered a page that embeds no bundle: that one is kept as text and as a screenshot, and nothing else is."""
    games, books, software = (_page(_line(_bundle("survival-fittest", ["Palworld"]))), CHALLENGE, _page(_line(_bundle("a-tool", ["A tool"], category="software"))))
    site = _site(monkeypatch, {LISTINGS[0]: games, LISTINGS[1]: books, LISTINGS[2]: software, LISTINGS[3]: games})

    run_coroutine(etl.main_async())  # the run ends normally: three listings gave bundles

    debug = fresh_root / DEBUG
    assert _debug_files(fresh_root) == ["humble_books_page.html"]
    assert (debug / "humble_books_page.html").read_text(encoding="utf-8") == CHALLENGE  # what the browser got
    assert site.screenshots == [_screenshot(fresh_root, "books")]  # one screenshot, of four listings


def test_a_run_where_no_listing_could_be_read_keeps_what_the_browser_got(monkeypatch: pytest.MonkeyPatch, fresh_root: Path) -> None:
    """Every listing answered a page that embeds no bundle: each is kept, with the "all" page's script data; the run fails."""
    previous = _previous_run(fresh_root)
    site = _site(monkeypatch, dict.fromkeys(LISTINGS, CHALLENGE))
    site.scripts[LISTINGS[3]] = [[{"source": "products", "data": []}]]  # the "all" page's script data, as its fallback reads it

    with pytest.raises(RuntimeError, match="read nothing"):
        run_coroutine(etl.get_humblebundle_data_async())

    debug = fresh_root / DEBUG
    assert _debug_files(fresh_root) == sorted([f"humble_{kind}_page.html" for kind in ("games", "books", "software", "all")] + ["humble_all_js_data.json"])  # the fake takes no screenshot: the paths it was asked for are kept apart
    assert (debug / "humble_software_page.html").read_text(encoding="utf-8") == CHALLENGE
    assert site.screenshots == [_screenshot(fresh_root, kind) for kind in ("games", "books", "software", "all")]
    assert _saved(fresh_root) == previous  # the debug files aside, nothing took the place of the last good bundles


# --- What is said of a bundle that could not be read, and of a page kept for a look (T-475) ---#

MADE_UP = "https://example.invalid/games/a-bundle?token=made-up"  # made up: no site answers it and the key is no key; it stands for what a message of an error can quote


class _ElementWhoseMarkupCannotBeRead:
    """What ``_extract_bundle_info`` asks of a markup element before it holds a link: the first question fails."""

    name = "div"

    def select_one(self, selector: str):
        raise RuntimeError(f"could not read the markup of {MADE_UP}")


class _BundleObjectWhoseDataCannotBeRead(dict):
    """An object of the script data: asked for its machine name, it fails."""

    def get(self, key, default=None):
        raise RuntimeError(f"could not read the data of {MADE_UP}")


def _lines_at(caplog: pytest.LogCaptureFixture, level: int, start: str) -> list[str]:
    """The lines of the ETL's logger at ``level`` that start with ``start``, in order."""
    return [record.getMessage() for record in caplog.records if record.name == "HumbleBundleETL" and record.levelno == level and record.getMessage().startswith(start)]


def test_the_debug_line_of_a_bundle_that_could_not_be_read_from_the_markup_says_the_class_of_an_error_whose_message_quotes_an_address(scraper: etl.HumbleBundleScraper, caplog: pytest.LogCaptureFixture) -> None:
    """The line quoted the message of the error. It says what ``error_text`` keeps of it: the class alone when the message quotes an address, and at DEBUG as before."""
    caplog.set_level(logging.DEBUG, logger="HumbleBundleETL")

    assert scraper._extract_bundle_info(_ElementWhoseMarkupCannotBeRead(), "games") is None  # the bundle is missed, never malformed, as before

    assert _lines_at(caplog, logging.DEBUG, "Failed to extract bundle info: ") == ["Failed to extract bundle info: RuntimeError"]
    assert "example.invalid" not in caplog.text and "could not read" not in caplog.text


def test_the_debug_line_of_a_bundle_that_could_not_be_read_from_the_script_data_says_the_class_of_an_error_whose_message_quotes_an_address(scraper: etl.HumbleBundleScraper, caplog: pytest.LogCaptureFixture) -> None:
    """The same for an object of the script data: the class of the error, and neither the address nor the message, at DEBUG."""
    caplog.set_level(logging.DEBUG, logger="HumbleBundleETL")

    assert scraper._extract_bundle_from_js_object(_BundleObjectWhoseDataCannotBeRead({"product_machine_name": "a_tool"}), "all") is None

    assert _lines_at(caplog, logging.DEBUG, "Failed to extract bundle from JS object: ") == ["Failed to extract bundle from JS object: RuntimeError"]
    assert "example.invalid" not in caplog.text and "could not read" not in caplog.text


def test_the_line_of_a_page_kept_for_a_look_is_a_warning_that_names_the_two_paths_it_kept(monkeypatch: pytest.MonkeyPatch, fresh_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line of a page kept for a look was one INFO line among those of a healthy run. It is a WARNING now, with the same words and the same two paths, and both files are there."""
    caplog.set_level(logging.INFO, logger="HumbleBundleETL")
    page = _FakePage(CHALLENGE)

    run_coroutine(etl.HumbleBundleScraper()._keep_debug_page(page, "books", CHALLENGE))

    kept = [record for record in caplog.records if record.name == "HumbleBundleETL" and record.getMessage().startswith("Kept what the books listing showed in ")]
    assert [logging.getLevelName(record.levelno) for record in kept] == ["WARNING"]
    debug = os.path.join(str(fresh_root), DEBUG)
    assert kept[0].getMessage() == f"Kept what the books listing showed in {os.path.join(debug, 'humble_books_page.html')} and {os.path.join(debug, 'humble_books_page.png')}"
    assert (fresh_root / DEBUG / "humble_books_page.html").read_text(encoding="utf-8") == CHALLENGE  # the page as the browser got it
    assert page.screenshots == [os.path.join(debug, "humble_books_page.png")]
