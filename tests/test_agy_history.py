"""Antigravity Reader receipts and phone projection on private fixtures."""
import json
from pathlib import Path
import time

import pytest

from dashboard import agy_history, mobile_history


SID = "12345678-1234-4321-8421-123456789abc"
OTHER_SID = "12345678-1234-4321-8421-123456789abd"
NAME = "FixtureAgent"
REGISTRATION = dict(agent_id=5, project_key="fixture", program="antigravity")


def _conversation(home, workspace, sid):
    transcript = (Path(home) / ".gemini/antigravity-cli/brain" / sid
                  / ".system_generated/logs/transcript.jsonl")
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text("{}\n")
    return transcript, dict(conversationId=sid, transcriptPath=str(transcript),
                            workspacePaths=[str(workspace)])


@pytest.fixture
def launch(tmp_path):
    root = tmp_path.resolve()
    runtime, home, workspace = (root / key for key in ("runtime", "home", "work"))
    generation = dict(session_id="$3", created=int(time.time()) - 1, tmux_pid=42)
    proof = "|".join([NAME, *(str(generation[key]) for key in ("session_id", "created", "tmux_pid"))])
    nonce = agy_history.prepare(runtime, home, NAME, 5, "fixture", workspace, proof)
    transcript = home / ".gemini/antigravity-cli/brain" / SID / ".system_generated/logs/transcript.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("{}\n")
    payload = dict(conversationId=SID, transcriptPath=str(transcript), workspacePaths=[str(workspace)])
    return runtime, generation, proof, nonce, transcript, payload


def test_exact_receipt_binds_id_path_and_registration(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_binding"] == "unbound"
    agy_history.record(runtime, NAME, nonce, payload)
    bound = agy_history.binding(runtime, NAME, REGISTRATION, generation)
    assert (bound["history_binding"], bound["history_session_id"], bound["transcript_path"]) == (
        "bound", SID, str(transcript))
    assert bound["history_workspace"] == payload["workspacePaths"][0]
    agy_history.record(runtime, NAME, nonce, payload)
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation) == bound
    assert agy_history.binding(runtime, NAME, dict(REGISTRATION, agent_id=6), generation)["transcript_path"] is None
    assert agy_history.binding(runtime, NAME, REGISTRATION, dict(generation, tmux_pid=13))["history_binding"] == "stale"


def test_accepts_the_full_transcript_path_issued_by_agy(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    full = transcript.with_name("transcript_full.jsonl")
    transcript.rename(full)
    agy_history.record(runtime, NAME, nonce, dict(payload, transcriptPath=str(full)))
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["transcript_path"] == str(full)


def test_direct_permission_resume_uses_the_bound_workspace(launch):
    runtime, generation, _, nonce, _, payload = launch
    workspace = Path(payload["workspacePaths"][0])
    workspace.mkdir()
    agy_history.record(runtime, NAME, nonce, payload)
    assert agy_history.resume_workspace(runtime, NAME, REGISTRATION, SID, session=generation) == workspace
    with pytest.raises(ValueError, match="workspace and conversation"):
        agy_history.resume_workspace(runtime, NAME, REGISTRATION, OTHER_SID, session=generation)
    with pytest.raises(ValueError, match="workspace and conversation"):
        agy_history.resume_workspace(runtime, NAME, REGISTRATION, SID, session={**generation, "created": 1})


def test_old_or_unrelated_callbacks_never_select_a_transcript(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    agy_history.record(runtime, NAME, "wrong", payload)
    agy_history.record(runtime, NAME, nonce, dict(payload, workspacePaths=[]))
    with pytest.raises(ValueError, match="unexpected transcript"):
        agy_history.record(runtime, NAME, nonce, dict(payload, conversationId=OTHER_SID))
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["transcript_path"] is None
    agy_history.record(runtime, NAME, nonce, payload)
    agy_history.record(runtime, NAME, nonce, dict(payload, conversationId=OTHER_SID,
                        transcriptPath=str(transcript).replace(SID, OTHER_SID)))
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_binding_reason_code"] == "session_conflict"


def test_authoritative_status_switches_between_top_level_conversations(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    home = transcript.parents[6]
    workspace = Path(payload["workspacePaths"][0])
    workspace.mkdir()
    other, other_payload = _conversation(home, workspace, OTHER_SID)
    assert agy_history.record(runtime, NAME, nonce, payload, authoritative=True) is True
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_session_id"] == SID
    assert agy_history.record(runtime, NAME, nonce, other_payload, authoritative=True) is True
    bound = agy_history.binding(runtime, NAME, REGISTRATION, generation)
    assert (bound["history_binding"], bound["history_session_id"], bound["transcript_path"]) == (
        "bound", OTHER_SID, str(other))
    assert agy_history.resume_workspace(runtime, NAME, REGISTRATION, OTHER_SID, session=generation) == workspace
    with pytest.raises(ValueError, match="workspace and conversation"):
        agy_history.resume_workspace(runtime, NAME, REGISTRATION, SID, session=generation)
    assert agy_history.record(runtime, NAME, nonce, payload, authoritative=True) is True
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_session_id"] == SID
    assert agy_history.resume_workspace(runtime, NAME, REGISTRATION, SID, session=generation) == workspace
    with pytest.raises(ValueError, match="workspace and conversation"):
        agy_history.resume_workspace(runtime, NAME, REGISTRATION, OTHER_SID, session=generation)
    index = agy_history._index(runtime, NAME)
    assert agy_history._read(agy_history._receipt(index, agy_history._read(index)))["source"] == "status"


def test_hook_after_status_cannot_replace_or_poison_the_top_level_binding(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    home = transcript.parents[6]
    workspace = Path(payload["workspacePaths"][0])
    _, other_payload = _conversation(home, workspace, OTHER_SID)
    assert agy_history.record(runtime, NAME, nonce, payload, authoritative=True) is True
    assert agy_history.record(runtime, NAME, nonce, other_payload) is False
    assert agy_history.record(runtime, NAME, nonce, other_payload) is False
    bound = agy_history.binding(runtime, NAME, REGISTRATION, generation)
    assert (bound["history_binding"], bound["history_session_id"]) == ("bound", SID)
    assert agy_history.record(runtime, NAME, nonce, other_payload, authoritative=True) is True
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_session_id"] == OTHER_SID
    assert agy_history.record(runtime, NAME, nonce, payload) is False
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_session_id"] == OTHER_SID


def test_hook_before_status_on_a_top_level_switch_is_ignored_then_status_wins(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    home = transcript.parents[6]
    workspace = Path(payload["workspacePaths"][0])
    _, other_payload = _conversation(home, workspace, OTHER_SID)
    assert agy_history.record(runtime, NAME, nonce, payload, authoritative=True) is True
    assert agy_history.record(runtime, NAME, nonce, other_payload) is False
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_session_id"] == SID
    assert agy_history.record(runtime, NAME, nonce, other_payload, authoritative=True) is True
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_session_id"] == OTHER_SID


def test_pre_status_hook_conflict_is_recovered_by_authoritative_status(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    home = transcript.parents[6]
    workspace = Path(payload["workspacePaths"][0])
    _, other_payload = _conversation(home, workspace, OTHER_SID)
    agy_history.record(runtime, NAME, nonce, payload)
    agy_history.record(runtime, NAME, nonce, other_payload)
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_binding_reason_code"] == "session_conflict"
    assert agy_history.record(runtime, NAME, nonce, other_payload, authoritative=True) is True
    bound = agy_history.binding(runtime, NAME, REGISTRATION, generation)
    assert (bound["history_binding"], bound["history_session_id"]) == ("bound", OTHER_SID)


def test_legacy_receipt_without_source_stays_bound_and_status_upgrades_it(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    agy_history.record(runtime, NAME, nonce, payload)
    index = agy_history._index(runtime, NAME)
    path = agy_history._receipt(index, agy_history._read(index))
    receipt = agy_history._read(path)
    receipt.pop("source", None)
    agy_history._atomic_json(path, receipt)
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_session_id"] == SID
    assert agy_history.record(runtime, NAME, nonce, payload, authoritative=True) is True
    assert agy_history._read(path)["source"] == "status"


def test_status_keeps_received_at_for_an_unchanged_binding(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    assert agy_history.record(runtime, NAME, nonce, payload, authoritative=True) is True
    index = agy_history._index(runtime, NAME)
    path = agy_history._receipt(index, agy_history._read(index))
    first = agy_history._read(path)
    time.sleep(0.01)
    assert agy_history.record(runtime, NAME, nonce, payload, authoritative=True) is True
    assert agy_history._read(path) == first


def test_status_does_not_bind_an_empty_transcript(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    transcript.write_text("")
    assert agy_history.record(runtime, NAME, nonce, payload, authoritative=True) is False
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_binding"] == "unbound"
    transcript.write_text("{}\n")
    assert agy_history.record(runtime, NAME, nonce, payload, authoritative=True) is True
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_session_id"] == SID


def test_status_resolves_an_omitted_transcript_from_the_official_files(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    home = transcript.parents[6]
    full = transcript.with_name("transcript_full.jsonl")
    full.write_text("{}\n")
    assert agy_history._resolve_status_transcript(home, SID, None) == full
    assert agy_history._resolve_status_transcript(home, SID, "") == full
    assert agy_history._resolve_status_transcript(home, SID, str(transcript)) == transcript
    full.unlink()
    assert agy_history._resolve_status_transcript(home, SID, None) == transcript
    transcript.write_text("")
    assert agy_history._resolve_status_transcript(home, SID, None) is None
    assert agy_history._resolve_status_transcript(home, OTHER_SID, None) is None


def test_status_resolves_agy_1_5_21_sibling_antigravity_transcript_path_and_rejects_foreign(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    home = transcript.parents[6]
    workspace = Path(payload["workspacePaths"][0])
    _, other_payload = _conversation(home, workspace, OTHER_SID)
    agy_history.record(runtime, NAME, nonce, payload)
    agy_history.record(runtime, NAME, nonce, other_payload)
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_binding_reason_code"] == "session_conflict"

    full = transcript.with_name("transcript_full.jsonl")
    full.write_text("{}\n")
    sibling = home / ".gemini/antigravity/brain" / SID / ".system_generated/logs/transcript.jsonl"
    assert agy_history._resolve_status_transcript(home, SID, str(sibling)) == full
    assert agy_history.record(runtime, NAME, nonce, dict(payload, transcriptPath=str(sibling)),
                              authoritative=True) is True
    bound = agy_history.binding(runtime, NAME, REGISTRATION, generation)
    assert (bound["history_binding"], bound["history_session_id"], bound["transcript_path"]) == (
        "bound", SID, str(full))

    wrong_sid = home / ".gemini/antigravity/brain" / OTHER_SID / ".system_generated/logs/transcript.jsonl"
    with pytest.raises(ValueError, match="unexpected transcript path"):
        agy_history._resolve_status_transcript(home, SID, str(wrong_sid))
    with pytest.raises(ValueError, match="unexpected transcript path"):
        agy_history._resolve_status_transcript(home, SID, "/etc/passwd")
    with pytest.raises(ValueError, match="unexpected transcript path"):
        agy_history._resolve_status_transcript(
            home, SID, str(sibling.with_name("other.jsonl")))


def test_status_can_bind_an_omitted_transcript_and_recover_a_hook_conflict(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    home = transcript.parents[6]
    workspace = Path(payload["workspacePaths"][0])
    _, other_payload = _conversation(home, workspace, OTHER_SID)
    agy_history.record(runtime, NAME, nonce, payload)
    agy_history.record(runtime, NAME, nonce, other_payload)
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_binding_reason_code"] == "session_conflict"
    omitted = dict(payload)
    omitted.pop("transcriptPath")
    assert agy_history.record(runtime, NAME, nonce, omitted, authoritative=True) is True
    bound = agy_history.binding(runtime, NAME, REGISTRATION, generation)
    assert (bound["history_binding"], bound["history_session_id"], bound["transcript_path"]) == (
        "bound", SID, str(transcript))


def test_hook_with_a_parent_conversation_is_ignored(launch):
    runtime, generation, _, nonce, transcript, payload = launch
    home = transcript.parents[6]
    workspace = Path(payload["workspacePaths"][0])
    _, other_payload = _conversation(home, workspace, OTHER_SID)
    subagent = dict(other_payload, parentConversationId="parent-conversation")
    index = agy_history._index(runtime, NAME)
    path = agy_history._receipt(index, agy_history._read(index))
    assert agy_history.record(runtime, NAME, nonce, subagent) is False
    assert not path.exists()
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_binding"] == "unbound"
    agy_history.record(runtime, NAME, nonce, payload)
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_session_id"] == SID
    assert agy_history.record(runtime, NAME, nonce, subagent) is False
    bound = agy_history.binding(runtime, NAME, REGISTRATION, generation)
    assert (bound["history_binding"], bound["history_session_id"]) == ("bound", SID)


def test_new_launch_invalidates_the_old_receipt(launch):
    runtime, generation, proof, nonce, transcript, payload = launch
    agy_history.record(runtime, NAME, nonce, payload)
    home = transcript.parents[6]
    fresh = agy_history.prepare(runtime, home, NAME, 5, "fixture", payload["workspacePaths"][0], proof)
    assert fresh != nonce
    agy_history.record(runtime, NAME, nonce, payload)
    result = agy_history.binding(runtime, NAME, REGISTRATION, generation)
    assert result["history_binding"] == "unbound" and result["transcript_path"] is None


def test_resume_binds_before_first_invocation_and_native_conflicts_invalidate_it(launch):
    runtime, generation, prior_tmux, old_nonce, transcript, payload = launch
    agy_history.record(runtime, NAME, old_nonce, payload)
    previous = agy_history.binding(runtime, NAME, REGISTRATION, generation)
    resumed = {**generation, "session_id": "$4"}
    nonce = agy_history.prepare(runtime, transcript.parents[6], NAME, 5, "fixture",
                                payload["workspacePaths"][0], prior_tmux.replace("|$3|", "|$4|"))
    with pytest.raises(ValueError, match="saved conversation"):
        agy_history.confirm_resume(runtime, NAME, old_nonce, SID, previous)
    with pytest.raises(ValueError, match="saved conversation"):
        agy_history.confirm_resume(runtime, NAME, nonce, OTHER_SID, previous)
    assert agy_history.binding(runtime, NAME, REGISTRATION, resumed)["history_binding"] == "unbound"
    agy_history.confirm_resume(runtime, NAME, nonce, SID, previous)
    assert agy_history.binding(runtime, NAME, REGISTRATION, generation)["history_binding"] == "stale"
    assert agy_history.binding(runtime, NAME, REGISTRATION, resumed)["history_session_id"] == SID
    agy_history.record(runtime, NAME, nonce, dict(payload, conversationId=OTHER_SID,
                        transcriptPath=str(transcript).replace(SID, OTHER_SID)))
    assert agy_history.binding(runtime, NAME, REGISTRATION, resumed)["history_binding_reason_code"] == "session_conflict"


def test_first_task_is_exact_and_consumed_once_for_the_bound_invocation(launch):
    runtime, _, _, nonce, _, payload = launch
    folder = runtime / "agy-first-task-fixture"
    folder.mkdir(mode=0o700)
    task = "First line.\n\n次の行も最初の依頼です。\n"
    original = folder / "payload"
    original.write_text(task, encoding="utf-8")
    original.chmod(0o600)
    trigger = "Begin the ORRERY task fixture"
    environment = {"AGENTSTACK_AGY_FIRST_TASK_TRIGGER": trigger, "AGENTSTACK_AGY_FIRST_TASK_DIR": str(folder)}
    event = dict(payload, invocationNum=0, lastUserInput=trigger)
    assert agy_history.first_task(runtime, NAME, nonce, dict(event, lastUserInput="other"), environment) is None
    assert agy_history.first_task(runtime, NAME, nonce, dict(event, invocationNum=1), environment) is None
    with pytest.raises(ValueError, match="does not match this launch"):
        agy_history.first_task(runtime, NAME, "stale", event, environment)
    assert original.is_file()
    output, receipt = agy_history.first_task(runtime, NAME, nonce, event, environment)
    assert output == {"injectSteps": [{"userMessage": task}]}
    assert receipt == folder / "acknowledged"
    assert agy_history.first_task(runtime, NAME, nonce, event, environment) is None


def test_dashboard_binding_rejects_a_symlink_and_protected_mode(monkeypatch, launch):
    from dashboard import server
    runtime, generation, _, nonce, transcript, payload = launch
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "_resume_registration", lambda name, programs: REGISTRATION if
                       name == NAME and "antigravity" in programs else None)
    row = dict(program="antigravity", name=NAME, running=True)
    agy_history.record(runtime, NAME, nonce, payload)
    def binding():
        return server._history_binding_fields(row, now=0, session_state=generation)
    assert binding()["history_binding"] == "bound"
    transcript.rename(transcript.with_name("moved.jsonl"))
    transcript.symlink_to("moved.jsonl")
    assert binding()["transcript_path"] is None
    monkeypatch.setattr(server, "FRESH_MODE", True)
    assert binding()["history_binding_reason_code"] == "protected_history_required"


def test_provider_setup_preserves_user_groups(tmp_path):
    hooks = tmp_path.resolve() / "hooks.json"
    custom = {"personal": {"Stop": [{"type": "command", "command": "echo personal"}]}}
    hooks.write_text(json.dumps(custom))
    agy_history.configure(hooks, "install")
    updated = json.loads(hooks.read_text())
    assert updated["personal"] == custom["personal"]
    assert set(updated["orrery-reader"]) == {"SessionStart", "PreInvocation"}
    saved = hooks.stat().st_mtime_ns
    agy_history.configure(hooks, "install")
    assert hooks.stat().st_mtime_ns == saved
    agy_history.configure(hooks, "uninstall")
    assert json.loads(hooks.read_text()) == custom
    hooks.write_text(json.dumps(dict(custom, **{"orrery-reader": {"enabled": False}})))
    original = hooks.read_bytes()
    with pytest.raises(ValueError, match="differs from the managed group"):
        agy_history.configure(hooks, "install")
    assert hooks.read_bytes() == original


def test_phone_keeps_provider_result_and_compact_label_without_payload(monkeypatch):
    client = mobile_history.HistoryClient(1)
    monkeypatch.setattr(client, "_get", lambda url: (200, {
        "ok": True, "provider": "antigravity", "mode": "cursor",
        "events": [
            dict(id="1", kind="tool_result", role="assistant", text="HIDDEN", references=[{"label": "HIDDEN"}]),
            dict(id="2", kind="system", role="system", text="Context compacted", system_detail="HIDDEN"),
        ],
    }))
    page = client.page(NAME)
    assert page["provider"] == "antigravity"
    assert [(row["kind"], row["text"]) for row in page["events"]] == [
        ("tool", "Tool result"), ("tool", "Context compacted")]
    assert "HIDDEN" not in json.dumps(page)
