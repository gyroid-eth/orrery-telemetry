"""Runtime contract gates for the AgentStack-owned mail core.

These tests intentionally fail when a required core API has not been ported yet.
Do not weaken them with skips or expected failures: they are the extraction gate.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from agentstack_mail.contract import COMPATIBILITY_TOOLS, ISOLATION_DEFAULTS, PUBLISHED_TOOLS, published_input_schema

LEGACY_ENV = {
    "PORT": "8765",
    "HTTP_PORT": "8765",
    "DATABASE_URL": "sqlite+aiosqlite:///./storage.sqlite3",
    "STORAGE_ROOT": "~/.mcp_agent_mail_git_mailbox_repo",
    "NOTIFICATIONS_SIGNALS_DIR": "~/.mcp_agent_mail/signals",
    "AGENT_NAME_ENFORCEMENT_MODE": "passthrough",
}

AGENTSTACK_ENV = {
    "AGENTSTACK_MAIL_HTTP_PORT": "28765",
    "AGENTSTACK_MAIL_DATABASE_URL": "sqlite+aiosqlite:////tmp/agentstack-mail.sqlite3",
    "AGENTSTACK_MAIL_STORAGE_ROOT": "/tmp/agentstack-mail-archive",
    "AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR": "/tmp/agentstack-mail-signals",
    "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE": "passthrough",
}


def _require_module(name: str) -> ModuleType:
    """Import a required runtime module, reporting a contract failure explicitly."""
    try:
        return importlib.import_module(name)
    except Exception as exc:  # pragma: no cover - exercised only by incomplete ports
        pytest.fail(
            f"runtime contract requires importable module {name!r}: {exc}",
            pytrace=False,
        )


def _require_attr(module: ModuleType, name: str) -> Any:
    """Resolve a required runtime API, reporting a contract failure explicitly."""
    try:
        return getattr(module, name)
    except AttributeError:
        pytest.fail(
            f"runtime contract requires {module.__name__}.{name}",
            pytrace=False,
        )


def _sqlite_path(url: str) -> Path:
    prefix = "sqlite+aiosqlite:///"
    assert url.startswith(prefix), f"expected an aiosqlite URL, got {url!r}"
    return Path(url.removeprefix(prefix)).expanduser().resolve()


def _load_settings() -> tuple[ModuleType, Any]:
    config = _require_module("agentstack_mail.config")
    clear_settings_cache = _require_attr(config, "clear_settings_cache")
    get_settings = _require_attr(config, "get_settings")
    clear_settings_cache()
    return config, get_settings()


def test_isolated_defaults_ignore_all_legacy_environment_names(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (tmp_path / ".env").write_text(
        "HTTP_PORT=8765\nDATABASE_URL=sqlite+aiosqlite:///./storage.sqlite3\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(tmp_path / "missing.env"))
    for name in AGENTSTACK_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in LEGACY_ENV.items():
        monkeypatch.setenv(name, value)
    # The module fixes its default paths when it is imported. Another test file can have
    # imported it under its own temporary HOME, so read it again under this test's HOME.
    monkeypatch.setenv("HOME", str(tmp_path))
    spec = importlib.util.find_spec("agentstack_mail.config")
    assert spec is not None and spec.loader is not None
    fresh = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, fresh)
    spec.loader.exec_module(fresh)

    config, settings = _load_settings()

    try:
        assert config is fresh
        assert settings.http.port == ISOLATION_DEFAULTS.port
        assert settings.http.path == ISOLATION_DEFAULTS.mcp_path == "/mcp"
        assert _sqlite_path(settings.database.url) == Path(
            ISOLATION_DEFAULTS.database
        ).expanduser().resolve()
        assert Path(settings.storage.root).expanduser().resolve() == Path(
            ISOLATION_DEFAULTS.archive
        ).expanduser().resolve()
        assert Path(settings.notifications.signals_dir).expanduser().resolve() == Path(
            ISOLATION_DEFAULTS.signals
        ).expanduser().resolve()
        assert settings.agent_name_enforcement_mode == "coerce"
    finally:
        _require_attr(config, "clear_settings_cache")()


def test_only_agentstack_prefixed_environment_names_override_defaults(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(tmp_path / "missing.env"))
    for name, value in LEGACY_ENV.items():
        monkeypatch.setenv(name, value)
    for name, value in AGENTSTACK_ENV.items():
        monkeypatch.setenv(name, value)

    config, settings = _load_settings()

    try:
        assert settings.http.port == int(
            AGENTSTACK_ENV["AGENTSTACK_MAIL_HTTP_PORT"]
        )
        assert settings.database.url == AGENTSTACK_ENV["AGENTSTACK_MAIL_DATABASE_URL"]
        assert settings.storage.root == AGENTSTACK_ENV["AGENTSTACK_MAIL_STORAGE_ROOT"]
        assert (
            settings.notifications.signals_dir
            == AGENTSTACK_ENV["AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR"]
        )
        assert settings.agent_name_enforcement_mode == "passthrough"
    finally:
        _require_attr(config, "clear_settings_cache")()


def test_invalid_agent_name_mode_keeps_frozen_coerce_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv(
        "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE",
        "passthrough-typo",
    )

    config, settings = _load_settings()
    try:
        assert settings.agent_name_enforcement_mode == "coerce"
    finally:
        _require_attr(config, "clear_settings_cache")()


def test_mcp_server_exposes_only_the_published_tools() -> None:
    app = _require_module("agentstack_mail.app")
    build_mcp_server = _require_attr(app, "build_mcp_server")

    async def inspect_server() -> tuple[set[str], Any, Any, Any]:
        mcp = build_mcp_server()
        tools = await mcp.get_tools()
        resources = await mcp.get_resources()
        resource_templates = await mcp.get_resource_templates()
        prompts = await mcp.get_prompts()
        return set(tools), resources, resource_templates, prompts

    tool_names, resources, resource_templates, prompts = asyncio.run(
        inspect_server()
    )

    assert tool_names == PUBLISHED_TOOLS
    assert not resources
    assert not resource_templates
    assert not prompts


def test_actual_tool_schemas_match_the_frozen_live_contract() -> None:
    app = _require_module("agentstack_mail.app")
    build_mcp_server = _require_attr(app, "build_mcp_server")
    fixture_path = Path(__file__).parents[1] / "fixtures" / "live-tools-list.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    schema_fields = ("inputSchema", "outputSchema", "_meta")
    expected = {
        tool["name"]: {key: tool[key] for key in schema_fields if key in tool}
        for tool in fixture["tools"]
        if tool["name"] in COMPATIBILITY_TOOLS
    }
    for name, record in expected.items():
        record["inputSchema"] = published_input_schema(name, record["inputSchema"])
    expected_read_tool_descriptions = {
        tool["name"]: tool["description"]
        for tool in fixture["tools"]
        if tool["name"] in {"search_messages", "summarize_thread"}
    }

    async def inspect_server() -> dict[str, dict[str, Any]]:
        tools = await build_mcp_server().get_tools()
        return {
            name: {key: dumped[key] for key in schema_fields if key in dumped}
            for name, tool in tools.items()
            if name in COMPATIBILITY_TOOLS and (
                dumped := tool.to_mcp_tool().model_dump(
                    mode="json",
                    by_alias=True,
                    exclude_none=True,
                )
            )
        }

    actual = asyncio.run(inspect_server())

    # #140 adds one optional, existing-owner-only recovery guard. Keep the
    # predecessor fixture frozen and compare every original field unchanged.
    registration_schema = actual["register_agent"]["inputSchema"]
    assert registration_schema["properties"].pop("existing_agent_id") == {
        "anyOf": [{"type": "integer"}, {"type": "null"}], "default": None,
    }
    assert "existing_agent_id" not in registration_schema.get("required", [])
    assert registration_schema["properties"].pop("peer_parent") == {
        "anyOf": [{"type": "string"}, {"type": "null"}], "default": None,
    }
    assert "peer_parent" not in registration_schema.get("required", [])
    assert actual == expected
    tools = asyncio.run(build_mcp_server().get_tools())
    assert {
        name: tools[name].description for name in expected_read_tool_descriptions
    } == expected_read_tool_descriptions


def test_published_tool_descriptions_do_not_reference_suppressed_resources() -> None:
    app = _require_module("agentstack_mail.app")
    build_mcp_server = _require_attr(app, "build_mcp_server")

    async def descriptions() -> list[str]:
        tools = await build_mcp_server().get_tools()
        assert {
            "register_agent",
            "macro_start_session",
            "list_contacts",
            "whois",
            "send_message",
        } <= set(tools)
        return [tool.description or "" for tool in tools.values()]

    assert all("resource://agents" not in text for text in asyncio.run(descriptions()))


def test_boundary_checks_the_actual_registry_after_mutation() -> None:
    app = _require_module("agentstack_mail.app")
    build_mcp_server = _require_attr(app, "build_mcp_server")
    mcp = build_mcp_server()

    mcp.remove_tool("whois")

    assert mcp.published_tool_names == PUBLISHED_TOOLS
    with pytest.raises(RuntimeError, match=r"missing=\['whois'\]"):
        mcp.assert_contract_boundary()


def test_boundary_rejects_a_tool_added_through_the_fastmcp_base_class() -> None:
    from fastmcp import FastMCP

    app = _require_module("agentstack_mail.app")
    build_mcp_server = _require_attr(app, "build_mcp_server")
    mcp = build_mcp_server()

    def rogue() -> None:
        return None

    FastMCP.tool(mcp, rogue, name="rogue")

    with pytest.raises(RuntimeError, match=r"extra=\['rogue'\]"):
        mcp.assert_contract_boundary()


def test_boundary_never_publishes_undeclared_tools_or_any_resource() -> None:
    # app.py no longer declares such bodies, so only this test reaches the
    # branches that keep a newly added one unpublished.
    boundary = _require_module("agentstack_mail.boundary")
    server = _require_attr(boundary, "CompatibilityFastMCP")(name="boundary-test")

    @server.tool(name="whois")
    def published_tool() -> None: ...

    @server.tool(name="hard_delete_agent")
    def unpublished_tool() -> None: ...

    @server.resource("resource://projects")
    def concrete_resource() -> None: ...

    @server.resource("resource://agents/{project_key}")
    def resource_template(project_key: str) -> None: ...

    async def published() -> tuple[set[str], set[str], set[str]]:
        return (
            set(await server.get_tools()),
            set(await server.get_resources()),
            set(await server.get_resource_templates()),
        )

    assert asyncio.run(published()) == ({"whois"}, set(), set())


def test_subset_tool_filter_fails_server_construction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("AGENTSTACK_MAIL_TOOLS_FILTER_ENABLED", "true")
    monkeypatch.setenv("AGENTSTACK_MAIL_TOOLS_FILTER_PROFILE", "minimal")
    config = _require_module("agentstack_mail.config")
    clear_settings_cache = _require_attr(config, "clear_settings_cache")
    app = _require_module("agentstack_mail.app")
    build_mcp_server = _require_attr(app, "build_mcp_server")
    clear_settings_cache()

    try:
        with pytest.raises(RuntimeError, match="tool boundary mismatch"):
            build_mcp_server()
    finally:
        clear_settings_cache()


def test_signals_are_per_message_debounced_by_message_id_and_fully_cleared(
    tmp_path: Path,
) -> None:
    storage = _require_module("agentstack_mail.storage")
    emit_notification_signal = _require_attr(storage, "emit_notification_signal")
    clear_notification_signal = _require_attr(storage, "clear_notification_signal")
    signal_debounce = _require_attr(storage, "_SIGNAL_DEBOUNCE")
    signal_debounce.clear()

    settings = SimpleNamespace(
        notifications=SimpleNamespace(
            enabled=True,
            signals_dir=str(tmp_path),
            include_metadata=True,
            clear_grace_seconds=0.0,
            debounce_ms=60_000,
        )
    )
    project_slug = "runtime-contract"
    agent_name = "BlueLake"
    agents_dir = tmp_path / "projects" / project_slug / "agents"
    per_message_dir = agents_dir / agent_name
    legacy_path = agents_dir / f"{agent_name}.signal"

    async def emit_signals() -> tuple[bool, bool, bool, bool]:
        first = await emit_notification_signal(
            settings,
            project_slug,
            agent_name,
            {"id": 101, "from": "GreenCastle", "subject": "first"},
        )
        second = await emit_notification_signal(
            settings,
            project_slug,
            agent_name,
            {"id": 102, "from": "GreenCastle", "subject": "second"},
        )
        duplicate = await emit_notification_signal(
            settings,
            project_slug,
            agent_name,
            {"id": 101, "from": "GreenCastle", "subject": "duplicate"},
        )
        legacy = await emit_notification_signal(
            settings,
            project_slug,
            agent_name,
        )
        return first, second, duplicate, legacy

    try:
        first, second, duplicate, legacy = asyncio.run(emit_signals())

        assert (first, second, duplicate, legacy) == (True, True, False, True)
        assert (per_message_dir / "101.signal").is_file()
        assert (per_message_dir / "102.signal").is_file()
        assert legacy_path.is_file()
        directory_identity = per_message_dir.stat()

        settings.notifications.clear_grace_seconds = 60.0
        assert asyncio.run(clear_notification_signal(settings, project_slug, agent_name, message_id=101))
        assert not (per_message_dir / "101.signal").exists()
        assert (per_message_dir / "102.signal").is_file() and legacy_path.is_file()
        settings.notifications.clear_grace_seconds = 0.0
        cleared = asyncio.run(
            clear_notification_signal(settings, project_slug, agent_name)
        )

        assert cleared is True
        assert not (per_message_dir / "101.signal").exists()
        assert not (per_message_dir / "102.signal").exists()
        assert not list(per_message_dir.iterdir())
        assert os.path.samestat(directory_identity, per_message_dir.stat())
        assert not legacy_path.exists()
    finally:
        signal_debounce.clear()
