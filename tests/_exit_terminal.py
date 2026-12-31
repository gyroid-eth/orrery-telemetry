"""Synthetic terminal observations for the actual exit submission protocol."""
import os
import re
import subprocess


class ExitPane:
    """Model the capture and key effects used by the shared exit protocol."""

    def __init__(self, submission, *, pane="%41", pane_pid=400, socket_path="/tmp/fixture-tmux",
                 editor="codex", pane_command=None, screen=None, after_paste=None,
                 after_interrupt=None, pid=19, legacy_metadata=False, fail_capture=False,
                 empty_generation_after=None, generation_missing_before=None, version="3.8"):
        self.pane = pane
        self.pane_pid = pane_pid
        self.socket_path = socket_path
        self.editor = editor
        self.pane_command = pane_command or editor
        self.input = ""
        self.screen = screen
        self.after_paste = after_paste
        self.after_interrupt = after_interrupt
        self.pid = pid
        self.legacy_metadata = legacy_metadata
        self.fail_capture = fail_capture
        self.empty_generation_after = empty_generation_after
        self.generation_missing_before = generation_missing_before
        self.version = version
        self.capture_count = 0
        self.mutations = []
        self.loaded = None
        self.metadata = submission["METADATA"]
        self.key_state = submission["KEY_STATE"]
        self.key_refused = submission["KEY_REFUSED"]
        self.generation = 1

    def current_generation(self):
        if (self.generation_missing_before is not None
                and self.capture_count <= self.generation_missing_before):
            return ""
        if self.empty_generation_after is not None and self.capture_count > self.empty_generation_after:
            return ""
        return self.generation

    def render(self):
        if self.screen is not None:
            return self.screen
        draft = self.input
        border = "─" * 44
        if self.editor == "agy":
            return f"{border}\n> {draft}\n{border}\nauto · Gemini 4 Neon · high\n", 1, 2 + len(draft)
        if self.editor == "claude":
            return f"{border}\n❯ {draft}\n{border}\n", 1, 2 + len(draft)
        if self.editor == "dsh":
            return f"  ╭{border}╮\n  ⌸ ❯ {draft}\n  ╰{border}╯\n", 1, 6 + len(draft)
        if self.editor == "hermes":
            return f"☤ Hermes\n{border}\nHermes ❯ {draft}\n{border}\n", 2, 9 + len(draft)
        return f"› {draft}\n? for shortcuts\n", 0, 2 + len(draft)

    def expand(self, template, row, col):
        values = {
            "session_name": "Example", "session_id": "$8", "session_created": 1000,
            "socket_path": self.socket_path, "pid": self.pid, "pane_id": self.pane,
            "pane_pid": self.pane_pid, "cursor_y": row, "pane_in_mode": 0, "cursor_x": col,
            "bracket_paste_flag": 1, "pane_current_command": self.pane_command,
            "@orrery-agy-mcp-preparing": "", "pane_width": 80, "pane_height": 24,
            "version": self.version,
            "pane_output_generation": self.current_generation(), "pane_dead": 0, "alternate_on": 0,
        }
        return re.sub(r"#\{([^{}]+)\}", lambda match: str(values[match[1]]), template)

    def command(self, args, **kwargs):
        stdout = ""
        if args[0] == "display-message" and len(args) > 4 and args[4] == self.metadata:
            if self.fail_capture:
                return subprocess.CompletedProcess(args, 1, "", "")
            self.capture_count += 1
            screen, row, col = self.render()
            template = self.metadata
            if self.legacy_metadata:
                template = template.partition("\t#{session_name}")[0]
                template = template.replace("\t#{@orrery-agy-mcp-preparing}", "")
                template = template.removesuffix("\t" + self.key_state)
            metadata = self.expand(template, row, col) + "\n"
            stdout = metadata + screen
            if args.count(";") == 2:
                stdout += metadata
        elif args[0] == "if-shell":
            _, row, col = self.render()
            prefix = "#{==:" + self.key_state + ","
            assert tuple(args[:4]) == ("if-shell", "-F", "-t", self.pane)
            assert args[4].startswith(prefix) and args[4].endswith("}")
            assert args[6] == "display-message -p " + self.key_refused
            keys = args[5].split()
            assert tuple(keys[:3]) == ("send-keys", "-t", self.pane) and len(keys) >= 4
            assert len(keys) == 4 or all(key == "BSpace" for key in keys[3:])
            if self.expand(self.key_state, row, col) != args[4][len(prefix):-1]:
                return subprocess.CompletedProcess(args, 0, self.key_refused + "\n", "")
            result = self.command(keys, **kwargs)
            return subprocess.CompletedProcess(args, result.returncode, result.stdout, result.stderr)
        elif args[0] == "load-buffer":
            self.loaded = kwargs["input"]
        elif args[0] == "paste-buffer":
            self.input = self.loaded
            self.screen = self.after_paste
            self.mutations.append(("paste", self.input))
            self.generation += 1
        elif args[0] == "send-keys":
            self.mutations.append(tuple(args))
            if args[-1] in {"C-m", "Tab"}:
                self.input = ""
            elif args[-1] in {"C-c", "Escape"}:
                self.screen = self.after_interrupt
            elif args[-1] == "BSpace":
                self.input = self.input[:-(len(args) - 3)]
            self.generation += 1
        elif args[0] != "delete-buffer":
            return None
        return subprocess.CompletedProcess(args, 0, stdout, "")


class ExitTerminal(ExitPane):
    def __init__(self, monkeypatch, server, name, *, created=17, **options):
        tmux = server._runtime_tmux_api()
        submission = tmux["module_api"]("pane_submission")
        super().__init__(submission, **options)
        self.name = name
        self.created = created
        monkeypatch.setitem(submission["submit"].__globals__, "try_lock", lambda _: os.open(os.devnull, os.O_RDONLY))
        monkeypatch.setattr(server, "_has_session", lambda _: True)
        monkeypatch.setattr(server, "_tmux_run", self.command)

    def command(self, args, **kwargs):
        result = super().command(args, **kwargs)
        if result is not None:
            return result
        if args[0] == "capture-pane":
            return subprocess.CompletedProcess(args, 0, self.render()[0], "")
        assert args[0] == "display-message", args
        if args[-1] == "#{pane_current_command}":
            stdout = self.pane_command
        elif args[-1] == "#{pane_pid}":
            stdout = str(self.pane_pid)
        elif args[-1] == "#{version}":
            stdout = self.version
        else:
            stdout = f"{self.name}|{self.created}|{self.pid}|{self.pane}"
        return subprocess.CompletedProcess(args, 0, stdout, "")
