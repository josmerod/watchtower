"""Unit tests for the alphaXiv trending papers ETL (T-355): the home page's JSON-LD read through fixtures only.

No test reaches alphaXiv: the page is a fixture, and the project root a ``tmp_path``.
"""

import json
from datetime import datetime

import pytest
import tenacity

from src.etl.arxiv import alphaxiv_trending_etl as axv
from src.exceptions.etl import ETLError

ARXIV_PAPER = "https://www.alphaxiv.org/abs/2611.41696"


def _article(url=ARXIV_PAPER, title="Platonic Reasoning", **extra):
    """One ``Article`` node as the home page carries it."""
    article = {
        "@type": "Article",
        "headline": title,
        "url": url,
        "datePublished": "2026-11-30T17:31:59.000Z",
        "dateModified": "2026-12-01T07:26:59.107Z",
        "description": "An abstract\nthat spans two   lines.",
        "image": "https://thumbnails.assets.alphaxiv.org/2611.41696v1.png",
        "author": [{"@type": "Person", "name": "Ana García"}, {"@type": "Person", "name": "Bob"}],
        "interactionStatistic": [
            {"@type": "InteractionCounter", "interactionType": {"@type": "ViewAction", "url": "https://schema.org/ViewAction"}, "userInteractionCount": 3787},
            {"@type": "InteractionCounter", "interactionType": {"@type": "LikeAction", "url": "https://schema.org/LikeAction"}, "userInteractionCount": 269},
        ],
    }
    article.update(extra)
    return article


def _page(*articles, list_name="Trending Papers", extra_lists=()):
    """The home page: a JSON-LD graph with a site, the other lists when given, and the trending list of ``articles``."""
    graph = [{"@type": "Organization", "name": "alphaXiv", "url": "https://www.alphaxiv.org"}, {"@type": "WebSite", "name": "alphaXiv"}, *extra_lists]
    if list_name is not None:
        graph.append({"@type": "ItemList", "name": list_name, "numberOfItems": len(articles), "itemListElement": [{"@type": "ListItem", "position": index + 1, "item": article} for index, article in enumerate(articles)]})
    return f"<html><head><title>Explore | alphaXiv</title><script type='application/ld+json'>{json.dumps({'@context': 'https://schema.org', '@graph': graph})}</script></head><body></body></html>"


def _trending_page(count):
    """A healthy page: ``count`` arXiv papers, numbered in the order of the list."""
    return _page(*[_article(url=f"https://www.alphaxiv.org/abs/2612.000{i:02d}", title=f"Paper {i}") for i in range(count)])


def _records(page):
    return [axv.paper_record(article, "2026-12-03T15:40:00") for article in axv.trending_articles(page)]


class _Response:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code

    def raise_for_status(self):
        # As the real one: the error carries the response, and the response is how the shared retry tells a refusal (a 4xx) from a server error.
        if self.status_code >= 400:
            raise axv.requests.HTTPError(f"{self.status_code} for the alphaXiv home page", response=self)


# --- reading the page ---


def test_a_paper_carries_what_the_tab_the_api_and_the_search_read():
    (record,) = _records(_page(_article()))
    assert record == {
        "source": "alphaxiv_trending",
        "source_category": "trending_research",
        "id": "https://arxiv.org/abs/2611.41696",
        "link": ARXIV_PAPER,
        "arxiv_id": "2611.41696",
        "title": "Platonic Reasoning",
        "summary": "An abstract that spans two lines.",  # one paragraph: the card shows it on one line
        "authors": ["Ana García", "Bob"],
        "published": "2026-11-30T17:31:59.000Z",
        "upvotes": 269,  # the likes of alphaXiv
        "views": 3787,
        "fetched_at": "2026-12-03T15:40:00",
        "platform": "alphaxiv",
        "content_type": "research_paper",
        "language": "en",
        "region": "global",
    }


def test_an_entry_that_is_not_an_arxiv_paper_links_to_alphaxiv_itself():
    url = "https://www.alphaxiv.org/abs/deepmind-media:gemma/cellgemma-report"
    (record,) = _records(_page(_article(url=url)))
    assert record["arxiv_id"] == ""
    assert record["id"] == record["link"] == url


def test_a_versioned_arxiv_id_stays_as_the_page_writes_it():
    (record,) = _records(_page(_article(url=f"{ARXIV_PAPER}v2")))
    assert record["arxiv_id"] == "2611.41696v2"
    assert record["id"] == "https://arxiv.org/abs/2611.41696v2"


def test_the_order_of_the_list_is_kept():
    assert [record["title"] for record in _records(_trending_page(5))] == [f"Paper {i}" for i in range(5)]


def test_an_abstract_longer_than_the_card_shows_is_cut():
    (record,) = _records(_page(_article(description="word " * 400)))
    assert len(record["summary"]) <= 800 and record["summary"].startswith("word")


def test_entities_of_the_source_are_decoded():
    """An abstract keeps the ``&gt;`` of the arXiv page it was copied from (seen live): it reads as the sign again."""
    (record,) = _records(_page(_article(title="R&D  &amp;  more", description="Re s &gt; 1/2&lt;x")))
    assert record["title"] == "R&D & more"
    assert record["summary"] == "Re s > 1/2<x"


@pytest.mark.parametrize("authors, expected", [({"@type": "Person", "name": "Solo"}, ["Solo"]), (["Ana", " Bob "], ["Ana", "Bob"]), ("plain", ["plain"]), (None, []), ([{"@type": "Person"}, {"name": 42}], [])])
def test_authors_in_the_shapes_schema_org_allows(authors, expected):
    (record,) = _records(_page(_article(author=authors)))
    assert record["authors"] == expected


def test_counters_missing_or_malformed_are_zero():
    page = _page(
        _article(interactionStatistic=None),
        _article(url="https://www.alphaxiv.org/abs/2612.00001", interactionStatistic=[{"interactionType": "LikeAction", "userInteractionCount": "269"}]),
        _article(url="https://www.alphaxiv.org/abs/2612.00002", interactionStatistic=[{"interactionType": {"@type": "ViewAction"}, "userInteractionCount": True}, {"interactionType": {"@type": "LikeAction"}, "userInteractionCount": 7}]),
    )
    assert [(record["views"], record["upvotes"]) for record in _records(page)] == [(0, 0), (0, 0), (0, 7)]


def test_the_list_is_taken_by_its_name_when_the_page_carries_another_one():
    highlights = {"@type": "ItemList", "name": "Highlights", "itemListElement": [{"@type": "ListItem", "position": 1, "item": _article(url="https://www.alphaxiv.org/abs/2612.99999", title="A highlight")}]}
    articles = axv.trending_articles(_page(*[_article(url=f"https://www.alphaxiv.org/abs/2612.000{i:02d}") for i in range(5)], extra_lists=[highlights]))
    assert [article["headline"] for article in articles] == ["Platonic Reasoning"] * 5


def test_another_list_stands_in_when_the_trending_one_lost_its_name():
    """The articles are what matters: a list renamed still serves, an empty one does not."""
    articles = axv.trending_articles(_page(_article(), list_name="Popular Today"))
    assert [article["headline"] for article in articles] == ["Platonic Reasoning"]


def test_entries_without_a_title_or_an_address_are_left_out():
    articles = axv.trending_articles(_page(_article(), _article(title="  "), _article(url="")))
    assert [article["url"] for article in articles] == [ARXIV_PAPER]


@pytest.mark.parametrize(
    "page",
    [
        "<html><body>Just a moment...</body></html>",  # no JSON-LD at all
        "<script type='application/ld+json'>{not json</script>",  # a block that is not JSON
        _page(list_name=None),  # a graph without the list
        _page(),  # a list with nothing in it
        _page(_article(title="")),  # a list whose entries are not articles
    ],
    ids=["no json-ld", "invalid block", "no list", "empty list", "no articles"],
)
def test_a_page_without_the_list_fails_the_run(page):
    with pytest.raises(ETLError, match="no JSON-LD list of articles"):
        axv.trending_articles(page)


# --- the request ---


def test_the_request_is_keyless_and_says_who_reads(monkeypatch):
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return _Response("<html>")

    monkeypatch.setattr(axv.requests, "get", fake_get)
    assert axv._request_home_page() == "<html>"
    ((url, kwargs),) = calls
    assert url == "https://www.alphaxiv.org/"  # no query string: nothing to leak
    assert kwargs == {"headers": {"User-Agent": axv.SCRAPER_BRANDED_USER_AGENT}, "timeout": axv.REQUEST_TIMEOUT_SECONDS}


def test_a_failed_request_is_tried_four_times_and_then_raises(monkeypatch):
    attempts = []

    def failing(url, **kwargs):
        attempts.append(url)
        return _Response("", status_code=503)  # a server error: what the shared retry asks again

    monkeypatch.setattr(axv.requests, "get", failing)
    monkeypatch.setattr(axv.fetch_home_page.retry, "wait", tenacity.wait_none())  # the shared policy waits between attempts; not here
    with pytest.raises(axv.requests.HTTPError):
        axv.fetch_home_page()
    assert len(attempts) == 4


def test_a_refused_request_is_raised_at_the_first_attempt(monkeypatch):
    """A 403 is final: asking three more times only waits longer for the same refusal. It used to be asked four times."""
    attempts = []

    def refusing(url, **kwargs):
        attempts.append(url)
        return _Response("", status_code=403)

    monkeypatch.setattr(axv.requests, "get", refusing)
    monkeypatch.setattr(axv.fetch_home_page.retry, "wait", tenacity.wait_none())
    with pytest.raises(axv.requests.HTTPError):
        axv.fetch_home_page()
    assert len(attempts) == 1


# --- the run ---


def test_a_run_writes_the_latest_file_under_the_project_root(monkeypatch, tmp_path):
    monkeypatch.setattr(axv, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(axv, "fetch_home_page", lambda: _trending_page(5))
    axv.main()
    path = tmp_path / "data" / "arxiv" / axv.OUTPUT_FILENAME
    records = json.loads(path.read_text(encoding="utf-8"))
    assert [record["title"] for record in records] == [f"Paper {i}" for i in range(5)]
    assert len({record["fetched_at"] for record in records}) == 1 and records[0]["fetched_at"]  # one clock for the whole run


def test_the_stamp_of_a_run_names_utc_with_its_zone(monkeypatch, tmp_path):
    """``fetched_at`` of every paper is an aware instant in UTC: the search and the API read it as one.

    It was ``utc_now()`` written as it is, without its zone. The module has one clock, the helper's: the clock of the
    machine takes no part.
    """
    monkeypatch.setattr(axv, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(axv, "fetch_home_page", lambda: _trending_page(5))
    monkeypatch.setattr(axv, "utc_now", lambda: datetime(2026, 12, 6, 12, 0))
    axv.main()
    records = json.loads((tmp_path / "data" / "arxiv" / axv.OUTPUT_FILENAME).read_text(encoding="utf-8"))
    assert {record["fetched_at"] for record in records} == {"2026-12-06T12:00:00+00:00"}


def test_a_page_with_too_few_papers_fails_and_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(axv, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(axv, "fetch_home_page", lambda: _trending_page(axv.MIN_TRENDING_PAPERS - 1))
    with pytest.raises(ETLError, match="fewer than the"):
        axv.main()
    assert not (tmp_path / "data").exists()


def test_a_failed_run_leaves_the_previous_file_as_it_was(monkeypatch, tmp_path):
    path = tmp_path / "data" / "arxiv" / axv.OUTPUT_FILENAME
    path.parent.mkdir(parents=True)
    path.write_text('[{"title": "yesterday"}]', encoding="utf-8")
    monkeypatch.setattr(axv, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(axv, "fetch_home_page", lambda: "<html><body>Just a moment...</body></html>")
    with pytest.raises(ETLError):
        axv.main()
    assert path.read_text(encoding="utf-8") == '[{"title": "yesterday"}]'


# --- the wiring: the file is read, and the script runs ---


def test_the_file_the_etl_writes_is_the_one_the_tab_the_api_and_the_watcher_read():
    from src.services.data_loader import ARXIV_SOURCES_CONFIG
    from src.watchers.data_freshness_watcher import SOURCE_FILES

    assert ARXIV_SOURCES_CONFIG["alphaxiv_trending"]["path"].replace("\\", "/").endswith(f"arxiv/{axv.OUTPUT_FILENAME}")
    (entry,) = [entry for entry in SOURCE_FILES if entry["key"] == "alphaxiv_trending"]
    assert entry["path"] == f"arxiv/{axv.OUTPUT_FILENAME}"


def test_the_subtab_sits_after_the_hf_one():
    from src.services.content_search import PAPERS_FILES
    from src.web.dashboard.components import arxiv_research_tab as tab

    assert tab._arxiv_source_keys()[1:3] == ["alphaxiv_trending", "all_arxiv"]
    assert tab._category_label("alphaxiv_trending") == "\U0001f4ac\ufe0f alphaXiv"
    assert tab._arxiv_placeholder("alphaxiv_trending") == "Filtrar alphaXiv por título, autor o resumen…"
    assert ("arxiv/alphaxiv_trending_latest.json", "alphaXiv Trending") in PAPERS_FILES


def test_the_script_is_in_the_cycle_next_to_the_hf_one():
    import run_all_etl_orchestrator as orch

    script = "src/etl/arxiv/alphaxiv_trending_etl.py"
    assert script in orch.ETL_SCRIPTS
    assert orch.ETL_SCRIPTS.index("src/etl/arxiv/hf_daily_papers_etl.py") < orch.ETL_SCRIPTS.index(script) < orch.ETL_SCRIPTS.index("src/watchers/courses_watcher.py")
