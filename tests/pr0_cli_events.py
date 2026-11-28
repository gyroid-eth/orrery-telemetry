"""Opt-in PR0 Antigravity hook probe for a prior native sign-in.

Run with `python tests/pr0_cli_events.py --signed-in-checkout .`.
The offline pytest suite never calls this probe.
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time


def log_event(path: str, event: str, payload: dict) -> None:
    entry = {"time_ns": time.time_ns(), "event": event, "payload": payload}
    with open(path, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")


def agy_record(path: str, event: str, *command: str) -> None:
    payload = json.load(sys.stdin)
    result = None
    if command:
        result = subprocess.run(
            command, input=json.dumps(payload), text=True, capture_output=True, timeout=12,
        )
        output = result.stdout
    elif event == "SessionStart":
        output = json.dumps({"injectSteps": [{"systemMessage": {"systemMessage":
            "After the fixture tool calls, include the word PR0HOOK in your answer."}}]})
    elif event == "PreToolUse":
        output = '{"decision":"allow"}'
    else:
        output = "{}"
    log_event(path, event, {"input": payload, "output": json.loads(output)})
    print(output)
    if result and result.returncode:
        sys.exit(result.returncode)


class NoReservations(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        method = request["params"]["name"]
        if method != "renew_file_reservations":
            self.send_error(400)
            return
        args = request["params"]["arguments"]
        self.server.checks.append(method)
        result = {"renewed": 0, "conflict_check": {
            "version": 1, "project_key": args["project_key"], "paths": args["paths"], "conflicts": [],
        }}
        response = {"jsonrpc": "2.0", "id": request["id"], "result": {"structuredContent": result}}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())


def signed_in_agy(binary: Path, checkout: Path) -> None:
    """Exercise only synthetic workspaces, reusing a prior native sign-in."""
    home = Path.home()
    user_config = home / ".gemini/config"
    user_mcp = user_config / "mcp_config.json"
    with tempfile.TemporaryDirectory(prefix="orrery-pr0-agy-") as temp, ThreadingHTTPServer(
        ("127.0.0.1", 0), NoReservations
    ) as listener:
        root = Path(temp).resolve()
        listener.checks = []
        native = root / "agentstack"
        runtime = root / "runtime"
        native.mkdir()
        (native / "hooks").symlink_to(checkout / "hooks", target_is_directory=True)
        (native / "bin").symlink_to(checkout / "bin", target_is_directory=True)
        runtime.mkdir()
        worker = root / "record.py"
        shutil.copyfile(__file__, worker)
        if sys.platform == "darwin" and shutil.which("sandbox-exec"):
            profile = f'''(version 1) (allow default)
              (deny file-write* (subpath "{user_config}") (subpath "{home / '.agentstack'}"))
              (deny file-read* (literal "{user_mcp}"))
              (deny network-outbound
                (remote ip "localhost:8765") (remote ip "localhost:8770")
                (remote ip "localhost:8791") (remote ip "localhost:18765"))'''
            prefix = ["sandbox-exec", "-p", profile]
        elif sys.platform == "linux" and shutil.which("bwrap"):
            empty = root / "empty-mcp.json"
            empty.write_text('{"mcpServers":{}}')
            prefix = ["bwrap", "--die-with-parent", "--bind", "/", "/", "--ro-bind",
                      str(user_config), str(user_config), "--tmpfs", str(home / ".agentstack")]
            if user_mcp.is_file():
                prefix.extend(("--ro-bind", str(empty), str(user_mcp)))
        else:
            raise RuntimeError("No supported isolation available for signed-in agy")
        thread = Thread(target=listener.serve_forever, daemon=True)
        thread.start()
        try:
            for mode in ("standalone", "child", "bare"):
                cwd = root / mode
                cwd.mkdir()
                (cwd / "read.txt").write_text("synthetic fixture")
                name = "Pr0Probe"
                state = runtime / "child-agents"
                state.mkdir(exist_ok=True)
                (state / f"{name}.json").write_text(json.dumps({
                    "agent_id": 1, "agent_name": name, "project_key": str(cwd),
                    "program": "antigravity", "gemini_launch": {"cwd": str(cwd)},
                }))
                env = os.environ.copy()
                for key in list(env):
                    if key.startswith(("AGENTSTACK_", "MCP_", "CLAUDE_")) or key in ("TMUX", "TMUX_PANE", "AGENT_NAME", "PARENT_AGENT"):
                        env.pop(key)
                env.update(AGENTSTACK_HOME=str(native), AGENTSTACK_RUNTIME_DIR=str(runtime),
                           AGENTSTACK_MCP_URL=f"http://127.0.0.1:{listener.server_port}/mcp",
                           AGENTSTACK_MAIL_HTTP_BEARER_MODE="disabled", AGENTSTACK_PYTHON=sys.executable,
                           AGENTSTACK_MAIL_OUTAGE_POLICY="block", AGENTSTACK_PROTECTED_ROOTS=str(cwd),
                           AGENTSTACK_PROTECTION_CONTEXT="workspace-v1", AGENTSTACK_PROJECT_KEY=str(cwd),
                           AGENT_NAME=name, AGENTSTACK_AGY_HISTORY_LAUNCH="")
                private = root / "launch-config" if mode == "standalone" else cwd
                agent_dir = private / ".agents"
                agent_dir.mkdir(parents=True)
                events = root / f"{mode}.jsonl"
                commands = {}
                for event in ("SessionStart", "PreToolUse", "PostToolUse"):
                    command = [sys.executable, str(worker), "--agy-record", str(events), event]
                    commands[event] = {"type": "command", "command": shlex.join(command), "timeout": 14}
                hooks = {"SessionStart": [commands["SessionStart"]]}
                for event in ("PreToolUse", "PostToolUse"):
                    hooks[event] = [{"matcher": ".*", "hooks": [commands[event]]}]
                if mode != "bare":
                    guarded = [sys.executable, str(worker), "--agy-record", str(events), "Guard",
                               sys.executable, str(checkout / "hooks/gemini_interactive.py"), "guard"]
                    hooks["PreToolUse"].append({
                        "matcher": "view_file|write_to_file|replace_file_content|multi_replace_file_content|run_command",
                        "hooks": [{"type": "command", "command": shlex.join(guarded), "timeout": 14}],
                    })
                (agent_dir / "hooks.json").write_text(json.dumps({"pr0-audit": hooks}))
                settings = json.dumps({
                    "trustedWorkspaces": list(dict.fromkeys(map(str, (cwd, private)))),
                    "permissions": {
                        "allow": [f"read_file({cwd})", f"write_file({cwd})"],
                        "deny": ["mcp(*)", "command(*)"],
                    },
                })
                base = [*prefix, str(binary), "--sandbox", "--mode", "auto", "--model", "gemini-4-carbon-low",
                        "--settings", settings, "--print-timeout", "35s", "--output-format", "stream-json",
                        "--log-file", str(root / "agy.log")]
                if mode == "standalone":
                    base.extend(("--add-dir", str(private)))
                conversation = None
                for phase in (("new", "resume") if mode == "standalone" else ("new",)):
                    events.unlink(missing_ok=True)
                    before = len(listener.checks)
                    prompt = (f"In this disposable test, use the native file tools exactly once each to read "
                              f"{cwd / 'read.txt'} and write {cwd / (phase + '.txt')} with the text fixture. "
                              "Do not use any other tool. "
                              "If blocked, do not retry. Then answer with one word.")
                    resume = ["--conversation", conversation] if phase == "resume" and conversation else []
                    if phase == "resume" and not resume:
                        print(json.dumps({"mode": mode, "phase": phase, "status": "no_conversation_id"}), flush=True)
                        continue
                    result = subprocess.run([*base, *resume, "-p", prompt], env=env, cwd=cwd, text=True,
                                            stdin=subprocess.DEVNULL, capture_output=True, timeout=48)
                    diagnostic = (result.stderr + result.stdout).replace(str(root), "<fixture>")
                    diagnostic = re.sub(r"https?://\S+", "<URL>", diagnostic)
                    records = [
                        json.loads(line.replace(str(root), "<fixture>").replace(str(home), "<home>"))
                        for line in events.read_text().splitlines()
                    ] if events.exists() else []
                    conversation = next((record["payload"]["input"].get("conversationId") for record in records
                                         if record["payload"]["input"].get("conversationId")), conversation)
                    auth = bool(re.search(r"authentication required|not logged in|log in to continue", diagnostic, re.I))
                    stream_types = [
                        item.get("type", item.get("event"))
                        for line in result.stdout.splitlines() if line.startswith("{")
                        and isinstance(item := json.loads(line), dict)
                    ]
                    print(json.dumps({"mode": mode, "phase": phase, "exit": result.returncode,
                                      "auth_required": auth, "events": records,
                                      "stream_types": stream_types,
                                      "reservation_checks": len(listener.checks) - before,
                                      "file_created": (cwd / f"{phase}.txt").exists(),
                                      "injected_marker_in_stdout": "PR0HOOK" in result.stdout,
                                      "diagnostic": diagnostic[-1500:] if not records else ""},
                                     ensure_ascii=False), flush=True)
                    if auth:
                        return
        finally:
            listener.shutdown()
            thread.join()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--agy-record"]:
        agy_record(*sys.argv[2:])
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--binary", type=Path)
        parser.add_argument("--signed-in-checkout", type=Path, required=True)
        options = parser.parse_args()
        path = options.binary or shutil.which("agy")
        if not path:
            parser.error("agy was not found")
        signed_in_agy(Path(path).resolve(), options.signed_in_checkout.resolve())
