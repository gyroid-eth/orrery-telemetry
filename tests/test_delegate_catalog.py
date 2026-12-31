"""The Off/Auto delegate catalog never probes names, browsers or screen tools."""
import json
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer

from dashboard import provider_server as server


def test_models_view_keeps_providers_and_skips_picker(monkeypatch):
    extension = sys.modules["_orrery_provider_dashboard_gemini"]
    monkeypatch.setattr(extension._Integration, "availability", lambda self: (["gemini-fixture"], ""))
    monkeypatch.setattr(extension, "_runtime_requirements", lambda base: ({}, ""))
    monkeypatch.setattr(server, "_spawn_catalog_providers", lambda: [])
    native = [{"id": "fixture", "models": [{"id": "fixture", "url_index": 0, "url_key": "a"*64,
               "harnesses": [{"id": h, "available": True} for h in ("dsh", "hermes")]}]}]
    monkeypatch.setattr(server._standard_catalog_module(), "discover_catalog", lambda *a, **kw: native)
    monkeypatch.setattr(server.codex_models, "provider_catalog", lambda: {"id": "codex"})
    calls = []

    def picker(has_native):
        calls.append(has_native)
        return {"names": [], "browser_modes": {}, "computer_modes": ["off"]}

    monkeypatch.setattr(server, "_spawn_picker_fields", picker)
    with ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever)
        thread.start()
        url = f"http://127.0.0.1:{httpd.server_port}/api/spawn-names"
        try:
            with urllib.request.urlopen(url + "?view=models", timeout=5) as response:
                compact = json.load(response)
            assert calls == []
            assert set(compact) == {"api", "models", "default_model", "providers"}
            with urllib.request.urlopen(url, timeout=5) as response:
                full = json.load(response)
            assert calls == [True]
            assert "names" in full and "browser_modes" in full
            assert full["worktree_picker"] is True
            assert compact["providers"] == full["providers"]
            assert [item["id"] for item in compact["providers"]] == ["claude", "codex", "fixture", "gemini"]
        finally:
            httpd.shutdown()
            thread.join()
