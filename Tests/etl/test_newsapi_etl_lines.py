"""The lines of the NewsAPI ETL name the type of a request error, never its message (T-410).

``src/etl/expanded/newsapi_etl.py`` joined the cycle in T-407 and left it on 2026-12-16, the user's answer: with a key it asked
NewsAPI for what ``news_get_newsapi.py`` already reads. Without ``WATCHTOWER_API__NEWS_API_KEY`` it skips with one
line and writes nothing, and with it a run fetches, transforms and writes its three files through ``write_json_whole``.
Its two lines of a failed request and the wrapper of ``main()`` are pinned here, as the guardians hold the modules on disk: the message of a request error repeats the address that was asked for, and a traceback prints it too. No network:
the session of the ETL is a stub that refuses every request.
"""

import json
import logging
from types import SimpleNamespace

import pytest
import requests

import src.etl.expanded.newsapi_etl as etl
from src.etl.expanded.newsapi_etl import NewsApiETL

ADDRESS = "https://newsapi.example.invalid/v2/everything?q=ai&pageSize=100"  # made up, as is the key below
KEY = "NOT-A-REAL-KEY"


class _Refusing:
    """A session whose every request dies as a transport does: no network is touched."""

    def get(self, url, **kwargs):
        raise requests.ConnectionError(f"connection refused for url: {url}")


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """Every path of the base class is resolved under tmp_path: nothing of a run goes near data/."""
    monkeypatch.setattr(etl.get_settings(), "project_root", str(tmp_path))


def test_a_failed_request_is_logged_by_its_type_never_its_message(caplog):
    etl_of_news = NewsApiETL(api_key=KEY, queries=["ai"], categories=["business"])  # one of each; an empty list means "all"
    caplog.set_level(logging.ERROR, logger=etl_of_news.logger.name)  # the logger of the instance, as the base class named it (T-491)
    etl_of_news._http_session = _Refusing()

    assert etl_of_news.extract() == []  # the run goes on: requests that failed are not the ETL's failure

    lines = [record.getMessage() for record in caplog.records]
    assert lines == ["Failed to fetch articles for query 'ai': ConnectionError", "Failed to fetch category 'business': ConnectionError"]
    assert "newsapi.org" not in caplog.text and "connection refused" not in caplog.text  # neither address nor message
    assert not any(record.exc_info for record in caplog.records)


def test_the_wrapper_of_main_names_the_type_and_prints_no_traceback(monkeypatch, caplog, tmp_path):
    """``main()`` closes the entry point: one line with the type of the error, and the raise, which ends the run non-zero."""
    monkeypatch.setattr(etl, "get_settings", lambda: SimpleNamespace(api=SimpleNamespace(news_api_key=KEY), project_root=str(tmp_path)))

    def run(self):
        raise requests.ConnectionError(f"connection refused for url: {ADDRESS}")

    monkeypatch.setattr(etl.NewsApiETL, "run", run)
    caplog.set_level(logging.ERROR, logger=etl.__name__)  # ``main()`` gives its logger the path of the module: read off the module, never typed (T-472)

    with pytest.raises(requests.ConnectionError):
        etl.main()

    assert [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR] == ["ETL failed: ConnectionError"]
    assert "example.invalid" not in caplog.text and "connection refused" not in caplog.text
    assert not any(record.exc_info for record in caplog.records)


# --- T-407: the keyed ETL joins the cycle. Without the key it skips with one line, and writes nothing ---

def test_without_a_key_main_skips_and_nothing_is_written(monkeypatch, caplog, tmp_path):
    """Without WATCHTOWER_API__NEWS_API_KEY ``main()`` says so once and ends: no run, no file of data, exit 0."""
    monkeypatch.setattr(etl, "get_settings", lambda: SimpleNamespace(api=SimpleNamespace(news_api_key=None), project_root=str(tmp_path)))
    ran: list[str] = []
    monkeypatch.setattr(etl.NewsApiETL, "run", lambda self: ran.append(self.name))
    caplog.set_level(logging.INFO, logger=etl.__name__)

    assert etl.main() is None

    assert ran == []
    assert [record.getMessage() for record in caplog.records if record.name == etl.__name__] == [
        "Starting NewsAPI Expanded ETL",
        "WATCHTOWER_API__NEWS_API_KEY not set; skipping NewsAPI Expanded ETL.",
    ]


def test_a_stage_without_a_key_reads_nothing_and_a_load_writes_nothing(monkeypatch, caplog):
    """The stages are safe on their own: extraction without the key reads nothing at INFO, and a load writes no empty file —
    the old defect put three of them in data/newsapi_expanded/output/ every cycle."""
    monkeypatch.setattr(etl.get_settings().api, "news_api_key", None)
    etl_of_news = NewsApiETL(api_key=None)
    caplog.set_level(logging.INFO, logger=etl_of_news.logger.name)

    assert etl_of_news.extract() == []

    output = etl_of_news.output_dir
    before = sorted(path.name for path in output.iterdir())
    etl_of_news.load([])

    assert sorted(path.name for path in output.iterdir()) == before  # not one newsapi_*.json
    assert [record.getMessage() for record in caplog.records if record.name == etl_of_news.logger.name and record.levelno == logging.INFO] == [
        "No NewsAPI key configured; skipping extraction.",
        "No NewsAPI key configured; nothing written.",
    ]


def test_a_run_with_a_key_fetches_transforms_and_writes_whole(monkeypatch, tmp_path):
    """With the key set a run writes its three files through write_json_whole, like every module of the cycle (T-407)."""
    monkeypatch.setattr(etl, "get_settings", lambda: SimpleNamespace(api=SimpleNamespace(news_api_key=KEY), project_root=str(tmp_path)))
    etl_of_news = NewsApiETL(api_key=KEY, queries=["ai"], categories=["business"])

    class _Answer:
        text = "ok"

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "articles": [
                    {"title": "A story", "url": "https://example.invalid/a", "publishedAt": "2026-12-01T09:00:00Z", "source": {"id": "s", "name": "S"}, "description": "A summary"},
                    {"title": "Another", "url": "https://example.invalid/b", "publishedAt": "2026-12-02T09:00:00Z", "source": {"id": "s", "name": "S"}, "description": "Another summary"},
                ]
            }

    class _Answering:
        def get(self, url, **kwargs):
            return _Answer()

    etl_of_news._http_session = _Answering()
    metrics = etl_of_news.run()

    articles = json.loads((etl_of_news.output_dir / "newsapi_latest.json").read_text(encoding="utf-8"))
    assert [article["title"] for article in articles] == ["A story", "Another"]
    assert metrics.records_loaded == 2
    assert (etl_of_news.output_dir / "newsapi_metrics.json").exists()
    assert any(path.name.startswith("newsapi_2") for path in etl_of_news.output_dir.glob("newsapi_2*.json"))  # the timestamped copy of the run
