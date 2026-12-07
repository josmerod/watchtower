"""The lines of the NewsAPI ETL name the type of a request error, never its message (T-410).

``src/etl/expanded/newsapi_etl.py`` is out of the cycle (no key, and nothing reads its output), so no line of it reaches
the common log today; it had no test of its own. Its two lines of a failed request and the wrapper of ``main()`` are
pinned here, as the guardians hold the modules in the cycle: the message of a request error repeats the address that was
asked for, and a traceback prints it too. No network: the session of the ETL is a stub that refuses every request.
"""

import logging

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


def test_the_wrapper_of_main_names_the_type_and_prints_no_traceback(monkeypatch, caplog):
    """``main()`` closes the entry point: one line with the type of the error, and the raise, which ends the run non-zero."""

    def run(self):
        raise requests.ConnectionError(f"connection refused for url: {ADDRESS}")

    monkeypatch.setattr(etl.NewsApiETL, "run", run)
    caplog.set_level(logging.ERROR, logger=etl.__name__)  # ``main()`` gives its logger the path of the module: read off the module, never typed (T-472)

    with pytest.raises(requests.ConnectionError):
        etl.main()

    assert [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR] == ["ETL failed: ConnectionError"]
    assert "example.invalid" not in caplog.text and "connection refused" not in caplog.text
    assert not any(record.exc_info for record in caplog.records)
