"""Unit tests for concurrent GitHub repo info batch fetching.

These tests verify the ThreadPoolExecutor-based ``get_github_repo_info_batch``
and the ``_GitHubRateLimiter`` without hitting the real GitHub API. All HTTP
calls are mocked.
"""

from __future__ import annotations

import logging
import time
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.utils import github_utils
from src.utils.github_utils import (
    _GitHubRateLimiter,
    GitHubQuotaExhausted,
    find_github_links_in_text,
    get_github_repo_info,
    get_github_repo_info_batch,
)

# ---------------------------------------------------------------------------
# _GitHubRateLimiter
# ---------------------------------------------------------------------------


class TestGitHubRateLimiter:
    """Tests for the thread-safe rate limiter."""

    def test_update_parses_headers(self) -> None:
        """update() should parse X-RateLimit-* headers correctly."""
        limiter = _GitHubRateLimiter(safety_threshold=10)
        headers = {"X-RateLimit-Remaining": "4995", "X-RateLimit-Reset": "1700000000"}
        limiter.update(headers)
        assert limiter._remaining == 4995
        assert limiter._reset_epoch == 1700000000.0

    def test_update_ignores_garbage(self) -> None:
        """update() should silently ignore non-integer headers."""
        limiter = _GitHubRateLimiter()
        limiter.update({"X-RateLimit-Remaining": "not-a-number"})
        assert limiter._remaining is None

    def test_acquire_no_block_when_quota_available(self) -> None:
        """acquire() should return immediately when remaining > threshold."""
        limiter = _GitHubRateLimiter(safety_threshold=10)
        limiter._remaining = 100
        limiter._reset_epoch = time.time() + 3600
        start = time.monotonic()
        limiter.acquire()
        elapsed = time.monotonic() - start
        assert elapsed < 0.1  # Should not block

    def test_acquire_no_block_without_headers(self) -> None:
        """acquire() should be a no-op when no headers have been seen."""
        limiter = _GitHubRateLimiter()
        start = time.monotonic()
        limiter.acquire()
        elapsed = time.monotonic() - start
        assert elapsed < 0.1

    def test_acquire_blocks_when_quota_exhausted(self) -> None:
        """acquire() should sleep until reset epoch when quota < threshold."""
        limiter = _GitHubRateLimiter(safety_threshold=10)
        limiter._remaining = 5  # Below threshold of 10
        limiter._reset_epoch = time.time() + 0.3  # Reset in 300ms
        start = time.monotonic()
        limiter.acquire()
        elapsed = time.monotonic() - start
        assert elapsed >= 0.25  # Should have slept ~0.3s

    def test_acquire_raises_instead_of_sleeping_towards_a_far_reset(self) -> None:
        """T-344: a script slept towards a reset half an hour away and was killed at its limit before it wrote anything."""
        limiter = _GitHubRateLimiter(safety_threshold=10, max_pause=120)
        limiter._remaining = 3
        limiter._reset_epoch = time.time() + 1800

        start = time.monotonic()
        with pytest.raises(GitHubQuotaExhausted) as raised:
            limiter.acquire()
        assert time.monotonic() - start < 0.1  # Nothing was waited for
        assert raised.value.remaining == 3
        assert 1795 <= raised.value.wait_seconds <= 1801

        # Nothing has changed, so the next lookup is skipped the same way
        with pytest.raises(GitHubQuotaExhausted):
            limiter.acquire()

        # A response that says the quota is back opens the limiter again
        limiter.update({"X-RateLimit-Remaining": "59", "X-RateLimit-Reset": str(int(time.time()) + 3600)})
        start = time.monotonic()
        limiter.acquire()
        assert time.monotonic() - start < 0.1

    def test_acquire_still_waits_for_a_reset_that_is_close(self, monkeypatch) -> None:
        """A reset within the pause budget is waited for as before, and the lookups go on once it has happened."""
        slept: list[float] = []
        monkeypatch.setattr(time, "sleep", slept.append)
        limiter = _GitHubRateLimiter(safety_threshold=10, max_pause=2)
        limiter._remaining = 3
        limiter._reset_epoch = time.time() + 0.5

        limiter.acquire()
        assert len(slept) == 1 and 1.4 <= slept[0] <= 1.6  # The half second that was left, and the second of margin
        assert limiter._remaining is None  # Not slept again before the next response says what the window holds
        limiter.acquire()

    def test_the_skip_is_announced_once_per_window(self, caplog) -> None:
        """Nine repositories left give one warning, not nine."""
        limiter = _GitHubRateLimiter(safety_threshold=10, max_pause=120)
        limiter._remaining = 3
        limiter._reset_epoch = time.time() + 1800

        with caplog.at_level(logging.WARNING, logger=github_utils.logger.name):
            for _ in range(9):
                with pytest.raises(GitHubQuotaExhausted):
                    limiter.acquire()

        warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "the lookups that still need it are skipped this run" in warnings[0].getMessage()


# ---------------------------------------------------------------------------
# get_github_repo_info_batch
# ---------------------------------------------------------------------------


def _make_mock_response(
    status_code: int = 200,
    stars: int = 42,
    languages: dict | None = None,
    remaining: str = "4990",
) -> MagicMock:
    """Create a mock requests.Response with GitHub-like data and headers."""
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = {
        "X-RateLimit-Remaining": remaining,
        "X-RateLimit-Reset": str(int(time.time()) + 3600),
    }
    resp.raise_for_status = MagicMock()
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.exceptions.HTTPError(f"{status_code} Error")
    resp.json.return_value = {
        "html_url": "https://github.com/test/repo",
        "description": "Test repo",
        "stargazers_count": stars,
        "forks_count": 3,
        "subscribers_count": 5,
        "open_issues_count": 1,
        "updated_at": "2024-01-01T00:00:00Z",
        "created_at": "2023-01-01T00:00:00Z",
        "language": "Python",
        "languages_url": "https://api.github.com/repos/test/repo/languages",
        "topics": ["ml", "ai"],
        "has_issues": True,
        "has_projects": False,
        "has_wiki": True,
        "has_pages": False,
        "default_branch": "main",
    }
    return resp


def _make_lang_response(status_code: int = 200, remaining: str = "4988") -> MagicMock:
    """Create a mock response for the languages endpoint."""
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = {"X-RateLimit-Remaining": remaining, "X-RateLimit-Reset": str(int(time.time()) + 3600)}
    resp.raise_for_status = MagicMock()
    resp.json.return_value = {"Python": 1000, "Shell": 50}
    return resp


class TestGetGitHubRepoInfoBatch:
    """Tests for the concurrent batch fetch function."""

    def test_empty_input_returns_empty(self) -> None:
        """Empty URL list should return empty dict without any HTTP calls."""
        result = get_github_repo_info_batch([])
        assert result == {}

    def test_single_url_success(self) -> None:
        """A single URL should fetch and return structured data."""
        repo_url = "https://github.com/test/repo"
        mock_resp = _make_mock_response(stars=99)
        mock_lang = _make_lang_response()

        with patch("src.utils.github_utils.requests.get", side_effect=[mock_resp, mock_lang]):
            result = get_github_repo_info_batch([repo_url])

        assert repo_url in result
        info = result[repo_url]
        assert info is not None
        assert info["github_stars"] == 99
        assert info["github_language"] == "Python"
        assert info["github_languages"] == {"Python": 1000, "Shell": 50}

    def test_multiple_urls_concurrent(self) -> None:
        """Multiple URLs should all appear in the result mapping."""
        urls = [
            "https://github.com/a/repo1",
            "https://github.com/b/repo2",
            "https://github.com/c/repo3",
        ]
        stars_by_repo = {"repo1": 0, "repo2": 10, "repo3": 20}

        # The workers call requests.get in whatever order the pool schedules them, so
        # each answer is chosen by URL. An ordered list handed out a repo's answer to
        # whichever worker called first and failed about one run in six.
        def side_effect(url: str, **kwargs: object) -> MagicMock:
            if url.endswith("/languages"):
                return _make_lang_response()
            return _make_mock_response(stars=stars_by_repo[url.rsplit("/", 1)[-1]])

        with patch("src.utils.github_utils.requests.get", side_effect=side_effect) as mock_get:
            result = get_github_repo_info_batch(urls)

        # Each repo needs 2 requests (repo info + languages)
        assert mock_get.call_count == 6
        assert len(result) == 3
        for url in urls:
            assert result[url] is not None
            assert result[url]["github_stars"] == stars_by_repo[url.rsplit("/", 1)[-1]]

    def test_duplicate_urls_deduplicated(self) -> None:
        """Duplicate URLs should be fetched only once and share results."""
        url = "https://github.com/test/repo"
        urls = [url, url, url]
        mock_resp = _make_mock_response(stars=77)
        mock_lang = _make_lang_response()

        with patch("src.utils.github_utils.requests.get", side_effect=[mock_resp, mock_lang]) as mock_get:
            result = get_github_repo_info_batch(urls)

        # Only 2 HTTP calls for 3 duplicate URLs (1 repo + 1 languages)
        assert mock_get.call_count == 2
        # Dict keys are unique, so 1 entry — but the result is correct
        assert len(result) == 1
        assert url in result
        assert result[url] is not None
        assert result[url]["github_stars"] == 77  # type: ignore[index]

    def test_failed_fetch_returns_none(self) -> None:
        """A 404 or network error should map to None, not crash."""
        url = "https://github.com/nonexistent/repo"
        error_resp = _make_mock_response(status_code=404)

        with patch("src.utils.github_utils.requests.get", return_value=error_resp):
            result = get_github_repo_info_batch([url])

        assert result[url] is None

    def test_partial_failure(self) -> None:
        """Mix of successful and failed fetches should not break the batch."""
        urls = ["https://github.com/ok/repo", "https://github.com/bad/repo"]
        ok_resp = _make_mock_response(stars=10)
        ok_lang = _make_lang_response()
        bad_resp = _make_mock_response(status_code=500)

        # The execution order depends on ThreadPoolExecutor scheduling, so we
        # use a flexible side_effect that returns responses per URL path
        def side_effect(url, **kwargs):
            if "ok" in url:
                # Alternate between repo info and languages based on call context
                if "languages" in url:
                    return ok_lang
                return ok_resp
            return bad_resp

        with patch("src.utils.github_utils.requests.get", side_effect=side_effect):
            result = get_github_repo_info_batch(urls)

        assert result[urls[0]] is not None
        assert result[urls[0]]["github_stars"] == 10  # type: ignore[index]
        assert result[urls[1]] is None

    def test_rate_limiter_integration(self) -> None:
        """The shared rate limiter should see updated headers after requests."""
        url = "https://github.com/test/repo"
        mock_resp = _make_mock_response(remaining="3500")
        mock_lang = _make_lang_response()

        with (
            patch("src.utils.github_utils.requests.get", side_effect=[mock_resp, mock_lang]),
            patch.object(_GitHubRateLimiter, "acquire") as mock_acquire,
            patch.object(_GitHubRateLimiter, "update") as mock_update,
        ):
            get_github_repo_info_batch([url])

        # acquire() should be called before each request
        assert mock_acquire.call_count == 2
        # update() should be called after each response
        assert mock_update.call_count == 2

    def test_an_exhausted_quota_skips_the_repos_without_sleeping(self, caplog) -> None:
        """Production's hang (T-344): nine repositories, three requests left and a reset an hour away."""
        urls = [f"https://github.com/o/repo{i}" for i in range(9)]

        def side_effect(url: str, **kwargs: object) -> MagicMock:
            return _make_lang_response(remaining="3") if url.endswith("/languages") else _make_mock_response(remaining="3")

        with (
            patch("src.utils.github_utils.requests.get", side_effect=side_effect) as mock_get,
            patch("src.utils.github_utils.time.sleep") as sleep,
            caplog.at_level(logging.WARNING, logger=github_utils.logger.name),
        ):
            result = get_github_repo_info_batch(urls)

        # The workers that had seen no answer yet sent their request; after the first answer none was sent
        assert 1 <= mock_get.call_count <= 5
        sleep.assert_not_called()
        assert result == dict.fromkeys(urls)
        warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
        assert len(warnings) == 1 and "the lookups that still need it are skipped this run" in warnings[0].getMessage()


# ---------------------------------------------------------------------------
# get_github_repo_info (single fetch with rate_limiter param)
# ---------------------------------------------------------------------------


class TestGetGitHubRepoInfoWithLimiter:
    """Verify the rate_limiter parameter on the single-fetch function."""

    def test_passes_rate_limiter(self) -> None:
        """When rate_limiter is provided, acquire/update should be called."""
        url = "https://github.com/test/repo"
        mock_resp = _make_mock_response()
        mock_lang = _make_lang_response()
        limiter = MagicMock(spec=_GitHubRateLimiter)

        with patch("src.utils.github_utils.requests.get", side_effect=[mock_resp, mock_lang]):
            get_github_repo_info(url, rate_limiter=limiter)

        assert limiter.acquire.call_count == 2
        assert limiter.update.call_count == 2

    def test_works_without_rate_limiter(self) -> None:
        """Backward compatibility: works fine without a rate_limiter."""
        url = "https://github.com/test/repo"
        mock_resp = _make_mock_response(stars=5)
        mock_lang = _make_lang_response()

        with patch("src.utils.github_utils.requests.get", side_effect=[mock_resp, mock_lang]):
            info = get_github_repo_info(url)

        assert info is not None
        assert info["github_stars"] == 5

    def test_a_spent_quota_gives_none_without_a_request(self, caplog) -> None:
        """The limiter's exception is the function's contract (None), with no request and no error in the log: the limiter has said why."""
        limiter = _GitHubRateLimiter(safety_threshold=10, max_pause=120)
        limiter._remaining = 3
        limiter._reset_epoch = time.time() + 1800

        with patch("src.utils.github_utils.requests.get") as mock_get, caplog.at_level(logging.DEBUG, logger=github_utils.logger.name):
            assert get_github_repo_info("https://github.com/test/repo", rate_limiter=limiter) is None

        mock_get.assert_not_called()
        assert [record.levelno for record in caplog.records if record.levelno >= logging.ERROR] == []
        warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
        assert len(warnings) == 1  # The announcement of the window, once
        assert warnings[0].startswith("GitHub rate limit nearly exhausted (3 remaining) and it resets in 180")
        assert warnings[0].endswith("the lookups that still need it are skipped this run")
        assert "Skipped GitHub repo test/repo" in caplog.text


def _refused(status_code: int) -> MagicMock:
    """A mock response that ``raise_for_status`` turns into the error ``requests`` raises: one that carries the response."""
    resp = _make_mock_response(status_code=status_code)
    response = requests.Response()
    response.status_code = status_code
    resp.raise_for_status.side_effect = requests.exceptions.HTTPError(f"{status_code} Client Error", response=response)
    return resp


class TestARepoThatAnswers404:
    """What the log says when a repository a paper cites is gone (T-381 (28))."""

    def test_a_404_is_a_warning_and_none(self, caplog) -> None:
        """A repository that answers 404 is gone, private or misspelt: a datum of the paper, not a failed lookup. It is skipped with a warning."""
        with patch("src.utils.github_utils.requests.get", return_value=_refused(404)), caplog.at_level(logging.WARNING, logger=github_utils.logger.name):
            assert get_github_repo_info("https://github.com/gone/repo") is None

        assert [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR] == []
        assert [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING] == ["GitHub repo gone/repo answers 404: gone, private or misspelt; skipped"]

    @pytest.mark.parametrize("status_code", [403, 429, 500])
    def test_any_other_error_status_stays_an_error(self, caplog, status_code: int) -> None:
        """A block, a rate limit or a server error is a failed lookup: said at ERROR, as before, and the result is None."""
        with patch("src.utils.github_utils.requests.get", return_value=_refused(status_code)), caplog.at_level(logging.WARNING, logger=github_utils.logger.name):
            assert get_github_repo_info("https://github.com/test/repo") is None

        errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
        assert len(errors) == 1 and errors[0] == f"HTTP error fetching GitHub repo test/repo: HTTPError {status_code}"
        assert [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING] == []


# ---------------------------------------------------------------------------
# find_github_links_in_text
# ---------------------------------------------------------------------------


class TestFindGithubLinksInText:
    """What a paper writes around a repository address: mostly punctuation."""

    @pytest.mark.parametrize(
        "around",
        [
            "at https://github.com/owner/repo. More",
            "(https://github.com/owner/repo)",
            "https://github.com/owner/repo, and",
            "https://github.com/owner/repo; and",
            "https://github.com/owner/repo:",
            "https://github.com/owner/repo!",
        ],
    )
    def test_punctuation_after_the_address(self, around: str) -> None:
        assert find_github_links_in_text(f"Code {around} text") == ["https://github.com/owner/repo"]

    def test_quotes_angle_brackets_and_the_end(self) -> None:
        text = "`https://github.com/a/b` <https://github.com/c/d> 'https://github.com/e/f' https://github.com/g/h"
        assert find_github_links_in_text(text) == ["https://github.com/a/b", "https://github.com/c/d", "https://github.com/e/f", "https://github.com/g/h"]

    def test_a_subpath_is_not_a_repository_address(self) -> None:
        assert find_github_links_in_text("https://github.com/o/r/issues/1 and https://github.com/o/r/tree/main") == []

    def test_a_trailing_slash_is_still_the_repository(self) -> None:
        assert find_github_links_in_text("https://github.com/o/r/ next") == ["https://github.com/o/r"]

    def test_a_dot_in_the_repository_name(self) -> None:
        assert find_github_links_in_text("See https://github.com/vercel/next.js. and https://github.com/vercel/next.js,") == ["https://github.com/vercel/next.js"]

    def test_a_clone_suffix_goes(self) -> None:
        assert find_github_links_in_text("git clone https://github.com/o/r.git") == ["https://github.com/o/r"]

    def test_a_fragment_or_a_query_is_not_a_subpath(self) -> None:
        assert find_github_links_in_text("https://github.com/o/r#readme and https://github.com/o2/r2?tab=readme-ov-file") == ["https://github.com/o/r", "https://github.com/o2/r2"]

    def test_http_addresses_come_out_as_https_once(self) -> None:
        assert find_github_links_in_text("http://github.com/o/r and https://github.com/o/r") == ["https://github.com/o/r"]

    def test_no_address(self) -> None:
        assert find_github_links_in_text("No code, see gitlab.com/o/r") == []
