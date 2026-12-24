"""S1 exercises the production submission protocol over a real tmux PTY."""

from collections import deque
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import time
from unittest.mock import Mock

import pytest

import _s1_tui
from _s1_tui import group_exited, isolated_terminal, native_program, native_sandbox, poll


pytestmark = pytest.mark.skipif(os.name != "posix", reason="S1 requires a POSIX PTY")
LIB = Path(__file__).resolve().parents[1] / "bin/lib"
RUNTIME = runpy.run_path(str(LIB / "runtime_tmux.py"))
SUBMISSION = RUNTIME["module_api"]("pane_submission")
HANDOFF = runpy.run_path(str(LIB / "runtime_tmux_consumer.py"))["_NotificationHandoff"]
NOTICE = "ORRERY Mail notification: message from FixtureSender. Please call fetch_inbox to read it."
DRAFT = "Keep this draft"

# Each row runs the notification, retry, and slash/approval scenarios with a
# real PTY editor. The same matrix probes installed native CLIs when opted in.
HARNESSES = {
    "claude": ("claude", ("--model", "sonnet")),
    "codex": ("codex", ("-c", "check_for_update_on_startup=false", "-c", 'model_provider="fixture"',
                        "-c", 'model_providers.fixture={name="Fixture",base_url="http://127.0.0.1:9/v1",'
                              'wire_api="responses",request_max_retries=0,stream_max_retries=0}')),
    "dsh": ("dsh", ()),
    "hermes": ("hermes", ("--tui",)),
    "agy": ("agy", ()),  # Antigravity
}
HARNESS_IDS = ["antigravity" if profile == "agy" else profile for profile in HARNESSES]


@pytest.fixture
def terminal():
    with isolated_terminal(native_executable("tmux")) as pane:
        yield pane


def editor_argv(terminal, profile):
    script = Path(__file__).with_name("_s1_tui.py")
    return [sys.executable, str(script), profile, str(terminal.events_file)]


def capture(terminal):
    return SUBMISSION["capture"](terminal.command, terminal.pane)


def has_output_generation(terminal):
    result = terminal.command("display-message", "-p", "-t", terminal.pane, "#{pane_output_generation}")
    result.check_returncode()
    generation = result.stdout.strip()
    assert not generation or generation.isdecimal(), result.stdout
    return bool(generation)


def composer(terminal, profile, draft=""):
    def ready():
        view = capture(terminal)
        if view and view.editor == profile and (view.draft == draft if draft else view.empty):
            return view
        return None

    return poll(ready, description=f"the {profile} composer with draft {draft!r}")


@pytest.fixture(params=HARNESSES, ids=HARNESS_IDS)
def editor(terminal, request):
    profile = request.param
    terminal.start(editor_argv(terminal, profile))
    composer(terminal, profile)
    return terminal, profile


def handoff(terminal, monkeypatch):
    runtime = terminal.root / "runtime"
    runtime.mkdir()
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(runtime))
    source = runtime / "notice.json"
    source.write_text(json.dumps({"message": {"id": 1}}), encoding="utf-8")
    info = source.stat()
    identity = f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_size}"
    return lambda: HANDOFF(source, identity, "fixture-notice")


def submit_notice(terminal, attempt, **options):
    return SUBMISSION["submit"](terminal.command, lambda: True, terminal.pane, NOTICE,
                                claim_handoff=attempt.claim, enter_handoff=attempt, **options)


def test_notification_waits_for_empty_composer_and_commits_once(editor, monkeypatch):
    terminal, profile = editor
    attempt = handoff(terminal, monkeypatch)
    reasons = []
    terminal.send(DRAFT, literal=True)
    composer(terminal, profile, DRAFT)
    assert submit_notice(terminal, attempt(), on_wait=reasons.append) == "refused"
    assert reasons == ["editor_not_empty"]
    assert not attempt().enter_attempted()
    assert terminal.events() == []
    composer(terminal, profile, DRAFT)

    terminal.send("C-u")
    composer(terminal, profile)
    assert submit_notice(terminal, attempt()) == "accepted"
    assert attempt().enter_attempted()
    assert terminal.events() == [["paste", NOTICE], ["enter", NOTICE], ["submit", NOTICE]]
    composer(terminal, profile)

    reasons.clear()
    assert submit_notice(terminal, attempt(), on_wait=reasons.append, retry_pending=True) == "unknown"
    assert reasons == ["prior_delivery_unconfirmed"]
    assert terminal.events() == [["paste", NOTICE], ["enter", NOTICE], ["submit", NOTICE]]


def test_uncertain_enter_preserves_owned_draft_without_resending(editor, monkeypatch):
    terminal, profile = editor
    attempt = handoff(terminal, monkeypatch)
    terminal.send("C-a")
    reasons = []
    assert submit_notice(terminal, attempt(), on_wait=reasons.append,
                         deadline=time.monotonic() + 1.5) == "unknown"
    assert reasons == ["enter_not_confirmed"]
    assert attempt().enter_attempted()
    composer(terminal, profile, NOTICE)

    reasons.clear()
    assert submit_notice(terminal, attempt(), on_wait=reasons.append, retry_pending=True) == "unknown"
    assert reasons == ["enter_not_confirmed"]
    assert terminal.events() == [["paste", NOTICE], ["enter", NOTICE]]
    composer(terminal, profile, NOTICE)

    terminal.send("C-a", "C-m")
    assert terminal.events() == [["paste", NOTICE], ["enter", NOTICE],
                                 ["enter", NOTICE], ["submit", NOTICE]]
    composer(terminal, profile)


@pytest.mark.parametrize("legacy_metadata", [False, True], ids=["native-metadata", "empty-generation"])
def test_slash_exit_respects_modal_and_the_selected_command(editor, legacy_metadata):
    terminal, profile = editor
    generation_available = not legacy_metadata and has_output_generation(terminal)
    version = terminal.command("display-message", "-p", "-t", terminal.pane, "#{version}")
    version.check_returncode()
    needs_tmux_38 = RUNTIME["tmux_version_at_least_38"](version.stdout) is False

    def command(*args, **kwargs):
        if legacy_metadata:
            args = tuple(arg.replace("#{pane_output_generation}", "") for arg in args)
        return terminal.command(*args, **kwargs)

    def exit_terminal():
        refused = []
        problem, interrupted = RUNTIME["submit_terminal_exit"](
            command, lambda: True, terminal.pane,
            on_refusal=lambda reason, _: refused.append(reason),
        )
        assert not interrupted
        return problem, refused

    terminal.send("C-g")
    poll(lambda: "Press enter to confirm" in terminal.screen(), description="approval modal")
    assert exit_terminal() == (
        "An approval or question is waiting for your response. Review it in the terminal, then try Exit again.",
        ["input_not_found"])
    assert terminal.events() == []
    assert "Press enter to confirm" in terminal.screen()

    terminal.send("C-g", "C-p")
    poll(lambda: "Press enter to confirm" not in terminal.screen(), description="dismissed approval")
    if not generation_available and profile not in {"agy", "dsh"}:
        expected = (RUNTIME["EXIT_NEEDS_TMUX_38"] if needs_tmux_38
                    else RUNTIME["EXIT_GENERATION_UNREADABLE"])
        assert exit_terminal() == (expected, ["completion_generation_unavailable"])
        assert terminal.events() == []
        composer(terminal, profile)
        return

    assert exit_terminal() == (RUNTIME["EXIT_COMMAND_UNCONFIRMED"], ["completion_mismatch"])
    assert terminal.events() == [["paste", "/exit"]]
    if generation_available:
        composer(terminal, profile)
    else:
        composer(terminal, profile, "/exit")
        terminal.send("C-u")  # Clear the retained draft as the operator would.
        composer(terminal, profile)

    terminal.send("C-p")
    pasted = [["paste", "/exit"], ["paste", "/exit"]]
    assert exit_terminal() == (None, [])
    assert terminal.events() == [*pasted, ["enter", "/exit"], ["submit", "/exit"]]
    composer(terminal, profile)


@pytest.mark.parametrize("marker", ["▴", "▾"], ids=["scroll-up", "scroll-down"])
def test_legacy_dsh_exit_refuses_a_scrollable_picker(terminal, marker):
    terminal.start([*editor_argv(terminal, "dsh"), " " + marker])
    composer(terminal, "dsh")

    def command(*args, **kwargs):
        args = tuple(arg.replace("#{pane_output_generation}", "") for arg in args)
        return terminal.command(*args, **kwargs)

    reasons = []
    result = RUNTIME["submit_terminal_exit"](
        command, lambda: True, terminal.pane,
        on_refusal=lambda reason, _: reasons.append(reason),
    )
    assert result == (RUNTIME["EXIT_COMMAND_UNCONFIRMED"], False)
    assert reasons == ["completion_generation_unavailable"]
    assert terminal.events() == [["paste", "/exit"]]
    view = SUBMISSION["capture"](command, terminal.pane)
    assert view.draft == view.selected_command == "/exit"
    assert not view.has_output_generation and not view.command_menu.complete


@pytest.mark.parametrize("pid_source", ["pid-file", "list-panes"])
def test_startup_timeout_reaps_the_server_and_its_pane(monkeypatch, pid_source):
    listed = []
    with pytest.raises(subprocess.TimeoutExpired), isolated_terminal(native_executable("tmux")) as terminal:
        command = terminal.command

        def timeout_after_start(*args, **kwargs):
            if args[0] == "list-panes":
                if pid_source == "pid-file":
                    return subprocess.CompletedProcess(args, 1, "", "")
                assert not terminal.pane_pid_file.exists()
                result = command(*args, **kwargs)
                result.check_returncode()
                listed.extend(int(pid) for pid in result.stdout.splitlines())
                return result
            result = command(*args, **kwargs)
            if args[0] == "new-session":
                result.check_returncode()
                poll(terminal.events_file.is_file, description="the started TUI process")
                if pid_source == "list-panes":
                    terminal.pane_pid_file.unlink()
                raise subprocess.TimeoutExpired(result.args, 3)
            return result

        monkeypatch.setattr(terminal, "command", timeout_after_start)
        terminal.start(editor_argv(terminal, "codex"))

    assert terminal.pane is None  # The startup response was lost.
    assert not terminal.root.exists()
    assert terminal.server.poll() is not None
    assert len(terminal.pane_pids) == 1
    if pid_source == "list-panes":
        assert set(listed) == terminal.pane_pids
    assert all(group_exited(pid) for pid in terminal.pane_pids)


def test_kill_server_timeout_forces_group_cleanup_and_removes_the_temp_dir(monkeypatch):
    with pytest.raises(subprocess.TimeoutExpired) as error, isolated_terminal(native_executable("tmux")) as terminal:
        terminal.start(editor_argv(terminal, "codex"))
        composer(terminal, "codex")
        command = terminal.command

        def timeout_on_kill(*args, **kwargs):
            if args[0] == "kill-server":
                assert terminal.server.poll() is None
                assert all(not group_exited(pid) for pid in terminal.pane_pids)
                raise subprocess.TimeoutExpired(args, 3)
            return command(*args, **kwargs)

        monkeypatch.setattr(terminal, "command", timeout_on_kill)

    assert error.value.cmd == ("kill-server",)
    assert terminal.server.returncode == -signal.SIGKILL
    assert all(group_exited(pid) for pid in terminal.pane_pids)
    assert not terminal.root.exists()


def test_exited_pane_group_stays_owned_until_cleanup():
    with isolated_terminal(native_executable("tmux")) as terminal:
        terminal.start(["/bin/sh", "-c", "read -r line"])
        terminal.command("set-option", "-w", "-t", terminal.pane, "remain-on-exit", "on").check_returncode()
        terminal.send("C-m")

        def pane_exited():
            result = terminal.command("display-message", "-p", "-t", terminal.pane, "#{pane_dead}")
            result.check_returncode()
            return result.stdout.strip() == "1"

        poll(pane_exited, description="the shell to exit normally")
        pid, = terminal.pane_pids
        assert not group_exited(pid)

    assert group_exited(pid)


def test_cleanup_does_not_sigkill_a_group_from_saved_numbers(monkeypatch, tmp_path):
    terminal = _s1_tui.Terminal("fixture-tmux", tmp_path)
    terminal.server = Mock()
    terminal.command = Mock(return_value=subprocess.CompletedProcess([], 1, "", ""))
    terminal.pane_lifetime = terminal.pane_lifetime_file.open("xb")
    terminal.pane_pids.add(1234)
    terminal.pane_pid_file.write_text("5678\n", encoding="ascii")
    monkeypatch.setattr(_s1_tui, "group_exited", lambda pid: True)
    killpg = Mock()
    monkeypatch.setattr(os, "killpg", killpg)

    terminal.close()

    assert terminal.pane_lifetime.closed
    assert terminal.pane_pids == {1234, 5678}
    killpg.assert_not_called()


def native_path(path):
    """Resolve each path component without probing a managed installation."""
    path = path.absolute()
    resolved = Path(path.anchor)
    remaining = deque(path.parts[1:])
    links = 0
    while remaining:
        part = remaining.popleft()
        if part == ".agentstack":
            raise PermissionError("managed stack executable is outside the probe boundary")
        if part == "..":
            resolved = resolved.parent
            continue
        candidate = resolved / part
        if candidate.is_symlink():
            links += 1
            if links > 40:
                return None
            target = candidate.readlink()
            if target.is_absolute():
                resolved = Path(target.anchor)
                remaining.extendleft(reversed(target.parts[1:]))
            else:
                remaining.extendleft(reversed(target.parts))
        else:
            resolved = candidate
    return resolved


def native_executable(program):
    for directory in os.get_exec_path():
        try:
            source = native_path(Path(directory) / program)
        except PermissionError:
            continue
        if source and source.is_file() and os.access(source, os.X_OK):
            return source
    pytest.skip(f"{program} has no eligible executable outside the managed stack")


@pytest.mark.parametrize("path_kind", ["direct", "file-link", "directory-link"])
def test_native_lookup_skips_managed_paths_before_probing_them(monkeypatch, path_kind):
    fixture = Path("/fixture")
    managed = fixture / ".agentstack" / "bin"
    shim = fixture / "shim"
    links = {
        "direct": {},
        "file-link": {shim / "fixture-cli": managed / "fixture-cli"},
        "directory-link": {shim: Path(".agentstack/bin")},
    }[path_kind]
    standalone = fixture / "standalone"
    executable = standalone / "fixture-cli"
    candidate_dir = managed if path_kind == "direct" else shim

    def check_symlink(path):
        assert ".agentstack" not in path.parts
        return path in links

    def check_file(path):
        assert ".agentstack" not in path.parts
        return path == executable

    monkeypatch.setattr(Path, "is_symlink", check_symlink)
    monkeypatch.setattr(Path, "readlink", lambda path: links[path])
    monkeypatch.setattr(Path, "is_file", check_file)
    monkeypatch.setattr(os, "access", lambda path, mode: path == executable and mode == os.X_OK)
    monkeypatch.setenv("PATH", str(candidate_dir))
    with pytest.raises(pytest.skip.Exception, match="no eligible executable"):
        native_executable("fixture-cli")
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (candidate_dir, standalone))))
    assert native_executable("fixture-cli") == executable


@pytest.mark.parametrize("profile", HARNESSES, ids=HARNESS_IDS)
@pytest.mark.skipif(sys.platform != "linux", reason="native probes require Linux namespaces")
def test_native_cli_offline(terminal, profile, monkeypatch):
    program, arguments = HARNESSES[profile]
    if os.environ.get("ORRERY_S1_NATIVE") != "1":
        pytest.skip("set ORRERY_S1_NATIVE=1 for isolated installed CLIs")
    source = native_executable(program)
    if not source.is_relative_to("/usr"):
        with source.open("rb") as binary:
            if binary.read(2) == b"#!":
                pytest.skip(f"{program} launcher needs its installation tree inside the sandbox")
    bubblewrap = native_executable("bwrap")
    sandbox = native_sandbox(str(bubblewrap), terminal.root)
    result = subprocess.run([*sandbox, "--", "/usr/bin/true"], env=terminal.env,
                            capture_output=True, text=True, timeout=5)
    if result.returncode:
        pytest.skip(f"sandbox setup failed: {result.stderr.strip()}")

    def start_native(pane):
        sandbox = native_sandbox(str(bubblewrap), pane.root)
        if profile == "claude":
            (pane.home / ".claude.json").write_text(json.dumps({
                "hasCompletedOnboarding": True,
                "projects": {"/workspace": {"hasTrustDialogAccepted": True}},
            }), encoding="utf-8")
            sandbox.extend(["--setenv", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1",
                            "--setenv", "ANTHROPIC_BASE_URL", "http://127.0.0.1:9",
                            "--setenv", "ANTHROPIC_AUTH_TOKEN", "s1-fixture"])
        pane.start(native_program(sandbox, source, program, arguments))

        def startup():
            screen = pane.screen()
            if "Select login method:" in screen or "Sign in with ChatGPT" in screen:
                return "sign-in"
            view = capture(pane)
            return "composer" if view and view.editor == profile and view.empty else None

        try:
            return poll(startup, timeout=8, description=f"the {profile} startup screen")
        except AssertionError as exc:
            pytest.fail(f"{exc}\n{pane.screen()}")

    if start_native(terminal) == "sign-in":
        sign_in = terminal.screen()
        problem, interrupted = RUNTIME["submit_terminal_exit"](terminal.command, lambda: True, terminal.pane)
        assert problem == RUNTIME["EXIT_INPUT_UNCONFIRMED"] and not interrupted
        assert terminal.screen() == sign_in
        pytest.skip(f"{program} opened a sign-in screen and refused terminal submission")

    attempt = handoff(terminal, monkeypatch)
    terminal.send(DRAFT, literal=True)
    composer(terminal, profile, DRAFT)
    assert submit_notice(terminal, attempt()) == "refused"
    composer(terminal, profile, DRAFT)

    terminal.send(*("BSpace",) * len(DRAFT))
    composer(terminal, profile)
    trace = []
    reasons = []

    def record(stage, result):
        trace.append((stage, result))

    assert submit_notice(terminal, attempt(), on_trace=record, on_wait=reasons.append) == "accepted", (
        trace, reasons, terminal.screen()
    )
    composer(terminal, profile)
    assert attempt().enter_attempted()
    assert submit_notice(terminal, attempt(), retry_pending=True, on_trace=record) == "unknown"
    assert [result for stage, result in trace if stage == "submit"] == ["C-m:attempted", "C-m:sent"]
    composer(terminal, profile)
    assert terminal.screen().count(NOTICE) == 1

    # The notification can leave provider retries running. Exercise /exit in
    # a fresh composer so the result depends on the actual slash picker.
    with isolated_terminal(native_executable("tmux")) as slash:
        assert start_native(slash) == "composer"
        slash.command("set-option", "-w", "-t", slash.pane, "remain-on-exit", "on").check_returncode()
        generation_available = has_output_generation(slash)
        refused = []
        result = RUNTIME["submit_terminal_exit"](slash.command, lambda: True, slash.pane,
                                                 on_refusal=lambda reason, _: refused.append(reason))
        if not generation_available and refused == ["completion_generation_unavailable"]:
            version = slash.command("display-message", "-p", "-t", slash.pane, "#{version}")
            version.check_returncode()
            needs_tmux_38 = RUNTIME["tmux_version_at_least_38"](version.stdout) is False
            refusal = ("EXIT_COMMAND_UNCONFIRMED" if profile in {"agy", "dsh"}
                       else "EXIT_NEEDS_TMUX_38" if needs_tmux_38
                       else "EXIT_GENERATION_UNREADABLE")
            assert result == (RUNTIME[refusal], False)
            pane_state = slash.command("display-message", "-p", "-t", slash.pane, "#{pane_dead}")
            pane_state.check_returncode()
            assert pane_state.stdout.strip() == "0"
            return
        assert result == (None, False), (result, refused, slash.screen())

        def interpreter_exited():
            exit_state = slash.command("display-message", "-p", "-t", slash.pane,
                                       "#{pane_dead} #{pane_dead_status}")
            exit_state.check_returncode()
            return exit_state.stdout.strip().split() if exit_state.stdout.startswith("1 ") else None

        # A CLI may keep the PTY open briefly while closing its background workers.
        try:
            exit_status = poll(interpreter_exited, timeout=15, description=f"{profile} to exit")
        except AssertionError as exc:
            pytest.fail(f"{exc}\n{slash.screen()}")
        assert exit_status == ["1", "0"]
