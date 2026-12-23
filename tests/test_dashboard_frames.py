"""Browser boundaries for the dashboard and its agent cards."""
from http.client import HTTPConnection
from pathlib import Path
import re
import shutil
import subprocess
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


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_bay_handlers_keep_name_out_of_code():
    source = Path(server.INDEX_HTML).read_text()
    bay = source.split("function bay(a,i){", 1)[1].split("\n}", 1)[0]
    assert 'data-name="${esc(a.name)}"' in bay
    code = """
    const name="O'Neil<demo>", card={dataset:{name}}, event={};
    const button={closest:selector=>selector==='.bay'?card:null};
    const openPanel=value=>require('assert').strictEqual(value,name);
    const killAgent=(e,value)=>openPanel(value), exitAgent=killAgent;
    """
    for action in ("killAgent", "exitAgent", "openPanel"):
        handler = re.search(r'onclick="(' + action + r'[^"]+)"', bay)[1]
        assert "${" not in handler
        target = "card" if action == "openPanel" else "button"
        code += f"(function(){{{handler}}}).call({target});\n"
    subprocess.run(["node", "-e", code], check=True, timeout=10)
