"""Deployment and client policy boundaries for the shared pane parser."""

import __future__
import ast
from dataclasses import replace
import inspect
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
from textwrap import dedent
from types import SimpleNamespace

import pytest

from _installed_client_payload import copy_client_library


LIB = Path(__file__).resolve().parents[1] / "bin/lib"
submission = runpy.run_path(str(LIB / "pane_submission.py"))
core = submission["_core"]
RULE = "─" * 60
SPINNER = "⣷  Running command... 4s"


@pytest.mark.parametrize("footer", [
    "Press up to edit queued messages     auto · Gemini Helium · low",
    "Press up to edit queued messages     plan · Another Model · high",
    "Press up to edit queued messages     Gemini 3.1 Pro · low",
    "accept-edits · Another Model · medium",
])
def test_agy_queue_footer_preserves_the_editor(footer):
    lines = [SPINNER, "▸ earlier (alt+m to send immediately)", RULE, "> ", RULE, footer]
    meta = "/tmp/test.sock\t100\t%1\t200\t3\t0\t2\t1\tagy"
    view = submission["frame"](meta, lines, "%1")
    assert view.editor == "agy" and view.empty


@pytest.mark.parametrize("footer, running", [
    ("  Press up to edit queued messages     accept-edits · Gemini Helium · low", True),
    # tmux returns the tabs that agy draws at some widths, such as 80 columns.
    ("  Press up to edit queued messages\t\taccept-edits · Gemini Helium · low", True),
    ("? for shortcuts                        accept-edits · Gemini Helium · low", False),
])
def test_agy_turn_goes_on_behind_several_queued_messages(footer, running):
    # Each waiting message pushes the spinner one row further from the editor.
    lines = [SPINNER, "▸ first", "▸ second", "▸ third (alt+m to send immediately)", RULE, "> ", RULE, footer]
    meta = "/tmp/test.sock\t100\t%1\t200\t5\t0\t2\t1\tagy"
    view = submission["frame"](meta, lines, "%1")
    assert view.editor == "agy" and view.empty and view.running is running


def test_codex_astra_startup_stars_are_not_a_draft():
    hint = "\x1b[2m\x1b[38;2;218;218;218mAsk Codex to do anything\x1b[0m"
    dot = "\x1b[38;2;103;103;103m⠁"

    def frame(prompt, below=dot, column=2, status="  GPT-6-Astra default · ~/work"):
        lines = ["  ⢀   ⠐", prompt, below, status, "  ← for agents · ? for shortcuts"]
        return submission["frame"](f"/tmp/test.sock\t100\t%1\t200\t1\t0\t{column}\t1\tcodex", lines, "%1")

    for prompt in (f"›{dot}{hint}  {dot}", f"› {hint}", f"» {hint} ⡀"):
        assert frame(prompt).empty
    prompt = f"› {hint} ⠁"
    assert not frame(prompt, column=3).empty
    assert not frame(prompt, below="  user draft").empty
    assert not frame(prompt, status="  user draft").empty
    assert frame(prompt, status="").empty
    assert not frame(prompt.replace("\x1b[2m", "")).empty
    assert not frame(prompt + " draft").empty
    assert not frame("› ⠁").empty
    assert not frame(prompt + " ✦").empty
    assert not frame(prompt, below="  ⠿").empty
    assert not frame("› Ask Codex to do anything ⠁").empty
    assert not frame("› \x1b[38;2;218;218;218mAsk Codex to do anything ⠁").empty
    assert not frame("› \x1b[2mAsk Codex to do\x1b[0m").empty
    assert not frame("› short draft", below="  wrapped").empty


@pytest.mark.parametrize("draft", ["Ask Codex to do", "\x1b[38;2;218;218;218mAsk Codex to do\x1b[0m"])
def test_narrow_codex_draft_stays_blocked(draft):
    rows = [" ⠁", f"› {draft}", "  ⠂", "  ? for shortcuts"]
    meta = "/tmp/test.sock\t100\t%1\t200\t1\t0\t2\t1\tcodex\t0\t18\t4\t10:100:%1:200:1:2:18:4:0:0:0"
    frame = submission["frame"](meta, rows, "%1")
    assert not frame.empty


@pytest.mark.parametrize("filename", ["pane_submission.py", "pane_submission_core.py"])
def test_watcher_can_load_pane_helpers_on_python39(filename):
    # macOS launchd can select system python3. Its grammar accepts str | None
    # as an expression but evaluating it at import time raises TypeError.
    tree = ast.parse((LIB / filename).read_text(encoding="utf-8"), feature_version=(3, 9))
    code = compile(tree, filename, "exec", dont_inherit=True)
    assert code.co_flags & __future__.annotations.compiler_flag


@pytest.mark.parametrize("editor", ["claude", "codex", "agy", "dsh", "hermes"])
def test_model_refresh_confirms_only_the_matching_picker(editor):
    before = SimpleNamespace(identity=1, editor=editor, slash_view=None)
    after = SimpleNamespace(identity=1, slash_view=(editor, "/model"))
    assert core.accepted_after_enter(before, after, "/model --refresh")
    assert not core.accepted_after_enter(before, after, "/models --refresh")
    assert not core.accepted_after_enter(before, after, "/model\nother")


@pytest.mark.parametrize("case", [
    "matched", "wrong", "unmarked", "unstyled", "title-selected", "wrapped", "answer", "gap", "duplicate",
    "misaligned", "short-name", "plugin-selected", "app-selected", "wrapped-aligned", "answer-aligned",
])
def test_codex_skill_titles_below_the_highlight(case):
    # Codex at 80 columns, with the terminal's RGB selection and a shared [Skill] column.
    def option(name, selected=False, tag="Skill"):
        marker = "\x1b[48;2;99;168;248m› " if selected else "  "
        return f"{marker}{name:<21}\x1b[0m[{tag}] Example"

    top = option("other" if case == "wrong" else "mod", case not in ("unmarked", "title-selected"))
    if case == "unstyled":
        top = top.replace("\x1b[48;2;99;168;248m", "")
    if case == "short-name":
        top = option("mo", True)
    if case in ("plugin-selected", "app-selected"):
        top = option("mod", True, "Plugin" if case == "plugin-selected" else "App")
    middle = {
        "wrapped": "        A wrapped description  [Skill] Example",
        "answer": "An answer with [Skill] in it",
        "wrapped-aligned": option("    wrapped text"),
        "answer-aligned": f"{'An answer':<23}[Skill] Example",
        "misaligned": "  Example Report  [Skill] Example",
        "gap": "",
        "duplicate": option("mod"),
    }.get(case, option("Example Report", case == "title-selected"))
    rows = [top, middle, option("C++ Helper"), option("Notes & Tasks"), option("PDF: Merge"),
            option("Report (weekly)"), option("A/B"), option("Example", tag="Plugin"), option("Viewer", tag="App"),
            option("Cloud", tag="Cloud skill"), option("Remote", tag="Example Provider"),
            "", "  enter insert · esc close", "", "› $mod",
            "", "  GPT-6 low · fixture"]
    meta = f"/tmp/fixture.sock\t100\t%1\t200\t{rows.index('› $mod')}\t0\t6\t1\tcodex"
    frame = submission["frame"](meta, rows, "%1")
    assert submission["picker_key"](frame, "$mod") == ("C-m" if case == "matched" else None)
    assert not submission["ready"](frame, "$mod")


@pytest.mark.parametrize("draft, options, allowed", [
    ("/log", ["/login", "/log"], True),
    ("/log", ["/log", "/logout"], True),
    ("/log", ["/login", "/logout"], False),
    ("/login", ["/login", "/log"], False),
    ("/logout", ["/logout", "/log"], False),
    ("/log", ["/log", "/login", "/logout"], True),
    ("/log", ["/log", "/log"], False),
    ("/log", ["/log", "wrapped description"], False),
])
def test_hermes_lower_menu_enter_submits_only_current_draft(draft, options, allowed):
    rows = [" ☤ model-one │ 0/200K pinned │ [░░░░░░░░░░] 0% │ 18s │ ⏱ 1s", RULE,
            "❯ " + draft, RULE, *[f"\x1b[48;5;234m {name}  Example\x1b[0m" for name in options]]
    meta = f"/tmp/fixture.sock\t100\t%1\t200\t2\t0\t{2+len(draft)}\t1\tpython3.14"
    frame = submission["frame"](meta, rows, "%1")
    assert frame.editor == "hermes" and frame.selected and frame.selected_command is None
    assert submission["picker_key"](frame, "/log") is None
    assert submission["ready"](frame, "/log") is allowed
    assert not submission["ready"](frame, "/login")
    assert not submission["ready"](frame, "/logout")
    if allowed:
        assert submission["completion_problem"](frame, "/log") is None
        assert not frame.codex_queue_hint
        guarded = replace(frame, key_state="17:100:%1:200:2:6:60:9:0:0:0")
        args = submission["observed_key_command"]("%1", guarded, "C-m", picker_before=guarded, picker_text="/log")
        assert args[0] == "if-shell" and args[5] == "send-keys -t %1 C-m"
        assert submission["observed_key_command"]("%1", frame, "C-m", picker_before=frame, picker_text="/log") is None
        for flag in ("waiting", "scrolled", "draft_continues"):
            assert not submission["ready"](replace(frame, **{flag: True}), "/log")
        assert not submission["ready"](replace(frame, command_ends_at_cursor=False), "/log")


def isolated(directory, script):
    subprocess.run([sys.executable, "-I", "-S", "-B", "-c", dedent(script)],
                   cwd=directory, check=True, timeout=15)


def test_standalone_core_uses_only_stdlib_and_defers_fcntl(tmp_path):
    shutil.copy2(LIB / "pane_submission_core.py", tmp_path)
    isolated(tmp_path, """
        import ast, runpy, sys
        from pathlib import Path

        path = Path("pane_submission_core.py")
        # Since Python 3.14, pathlib itself loads fcntl where it exists.
        sys.modules.pop("fcntl", None)
        api = runpy.run_path(str(path))
        assert "fcntl" not in sys.modules
        assert not {"mobile_input", "question_screen", "agentstack_mail"} & sys.modules.keys()
        assert api["_row_width"]("a界") == 3
        assert callable(api["try_lock"])
        # Include imports inside callbacks and platform-specific branches.
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                assert not node.level and node.module.split(".")[0] in sys.stdlib_module_names
            if isinstance(node, ast.Import):
                assert all(item.name.split(".")[0] in sys.stdlib_module_names for item in node.names)
    """)


def test_installed_facade_loads_its_sibling_with_both_loaders(tmp_path):
    copy_client_library(tmp_path)
    isolated(tmp_path, r"""
        import pickle, runpy, sys
        from pathlib import Path

        lib = Path("bin/lib").resolve()
        original_path = sys.path.copy()
        sys.modules["pane_submission_core"] = None
        direct = runpy.run_path(str(lib / "pane_submission.py"))
        runtime = runpy.run_path(str(lib / "runtime_tmux.py"))
        cached = runtime["module_api"]("pane_submission")
        assert sys.path == original_path
        assert direct["SlashMenu"] is cached["SlashMenu"]
        menu = direct["SlashMenu"](True, "/log")
        assert pickle.loads(pickle.dumps(menu)) == menu
        assert Path(sys.modules[menu.__module__].__file__) == lib / "pane_submission_core.py"
        metadata = f"{lib / 'socket'}\t100\t%1\t200\t1\t0\t2\t1\tagy"
        for api in (direct, cached):
            frame = api["frame"](metadata, ["─" * 60, "> ", "─" * 60, "plan"], "%1")
            assert frame.editor == "agy" and frame.empty
    """)


def test_future_annotations_and_pickle_work_after_runpy_returns(tmp_path):
    shutil.copy2(LIB / "pane_submission.py", tmp_path)
    shutil.copy2(LIB / "pane_submission_core.py", tmp_path)
    isolated(tmp_path, r"""
        import pickle, runpy
        from pathlib import Path

        api = runpy.run_path("pane_submission.py")
        metadata = f"{Path('socket').resolve()}\t100\t%1\t200\t1\t0\t6\t1\tagy"
        rule = "─" * 60
        rows = [rule, "> /log", rule, "> /log  Record", api["AGY_COMMAND_HELP"], "plan"]
        again = runpy.run_path("pane_submission.py")
        assert api["SlashMenu"] is again["SlashMenu"]
        for loaded in (api, again):
            frame = loaded["frame"](metadata, rows, "%1")
            assert frame.selected_command == "/log"
            assert isinstance(frame.command_menu, api["SlashMenu"])
            assert pickle.loads(pickle.dumps(frame.command_menu)) == frame.command_menu
    """)


@pytest.mark.parametrize("source, error", [
    (None, ImportError),
    ("raise RuntimeError('broken core')", RuntimeError),
    ("raise FileNotFoundError('unrelated file')", FileNotFoundError),
])
def test_failed_sibling_load_leaves_no_partial_module(tmp_path, source, error):
    facade = shutil.copy2(LIB / "pane_submission.py", tmp_path)
    if source is not None:
        (tmp_path / "pane_submission_core.py").write_text(source, encoding="utf-8")
    before = {name for name in sys.modules if name.startswith("_orrery_pane_submission_core_")}
    with pytest.raises(error):
        runpy.run_path(facade)
    assert {name for name in sys.modules if name.startswith("_orrery_pane_submission_core_")} == before


@pytest.mark.parametrize("function, flag, args, kwargs", [
    (core._agy_slash_menu, "normalize_agy_spinner", ([], [], 0, 0), {}),
    (core.ScreenParser, "normalize_agy_spinner", (submission["Frame"],), {}),
    (core._navigation_menu, "allow_running_agy_nav", (None,), {}),
    (core.slash_navigation_key, "allow_running_agy_nav", (None, "/log"), {}),
    (core.slash_navigation_matches, "allow_running_agy_nav", (None, None), {}),
    (core.picker_key, "allow_running_agy_nav", (None, "/log"), {"legacy_picker_key": None}),
    (core.picker_effect_matches, "allow_running_agy_nav", (None, None),
     {"agy_guarded": None, "agy_completed": None}),
    (core._matches_paste_summary, "dsh_preview_check", (None, ""), {}),
    (core.ready, "dsh_preview_check", (None, ""), {"legacy_ready": None, "clipped_matches": None}),
])
def test_core_requires_explicit_client_policy(function, flag, args, kwargs):
    assert inspect.signature(function).parameters[flag].kind is inspect.Parameter.KEYWORD_ONLY
    with pytest.raises(TypeError, match=flag):
        function(*args, **kwargs)


def test_terminal_input_check_uses_the_facade_process_hooks(monkeypatch):
    check = submission["_editor_has_terminal_input"]
    monkeypatch.setitem(check.__globals__, "sys", SimpleNamespace(platform="linux"))
    devices = {
        "/proc/200/fd/0": SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=3),
        "/dev/pts/3": SimpleNamespace(st_rdev=3),
        "/dev/pts/4": SimpleNamespace(st_rdev=4),
    }
    monkeypatch.setitem(check.__globals__, "os", SimpleNamespace(stat=devices.__getitem__))
    assert check(200, "pts/3")
    assert not check(200, "pts/4")


def test_spinner_and_running_navigation_are_independent_opt_ins(tmp_path):
    class RunningParser(core.ScreenParser):
        def frame_fields(self, composer):
            return dict(running=True)

    def menu(spinner, moved=False, tip="Tip", *, parser=None):
        fields = [str(tmp_path / "socket"), "100", "%1", "200", "3", "0", "6", "1", "agy"]
        rows = [spinner, tip, RULE, "> /log", RULE,
                ("  " if moved else "> ") + "/logout  Log out",
                ("> " if moved else "  ") + "/log     Record a session",
                core.AGY_COMMAND_HELP, "plan"]
        if parser is None:
            return submission["frame"]("\t".join(fields), rows, "%1")
        view = parser.parse(fields, rows, "%1")
        return replace(view, key_state="17:100:%1:200:3:6:60:9:0:0:0")

    changed = "⣯  \x1b[90mGenerating...\x1b[39m"
    before, after = menu(SPINNER), menu(changed, True)
    assert before.command_menu.screen[0] == SPINNER
    assert not submission["picker_effect_matches"](before, after, "Down")

    literal = RunningParser(submission["Frame"], normalize_agy_spinner=False)
    assert menu(SPINNER, parser=literal).command_menu.screen[0] == SPINNER
    parser = RunningParser(submission["Frame"], normalize_agy_spinner=True)
    before, after = menu(SPINNER, parser=parser), menu(changed, True, parser=parser)
    assert before.command_menu.screen[0] == core.AGY_SPINNER_NORMALIZED
    assert core.slash_navigation_key(before, "/log", allow_running_agy_nav=False) is None
    assert core.slash_navigation_key(before, "/log", allow_running_agy_nav=True) == "Down"
    assert core.slash_navigation_key(replace(before, key_state=None), "/log", allow_running_agy_nav=True) is None
    assert core.slash_navigation_matches(before, after, "Down", allow_running_agy_nav=True)
    other = menu(changed, True, "Different tip", parser=parser)
    assert not core.slash_navigation_matches(before, other, "Down", allow_running_agy_nav=True)


@pytest.mark.parametrize("above", [
    [" " + SPINNER], ["⣷   Working..."], [SPINNER, "⣷ Working…"], [SPINNER, "a", "b", "c"],
])
def test_spinner_normalization_preserves_unrelated_or_ambiguous_rows(above):
    screen = [*above, RULE, "> /log"]
    assert core.spinner_index(screen, len(above) + 1) is None
    core.normalize_spinner_row(screen, len(above) + 1)
    assert screen == [*above, RULE, "> /log"]


def test_spinner_index_is_read_only_and_normalization_changes_only_the_live_row():
    rows = [SPINNER, "transcript", SPINNER + "  ", "tip", RULE, "> draft  ", RULE, "plan"]
    screen = rows.copy()
    assert core.spinner_index(screen, 5) == 2
    assert screen == rows
    core.normalize_spinner_row(screen, 5)
    assert screen == [*rows[:2], core.AGY_SPINNER_NORMALIZED, *rows[3:]]


def test_default_screen_parser_handles_dsh_leftover_and_scroll_markers():
    import json

    class DefaultParser(core.ScreenParser):
        def frame_fields(self, composer):
            return {}

    parser = DefaultParser(submission["Frame"], normalize_agy_spinner=False)
    assert parser.box_edge is parser.dsh_header
    path = Path(__file__).with_name("fixtures") / "pane-frames/dsh-exit-leftover-80/frame.ansi"
    header, *rows = path.read_text(encoding="utf-8").splitlines()
    meta = json.loads(header)
    assert next(row for row in rows if "commands ·" in row).endswith("e")
    fields = ["/tmp/socket", "100", "%1", "200", str(meta["cursor_y"]), "0", str(meta["cursor_x"]), "1", "dsh"]
    parsed = parser.parse(fields, rows, "%1")
    assert parsed is not None and parsed.editor == "dsh"
    assert parsed.selected_command == parsed.draft == "/exit"
    assert parsed.command_menu.complete is True

    scrolled_rows = [row + " ▾" if "commands ·" in row else row for row in rows]
    scrolled = parser.parse(fields, scrolled_rows, "%1")
    assert scrolled is not None and scrolled.selected_command == "/exit"
    assert scrolled.command_menu.complete is False


@pytest.mark.parametrize("row,expected", [
    ("☤ gpt-4o-mini │ ctx --", True),
    ("☤ fixture · 2%", True),
    ("☤ fixture │ ⏱ 4s", True),
    ("☤ ❯ /help", False),
    ("☤ ❯", False),
    ("☤ ❯ ", False),
    ("model │ ☤ ❯ /help", False),
])
def test_hermes_status_excludes_busy_prompt(row, expected):
    assert bool(core.HERMES_STATUS.match(row)) is expected


@pytest.mark.parametrize("above,tail,menu,expected", [
    (["⣷  Working..."], ["─" * 10, "plan"], False, True),
    (["⣷  Generating..."], ["─" * 10, "plan"], False, True),
    (["⣷  Running command... 4s"], ["─" * 10, "plan"], False, True),
    ([], ["─" * 10, "● [12:34:56] shell running", "─" * 10, "plan"], False, True),
    ([], ["─" * 10, "● [12:34:56] shell running", "─" * 10, "plan"], True, False),
    ([], ["─" * 10, "● [12:34:56] shell running", "plan", "auto"], False, False),
    ([], ["─" * 10, "● [12:34:56] shell running", "─" * 10], False, False),
    ([], ["─" * 10, "● [12:34:56] shell done", "─" * 10, "plan"], False, False),
    (["● [12:34:56] 20m timer running"], ["─" * 10, "plan"], False, False),
    (["● [12:34:56] shell running"], ["─" * 10, "plan"], False, False),
    ([], ["─" * 10, "esc to cancel   auto · model"], False, True),
    ([], ["─" * 10, "esc to cancel   auto · model"], True, False),
    ([], ["─" * 10, "● [12:34:56] shell running", "─" * 10, "esc to cancel   auto · model"], False, True),
    ([], ["─" * 10, "● [12:34:56] shell running", "─" * 10, "? for shortcuts   auto · model"], False, False),
])
def test_agy_running_matches_spinners_tool_rows_and_footer(above, tail, menu, expected):
    assert core.agy_running(above, tail, menu=menu) is expected


@pytest.mark.parametrize("count", [1, 2, 3, 4, "wrapped"])
def test_agy_timers_do_not_hide_a_running_tool(count):
    if count == "wrapped":
        timers = ["● [22:02:55] 11h 12m timer", "  running"]
    else:
        timers = ["● [12:00:00] 20m timer running", "● [12:01:00] 5s timer running",
                  "● [22:02:55] 11h 12m timer running", "● [23:59:59] 1h 2m 3s timer running"][:count]

    def running(rows):
        rule = "─" * (28 if count == "wrapped" else 60)
        pane = submission["frame"]("/unused/tmux.sock\t100\t%1\t200\t1\t0\t2\t1\tagy",
                                   [rule, "> ", rule, *rows, rule, "plan"], "%1")
        assert pane.editor == "agy" and pane.empty
        return pane.running

    assert not running(timers)
    for index in range(len(timers) + 1):
        if index == len(timers) or timers[index].startswith("●"):
            assert running([*timers[:index], "● [12:00:00] shell running", *timers[index:]])
    if count == 1:
        assert running(["● [12:00:00] start timer running"])


@pytest.mark.parametrize("row,line,expected", [
    ("• Working (3s • esc to interrupt)", "\x1b[2m(3s • esc to interrupt)\x1b[0m", True),
    ("• Reconnecting... 3/5 (12s • esc to interrupt)", "\x1b[0;2m(12s • esc to interrupt)\x1b[0m", True),
    ("• Working (3s • esc to interrupt)", "• Working (3s • esc to interrupt)", True),
    ("• Compacting context (1m 2s • esc to interrupt)", "• Compacting context (1m 2s • esc to interrupt)", True),
    ("• Reconnecting... 3/5 (12s • esc to interrupt)", "• Reconnecting... 3/5 (12s • esc to interrupt)", False),
    ("  • Working (3s • esc to interrupt)", "\x1b[2m(3s • esc to interrupt)\x1b[0m", False),
])
def test_codex_status_running_preserves_dim_and_colorless_rules(row, line, expected):
    assert core.codex_status_running([row], [line]) is expected


@pytest.mark.parametrize("editor,exe,argv,expected", [
    ("claude", "claude", [], True),
    ("codex", "codex-aarch64-unknown-linux-gnu", [], True),
    ("dsh", "node-mainthread", ["node", "/opt/node_modules/@deepseek-ai/dsh/lib/bin.js"], True),
    ("dsh", "other-mainthread", ["node", "/opt/node_modules/@deepseek-ai/dsh/lib/bin.js"], False),
    ("hermes", "python3.12", ["python3", "-m", "hermes_cli.main"], True),
    ("agy", "node", ["node", "/opt/bin/gemini"], True),
])
def test_core_editor_process_identifies_five_harnesses(monkeypatch, editor, exe, argv, expected):
    monkeypatch.setattr(core, "process_argv", lambda pid: argv)
    assert core.editor_process(editor, 200, exe, claude_version_match=lambda *_: False) is expected


def test_core_editor_process_delegates_claude_version_check(monkeypatch):
    seen = []
    monkeypatch.setattr(core, "process_argv", lambda pid: (_ for _ in ()).throw(AssertionError("should not read argv")))
    assert core.editor_process("claude", 200, "2.1.358", claude_version_match=lambda pid, ver: seen.append((pid, ver)) or True)
    assert seen == [(200, "2.1.358")]
    assert not core.editor_process("claude", 200, "2.1.358", claude_version_match=lambda pid, ver: False)


def test_core_foreground_group_candidates_filters_descendants(monkeypatch):
    table = (
        "200 1 200 200 pts/3 Ss bash\n"
        "201 200 200 200 pts/3 S+ node-mainthread\n"
        "202 200 202 200 pts/3 S background\n"
        "203 200 200 200 pts/3 T stopped\n"
        "204 999 200 200 pts/3 S+ unrelated\n"
    )
    monkeypatch.setattr(core, "process_columns", lambda *args: table)
    assert list(core.foreground_group_candidates(200)) == [(201, "pts/3", "node-mainthread")]
    assert list(core.foreground_group_candidates(200, terminal="pts/4")) == []


def _hermes_picker_screen(title, hint, choices, *, compact=False, with_status=False, claude_footer=False,
                          prompt="❯ \x1b[3mTurn these notes into a to-do list\x1b[0m",
                          clipped_bottom=False, zero_dash_title=False, selected_index=0):
    width = 68
    if zero_dash_title:
        top = f"╭─ {title} ╮"
    else:
        top = f"╭─ {title} " + "─" * max(2, width - len(title) - 5) + "╮"
    bot = "╰" + "─" * (width - 2) + "╯"
    body = ["│" + " " * (width - 2) + "│", f"│ {hint:<{width - 4}} │", "│" + " " * (width - 2) + "│"]
    for idx, label in enumerate(choices):
        prefix = "❯ " if idx == selected_index else "  "
        body.append(f"│ {prefix}{label:<{width - 6}} │")
    if not clipped_bottom:
        body.append("│" + " " * (width - 2) + "│")
    rule = "─" * (56 if compact else 80)
    lines = [top, *body] if clipped_bottom else [top, *body, bot]
    if with_status:
        lines.append(" ☤ deepseek-flash │ ~16.5K/1M │ [░░░░░░░░░░] ~2%")
    elif not clipped_bottom:
        lines.extend(["", ""])
    lines.extend([rule, prompt])
    if not compact:
        lines.append(rule)
    if claude_footer:
        lines.append("  ⏵⏵ auto mode on (shift+tab to cycle)")
    return lines


@pytest.mark.parametrize("title,hint,choices,compact,expected", [
    ("⚙ Model Picker — Select Provider", "Current: deepseek-flash on Custom endpoint",
     ["custom-provider (2 models)  ← current", "Other provider (4 models)", "Cancel"], False, ("hermes", "/model")),
    ("⚙ Model Picker — custom-provider", "Select a model (2 models)",
     ["deepseek-flash", "← Back", "Cancel"], False, ("hermes", "/model")),
    ("⚙ Model Picker — Reasoning effort for deepseek-flash", "Choose reasoning effort",
     ["high  ← current", "medium", "← Back", "Cancel"], False, ("hermes", "/model")),
    ("⚙ モデルピッカー — プロバイダーを選択", "現在: Custom の deepseek-flash",
     ["custom-provider (2 モデル)  ← 現在", "キャンセル"], False, ("hermes", "/model")),
    ("⚙ Model Picker — Select Provider", "Current: deepseek-flash on Custom endpoint",
     ["custom-provider (2 models)  ← current", "Cancel"], True, ("hermes", "/model")),
    ("⚙ Command Palette", "Type to filter 40 commands — ↑/↓ then Enter inserts, Esc cancels",
     ["/model  —  Switch model", "/help  —  Show help"], False, ("hermes", "palette")),
    ("⚙ コマンドパレット", "入力して 40 件のコマンドを絞り込み",
     ["/model  —  モデル切替"], False, ("hermes", "palette")),
    ("cli.tui.picker_title_provider", "cli.tui.picker_current_hint",
     ["cli.tui.picker_provider_row_one", "cli.shared.cancel"], False, ("hermes", "/model")),
])
def test_hermes_scroll_list_panels_are_detected_as_slash_views(title, hint, choices, compact, expected):
    lines = _hermes_picker_screen(title, hint, choices, compact=compact)
    plain = [core.SGR.sub("", row) for row in lines]
    assert core._slash_view(plain) == expected


@pytest.mark.parametrize("title,choices,kwargs,expected", [
    # Tall terminal (47+ rows): panel exceeds 40 body rows between borders.
    ("⚙ Command Palette", [f"/cmd-{i:02d}  —  Description {i}" for i in range(44)], {}, ("hermes", "palette")),
    ("⚙ Model Picker — OpenRouter", [f"provider/model-{i:02d}" for i in range(44)], {}, ("hermes", "/model")),
    # Opened while Hermes is working: ☤ ❯ (wide) or ☤ (compact).
    ("⚙ Command Palette", ["/model  —  Switch model", "/help  —  Show help"],
     {"prompt": "☤ ❯ \x1b[3mmsg=queue · /queue · /bg · /steer · Ctrl+C cancel\x1b[0m"}, ("hermes", "palette")),
    ("⚙ Model Picker — Select Provider", ["custom-provider", "Cancel"],
     {"prompt": "☤ ❯ \x1b[3mmsg=queue · /queue · /bg · /steer · Ctrl+C cancel\x1b[0m"}, ("hermes", "/model")),
    ("⚙ Command Palette", ["/model  —  Switch model", "/help  —  Show help"],
     {"compact": True, "prompt": "☤ "}, ("hermes", "palette")),
    # Non-default profile prepends profile name before ❯.
    ("⚙ Model Picker — Select Provider", ["custom-provider", "Cancel"],
     {"prompt": "coder ❯ \x1b[3mTurn these notes into a to-do list\x1b[0m"}, ("hermes", "/model")),
    ("⚙ Command Palette", ["/model  —  Switch model", "/help  —  Show help"],
     {"compact": True, "prompt": "work-1.2 ❯ "}, ("hermes", "palette")),
    # Wrapped descriptions clip the bottom border ╰───╯ off a short terminal.
    ("⚙ Command Palette", ["/model  —  Switch model", "    wrapped description line"],
     {"clipped_bottom": True}, ("hermes", "palette")),
    ("⚙ Command Palette", ["/cmd-01  —  First wrapped line", "    second wrapped line"],
     {"clipped_bottom": True, "selected_index": -1}, ("hermes", "palette")),
    # Narrow terminal where box_width - len(title) - 3 == 0 leaves zero dashes before ╮.
    ("⚙ Model Picker — OpenRouter", ["deepseek-flash", "Cancel"],
     {"zero_dash_title": True}, ("hermes", "/model")),
])
def test_hermes_picker_edge_cases_are_detected_as_slash_views(title, choices, kwargs, expected):
    lines = _hermes_picker_screen(title, "Hint row", choices, **kwargs)
    plain = [core.SGR.sub("", row) for row in lines]
    assert core._slash_view(plain) == expected


def test_hermes_picker_box_in_prose_or_claude_is_not_a_slash_view():
    title = "⚙ Model Picker — Select Provider"
    hint = "Current: deepseek-flash on Custom endpoint"
    choices = ["custom-provider (2 models)  ← current", "Cancel"]
    # Normal Hermes chat has the ☤ status bar between scrollback prose and the composer rule.
    hermes_prose = [core.SGR.sub("", r) for r in _hermes_picker_screen(title, hint, choices, with_status=True)]
    assert core._slash_view(hermes_prose) is None
    # Clipped box in normal Hermes prose still sits above the ☤ status bar.
    clipped_prose = [core.SGR.sub("", r) for r in _hermes_picker_screen(
        title, hint, choices, with_status=True, clipped_bottom=True)]
    assert core._slash_view(clipped_prose) is None
    # Claude Code chat has its mode/status footer below the lower composer rule.
    claude_prose = [core.SGR.sub("", r) for r in _hermes_picker_screen(title, hint, choices, claude_footer=True)]
    assert core._slash_view(claude_prose) is None
    # Non-Hermes / special-state prompts (dsh │ ❯, Hermes approval ⚠ ❯) do not match.
    for prompt in ("│ ❯ ", "⌸ ❯ ", "⚠ ❯ ", "? ❯ ", "🔐 ❯ ", "⚙ ❯ "):
        other = [core.SGR.sub("", r) for r in _hermes_picker_screen(title, hint, choices, prompt=prompt)]
        assert core._slash_view(other) is None


@pytest.mark.parametrize("status,steer,expected", [
    # 80-col live Hermes: session title badge clips "│ ⏱ ..." off to ".. ─ ...".
    (" ☤ deepseek-flash │ 0/1M │ [░░░░░░░░░░] 0% │ 1m │ .. ─ Synthetic task...", True, True),
    (" ☤ deepseek-flash │ 0/1M │ [░░░░░░░░░░] 0% │ 1m │ .. ─ Synthetic task...", False, False),
    # Narrow (<76 col) Hermes omits prompt_elapsed altogether.
    (" ☤ fixture-model · ~26% · 16m", True, True),
    (" ☤ fixture-model · ~26% · 16m", False, False),
    # Custom status_bar.fields without prompt_elapsed.
    (" ☤ deepseek-flash │ 0/1M │ [░░░░░░░░░░] 0%", True, True),
    # Finished turn marker (✓ idle_since) never authorizes steer.
    (" ☤ gpt-4o │ ~181/128K │ [░░░░░░░░░░] ~0% │ 4s │ ⏲ 2s │ ✓ 0s", True, False),
    # Existing ⏱ and ⏲ contracts remain unchanged.
    (" ☤ fixture │ ⏱ 4s", False, True),
    (" ☤ fixture │ ⏱ 4s", True, True),
    (" ☤ gpt-4o-mini │ ctx -- │ [░░░░░░░░░░] -- │ 53s │ ⏲ 0s", False, False),
    (" ☤ gpt-4o-mini │ ctx -- │ [░░░░░░░░░░] -- │ 53s │ ⏲ 0s", True, True),
])
def test_hermes_running_for_steer_when_timer_is_clipped_or_omitted(status, steer, expected):
    parser = core.ScreenParser(SimpleNamespace, normalize_agy_spinner=False)
    rule = "─" * 80
    lines = [status, rule, "☤ ❯ \x1b[3mmsg=interrupt · /queue · /bg · /steer · Ctrl+C cancel\x1b[0m", rule]
    plain = [core.SGR.sub("", row) for row in lines]
    assert parser._hermes_running(lines, plain, 2, steer=steer) is expected
