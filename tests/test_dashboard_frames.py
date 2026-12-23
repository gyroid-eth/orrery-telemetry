"""Browser boundaries for the dashboard."""
from http.client import HTTPConnection
import threading

import pytest

from dashboard import server
from _dashboard_http_fixture import dashboard_http_fixture, install_offline_quotas


def request_page(monkeypatch, path, site="cross-site"):
    install_offline_quotas(server, monkeypatch=monkeypatch)
    with dashboard_http_fixture(server) as http:
        worker = threading.Thread(target=http.handle_request, daemon=True)
        worker.start()
        client = HTTPConnection(*http.server_address, timeout=5)
        try:
            client.request("GET", path, headers={"Sec-Fetch-Dest": "iframe",
                                                 "Sec-Fetch-Mode": "navigate",
                                                 "Sec-Fetch-Site": site})
            response = client.getresponse()
            response.read()
            return response
        finally:
            client.close()
            worker.join(timeout=5)


def test_dashboard_frame_policy(monkeypatch):
    response = request_page(monkeypatch, "/")
    assert response.status == 200
    assert response.getheader("X-Frame-Options") == "SAMEORIGIN"
    assert response.getheader("Content-Security-Policy") == "frame-ancestors 'self'"


@pytest.mark.parametrize("path", ["/api/fs/dirs", "/api/fs/dir-search"])
def test_dashboard_navigation_stops_before_search(monkeypatch, path):
    hits = []
    for method in ("_spawn_directory_suggestions_query", "_spawn_directory_search_query"):
        monkeypatch.setattr(server, method, lambda query: hits.append(query) or {})
    assert request_page(monkeypatch, path).status == 403
    assert not hits
    assert request_page(monkeypatch, path, "same-origin").status == 200
    assert hits == [""]
