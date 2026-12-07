"""The OAuth client of the Reddit ETL reads the JSON API by Reddit's rules for script apps (T-260).

No network: ``http`` is a double that records every call and answers from a script. No real credential: the
client id, the secret and the tokens here are made up, and the environment is only ever cleared.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
import requests

import src
from src.etl.news import reddit_oauth

CLIENT_ID = "made-up-client-id"
SECRET = "made-up-secret-not-a-real-one"  # pragma: allowlist secret - a made-up value for the double, not a credential
TOKEN = "made-up-bearer-token-one"
NEW_TOKEN = "made-up-bearer-token-two"
TOKEN_OK = {"access_token": TOKEN, "token_type": "bearer", "expires_in": 3600, "scope": "*"}
NEW_URL = "https://oauth.reddit.com/r/homelab/new"


class _Response:
    """What requests hands back: a status, headers, and a JSON body (or a text one)."""

    def __init__(self, status_code: int = 200, payload: Any = None, text: str = "", headers: dict[str, str] | None = None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers = headers or {}

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("No JSON body")
        return self._payload


def _page(*names: str, after: str | None = None) -> dict[str, Any]:
    """A page of a ``/new`` listing as Reddit documents it, trimmed: one link child per fullname, in order."""
    return {"kind": "Listing", "data": {"after": after, "dist": len(names), "children": [{"kind": "t3", "data": {"name": name, "title": f"post {name}"}} for name in names]}}


class _Http:
    """``requests`` as a double: every call is recorded; the token and listing replies are served in order, the last one repeating."""

    def __init__(self, *, token_replies: tuple[_Response, ...] = (), listing_replies: tuple[_Response, ...] = ()):
        self.token_replies = list(token_replies)
        self.listing_replies = list(listing_replies)
        self.posts: list[dict[str, Any]] = []
        self.gets: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> _Response:
        self.posts.append({"url": url, **kwargs})
        return self.token_replies[min(len(self.posts) - 1, len(self.token_replies) - 1)]

    def get(self, url: str, **kwargs: Any) -> _Response:
        self.gets.append({"url": url, **kwargs})
        return self.listing_replies[min(len(self.gets) - 1, len(self.listing_replies) - 1)]


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def no_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_USER_AGENT"):
        monkeypatch.delenv(name, raising=False)


def _client(http: _Http, **kwargs: Any) -> tuple[reddit_oauth.RedditOAuthClient, list[float], _Clock]:
    sleeps: list[float] = []
    clock = _Clock()
    client = reddit_oauth.RedditOAuthClient(CLIENT_ID, SECRET, http=http, sleeper=sleeps.append, clock=clock, **kwargs)
    return client, sleeps, clock


# --- The requests, as Reddit's rules for script apps want them ---


def test_the_token_request_follows_reddits_rules_for_a_script_app(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, _page("t3_a")),))
    client, _, _ = _client(http)

    client.fetch_new("homelab")

    (post,) = http.posts
    assert post["url"] == "https://www.reddit.com/api/v1/access_token"
    assert post["auth"] == (CLIENT_ID, SECRET)  # HTTP Basic client_id:client_secret, never in the body
    assert post["data"] == {"grant_type": "client_credentials"}  # no scope: a script app reads public listings with none
    assert post["headers"] == {"User-Agent": reddit_oauth.build_user_agent(CLIENT_ID), "Accept": "application/json"}
    assert post["timeout"] == 10


def test_the_listing_request_carries_the_token_as_a_bearer(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, _page("t3_a")),))
    client, _, _ = _client(http)

    names = [child["name"] for child in client.fetch_new("homelab")]

    (get,) = http.gets
    assert names == ["t3_a"]
    assert get["url"] == NEW_URL
    assert get["params"] == {"limit": 100}
    assert get["headers"] == {"User-Agent": client.user_agent, "Authorization": f"Bearer {TOKEN}"}
    assert get["timeout"] == 10


def test_the_subreddit_name_is_quoted_into_the_path(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, _page("t3_a")),))
    client, _, _ = _client(http)

    client.fetch_new("a b/../c")

    assert http.gets[0]["url"] == "https://oauth.reddit.com/r/a%20b%2F..%2Fc/new"


def test_the_user_agent_is_built_from_the_app_and_the_project_and_never_from_the_http_library(no_credentials: None) -> None:
    agent = reddit_oauth.build_user_agent(CLIENT_ID)

    assert agent == f"script:watchtower.{CLIENT_ID}:v{src.__version__} (by /u/watchtower)"  # <platform>:<app id>:<version> (by /u/<username>)
    assert "python-requests" not in agent and "requests" not in agent


def test_the_user_agent_the_user_sets_wins(monkeypatch: pytest.MonkeyPatch, no_credentials: None) -> None:
    monkeypatch.setenv("REDDIT_USER_AGENT", "web:my-app:v2 (by /u/someone)")
    http = _Http(token_replies=(_Response(200, TOKEN_OK),))

    client, _, _ = _client(http)

    assert client.user_agent == "web:my-app:v2 (by /u/someone)"
    assert http.posts == []  # building the client asks Reddit for nothing


def test_a_blank_user_agent_setting_falls_back_to_the_built_one(monkeypatch: pytest.MonkeyPatch, no_credentials: None) -> None:
    monkeypatch.setenv("REDDIT_USER_AGENT", "   ")

    assert reddit_oauth.build_user_agent(CLIENT_ID) == f"script:watchtower.{CLIENT_ID}:v{src.__version__} (by /u/watchtower)"


def test_without_both_credentials_there_is_no_client(monkeypatch: pytest.MonkeyPatch, no_credentials: None) -> None:
    assert reddit_oauth.client_from_env(http=_Http()) is None  # neither
    monkeypatch.setenv("REDDIT_CLIENT_ID", CLIENT_ID)
    assert reddit_oauth.client_from_env(http=_Http()) is None  # the id alone
    monkeypatch.delenv("REDDIT_CLIENT_ID")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", SECRET)
    assert reddit_oauth.client_from_env(http=_Http()) is None  # the secret alone
    monkeypatch.setenv("REDDIT_CLIENT_ID", "   ")
    assert reddit_oauth.client_from_env(http=_Http()) is None  # a blank id is no id
    monkeypatch.setenv("REDDIT_CLIENT_ID", CLIENT_ID)
    client = reddit_oauth.client_from_env(http=_Http())
    assert isinstance(client, reddit_oauth.RedditOAuthClient)  # both
    assert client.user_agent == reddit_oauth.build_user_agent(CLIENT_ID)


# --- One token per run ---


def test_one_token_serves_every_listing_of_the_run(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, _page("t3_a")),))
    client, sleeps, _ = _client(http)

    for _ in range(5):
        client.fetch_new("homelab")

    assert len(http.posts) == 1  # asked once
    assert len(http.gets) == 5 and all(get["headers"]["Authorization"] == f"Bearer {TOKEN}" for get in http.gets)
    assert sleeps == []  # the ETL paces between groups; the client only waits between pages and on a 429


def test_a_token_that_ran_out_is_renewed_before_the_next_listing(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK), _Response(200, {**TOKEN_OK, "access_token": NEW_TOKEN})), listing_replies=(_Response(200, _page("t3_a")),))
    client, _, clock = _client(http)

    client.fetch_new("homelab")
    clock.now += 3600  # an hour later, past the margin
    client.fetch_new("homelab")

    assert len(http.posts) == 2
    assert [get["headers"]["Authorization"] for get in http.gets] == [f"Bearer {TOKEN}", f"Bearer {NEW_TOKEN}"]


def test_a_token_answer_that_is_form_encoded_is_read_too(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, text="access_token=encoded-token&token_type=bearer&expires_in=3600"),), listing_replies=(_Response(200, _page("t3_a")),))

    client, _, _ = _client(http)

    assert client.fetch_new("homelab") and http.gets[0]["headers"]["Authorization"] == "Bearer encoded-token"


def test_a_failed_token_request_is_not_repeated_in_the_run(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(401),))
    client, _, _ = _client(http)

    with pytest.raises(reddit_oauth.RedditOAuthError, match=r"the token request answered HTTP 401"):
        client.fetch_new("homelab")
    with pytest.raises(reddit_oauth.RedditOAuthError, match=r"HTTP 401"):
        client.fetch_new("technology")  # the next group: the same answer, and Reddit is not asked again

    assert len(http.posts) == 1
    assert http.gets == []  # no listing is tried without a token


def test_a_token_answer_without_a_token_is_an_error(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, {"error": "unsupported_grant_type"}),))
    client, _, _ = _client(http)

    with pytest.raises(reddit_oauth.RedditOAuthError, match="no access token"):
        client.fetch_new("homelab")


def test_a_network_error_on_the_token_request_is_an_error_of_its_class(no_credentials: None) -> None:
    class Down(_Http):
        def post(self, url: str, **kwargs: Any) -> _Response:
            raise requests.ConnectionError("Max retries exceeded with url: /api/v1/access_token")

    client, _, _ = _client(Down(token_replies=(_Response(200, TOKEN_OK),)))

    with pytest.raises(reddit_oauth.RedditOAuthError, match="ConnectionError"):
        client.fetch_new("homelab")


# --- 401, 403, 429 ---


def test_a_401_gets_one_new_token_and_one_retry(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK), _Response(200, {**TOKEN_OK, "access_token": NEW_TOKEN})), listing_replies=(_Response(401), _Response(200, _page("t3_a"))))
    client, sleeps, _ = _client(http)

    names = [child["name"] for child in client.fetch_new("homelab")]

    assert names == ["t3_a"]
    assert len(http.posts) == 2  # the first token, then the new one
    assert [get["headers"]["Authorization"] for get in http.gets] == [f"Bearer {TOKEN}", f"Bearer {NEW_TOKEN}"]
    assert http.gets[0]["url"] == http.gets[1]["url"] and http.gets[0]["params"] == http.gets[1]["params"]  # the same listing, once more
    assert sleeps == []


def test_a_second_401_in_the_run_is_not_retried(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK), _Response(200, {**TOKEN_OK, "access_token": NEW_TOKEN})), listing_replies=(_Response(401), _Response(200, _page("t3_a")), _Response(401)))
    client, _, _ = _client(http)

    client.fetch_new("homelab")  # 401, one new token, 200
    with pytest.raises(reddit_oauth.RedditOAuthError, match=r"r/technology: HTTP 401"):
        client.fetch_new("technology")  # the run already refreshed: no second refresh, no retry

    assert len(http.posts) == 2
    assert len(http.gets) == 3


def test_a_refresh_that_cannot_get_a_token_ends_the_json_path_for_the_run(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK), _Response(403)), listing_replies=(_Response(401),))
    client, _, _ = _client(http)

    with pytest.raises(reddit_oauth.RedditOAuthError, match=r"the token request answered HTTP 403"):
        client.fetch_new("homelab")
    with pytest.raises(reddit_oauth.RedditOAuthError, match=r"HTTP 403"):
        client.fetch_new("technology")

    assert len(http.posts) == 2 and len(http.gets) == 1


def test_a_403_is_never_retried(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(403),))
    client, sleeps, _ = _client(http)

    with pytest.raises(reddit_oauth.RedditOAuthError, match=r"r/homelab: HTTP 403"):
        client.fetch_new("homelab")

    assert len(http.gets) == 1 and len(http.posts) == 1
    assert sleeps == []


def test_a_429_backs_off_once_and_retries(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(429, headers={"x-ratelimit-reset": "7.5"}), _Response(200, _page("t3_a"))))
    client, sleeps, _ = _client(http)

    assert [child["name"] for child in client.fetch_new("homelab")] == ["t3_a"]

    assert sleeps == [7.5]  # what the header announces, when it is shorter than the ETL's minute
    assert len(http.gets) == 2


def test_a_429_without_the_header_waits_the_etls_minute(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(429), _Response(200, _page("t3_a"))))

    client, sleeps, _ = _client(http)

    client.fetch_new("homelab")

    assert sleeps == [60.0]


def test_a_429_that_survives_its_back_off_is_not_retried_again(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(429, headers={"x-ratelimit-reset": "900"}),))
    client, sleeps, _ = _client(http)

    with pytest.raises(reddit_oauth.RedditOAuthError, match=r"r/homelab: HTTP 429"):
        client.fetch_new("homelab")

    assert sleeps == [60.0]  # never longer than the RSS path waits
    assert len(http.gets) == 2


def test_any_other_status_is_an_error_without_a_retry(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(404),))
    client, sleeps, _ = _client(http)

    with pytest.raises(reddit_oauth.RedditOAuthError, match=r"r/homelab: HTTP 404"):
        client.fetch_new("homelab")

    assert len(http.gets) == 1 and sleeps == []


def test_a_network_error_on_a_listing_is_an_error_of_its_class(no_credentials: None) -> None:
    class Down(_Http):
        def get(self, url: str, **kwargs: Any) -> _Response:
            raise requests.ReadTimeout("Read timed out. (read timeout=10)")

    client, _, _ = _client(Down(token_replies=(_Response(200, TOKEN_OK),)))

    with pytest.raises(reddit_oauth.RedditOAuthError, match="r/homelab: ReadTimeout"):
        client.fetch_new("homelab")


def test_an_answer_that_is_not_a_listing_is_an_error(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, {"error": 404}),))
    with pytest.raises(reddit_oauth.RedditOAuthError, match="no listing"):
        _client(http)[0].fetch_new("homelab")

    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, text="<html>blocked</html>"),))
    with pytest.raises(reddit_oauth.RedditOAuthError, match="not JSON"):
        _client(http)[0].fetch_new("homelab")


# --- What comes back ---


def test_only_link_children_are_returned(no_credentials: None) -> None:
    page = _page("t3_a", "t3_b")
    page["data"]["children"].insert(1, {"kind": "more", "data": {"children": ["t3_x"]}})
    page["data"]["children"].append({"kind": "t3", "data": None})
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, page),))

    children = _client(http)[0].fetch_new("homelab")

    assert [child["name"] for child in children] == ["t3_a", "t3_b"]  # newest first, as the listing orders them


def test_pages_follow_the_cursor_until_the_last_known_post(no_credentials: None) -> None:
    """r/hypeurls pages back to the post the last run knew: the cursor is the last child of a page, and the page that holds the known post is the last one asked."""
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, _page("t3_e", "t3_d", after="t3_d")), _Response(200, _page("t3_c", "t3_b", after="t3_b"))))
    client, sleeps, _ = _client(http)

    children = client.fetch_new("hypeurls", max_pages=3, stop_at="t3_c")

    assert [child["name"] for child in children] == ["t3_e", "t3_d", "t3_c", "t3_b"]  # whole pages, newest first
    assert [get["params"] for get in http.gets] == [{"limit": 100}, {"limit": 100, "after": "t3_d"}]
    assert len(http.gets) == 2  # t3_c is in the second page: no third page although it names a cursor
    assert sleeps == [1.0]  # a pause between the pages, as the ETL always did


def test_a_page_without_a_cursor_ends_the_listing(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, _page("t3_a")),))
    client, sleeps, _ = _client(http)

    client.fetch_new("homelab", max_pages=3, stop_at="t3_zzz")

    assert len(http.gets) == 1 and sleeps == []


def test_a_listing_that_reaches_the_last_known_post_stops_paging(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, _page("t3_e", "t3_d", after="t3_d")),))
    client, sleeps, _ = _client(http)

    children = client.fetch_new("hypeurls", max_pages=3, stop_at="t3_d")

    assert [child["name"] for child in children] == ["t3_e", "t3_d"]
    assert len(http.gets) == 1  # the last known post is in the first page: nothing older is wanted


def test_max_pages_caps_the_listing(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, _page("t3_a", after="t3_a")),))
    client, sleeps, _ = _client(http)

    client.fetch_new("hypeurls", max_pages=3, stop_at="t3_zzz")

    assert len(http.gets) == 3 and sleeps == [1.0, 1.0]


def test_a_post_that_comes_back_in_two_pages_is_kept_once(no_credentials: None) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK),), listing_replies=(_Response(200, _page("t3_b", "t3_a", after="t3_a")), _Response(200, _page("t3_a", after="t3_z"))))
    client, _, _ = _client(http)

    children = client.fetch_new("hypeurls", max_pages=2, stop_at="t3_zzz")

    assert [child["name"] for child in children] == ["t3_b", "t3_a"]


# --- Nothing leaks ---


def test_no_error_or_log_line_holds_a_credential_or_a_token(no_credentials: None, caplog: pytest.LogCaptureFixture) -> None:
    http = _Http(token_replies=(_Response(200, TOKEN_OK), _Response(200, {**TOKEN_OK, "access_token": NEW_TOKEN})), listing_replies=(_Response(401), _Response(403), _Response(429, headers={"x-ratelimit-reset": "2"})))
    client, _, _ = _client(http)
    said: list[str] = []

    with caplog.at_level(logging.DEBUG, logger=reddit_oauth.logger.name):
        for _ in range(3):  # 401 (a new token) then 403; then a 429 twice; then a 429 twice again
            try:
                client.fetch_new("homelab")
            except reddit_oauth.RedditOAuthError as exc:
                said.append(str(exc))

    text = caplog.text + " ".join(said)
    assert said == ["r/homelab: HTTP 403", "r/homelab: HTTP 429", "r/homelab: HTTP 429"]  # the statuses are named
    for secret in (SECRET, TOKEN, NEW_TOKEN):
        assert secret not in text
