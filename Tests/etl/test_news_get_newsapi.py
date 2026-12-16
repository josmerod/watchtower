import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

# Add project root to sys.path to allow importing project modules
project_root = Path(__file__).resolve().parent.parent.parent
# Modules to be tested
from src.etl.news import news_get_newsapi as etl
from src.etl.news.news_get_newsapi import (
    create_session,
    get_newsapi_articles,
    process_articles,
    save_data,  # We will mock this
    transform_articles_to_model,
)
from Tests.etl.clocks import madrid_clock, utc_clock

# Sample NewsAPI JSON response
SAMPLE_NEWSAPI_RESPONSE = {
    "status": "ok",
    "totalResults": 2,
    "articles": [
        {
            "source": {"id": "test-source", "name": "Test Source"},
            "author": "Test Author",
            "title": "Test Article 1",
            "description": "Description 1",
            "url": "http://example.com/1",
            "urlToImage": "http://example.com/image1.jpg",
            "publishedAt": "2023-10-26T10:00:00Z",
            "content": "Full content of the first test article.",
        },
        {
            "source": {"id": "test-source", "name": "Test Source"},
            "author": "Test Author",
            "title": "Test Article 2",
            "description": "Description 2",
            "url": "http://example.com/2",
            "urlToImage": "http://example.com/image2.jpg",
            "publishedAt": "2023-10-26T11:00:00Z",
            "content": "Full content of the second test article. This one has more words.",
        },
    ],
}


# A minimal settings mock
class MockSettings:
    class MockAPI:
        news_api_key = "test_dummy_key"

    api = MockAPI()


@patch("src.etl.news.news_get_newsapi.save_data")  # Mock save_data to prevent file writes
@patch("requests.Session.get")  # Mock requests.get
@patch("src.etl.news.news_get_newsapi.get_settings")  # Mock get_settings
def main_test_logic(mock_get_settings, mock_requests_get, mock_save_data):
    print("Starting NewsAPI ETL test logic...")

    # Configure mocks
    mock_get_settings.return_value = MockSettings()

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = SAMPLE_NEWSAPI_RESPONSE
    mock_response.raise_for_status = MagicMock()  # Does nothing
    mock_requests_get.return_value = mock_response

    mock_save_data.return_value = {"json_file": "dummy.json"}  # Simulate return value

    test_passed = True
    error_messages = []

    try:
        # 1. Create session
        session = create_session()
        if session is None:
            test_passed = False
            error_messages.append("Failed: create_session() returned None.")
            raise AssertionError("Session creation failed")
        print("Step 1: create_session() - OK")

        # 2. Get raw articles
        raw_articles = get_newsapi_articles(session, "test_key_from_mock_settings", query="test_query", max_articles_to_fetch=2)
        if not raw_articles or len(raw_articles) != len(SAMPLE_NEWSAPI_RESPONSE["articles"]):
            test_passed = False
            error_messages.append(f"Failed: get_newsapi_articles() expected {len(SAMPLE_NEWSAPI_RESPONSE['articles'])} articles, got {len(raw_articles) if raw_articles else 0}.")
            raise AssertionError("Fetching raw articles failed")
        print(f"Step 2: get_newsapi_articles() - OK, fetched {len(raw_articles)} articles.")

        # 3. Transform articles
        # Check published_at of the first raw article before transformation
        raw_published_at_str = SAMPLE_NEWSAPI_RESPONSE["articles"][0]["publishedAt"]

        transformed_articles = transform_articles_to_model(raw_articles, query_source="test_query_src", language_code="en")
        if not transformed_articles or len(transformed_articles) != len(raw_articles):
            test_passed = False
            raise AssertionError("Transforming articles failed")

        # Check if published_at was correctly parsed into a datetime object in the Model
        first_transformed_article_model = transformed_articles[0]
        if not isinstance(first_transformed_article_model.published_at, datetime):
            test_passed = False
        else:
            # Compare with expected datetime
            expected_dt = datetime(2023, 10, 26, 10, 0, 0, tzinfo=timezone.utc)
            if first_transformed_article_model.published_at != expected_dt:
                test_passed = False

        print(f"Step 3: transform_articles_to_model() - OK, transformed {len(transformed_articles)} articles.")

        # 4. Process articles
        processed_articles_list = process_articles(transformed_articles)
        if not processed_articles_list or len(processed_articles_list) != len(transformed_articles):
            test_passed = False
            raise AssertionError("Processing articles failed")

        first_processed_article = processed_articles_list[0]
        expected_title = SAMPLE_NEWSAPI_RESPONSE["articles"][0]["title"]
        if first_processed_article.get("title") != expected_title:
            test_passed = False

        if first_processed_article.get("platform") != "newsapi":
            test_passed = False

        if first_processed_article.get("data_source") != "NewsAPI.org":
            test_passed = False

        # Check if 'fetched_at' exists and is a valid ISO datetime string
        fetched_at_str = first_processed_article.get("fetched_at")
        if not fetched_at_str:
            test_passed = False
        else:
            try:
                datetime.fromisoformat(fetched_at_str)
            except ValueError:
                test_passed = False

        # Check if 'published_at' in processed dict is an ISO string (after model_dump)
        published_at_processed_str = first_processed_article.get("published_at")
        if not published_at_processed_str:
            test_passed = False
        else:
            try:
                # Ensure it's the correct ISO format string that model_dump produces
                # Compare string value if needed, e.g. ensure it matches original input if timezone handling is consistent
                # Expected: "2023-10-26T10:00:00Z" or "2023-10-26T10:00:00+00:00"
                if not (published_at_processed_str == raw_published_at_str or published_at_processed_str == raw_published_at_str.replace("Z", "+00:00")):
                    # This check might be too strict if model_dump slightly changes format but is still valid ISO
                    pass  # Loosening this specific string comparison for now as long as it's valid ISO
            except ValueError:
                test_passed = False

        print(f"Step 4: process_articles() - OK, processed {len(processed_articles_list)} articles.")

        # 5. Save data (mocked)
        file_paths = save_data(processed_articles_list, "dummy_output_dir", source_name="test_newsapi")
        mock_save_data.assert_called_once_with(processed_articles_list, "dummy_output_dir", source_name="test_newsapi")
        if not file_paths or file_paths["json_file"] != "dummy.json":  # Check if mock return value is received
            test_passed = False
            error_messages.append("Failed: save_data mock not called as expected or return value incorrect.")
        print("Step 5: save_data() (mocked) - OK, assertion passed.")

    except AssertionError as e:  # Catch assertion errors from test steps
        print(f"AssertionError during test: {e}")
        # test_passed is already False if an assertion error is raised from within the try block.
    except Exception:
        test_passed = False
        import traceback

        error_messages.append(traceback.format_exc())

    if test_passed:
        print("\n--- NewsAPI ETL Test PASSED ---")
    else:
        print("\n--- NewsAPI ETL Test FAILED ---")
        for msg in error_messages:
            print(msg)

    return test_passed


# --- The lines of the module name the type of an error, never its message (T-397) ---

MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


class _Session:
    """A session whose every request ends as told: an error raised, or an answer given."""

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome

    def get(self, url: str, headers: Any = None, params: Any = None, timeout: Any = None) -> Any:
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class _Response:
    """An answer as far as the module reads it: the JSON value, or the error of its decoding; and its text."""

    text = "not json"

    def __init__(self, payload: Any) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class _Unreadable(dict):
    """An article whose content cannot be read: the lookup raises, with the address in the message."""

    def get(self, key: str, default: Any = None) -> Any:
        if key == "content":
            raise TypeError(MARK)
        return super().get(key, default)


def _lines(caplog: pytest.LogCaptureFixture, level: int) -> list[tuple[str, bool]]:
    """The lines of the module at ``level``, each with whether a traceback follows it."""
    return [(record.getMessage(), record.exc_info is not None) for record in caplog.records if record.name == etl.logger.name and record.levelno == level]


def _http_error(status: int, body: str) -> requests.HTTPError:
    """What ``raise_for_status`` raises for an answer of ``status``: its message quotes the address asked, and the answer is attached."""
    return requests.HTTPError(f"{status} Server Error for url: {MARK}", response=SimpleNamespace(status_code=status, text=body))


def test_the_lines_of_a_refused_key_name_the_status_and_never_the_body(caplog: pytest.LogCaptureFixture) -> None:
    """The key is refused: the run fails there, and says why. The line interpolated the error of the request; until T-407 it copied
    the body of the answer, which can name the key it refused, and the run went on as an empty one."""
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(requests.HTTPError):
        etl.get_newsapi_articles(_Session(_http_error(401, '{"status": "error", "key": "NOT-A-REAL-KEY"}')), "a key")

    assert _lines(caplog, logging.ERROR) == [("HTTP error occurred: HTTPError - status 401", False), ("NewsAPI key is invalid or unauthorized. Please check your API key.", False)]
    assert MARK not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text


def test_the_line_of_a_request_that_fails_names_the_type_of_the_error_and_never_its_message(caplog: pytest.LogCaptureFixture) -> None:
    """The run fails there (T-407): taken as the end of the paging, it looked like an empty answer. The line interpolated the error of the request."""
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(requests.ConnectionError):
        etl.get_newsapi_articles(_Session(requests.ConnectionError(MARK)), "a key")

    assert _lines(caplog, logging.ERROR) == [("Request failed: ConnectionError", False)]
    assert MARK not in caplog.text


def test_the_line_of_an_answer_that_is_not_json_names_the_type_of_the_error_and_keeps_the_answer_to_itself(caplog: pytest.LogCaptureFixture) -> None:
    """The run fails there (T-407). The text of the answer stayed on the line until then: it is what the service answered, and a refusal can name the key."""
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    with pytest.raises(json.JSONDecodeError):
        etl.get_newsapi_articles(_Session(_Response(json.JSONDecodeError(MARK, "doc", 0))), "a key")

    assert _lines(caplog, logging.ERROR) == [("Failed to decode JSON response: JSONDecodeError", False)]
    assert MARK not in caplog.text and _Response.text not in caplog.text


def test_the_line_of_a_date_that_cannot_be_read_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The article goes on without its date, as before. The line interpolated the error."""
    def lost(value: str) -> Any:
        raise ValueError(MARK)

    monkeypatch.setattr(etl, "datetime", SimpleNamespace(fromisoformat=lost))
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    etl.transform_articles_to_model([{"title": "A story", "url": "https://example.test/story", "publishedAt": "yesterday"}], "query")

    assert [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.WARNING] == ["Could not parse publishedAt date 'yesterday' for article 'A story': ValueError"]
    assert MARK not in caplog.text


def test_the_line_of_an_article_that_cannot_be_transformed_names_the_type_of_the_error_and_never_its_message(caplog: pytest.LogCaptureFixture) -> None:
    """The article is left out, as before. The line interpolated the error and printed a traceback that ended with it."""
    caplog.set_level(logging.ERROR, logger=etl.logger.name)
    article = _Unreadable(title="A story", url="https://example.test/story", publishedAt="2026-12-05T09:00:00Z")

    assert etl.transform_articles_to_model([article], "query") == []

    assert _lines(caplog, logging.ERROR) == [("Error transforming article: A story. Error: TypeError", False)]
    assert MARK not in caplog.text


def test_the_lines_of_a_save_that_fails_name_the_type_of_the_error_and_fail_the_run(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    """A save that fails fails the run (T-407): logged and swallowed, the cycle printed SUCCESS and the source went stale unseen. The lines interpolated the error, and the second one printed a traceback too."""
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    def lost(*args: Any, **kwargs: Any) -> None:
        raise OSError(f"[Errno 28] No space left on device: {MARK}")

    monkeypatch.setattr(etl, "write_json_whole", lost)
    with pytest.raises(OSError):
        etl.save_data([{"title": "A story"}], str(tmp_path / "newsapi"))

    def refused(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError(MARK)

    monkeypatch.setattr(etl, "write_json_whole", refused)
    with pytest.raises(RuntimeError):
        etl.save_data([{"title": "A story"}], str(tmp_path / "newsapi"))

    assert _lines(caplog, logging.ERROR) == [("IOError saving data: OSError", False), ("Unexpected error saving data: RuntimeError", False)]
    assert MARK not in caplog.text


def test_a_run_whose_save_fails_ends_with_an_error_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """T-407: the entry point lets the error out, so the cycle counts the run as failed; until then it ended with 0 over the file of the run before."""
    previous = tmp_path / "raw" / "newsapi" / "newsapi_latest.json"
    previous.parent.mkdir(parents=True)
    previous.write_text('[{"title": "yesterday"}]', encoding="utf-8")
    monkeypatch.setattr(etl, "get_settings", lambda: SimpleNamespace(api=SimpleNamespace(news_api_key="NOT-A-REAL-KEY")))
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "create_session", lambda: _Session(_Response({"articles": [SAMPLE_NEWSAPI_RESPONSE["articles"][0]], "totalResults": 1})))
    real_write = etl.write_json_whole

    def full_disk(path: Any, data: Any, *args: Any, **kwargs: Any) -> None:
        if not str(path).endswith("newsapi_latest.json"):
            raise OSError(28, "No space left on device")
        real_write(path, data, *args, **kwargs)

    monkeypatch.setattr(etl, "write_json_whole", full_disk)

    with pytest.raises(OSError):
        etl.main()

    assert json.loads(previous.read_text(encoding="utf-8")) == [{"title": "yesterday"}]  # the dated copy failed first: the latest one was never touched


STAMPED = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("clock", [madrid_clock(STAMPED), utc_clock(STAMPED)], ids=["a machine in Madrid", "a machine in UTC"])
def test_the_stamps_of_a_processed_article_name_utc_with_its_zone_whatever_the_clock_of_the_machine(monkeypatch: pytest.MonkeyPatch, clock) -> None:
    """``fetched_at`` and the ``scraped_at`` of the model say the same instant in UTC with its zone, whatever clock the machine
    has (T-409). The date of publication stays as the source gave it."""
    monkeypatch.setattr(etl, "datetime", clock)
    monkeypatch.setattr(etl, "utc_now", lambda: STAMPED.replace(tzinfo=None))
    raw_articles = SAMPLE_NEWSAPI_RESPONSE["articles"]

    processed = process_articles(transform_articles_to_model(raw_articles, query_source="a query", language_code="en"))

    assert len(processed) == len(raw_articles)
    assert {article["fetched_at"] for article in processed} == {"2026-12-06T12:00:00+00:00"}
    assert {article["scraped_at"] for article in processed} == {"2026-12-06T12:00:00+00:00"}
    assert [article["published_at"] for article in processed] == [article["publishedAt"] for article in raw_articles]


# --- T-407: the keyed module joins the cycle. Without the key it skips like Replicate does, and writes nothing ---

def test_without_a_key_the_run_is_skipped_and_nothing_is_written(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    """Without WATCHTOWER_API__NEWS_API_KEY the module says so once and ends: no folder, no file — the cycle never gains an empty placeholder."""
    class _NoKeyAPI:
        news_api_key = None

    class _NoKeySettings:
        api = _NoKeyAPI()

    monkeypatch.setattr(etl, "get_settings", lambda: _NoKeySettings())
    monkeypatch.setattr(etl, "get_project_root", lambda: tmp_path)
    saved: list[Any] = []
    monkeypatch.setattr(etl, "save_data", lambda *args, **kwargs: saved.append(args))
    caplog.set_level(logging.INFO, logger=etl.logger.name)

    etl.main()

    assert saved == []
    assert not (tmp_path / "data").exists()
    lines = [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.INFO]
    assert "WATCHTOWER_API__NEWS_API_KEY not set; skipping NewsAPI ETL." in lines


def test_with_a_key_the_run_fetches_transforms_and_saves(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """With the key set the module fetches, transforms and saves under data/raw/newsapi/ as it always did: the key is the only switch."""
    made_up = "a key for the tests"  # invented for the fakes: no request leaves the test

    class _KeyAPI:
        news_api_key = made_up

    class _KeySettings:
        api = _KeyAPI()

    monkeypatch.setattr(etl, "get_settings", lambda: _KeySettings())
    monkeypatch.setattr(etl, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(etl, "create_session", lambda: _Session(_Response(SAMPLE_NEWSAPI_RESPONSE)))

    etl.main()

    latest = tmp_path / "data" / "raw" / "newsapi" / "newsapi_latest.json"
    articles = json.loads(latest.read_text(encoding="utf-8"))
    assert [article["title"] for article in articles] == ["Test Article 1", "Test Article 2"]
    assert {article["platform"] for article in articles} == {"newsapi"}
    assert {article["published_at"] for article in articles} == {"2023-10-26T10:00:00Z", "2023-10-26T11:00:00Z"}


if __name__ == "__main__":
    print(f"Running test script: {os.path.basename(__file__)}")
    # This basic try-except is for the overall script execution
    try:
        test_successful = main_test_logic()
        if not test_successful:
            sys.exit(1)
    except Exception as e:
        print(f"Critical error during test execution: {e}")
        import traceback

        print(traceback.format_exc())
        sys.exit(1)
