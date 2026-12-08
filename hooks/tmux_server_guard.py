"""Reject accidental shutdown of the tmux server selected by the agent shell."""
from __future__ import annotations

from getopt import GetoptError, getopt
import json
import os
import sys

from codex_shell_targets import inspect_shell_commands


MESSAGE = (
    "TMUX_KILL_SERVER_DENIED: kill-server without -L or -S can stop the shared tmux server. "
    "Use tmux -L <name> for an isolated server."
)
_SHELLS = {"bash", "sh", "dash", "zsh", "ksh"}
_KILL_SERVER = {"kill-ser", "kill-serv", "kill-serve", "kill-server"}


class _SharedServerShutdown(Exception):
    pass


def _shell_source(args: list[str]) -> str | None:
    options = iter(args)
    for option in options:
        if option in ("-", "+", "--") or not option.startswith(("-", "+")):
            break
        if option in ("--init-file", "--rcfile"):
            next(options, None)
        elif not option.startswith("--"):
            if "o" in option or "O" in option:
                next(options, None)
            if option.startswith("-") and "c" in option:
                return next(options, None)
    return None


def _inspect_tmux(args: list[str]) -> None:
    # tmux parses global options up to its first command. Options on the
    # command itself (or values to options such as -f) cannot select a socket.
    try:
        flags, commands = getopt(args, "2CDhlNquVvc:f:L:S:T:")
    except GetoptError:
        return
    options = dict(flags)
    if options.get("-S", options.get("-L")) or "-V" in options or "-h" in options:
        return
    starts_command = True
    for word in commands:
        separator = word.endswith(";") and not word.endswith("\\;")
        if starts_command and (word[:-1] if separator else word) in _KILL_SERVER:
            raise _SharedServerShutdown
        starts_command = separator


def _inspect_argv(words: list[str], depth: int) -> None:
    program, *args = words
    executable = os.path.basename(program)
    if executable == "tmux":
        _inspect_tmux(args)
    elif depth < 8:
        if program in {"command", "exec"}:
            if args and args[0] == "--":
                args = args[1:]
            if args:
                _inspect_argv(args, depth + 1)
        elif executable == "env":
            try:
                _, args = getopt(args, "iu:C:", ["ignore-environment", "unset=", "chdir="])
            except GetoptError:
                return
            for index, word in enumerate(args):
                if "=" not in word:
                    _inspect_argv(args[index:], depth + 1)
                    break
        elif executable in _SHELLS and (source := _shell_source(args)) is not None:
            inspect_shell_commands(source, lambda command: _inspect_argv(command, depth + 1))


def check(command: str | None) -> str | None:
    if not isinstance(command, str) or "kill-ser" not in command.replace("\\\n", ""):
        return None

    try:
        inspect_shell_commands(command, lambda words: _inspect_argv(words, 0))
    except _SharedServerShutdown:
        return MESSAGE
    except ValueError:
        # Leave unsupported shell syntax to the shell itself.
        pass
    return None


def main() -> int:
    event = json.load(sys.stdin)
    if event.get("tool_name") == "Bash":
        reason = check((event.get("tool_input") or {}).get("command"))
        if reason:
            print(reason, file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
