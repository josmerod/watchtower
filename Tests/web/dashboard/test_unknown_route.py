"""A path that matches no route answers 404, not the page (T-348).

Dash adds a catch-all route (``/<path:path>``, for ``dcc.Location``) that served the page to any path, so an old link or
an API path under the dashboard's name answered 200 with the dashboard, and a reader who trusted the status code
believed the route existed. The dashboard has one page, at ``/``.
"""

import pytest

from src.web.dashboard.app import app as dashboard_app

UNKNOWN = ["/api/v1/sources", "/api/v1/", "/old-route", "/valencia", "/Health", "/index.html", "/api/v1/health"]
OWN = ["/", "/health", "/layout-build", "/docs", "/_dash-layout", "/_dash-dependencies"]


@pytest.fixture(scope="module")
def client():
    """One test client for the module: the app is built once."""
    return dashboard_app.server.test_client()


@pytest.mark.parametrize("path", UNKNOWN)
def test_unknown_path_is_404(client, path):
    response = client.get(path)

    assert response.status_code == 404, path
    assert "_dash-layout" not in response.get_data(as_text=True), "the dashboard's page was served"  # every page loads its layout through this route


@pytest.mark.parametrize("path", OWN)
def test_own_routes_still_answer(client, path):
    assert client.get(path).status_code == 200, path


def test_the_page_is_served_at_the_root_only(client):
    """The root and the catch-all are two rules; the hook cuts the catch-all and leaves the root alone."""
    catch_all = [rule.rule for rule in dashboard_app.server.url_map.iter_rules() if rule.endpoint == "/<path:path>"]

    assert catch_all == ["/<path:path>"]
    assert client.get("/").status_code == 200
