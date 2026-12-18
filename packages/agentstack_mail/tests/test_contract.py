import json
from pathlib import Path

from agentstack_mail.contract import (
    COMPATIBILITY_TOOLS,
    CONTRACT_VERSION,
    DIRECT_LOCAL_TOOLS,
    ISOLATION_DEFAULTS,
    LEGACY_COLLISION_VALUES,
    LOCAL_ONLY_TOOLS,
    MODEL_COMPATIBILITY_TOOLS,
    NON_COMPATIBILITY_UPSTREAM_TOOLS,
    POST_CUTOVER_PUBLISHED_TOOLS,
    PEER_TOOLS,
    PUBLISHED_TOOLS,
    POLICY_EXCLUDED_UPSTREAM_TOOLS,
    RUNTIME_REQUIRED_TOOLS,
    SERVICE_IDENTITY,
)


def test_service_identity_is_independent() -> None:
    assert CONTRACT_VERSION == 1
    assert SERVICE_IDENTITY["distribution"] == "agentstack-mail"
    assert SERVICE_IDENTITY["python_package"] != LEGACY_COLLISION_VALUES["python_package"]
    assert (
        SERVICE_IDENTITY["mcp_provider_identity"]
        != LEGACY_COLLISION_VALUES["mcp_provider_identity"]
    )
    assert SERVICE_IDENTITY["mcp_provider_identity"] == "orrery-mail"
    assert SERVICE_IDENTITY["claude_client_key"] == "orrery-mail"
    assert SERVICE_IDENTITY["codex_client_key"] == "orrery-mail"
    assert SERVICE_IDENTITY["client_key_policy"] == "fixed"
    assert SERVICE_IDENTITY["launchd_label"] == "org.orrery.mail"
    assert SERVICE_IDENTITY["mcp_provider_identity"] in {
        SERVICE_IDENTITY["claude_client_key"],
        SERVICE_IDENTITY["codex_client_key"],
    }
    assert SERVICE_IDENTITY["environment_prefix"] == "AGENTSTACK_MAIL_"


def test_display_name_is_the_product_name_and_reaches_server_info() -> None:
    # The display name is the one string a human sees when asking "which
    # server am I talking to"; the machine identifiers above deliberately
    # keep their historical values. Assert both the contract value and that
    # the built server actually carries it — a hardcoded FastMCP name drifted
    # silently once before (serverInfo stayed "agentstack-mail" for a day
    # after the ORRERY rename).
    assert SERVICE_IDENTITY["display_name"] == "ORRERY Mail"

    from agentstack_mail.app import build_mcp_server

    server = build_mcp_server()
    assert server.name == SERVICE_IDENTITY["display_name"]
    assert SERVICE_IDENTITY["display_name"] in (server.instructions or "")


def test_storage_and_network_defaults_do_not_collide() -> None:
    assert ISOLATION_DEFAULTS.port != LEGACY_COLLISION_VALUES["port"]
    assert ISOLATION_DEFAULTS.database != LEGACY_COLLISION_VALUES["database"]
    assert ISOLATION_DEFAULTS.archive != LEGACY_COLLISION_VALUES["archive"]
    assert ISOLATION_DEFAULTS.signals != LEGACY_COLLISION_VALUES["signals"]
    assert ISOLATION_DEFAULTS.mcp_url == "http://127.0.0.1:18765/mcp"
    assert ISOLATION_DEFAULTS.api_url == "http://127.0.0.1:18765/api/"


def test_compatibility_surface_matches_caller_audit() -> None:
    fixture_path = Path(__file__).parents[1] / "fixtures" / "compatibility-tools-v1.json"
    fixture = json.loads(fixture_path.read_text())

    assert fixture["contract_version"] == CONTRACT_VERSION
    assert set(fixture["runtime_required"]) == RUNTIME_REQUIRED_TOOLS
    assert set(fixture["model_compatibility"]) == MODEL_COMPATIBILITY_TOOLS
    assert set(fixture["compatibility_union"]) == COMPATIBILITY_TOOLS
    assert set(fixture["local_only_not_upstream"]) == LOCAL_ONLY_TOOLS
    assert set(fixture["direct_local_published"]) == DIRECT_LOCAL_TOOLS == {"show_files"}
    assert set(fixture["peer_published"]) == PEER_TOOLS == {"send_sticker", "spawn_peer_child"}
    assert PUBLISHED_TOOLS == COMPATIBILITY_TOOLS | DIRECT_LOCAL_TOOLS | PEER_TOOLS
    assert not DIRECT_LOCAL_TOOLS & LOCAL_ONLY_TOOLS
    assert (
        set(fixture["non_compatibility_upstream"])
        == NON_COMPATIBILITY_UPSTREAM_TOOLS
    )
    assert (
        set(fixture["policy_excluded_upstream"])
        == POLICY_EXCLUDED_UPSTREAM_TOOLS
    )
    assert len(RUNTIME_REQUIRED_TOOLS) == 12
    assert len(MODEL_COMPATIBILITY_TOOLS) == 23
    # 24 at cutover, plus unretire_agent published on 2026-08-28. The two
    # historical sets keep their sizes: what grew is the post-cutover set, so
    # the record still says what the predecessor exposed.
    assert len(COMPATIBILITY_TOOLS) == 25
    assert POST_CUTOVER_PUBLISHED_TOOLS == {"unretire_agent"}
    assert not POST_CUTOVER_PUBLISHED_TOOLS & MODEL_COMPATIBILITY_TOOLS
    assert not POST_CUTOVER_PUBLISHED_TOOLS & RUNTIME_REQUIRED_TOOLS
    assert set(fixture["post_cutover_published"]) == POST_CUTOVER_PUBLISHED_TOOLS
    assert "retire_agent" in RUNTIME_REQUIRED_TOOLS - MODEL_COMPATIBILITY_TOOLS
    assert "macro_contact_handshake" in MODEL_COMPATIBILITY_TOOLS
    assert {"search_messages", "summarize_thread"} <= MODEL_COMPATIBILITY_TOOLS
    assert "create_agent_identity" not in COMPATIBILITY_TOOLS
    assert "runtime_status" not in COMPATIBILITY_TOOLS
    assert POLICY_EXCLUDED_UPSTREAM_TOOLS <= NON_COMPATIBILITY_UPSTREAM_TOOLS


def test_live_tool_fixture_is_a_complete_contract_partition() -> None:
    fixture_root = Path(__file__).parents[1] / "fixtures"
    live = json.loads((fixture_root / "live-tools-list.json").read_text())
    live_names = {tool["name"] for tool in live["tools"]}

    assert live_names == COMPATIBILITY_TOOLS | NON_COMPATIBILITY_UPSTREAM_TOOLS
    assert not COMPATIBILITY_TOOLS & NON_COMPATIBILITY_UPSTREAM_TOOLS
