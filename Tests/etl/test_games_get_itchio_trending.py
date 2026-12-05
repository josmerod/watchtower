"""itch.io trending games: a run that reads nothing fails instead of writing empty files (the T-362 rule), and the line of a
failure names the type of the error, never the message of the exception (T-394).

Until now the module wrote an empty ``itchio_trending.json`` and an empty CSV "to avoid breaking the data service"
when the request failed, wrote ``[]`` and a header-only CSV when the page held no game, and ended normally, so the
cycle printed ``SUCCESS`` over an empty table. No test reaches itch.io: ``requests.get`` is faked, and the project
root is ``tmp_path``.
"""

import json
import logging
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from src.etl.games import games_get_itchio_trending as etl

ITC_URL = "https://itch.io/games/top-sellers"
JSON_FILE = "data/games/itchio_trending.json"
CSV_FILE = "data/games/itchio_trending.csv"

# What a good run left behind: a failed run must leave both files as they are, and add nothing next to them.
PREVIOUS_JSON = b'[{"title":"Yesterday Game","author":"Studio","price":"Free","link":"https://example.invalid/yesterday","fetched_at":"2026-12-04T06:00:00+00:00"}]'
PREVIOUS_CSV = b"title|author|price|link|fetched_at\r\nYesterday Game|Studio|Free|https://example.invalid/yesterday|2026-12-04T06:00:00+00:00\r\n"


def _page(*cells: str) -> str:
    """A top-sellers page in the shape the module reads: one ``game_cell`` per game."""
    return "<html><body><div class='game_list'>" + "".join(cells) + "</div></body></html>"


def _game(slug: str, title: str, author: str, price: str = "Free") -> str:
    """One game as the page lists it: the title links to the game, then its author and its price."""
    return f"<div class='game_cell'><div class='game_title'><a href='https://{slug}.itch.io/{slug}'>{title}</a></div><div class='game_author_name'><a>{author}</a></div><div class='price_value'>{price}</div></div>"


class _Response:
    """What requests answers: a status and the page."""

    def __init__(self, text: str = "", status_code: int = 200) -> None:
        self.content = text.encode("utf-8")
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise etl.requests.HTTPError(f"{self.status_code} Server Error for url: {etl.ITC_URL}")


def _refused(url: str, **kwargs) -> None:
    raise etl.requests.ConnectionError(f"HTTPSConnectionPool(host='itch.io', port=443): Max retries exceeded with url: {url} (Caused by NewConnectionError)")


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path``: the paths the module builds and the folders it asks for land there, never under data/."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "ensure_directories", lambda directories: [(tmp_path / name).mkdir(parents=True, exist_ok=True) for name in directories])
    return tmp_path


def _previous_run(root: Path) -> dict[str, bytes]:
    """The two files a good run left, under the root; the same dictionary is what the root must hold after a failed run."""
    previous = {JSON_FILE: PREVIOUS_JSON, CSV_FILE: PREVIOUS_CSV}
    for name, content in previous.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return previous


def _files(root: Path) -> dict[str, bytes]:
    """Every file under the root's data/, by path and byte for byte: all that a run left behind."""
    data = root / "data"
    if not data.exists():
        return {}
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in data.rglob("*") if path.is_file()}


# --- the run ---


def test_a_page_with_games_is_saved_as_json_and_csv_as_before(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """A page with games: the run ends, and the two files hold them in the format they always had."""
    page = _page(_game("zeta", "Zeta Game", "Studio Z", "$4.99"), _game("alpha", "Alpha Game", "Studio A"))
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(page))

    etl.get_itchio_trending()

    records = json.loads((root / JSON_FILE).read_text(encoding="utf-8"))
    assert [(record["title"], record["author"], record["price"], record["link"]) for record in records] == [
        ("Alpha Game", "Studio A", "Free", "https://alpha.itch.io/alpha"),  # sorted by title, as before
        ("Zeta Game", "Studio Z", "$4.99", "https://zeta.itch.io/zeta"),
    ]
    assert len({record["fetched_at"] for record in records}) == 1 and records[0]["fetched_at"]  # one clock for the whole run
    lines = (root / CSV_FILE).read_text(encoding="utf-8").splitlines()
    assert lines[0] == "title|author|price|link|fetched_at"
    assert [line.split("|")[:4] for line in lines[1:]] == [["Alpha Game", "Studio A", "Free", "https://alpha.itch.io/alpha"], ["Zeta Game", "Studio Z", "$4.99", "https://zeta.itch.io/zeta"]]


@pytest.mark.parametrize("answer", [None, 500], ids=["the connection is refused", "the site answers 500"])
def test_a_failed_request_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, answer: int | None) -> None:
    """A failed request ends the run with its error: no empty file takes the place of the last good one."""
    previous = _previous_run(root)
    attempts: list[str] = []

    def answering(url: str, **kwargs) -> _Response:
        attempts.append(url)
        if answer is None:
            _refused(url)
        return _Response("<html><body>Internal Server Error</body></html>", status_code=answer)

    monkeypatch.setattr(etl.requests, "get", answering)

    with pytest.raises(SystemExit) as stopped:
        etl.main()

    assert stopped.value.code == 1
    assert attempts == [ITC_URL]  # the fetch has no retry: one attempt, and its error ends the run
    assert _files(root) == previous


@pytest.mark.parametrize("page", ["<html><body>Just a moment...</body></html>", "<html><body><div class='landing'>itch.io</div></body></html>"], ids=["a challenge page", "a page without a game cell"])
def test_a_page_without_games_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, page: str) -> None:
    """The request succeeded and the page holds no game: nothing was read, and the run says so instead of saving ``[]``."""
    previous = _previous_run(root)
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(page))

    with pytest.raises(SystemExit) as stopped:
        etl.main()

    assert stopped.value.code == 1
    assert _files(root) == previous


@pytest.mark.parametrize("page", [None, "<html><body>Just a moment...</body></html>"], ids=["a refused connection", "a page without games"])
def test_no_empty_file_is_written_on_a_root_that_had_none(monkeypatch: pytest.MonkeyPatch, root: Path, page: str | None) -> None:
    """Where no good run ever wrote, a failed one writes nothing either: there is no file to keep."""
    attempts: list[str] = []

    def answering(url: str, **kwargs) -> _Response:
        attempts.append(url)
        if page is None:
            _refused(url)
        return _Response(page)

    monkeypatch.setattr(etl.requests, "get", answering)

    with pytest.raises(SystemExit) as stopped:
        etl.main()

    assert stopped.value.code == 1
    assert attempts == [ITC_URL]
    assert _files(root) == {} and not (root / "data").exists()


# --- T-377: the title of a card is the name its link states, not the text of the whole element ---
#
# Until now the module read the text of the whole title element, and the price tag and the sale tag ("In bundle",
# "-20%") of the card came with it ("Night of the Nun... aka Nun Massacre$4.95In bundle"); the author came with the
# "Verified Account" badge of the card next to it ("YeahMaybeVerified Account").

# The top-sellers page as itch.io served it on 2026-12-05, trimmed to seven cards kept whole (their screenshots dropped)
TOP_SELLERS = Path(__file__).parent / "fixtures" / "itchio_top_sellers.html"

CARDS = [  # what the card's title and author elements say as a whole, then the title, the author and the price it states
    ("The Choicer Voicer$5", "The Choicer Voicer", "YeahMaybeVerified Account", "YeahMaybe", "$5"),  # a price tag next to the title; the author's badge
    ("Empty Box:空盒子$2.99", "Empty Box:空盒子", "MIMU製作組", "MIMU製作組", "$2.99"),  # a price tag; a title outside ASCII
    ("Suzy Says!", "Suzy Says!", "MOONBIT", "MOONBIT", "Free"),  # no price tag
    ("Trench Engr.$19.99-20%", "Trench Engr.", "Turkraft Games", "Turkraft Games", "$19.99"),  # a price tag with a sale tag
    ("Night of the Nun... aka Nun Massacre$4.95In bundle", "Night of the Nun... aka Nun Massacre", "Puppet Combo", "Puppet Combo", "$4.95"),  # a price tag with a bundle tag
    ("Flopbox – Gore Ragdoll Physics Sandbox$4.99", "Flopbox – Gore Ragdoll Physics Sandbox", "kareem8", "kareem8", "$4.99"),  # a price tag; a dash inside the title
    ("Of The World", "Of The World", "temmieVerified Account", "temmie", "Free"),  # no price tag; the author's badge
]


def _cells() -> list:
    """The cards of the captured page, in the order it lists them."""
    return BeautifulSoup(TOP_SELLERS.read_text(encoding="utf-8"), "html.parser").find_all("div", class_="game_cell")


def _stated() -> list[tuple[str, str, str]]:
    """The title, the author and the price each captured card states, sorted by title as the module sorts its list."""
    return sorted((title, author, price) for _, title, _, author, price in CARDS)


@pytest.mark.parametrize("card", CARDS, ids=[glued for glued, *_ in CARDS])
def test_a_card_is_recorded_by_the_title_and_the_author_it_states(monkeypatch: pytest.MonkeyPatch, root: Path, card: tuple) -> None:
    """One card of the captured page per case: its title and its author as the card states them, with nothing of what sits next to them."""
    glued_title, title, glued_author, author, price = card
    cell = next(cell for cell in _cells() if cell.find("div", class_="game_title").get_text(strip=True) == glued_title)
    assert cell.find("div", class_="game_author").get_text(strip=True) == glued_author  # the capture is the page as served: whole elements read glued
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(_page(str(cell))))

    etl.get_itchio_trending()

    (record,) = json.loads((root / JSON_FILE).read_text(encoding="utf-8"))
    assert (record["title"], record["author"], record["price"]) == (title, author, price)


def test_the_top_sellers_page_is_recorded_by_the_names_its_cards_state(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The captured page, seven cards: the JSON list keeps its keys and the CSV its columns, and no price tag, sale tag or badge is left inside a title or an author."""
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(TOP_SELLERS.read_text(encoding="utf-8")))

    etl.get_itchio_trending()

    records = json.loads((root / JSON_FILE).read_text(encoding="utf-8"))
    assert [list(record) for record in records] == [["title", "author", "price", "link", "fetched_at"]] * 7  # the keys, as before
    assert [(record["title"], record["author"], record["price"]) for record in records] == _stated()
    assert all(record["link"].startswith("https://") and record["fetched_at"] for record in records)
    lines = (root / CSV_FILE).read_text(encoding="utf-8").splitlines()
    assert lines[0] == "title|author|price|link|fetched_at"  # the columns, as before
    assert [line.split("|")[:3] for line in lines[1:]] == [list(values) for values in _stated()]


@pytest.mark.parametrize(
    ("element", "expected"),
    [
        ("<div class='game_title'>A title that links nowhere</div>", "A title that links nowhere"),  # no link: the element's own text
        ("<div class='game_title'><a href='/x'><span>A title in a span</span></a><div class='price_tag'><div class='price_value'>$3</div></div></div>", "A title in a span"),  # the name inside the link, whatever wraps it
        ("<div class='game_title'></div>", "Unknown Title"),  # nothing stated: the fallback, as before
        (None, "Unknown Title"),  # no element: the fallback, as before
    ],
    ids=["no link", "a span inside the link", "an empty element", "no element"],
)
def test_what_is_read_when_a_card_links_nowhere(element: str | None, expected: str) -> None:
    """The helper's contract at its edges: the text of the link, else the element's own, else the fallback."""
    card = BeautifulSoup(f"<html><body>{element}</body></html>", "html.parser").find("div")

    assert etl.own_text(card, "Unknown Title") == expected


# --- T-394: the line of a failure names the type of the error, never the message of the exception ---
#
# The message of a ``requests`` exception repeats the address that was asked ("Max retries exceeded with url: …",
# "Server Error for url: …"), and an uncaught exception printed its whole traceback to the log of the script.


@pytest.mark.parametrize(
    ("answer", "line"),
    [(None, "itch.io did not answer (ConnectionError)"), (500, "itch.io answered HTTP 500")],
    ids=["the connection is refused", "the site answers 500"],
)
def test_a_failed_request_ends_the_run_with_one_line_by_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, answer: int | None, line: str) -> None:
    """The exit code is 1, the previous files stay, and the one line of the error holds the type and the status, no address."""
    previous = _previous_run(root)

    def answering(url: str, **kwargs) -> _Response:
        if answer is None:
            _refused(url)
        return _Response("<html><body>Internal Server Error</body></html>", status_code=answer)

    monkeypatch.setattr(etl.requests, "get", answering)

    with caplog.at_level(logging.INFO):
        with pytest.raises(SystemExit) as stopped:
            etl.main()

    assert stopped.value.code == 1
    errors = [record for record in caplog.records if record.levelname == "ERROR"]
    assert [record.getMessage() for record in errors] == [f"Itch.io trending ETL failed: {line}"]
    assert all(record.exc_info is None for record in caplog.records)  # one line: no traceback in the log
    assert "https://" not in caplog.text and "url:" not in caplog.text and "host=" not in caplog.text  # no address, however the exception words it
    assert _files(root) == previous


def test_a_page_without_games_ends_the_run_with_one_line(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Nothing was read: the exit code is 1, and the log holds the reason once, not a traceback."""
    previous = _previous_run(root)
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response("<html><body>Just a moment...</body></html>"))

    with caplog.at_level(logging.INFO):
        with pytest.raises(SystemExit) as stopped:
            etl.main()

    assert stopped.value.code == 1
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("INFO", "Fetching itch.io trending games"),
        ("ERROR", "Itch.io trending ETL failed: itch.io trending games ETL read nothing: the page lists no game; nothing was saved and the previous files are kept"),
    ]
    assert all(record.exc_info is None for record in caplog.records)
    assert _files(root) == previous


def test_a_game_that_cannot_be_read_is_skipped_with_one_line_by_the_type_of_its_error(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """One card fails while it is read: the others are recorded, and the line of the warning says what failed without its message."""
    reading = etl.own_text

    def failing_on_one_author(element, fallback: str) -> str:
        if element is not None and "Studio A" in element.get_text() and fallback == "Unknown Author":
            raise ValueError("the message of this exception repeats an address: https://example.invalid/a/game")
        return reading(element, fallback)

    monkeypatch.setattr(etl, "own_text", failing_on_one_author)
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(_page(_game("alpha", "Alpha Game", "Studio A"), _game("beta", "Beta Game", "Studio B"))))

    with caplog.at_level(logging.INFO):
        etl.main()  # the run ends: the other card is a record

    warnings = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    assert warnings == ["A game of the page could not be read (ValueError)"]
    assert "example.invalid" not in caplog.text and all(record.exc_info is None for record in caplog.records)
    assert [record["title"] for record in json.loads((root / JSON_FILE).read_text(encoding="utf-8"))] == ["Beta Game"]


# --- T-394: a record needs a title the page states ---
#
# For every game the page holds a link on its thumbnail and a link on its title, both ``a.game_link``. The day it
# holds no card (``div.game_cell``) the module fell back to those links and recorded every one of them, the
# thumbnails included: "Unknown Title" by "Unknown Author" at "Free", two records per game, with the exit code 0.

GAME = "https://{slug}.itch.io/{slug}"


def _links_page(*games: tuple[str, str]) -> str:
    """A page without cards: per game, the link on its thumbnail (an image, no text) and the link on its title."""
    return "<html><body><div class='game_grid'>" + "".join(f"<a class='thumb_link game_link' href='{GAME.format(slug=slug)}'><img src='/x.gif'></a><a class='title game_link' href='{GAME.format(slug=slug)}'>{title}</a>" for slug, title in games) + "</div></body></html>"


def _thumb_links_page(*slugs: str) -> str:
    """A page without cards and without a title: the links on thumbnails alone."""
    return "<html><body>" + "".join(f"<a class='thumb_link game_link' href='{GAME.format(slug=slug)}'><img src='/x.gif'></a>" for slug in slugs) + "</body></html>"


def _records(root: Path) -> list[dict]:
    return json.loads((root / JSON_FILE).read_text(encoding="utf-8"))


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]


def test_a_page_of_links_alone_records_the_links_that_state_a_title(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """One record per game, by the title its link states; a link states no price, so none is written (not "Free")."""
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(_links_page(("zeta", "Zeta Game"), ("alpha", "Alpha Game"))))

    with caplog.at_level(logging.INFO):
        etl.main()

    records = _records(root)
    (fetched_at,) = {record["fetched_at"] for record in records}
    assert records == [
        {"title": "Alpha Game", "author": "Unknown Author", "price": None, "link": GAME.format(slug="alpha"), "fetched_at": fetched_at},
        {"title": "Zeta Game", "author": "Unknown Author", "price": None, "link": GAME.format(slug="zeta"), "fetched_at": fetched_at},
    ]  # sorted by title, as the cards are
    assert (root / CSV_FILE).read_text(encoding="utf-8").splitlines() == [
        "title|author|price|link|fetched_at",
        f"Alpha Game|Unknown Author||{GAME.format(slug='alpha')}|{fetched_at}",  # no price: an empty field
        f"Zeta Game|Unknown Author||{GAME.format(slug='zeta')}|{fetched_at}",
    ]
    assert _warnings(caplog) == []  # the link on a thumbnail is no record by design: nothing warns


@pytest.mark.parametrize(
    ("page", "held"),
    [
        (_thumb_links_page("alpha", "beta"), "2 links"),
        ("<html><body><div class='game_cell'><div class='game_title'></div><div class='game_author'><a>Studio</a></div></div></body></html>", "1 card"),
        ("<html><body><div class='game_cell'><div class='game_author'><a>Studio</a></div></div></body></html>", "1 card"),  # no title element at all
    ],
    ids=["thumbnails alone", "a card with an empty title", "a card without a title element"],
)
def test_a_page_whose_items_state_no_title_fails_the_run_and_keeps_the_previous_files(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture, page: str, held: str) -> None:
    """A record without a title is not a record: the page was read and nothing in it is a game, which is a failed run."""
    previous = _previous_run(root)
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(page))

    with caplog.at_level(logging.INFO):
        with pytest.raises(SystemExit) as stopped:
            etl.main()

    assert stopped.value.code == 1
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("INFO", "Fetching itch.io trending games"),
        ("ERROR", f"Itch.io trending ETL failed: itch.io trending games ETL read nothing: the page holds {held} and none states a title; nothing was saved and the previous files are kept"),
    ]
    assert all(record.exc_info is None for record in caplog.records)
    assert _files(root) == previous


def test_a_card_that_states_no_title_is_left_out_and_the_run_says_how_many(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The other cards are records and the run ends well; one warning gives the count of those left out."""
    untitled = "<div class='game_cell'><div class='game_title'></div><div class='game_author_name'><a>Studio</a></div></div>"
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(_page(_game("alpha", "Alpha Game", "Studio A"), untitled, _game("zeta", "Zeta Game", "Studio Z"))))

    with caplog.at_level(logging.INFO):
        etl.main()  # no SystemExit

    assert [record["title"] for record in _records(root)] == ["Alpha Game", "Zeta Game"]
    assert _warnings(caplog) == ["1 card on the page states no title: not recorded"]


def test_a_second_run_on_an_unchanged_page_keeps_the_exit_code_0(monkeypatch: pytest.MonkeyPatch, root: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Nothing new on the page is no failure: the same games are written again, and the scheduler reads SUCCESS."""
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(_page(_game("alpha", "Alpha Game", "Studio A"), _game("zeta", "Zeta Game", "Studio Z", "$4.99"))))

    with caplog.at_level(logging.INFO):
        etl.main()
        first = _records(root)
        etl.main()

    second = _records(root)
    assert [dict(record, fetched_at=None) for record in first] == [dict(record, fetched_at=None) for record in second] == [
        {"title": "Alpha Game", "author": "Studio A", "price": "Free", "link": GAME.format(slug="alpha"), "fetched_at": None},
        {"title": "Zeta Game", "author": "Studio Z", "price": "$4.99", "link": GAME.format(slug="zeta"), "fetched_at": None},
    ]
    assert _warnings(caplog) == [] and not [record for record in caplog.records if record.levelname == "ERROR"]


def test_twenty_games_are_recorded_whatever_the_page_holds_per_game(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The limit counts games, not items: on a page of links, two of them make one game."""
    monkeypatch.setattr(etl.requests, "get", lambda url, **kwargs: _Response(_links_page(*[(f"game{n:02d}", f"Game {n:02d}") for n in range(30)])))

    etl.main()

    assert [record["title"] for record in _records(root)] == [f"Game {n:02d}" for n in range(20)]
