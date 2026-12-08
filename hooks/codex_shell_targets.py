"""Extract direct shell write targets without evaluating the command."""
from __future__ import annotations

import os
import re
from collections.abc import Callable


_WORD_PART = r"""'[^']*'|"(?:[^"\\]|\\[\s\S])*"|\\[\s\S]|[^ \t\n'"\\;&|()<>\x00]+"""
_PARTS = re.compile(_WORD_PART)
_LEX = re.compile(
    r"(?P<space>[ \t]+|\\\n)|(?P<comment>\#[^\n]*)|"
    r"(?P<redirect>[0-9]*(?:<<<|<<-|<<|<&|<>|>>|>\||>&|>|<)|&>>?)|"
    r"(?P<separator>;;&|;;|;&|;\||&&|\|\||\|&|[;|&()\n])"
)
_ASSIGNMENT = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*=")
_SED_SHORT = re.compile(r"-[EHalnrsuzb]*([efIi])?(.*)")
_SED_LONG_FLAGS = frozenset((
    "--binary", "--debug", "--follow-symlinks", "--null-data", "--posix",
    "--quiet", "--regexp-extended", "--sandbox", "--separate", "--silent", "--unbuffered",
))
_DOUBLE_QUOTED = re.compile(r"""\\([$\x60"\\\n])|([$\x60])""")
_FD = re.compile(r"(?:[0-9]+-?|-)")
_SINKS = frozenset(("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"))
_CONTROL = frozenset(("if", "then", "elif", "else", "while", "until", "do", "!", "{"))


def _word(raw: str, *, literal: bool = False) -> str:
    def unescape(match: re.Match) -> str:
        if match[2] is not None:
            if literal:
                raise ValueError("shell write target contains an expansion")
            return match[2]
        return match[1].replace("\n", "")

    value = []
    for part in _PARTS.findall(raw):
        if part.startswith("'"):
            value.append(part[1:-1])
        elif part.startswith('"'):
            value.append(_DOUBLE_QUOTED.sub(unescape, part[1:-1]))
        elif part.startswith("\\"):
            value.append(part[1:].replace("\n", ""))
        elif literal and any(c in part for c in "$`*?[]{}~"):
            raise ValueError("shell write target contains an expansion")
        else:
            value.append(part)
    return "".join(value)


def _target(raw: str) -> str:
    path = _word(raw, literal=True)
    if not os.path.isabs(path) or any(ord(c) < 32 for c in path):
        raise ValueError("shell write target must be an absolute literal path. Reserve it or use apply_patch.")
    return path


def _redirect_path(operator: str, raw: str, targets: list[tuple[str, str]]) -> None:
    if operator in ("<", "<&", "<<<"):
        return
    if operator == ">&" and _FD.fullmatch(_word(raw)):
        return
    path = _target(raw)
    if path not in _SINKS:
        targets.append((path, "Edit"))


def _tee_targets(words: list[str]) -> list[tuple[str, str]]:
    targets = []
    options = True
    for raw in words:
        word = _word(raw)
        if options and word == "--":
            options = False
            continue
        if options and word.startswith("-") and word != "-":
            if word in ("--help", "--version"):
                return []
            if (word not in ("--append", "--ignore-interrupts", "--output-error", "-p")
                    and not word.startswith("--output-error=") and not re.fullmatch(r"-[aip]+", word)):
                raise ValueError("unsupported tee option. Use literal output paths.")
            continue
        # Keep later operands literal when BSD getopt has already stopped.
        options = False
        path = _target(raw)
        if path not in _SINKS:
            targets.append((path, "Edit"))
    return targets


def _sed_targets(words: list[str]) -> list[tuple[str, str]]:
    backup = None
    unknown_option = False
    scripts = False
    operands = []
    options = True
    index = 0
    while index < len(words):
        raw = words[index]
        word = _word(raw)
        short = _SED_SHORT.fullmatch(word) if options and not word.startswith("--") else None
        short_flag = short[1] if short else None
        long_option = word.partition("=")[0]
        index += 1
        if options and word == "--":
            options = False
        elif options and (short_flag in ("I", "i") or
                          long_option.startswith("--i") and "--in-place".startswith(long_option)):
            if backup is not None:
                raise ValueError("multiple sed in-place options")
            literal = _word(raw, literal=True)
            backup = literal.partition("=")[2] if short_flag is None else _SED_SHORT.fullmatch(literal)[2]
            if short_flag in ("I", "i") and not backup and index < len(words):
                suffix = _word(words[index])
                # BSD sed consumes a separate suffix, whereas GNU sed uses
                # the next argument as an option or script.
                if suffix == "" or (suffix.startswith(".") and "/" not in suffix):
                    backup = _word(words[index], literal=True)
                    index += 1
                elif "/" not in suffix:
                    raise ValueError("ambiguous sed -i option. Use an attached backup suffix, -i '' or --in-place.")
        elif options and (word in ("--expression", "--file") or (short_flag in ("e", "f") and not short[2])):
            scripts = True
            index += 1
        elif options and (short_flag in ("e", "f") or word.startswith(("--expression=", "--file="))):
            scripts = True
        elif options and word.startswith("-") and word != "-":
            unknown_option |= word not in _SED_LONG_FLAGS and (short is None or bool(short[2]))
        else:
            operands.append(raw)
    if backup is None:
        return []
    if unknown_option:
        raise ValueError("unsupported sed in-place option. Use an explicit edit command or apply_patch.")
    if "*" in backup or "/" in backup:
        raise ValueError("sed backup suffix must be literal and cannot contain '/' or '*'")
    targets = []
    for raw in operands if scripts else operands[1:]:
        path = _target(raw)
        targets.extend(((path, "MoveSource"), (path, "Edit")))
        if backup:
            backup_path = path + backup
            targets.extend(((backup_path, "MoveSource"), (backup_path, "Edit")))
    if not targets:
        raise ValueError("could not determine sed in-place targets. Use apply_patch.")
    return targets


def _pipeline_start(words: list[str], *, assignments: bool = False) -> int:
    first = 0
    while first < len(words):
        word = words[first]
        if word == "time":
            first += 1
            for option in ("-p", "--"):
                if first < len(words) and words[first] == option:
                    first += 1
        elif word in _CONTROL or (assignments and _ASSIGNMENT.match(word)):
            first += 1
        else:
            break
    return first


def _command_targets(words: list[str]) -> list[tuple[str, str]]:
    words = words[_pipeline_start(words, assignments=True):]
    if words and _word(words[0]) in ("command", "exec"):
        words = words[1:]
        if words and _word(words[0]) == "--":
            words = words[1:]
    if not words:
        return []
    program = os.path.basename(_word(words[0]))
    if program == "tee":
        return _tee_targets(words[1:])
    if program == "sed":
        return _sed_targets(words[1:])
    return []


_WORD_END = frozenset(" \t\n;&|()<>")
_BACKTICK = "\x60"
_HEREDOC = ("<<", "<<-")
_CASE_TERMINATORS = (";;", ";&", ";;&", ";|")
_INPUT_REDIRECTS = ("<", "<&", "<<<", *_HEREDOC)


class _ShellParser:
    def __init__(self, source: str, command: Callable[[list[str]], None],
                 redirect: Callable[[str, str], None] | None = None) -> None:
        self.source = source
        self.command = command
        self.redirect = redirect

    def _after_line_continuations(self, position: int) -> int:
        while self.source.startswith("\\\n", position):
            position += 2
        return position

    def _command_open(self, position: int) -> int | None:
        if self.source[position] == "$":
            opening = self._after_line_continuations(position + 1)
            if self.source.startswith("(", opening):
                return opening
        return None

    def _expansion(self, start: int, depth: int, opening: int | None) -> int:
        if depth >= 64:
            raise ValueError("shell substitution nesting is too deep")
        source = self.source
        if opening is not None:
            second = self._after_line_continuations(opening + 1)
            if source.startswith("(", second):
                return self._arithmetic(second + 1, depth + 1)
            return self.commands(opening + 1, depth + 1, substitution=True)
        # Backticks remove these escapes at the outer substitution boundary.
        inner = []
        position = start + 1
        while position < len(source):
            char = source[position]
            if char == _BACKTICK:
                _ShellParser("".join(inner), self.command, self.redirect).commands(0, depth + 1)
                return position + 1
            if (char == "\\" and position + 1 < len(source)
                    and source[position + 1] in ("\\", "$", _BACKTICK)):
                position += 1
                char = source[position]
            inner.append(char)
            position += 1
        raise ValueError("unterminated shell command substitution")

    def _arithmetic(self, position: int, depth: int) -> int:
        source = self.source
        parens = 2
        while position < len(source):
            char = source[position]
            if char == "\\":
                position += 2
                continue
            opening = self._command_open(position)
            if opening is not None or char == _BACKTICK:
                position = self._expansion(position, depth, opening)
                continue
            parens += (char == "(") - (char == ")")
            position += 1
            if parens == 0:
                return position
        raise ValueError("unterminated shell arithmetic")

    def _word_at(self, start: int, depth: int, *, delimiter: bool) -> tuple[str, int]:
        source = self.source
        position = start
        double_quoted = False
        parts = []
        while position < len(source):
            char = source[position]
            if char in _WORD_END and not double_quoted:
                break
            if char == "\\":
                if position + 1 == len(source):
                    raise ValueError("trailing shell escape")
                parts.append(source[position:position + 2])
                position += 2
                continue
            if char == "'" and not double_quoted:
                end = source.find("'", position + 1)
                if end < 0:
                    raise ValueError("unterminated single-quoted shell word")
                parts.append(source[position:end + 1])
                position = end + 1
                continue
            if char == '"':
                double_quoted = not double_quoted
            opening = self._command_open(position)
            if opening is not None or char == _BACKTICK:
                if delimiter:
                    raise ValueError("unsupported shell heredoc delimiter")
                position = self._expansion(position, depth, opening)
                # The text of a substitution is a nested command, not part
                # of this word's quotes. Preserve the word's dynamic status.
                parts.append("$")
                continue
            parts.append(char)
            position += 1
        if double_quoted:
            raise ValueError("unterminated double-quoted shell word")
        return "".join(parts), position

    def _expand_heredoc(self, depth: int) -> None:
        # Quote characters in a heredoc body are literal. The expansion
        # itself starts a new shell context with its own quote rules.
        position = 0
        while position < len(self.source):
            char = self.source[position]
            if char == "\\" and self.source[position + 1:position + 2] in ("\\", "$", _BACKTICK):
                position += 2
            elif (opening := self._command_open(position)) is not None or char == _BACKTICK:
                position = self._expansion(position, depth, opening)
            else:
                position += 1

    def _heredocs(self, position: int, queue: list[tuple[str, bool, bool]], depth: int) -> int:
        source = self.source
        for delimiter, strip_tabs, quoted in queue:
            body = []
            line = ""
            while position < len(source):
                end = source.find("\n", position)
                if end == -1:
                    end = len(source)
                line += source[position:end]
                position = min(end + 1, len(source))
                if not quoted and end < len(source) and (len(line) - len(line.rstrip("\\"))) % 2:
                    line = line[:-1]
                    continue
                line = line.lstrip("\t") if strip_tabs else line
                if line == delimiter:
                    break
                if not quoted:
                    body.append(line)
                line = ""
            else:
                if line and not quoted:
                    body.append(line)
            if body:
                _ShellParser("\n".join(body), self.command, self.redirect)._expand_heredoc(depth)
        queue.clear()
        return position

    def commands(self, position: int, depth: int = 0, *, substitution: bool = False) -> int:
        source = self.source
        words = []
        heredocs = []
        pending = None
        comparison = False
        groups = 0
        cases: list[str] = []
        pattern_started = False
        pattern_groups = 0
        while position < len(source):
            match = _LEX.match(source, position)
            if match is None:
                kind = "word"
                token, position = self._word_at(position, depth, delimiter=pending in _HEREDOC)
            else:
                kind, token = match.lastgroup, match[0]
                position = match.end()
            if kind in ("space", "comment"):
                continue
            if comparison:
                comparison = token != "]]"
                continue
            if pending is not None:
                if kind == "word":
                    if pending in _HEREDOC:
                        quoted = any(char in token.replace("\\\n", "") for char in "'\"\\")
                        heredocs.append((_word(token), pending == "<<-", quoted))
                    elif self.redirect is not None:
                        self.redirect(pending, token)
                    pending = None
                    continue
                if pending not in _INPUT_REDIRECTS or pending in _HEREDOC:
                    raise ValueError("could not determine shell redirection target")
                pending = None
            if kind == "separator" and token == "\n" and heredocs:
                position = self._heredocs(position, heredocs, depth)

            phase = cases[-1] if cases else None
            if phase in ("selector", "in"):
                if kind == "separator" and token == "\n":
                    continue
                if kind != "word" or (phase == "in" and token != "in"):
                    raise ValueError("invalid shell case header")
                cases[-1] = "in" if phase == "selector" else "pattern"
                pattern_started = False
                pattern_groups = 0
                continue
            if phase == "pattern":
                if kind == "separator" and token == "\n":
                    continue
                if kind == "word" and token == "esac" and not pattern_started:
                    cases.pop()
                elif kind == "separator" and token == "(" and pattern_started:
                    pattern_groups += 1
                elif kind == "separator" and token == ")":
                    if pattern_groups:
                        pattern_groups -= 1
                    else:
                        cases[-1] = "body"
                pattern_started = True
                continue
            if kind == "word" and token in ("case", "esac") and _pipeline_start(words) == len(words):
                if token == "case":
                    cases.append("selector")
                    words.clear()
                    continue
                if phase == "body":
                    cases.pop()
                    words.clear()
                    continue

            if kind == "word" and token == "[[" and _pipeline_start(words) == len(words):
                comparison = True
                continue
            if kind == "redirect":
                pending = token.lstrip("0123456789")
            elif kind == "word":
                words.append(token)
            elif kind == "separator":
                self.command(words)
                words = []
                if phase == "body" and token in _CASE_TERMINATORS:
                    cases[-1] = "pattern"
                    pattern_started = False
                    pattern_groups = 0
                elif token == "(":
                    if source.startswith("(", position):
                        position = self._arithmetic(position + 1, depth)
                    else:
                        groups += 1
                elif token == ")":
                    if groups:
                        groups -= 1
                    elif substitution:
                        if cases:
                            raise ValueError("unresolved shell case in command substitution")
                        if heredocs:
                            raise ValueError("unresolved shell heredoc in command substitution")
                        return position
        if cases:
            raise ValueError("unterminated shell case statement")
        if substitution:
            raise ValueError("unterminated shell command substitution")
        if pending is not None and (pending not in _INPUT_REDIRECTS or pending in _HEREDOC):
            raise ValueError("missing shell redirection target")
        self.command(words)
        return position


def inspect_shell_commands(source: str, inspect: Callable[[list[str]], None]) -> None:
    """Visit shell command words, including commands inside shell expansions."""
    def command(words: list[str]) -> None:
        words = words[_pipeline_start(words, assignments=True):]
        if words:
            inspect([_word(word) for word in words])

    _ShellParser(source, command).commands(0)


def shell_targets(command: str) -> list[tuple[str, str]]:
    if "\x00" in command:
        raise ValueError("null byte in shell command")
    targets: list[tuple[str, str]] = []
    _ShellParser(command, lambda words: targets.extend(_command_targets(words)),
                 lambda operator, word: _redirect_path(operator, word, targets)).commands(0)
    return list(dict.fromkeys(targets))
