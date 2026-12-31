"""Ephemeral tmux transports and legacy target admission from existing truth.

No socket registry, mode selector, SQLite reads or new client journal.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import time
import threading
import weakref

_MODULES = {}
_CACHE_LOCK = threading.RLock()


def module_api(name):
    """Load code once per consumer process; placement/live data stays fresh."""
    with _CACHE_LOCK:
        if name not in _MODULES:
            path = Path(__file__).with_name(name + ".py")
            if name == "terminal_state" and not path.is_file():
                path = Path(__file__).resolve().parents[2]/"dashboard/terminal_state.py"
            _MODULES[name] = runpy.run_path(str(path))
        return _MODULES[name]

class RuntimeAPIView:
    """Expose process observation helpers needed by legacy admission."""
    def __getitem__(self,name):
        return module_api('process_observation')[name]


def runtime_api_view():
    return RuntimeAPIView()


SPEC = json.loads(Path(__file__).with_name('runtime_tmux_contract.json').read_text())
CONTRACT = SPEC['contract']
CAPABILITIES = [name for name in SPEC['capabilities'] if not name.startswith('global-target-')]
OPERATIONS = tuple(SPEC['operations'])
REASONS = SPEC['reasons']


class TargetError(RuntimeError):
    pass


class _PinnedIdentity(tuple):
    """Keep an unlinked Linux socket's inode allocated while its identity is live."""

    class _Owner:
        """Tuples cannot themselves be weakly referenced."""


def _pin_socket(path, identity, changed):
    if identity is None or not hasattr(os, 'O_PATH'):
        return identity
    pinned = _PinnedIdentity(identity)
    pinned._owner = _PinnedIdentity._Owner()
    try:
        fd = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if not stat.S_ISSOCK(info.st_mode) or (info.st_dev, info.st_ino) != identity[-2:]:
                raise TargetError(changed)
            weakref.finalize(pinned._owner, os.close, fd)
        except BaseException:
            os.close(fd)
            raise
    except OSError as exc:
        raise TargetError(changed) from exc
    return pinned


def result_schema(name):
    fields = SPEC['result_fields'][name]
    properties = {key: SPEC['result_properties'][key] for key in fields}
    if 'reason' in properties:properties['reason']={'enum':list(REASONS)}
    if 'capabilities' in properties:properties['capabilities']={'const':CAPABILITIES}
    if 'ok' in properties:
        properties['ok'] = {'const': name != 'error'}
    if 'allowed' in properties:
        properties['allowed'] = {'const': name != 'error'}
    if name == 'legacy-target':
        properties['server_pid'] = {'type':'integer','minimum':1}
    result = {'type':'object','additionalProperties':False,'required':fields,'properties':properties}
    if name == 'error':
        return {'anyOf':[{**result,'properties':{**properties,
            'reason':{'enum':[r for r,k in REASONS.items() if k==kind]},
            'failure_kind':{'const':kind}}} for kind in ('target','transport','helper')]}
    return result


def print_result(value, name):
    root = Path(__file__).resolve().parents[2]
    installed = Path(__file__).with_name('schema_contract.py')
    validator = runpy.run_path(str(installed if installed.is_file() else
        root / 'packages/agentstack_mail/src/agentstack_mail/schema_contract.py'))
    validator['validate_schema'](value, result_schema(name))
    print(json.dumps(value, ensure_ascii=False))


def check_pinned_transport(pinned, reply):
    """Compare validated replies; the returned pin lives only in consumer memory."""
    if any(pinned[key] != reply[key] for key in ('transport','socket_path','argv')):
        raise TargetError('TMUX_SOCKET_CHANGED')
    if pinned['server_pid'] is not None and pinned['server_pid'] != reply['server_pid']:
        raise TargetError('TMUX_SOCKET_CHANGED')
    return {**pinned,'server_pid':reply['server_pid']}


def lstat_if_present(path):
    return module_api('legacy_consumer')['lstat_if_present'](path)


def private_directory(path, *, create=False):
    path = Path(path)
    if create:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_mode & 0o700 != 0o700
            or path.resolve() != path):
        raise TargetError('TMUX_DIRECTORY_UNSAFE')
    return path


def validate_socket(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise TargetError('TMUX_SOCKET_UNSAFE')
    try:
        private_directory(path.parent)
        info = path.lstat()
    except OSError as exc:
        raise TargetError('TMUX_SOCKET_UNSAFE') from exc
    # tmux itself creates 0660 sockets. The UID-owned 0700 parent prevents
    # group traversal; never chmod somebody's existing server socket.
    if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o007 or info.st_mode & 0o600 != 0o600):
        raise TargetError('TMUX_SOCKET_UNSAFE')
    return info.st_dev, info.st_ino


class Transport:
    def __init__(self, socket_path, *, binary=None, run=None, allow_absent=False):
        self.path = Path(socket_path)
        self.binary = binary or shutil.which('tmux')
        if not self.binary:
            raise TargetError('TMUX_UNAVAILABLE')
        self.run = subprocess.run if run is None else run
        if allow_absent and lstat_if_present(self.path) is None:
            if not self.path.is_absolute() or self.path.resolve() != self.path:
                raise TargetError('TMUX_SOCKET_UNSAFE')
            if lstat_if_present(self.path.parent) is not None:
                private_directory(self.path.parent)
            self.identity = None
        else:
            self.identity = validate_socket(self.path)

    @property
    def identity(self):
        return self._identity

    @identity.setter
    def identity(self, value):
        # A successful new-session may also replace a stale socket.
        self._identity = _pin_socket(self.path, value, 'TMUX_SOCKET_CHANGED')

    @property
    def argv(self):
        return [self.binary, '-S', str(self.path)]

    def command(self, *args, deadline=None, input=None):
        if self.identity is None:
            raise TargetError('TMUX_TARGET_UNAVAILABLE')
        if validate_socket(self.path) != self.identity:
            raise TargetError('TMUX_SOCKET_CHANGED')
        timeout = 5 if deadline is None else min(5, deadline - time.monotonic())
        if timeout <= 0:
            raise TargetError('TMUX_TARGET_UNAVAILABLE')
        env = {k: v for k, v in os.environ.items() if k not in ('TMUX', 'TMUX_PANE')}
        # Only the tmux client needs UTF-8; C clients sanitize TAB in formats.
        env.pop('LC_ALL', None)
        env['LC_CTYPE'] = 'C.UTF-8'
        try:
            result = self.run([*self.argv, *args], capture_output=True, text=True,
                              timeout=timeout, env=env, **({'input':input} if input is not None else {}))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TargetError('TMUX_TARGET_UNAVAILABLE') from exc
        if validate_socket(self.path) != self.identity:
            raise TargetError('TMUX_SOCKET_CHANGED')
        return result

    def public(self):
        # A delta, not inherited credentials or a second environment record.
        return {'transport': 'legacy-default', 'socket_path': str(self.path),
                'argv': self.argv, 'environment_unset': ['TMUX', 'TMUX_PANE'],
                'server_pid': getattr(self, 'server_pid', None)}


def legacy_endpoint(*, environ=None):
    """The socket path (and inherited server PID) legacy_transport resolves, with
    no process and no socket check. A caller that keeps a transport compares
    its socket with this path to know the environment still names it."""
    env = os.environ if environ is None else environ
    inherited = env.get('TMUX')
    server_pid = None
    if inherited:
        parts = inherited.rsplit(',', 2)
        if len(parts) != 3 or not parts[1].isdigit():
            raise TargetError('LEGACY_TMUX_TRANSPORT_UNAVAILABLE')
        path = Path(parts[0])
        server_pid = parts[1]
    else:
        base = Path(env.get('TMUX_TMPDIR') or '/tmp').resolve()
        path = base / ('tmux-' + str(os.getuid())) / 'default'
    # Resolve the /tmp alias, while retaining no-symlink validation below the
    # trusted temp directory. Do not silently resolve a substituted socket.
    if str(path).startswith('/tmp/'):
        path = Path('/tmp').resolve() / path.relative_to('/tmp')
    global_parent = Path('/tmp').resolve() / ('orrery-tmux-' + str(os.getuid()))
    if path.parent == global_parent:
        raise TargetError('GLOBAL_TMUX_LEGACY_CONSUMER_REFUSED')
    return path, server_pid


def legacy_transport(*, run=None, binary=None, environ=None):
    """Resolve once at consumer bootstrap; subsequent calls use explicit -S.

    An inherited custom endpoint must prove its exact socket/server PID. A
    dedicated global endpoint can never become a legacy consumer endpoint.
    """
    env = os.environ if environ is None else environ
    inherited = env.get('TMUX')
    path, server_pid = legacy_endpoint(environ=env)
    transport = Transport(path, binary=binary, run=run, allow_absent=not inherited)
    if transport.identity is None:
        # Read-only bootstrap of an actually absent default endpoint.
        return transport
    # tmux replaces control characters (including TAB) under a C-locale client.
    result = transport.command('display-message', '-p', '#{socket_path}|#{pid}')
    if module_api('legacy_consumer')['server_absent'](result):
        # A safe stale socket is an empty server, not an unknown transport.
        # Only inventory reads consume this result; targets still need proof.
        return transport
    fields = result.stdout.strip().rsplit('|', 1)
    if (result.returncode or len(fields) != 2 or not fields[1].isdigit()
            or Path(fields[0]) != path or (server_pid and fields[1] != server_pid)):
        raise TargetError('LEGACY_TMUX_TRANSPORT_UNAVAILABLE')
    transport.server_pid = int(fields[1])
    return transport


def panes(transport, *, session=None, pane=None, window=None, all_panes=False, deadline=None):
    if sum(value is not None for value in (session,pane,window)) + bool(all_panes) != 1:
        raise TargetError('TMUX_TARGET_INPUT_INVALID')
    if all_panes:
        args = ['list-panes', '-a']
    elif session is not None:
        if not isinstance(session, str) or not session or any(c in session for c in '\r\n\0:'):
            raise TargetError('TMUX_TARGET_INPUT_INVALID')
        args = ['list-panes', '-s', '-t', session if re.fullmatch(r'\$[0-9]+',session) else '=' + session]
    elif window is not None:
        if not isinstance(window,str) or re.fullmatch(r'@[0-9]+',window) is None:
            raise TargetError('TMUX_TARGET_INPUT_INVALID')
        args = ['list-panes', '-t', window]
    else:
        if not isinstance(pane, str) or re.fullmatch(r'%[0-9]+', pane) is None:
            raise TargetError('TMUX_TARGET_INPUT_INVALID')
        args = ['display-message', '-p', '-t', pane]
    fmt = '#{session_id}\t#{session_name}\t#{pane_id}\t#{pane_pid}'
    result = transport.command(*args, '-F', fmt, deadline=deadline) if pane is None else transport.command(*args, fmt, deadline=deadline)
    if result.returncode:
        raise TargetError('TMUX_TARGET_UNAVAILABLE')
    rows = []
    for line in result.stdout.splitlines():
        fields = line.split('\t')
        if (len(fields) != 4 or re.fullmatch(r'\$[0-9]+', fields[0]) is None
                or re.fullmatch(r'%[0-9]+', fields[2]) is None
                or not fields[3].isdigit() or int(fields[3]) < 1
                or (session is not None and (fields[0] if re.fullmatch(r'\$[0-9]+',session) else fields[1]) != session)
                or (pane is not None and fields[2] != pane)):
            raise TargetError('TMUX_TARGET_UNAVAILABLE')
        rows.append(dict(session_id=fields[0], session=fields[1], pane_id=fields[2], pid=int(fields[3])))
    if not rows:
        raise TargetError('TMUX_TARGET_UNAVAILABLE')
    return rows


# cockpit (gyroid-eth/orrery bridge/runtime_target.py) compatibility entry points; global storage no longer exists, so always empty.
def installed_hints(home, deadline):
    del home, deadline
    return {}


def global_proofs(client_home, *, api=None, deadline=None):
    del client_home, api, deadline
    return []


def legacy_admission(transport, client_home, *, session=None, pane=None, window=None,
                     operation='capture', api=None, proof_reader=None, deadline=None):
    del client_home, proof_reader
    if operation not in OPERATIONS:
        raise TargetError('TMUX_OPERATION_INVALID')
    if api is None:
        api = module_api('process_observation')
    deadline = time.monotonic() + 5 if deadline is None else deadline
    targets = panes(transport, session=session, pane=pane, window=window, deadline=deadline)
    # A session-wide destructive operation protects every constituent pane.
    if operation == 'kill-session' and session is None:
        targets = panes(transport, session=targets[0]['session'], deadline=deadline)
    for target in targets:
        start = api['process_start'](target['pid'], deadline=deadline)
        if not start or start == 'absent':
            raise TargetError('TMUX_TARGET_UNAVAILABLE')
        target['process_start'] = start
    # Re-read socket and actual pane membership after checking process starts.
    after = panes(transport, session=session, pane=pane, window=window, deadline=deadline)
    if operation == 'kill-session' and session is None:
        after = panes(transport, session=after[0]['session'], deadline=deadline)
    expected = [{k: v for k, v in row.items() if k != 'process_start'} for row in targets]
    if after != expected:
        raise TargetError('TMUX_TARGET_CHANGED')
    for target in targets:
        if api['process_start'](target['pid'], deadline=deadline) != target['process_start']:
            raise TargetError('TMUX_TARGET_CHANGED')
    digest = hashlib.sha256(json.dumps([transport.public(), targets], sort_keys=True).encode()).hexdigest()
    return {'contract': CONTRACT, 'ok': True, 'allowed': True, 'operation': operation,
            **transport.public(), 'panes': targets, 'state_sha256': digest}


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('capabilities')
    sub.add_parser('legacy-transport')
    admit = sub.add_parser('legacy-target')
    selection = admit.add_mutually_exclusive_group(required=True)
    selection.add_argument('--session')
    selection.add_argument('--pane')
    selection.add_argument('--window')
    admit.add_argument('--operation', choices=OPERATIONS, required=True)
    options = parser.parse_args(argv)
    try:
        if options.command == 'capabilities':
            value = {'contract': CONTRACT, 'capabilities': CAPABILITIES}
        else:
            transport = legacy_transport()
            if options.command == 'legacy-transport':
                value = {'contract': CONTRACT, 'ok': True, **transport.public()}
            else:
                home = Path(os.environ.get('AGENTSTACK_HOME', str(Path.home() / '.agentstack')))
                value = legacy_admission(transport, home, session=options.session,
                                         pane=options.pane, window=options.window, operation=options.operation)
        print_result(value, options.command)
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc,TargetError) and str(exc) in REASONS else 'TMUX_HELPER_FAILED'
        print_result({'contract':CONTRACT,'ok':False,'allowed':False,'reason':reason,
                      'failure_kind':REASONS[reason]},'error')
        return 70 if reason=='TMUX_HELPER_FAILED' else 2

def compact_readiness(text,provider):
    return module_api('terminal_state')['compact_readiness'](text,provider)

def compact_refusal(readiness):
    return module_api('terminal_state')['compact_refusal'](readiness)


EXIT_INPUT_UNCONFIRMED = (
    "Cannot confirm an empty agent input (reason unknown). Check the terminal, "
    "then try Exit again only when the input is empty.")
EXIT_VIEW_OPEN = (
    "A status or selection screen is open. Close it manually (Esc), then try Exit again.")
EXIT_DRAFT_PRESENT = (
    "An unsent input is still present. Save or clear it manually, then try Exit again.")
EXIT_APPROVAL_WAITING = (
    "An approval or question is waiting for your response. Review it in the terminal, then try Exit again.")
# do_exit() then looks for a limit screen, which it can close itself.
EXIT_INPUT_REFUSALS = (EXIT_INPUT_UNCONFIRMED, EXIT_VIEW_OPEN, EXIT_DRAFT_PRESENT, EXIT_APPROVAL_WAITING)
EXIT_COMMAND_UNCONFIRMED = (
    "Cannot confirm /exit in the agent input. Check the terminal before trying Exit again.")
EXIT_AGENT_WORKING = "The agent is working. Wait for its input prompt and try Exit again."
EXIT_INPUT_BUSY = "The agent input is in use. Try Exit again."
EXIT_NEEDS_TMUX_38 = (
    "Exit needs tmux 3.8 or later for Claude Code, Codex, Hermes, and Antigravity. "
    "Update tmux and restart its server, or close the agent from its terminal.")
EXIT_GENERATION_UNREADABLE = (
    "Exit could not verify the pane's output generation. Try Exit again.")

_TMUX_VERSION = re.compile(
    r'^(?:tmux\s+)?(?:next-)?v?(\d+)\.(\d+)(?:\.\d+)?(?:[-+]?[A-Za-z][A-Za-z0-9._-]*)?$')


def tmux_version_at_least_38(value):
    """Compare a whole tmux version string, including 3.7c or next-3.9."""
    match = _TMUX_VERSION.fullmatch((value or '').strip())
    if match is None:
        # A bare major, or text such as unknown-2, is not a version proof.
        return None
    return (int(match[1]), int(match[2])) >= (3, 8)


def _exit_running(view, state):
    # Hermes can hide its timer and draw slash candidates below the lower rule.
    return state == 'work' or bool(view and (view.running or getattr(view, 'hermes_busy', False)))


def terminal_exit_guard(view, plain, *, activity=None, modal_activity=None,
                        interrupt_key=None, prepared=False, running=None, state=None):
    """Return the reason to keep /exit out of a captured editor, or None.

    This is the shared refusal policy used by the dashboard exit path and by
    the redacted replay tests. ``view`` is the pane parser frame, ``plain`` the
    SGR-stripped screen rows.
    """
    if view is None or not view.editor:
        return 'input-not-found'
    if view.scrolled:
        return 'editor-scrolled'
    if view.draft_continues:
        return 'draft-continues'
    if state is None and activity is not None:
        state = activity('\n'.join(plain))
    if running is None:
        running = _exit_running(view, state)
    if modal_activity is not None and modal_activity(plain):
        return 'modal-open'
    if state in ('ask', 'question'):
        return 'agent-waiting'
    if running and (not interrupt_key or prepared):
        return 'agent-working'
    return None


def exit_input_diagnostic(view, plain, modal_activity, *, state=None):
    """Explain a captured refusal; never use this to authorize terminal input."""
    # A complete native modal may have no parseable composer. The existing
    # provider activity classifier already distinguishes current Hermes/DSH
    # approval and question chrome from transcript output.
    if state in ('ask', 'question'):
        return EXIT_APPROVAL_WAITING
    if view is None:
        return None
    # Codex /status can be parsed as a nonempty editor from an earlier prompt.
    # Require both the native title and the current footer, not just a word
    # from scrollback. OSC8 is stripped by the caller.
    rows = [row.strip() for row in plain if row.strip()]
    if (rows and rows[-1].endswith('esc close')
            and rows[-1].startswith('←/→ tabs · ↑/↓/j/k select · c copy all ·')
            and any(re.fullmatch(r'>_ Session status(?:\s+v[0-9][\w.\-]*)?', row)
                    for row in rows)):
        return EXIT_VIEW_OPEN
    # A verified current model picker is a selection, not an approval.
    # Only match the full numbered menu and its closing controls, never
    # a title or a historical picker followed by a normal input.
    if rows and rows[-1] == 'Enter to select · Esc to cancel':
        picker = next((i for i in range(len(rows) - 2, max(-1, len(rows) - 40), -1)
                       if rows[i] == 'Select a model'), None)
        if picker is not None:
            choices = rows[picker + 1:-1]
            if (len(choices) >= 2
                    and all(re.fullmatch(r'[>›❯]?\s*[1-9]\d*\.\s+\S.*', row)
                            for row in choices)
                    and sum(row.startswith(('>', '›', '❯')) for row in choices) == 1):
                return EXIT_VIEW_OPEN
    if modal_activity(plain) in ('ask', 'question'):
        return EXIT_APPROVAL_WAITING
    if view.slash_view:
        return EXIT_VIEW_OPEN
    if module_api('terminal_state')['codex_menu']('\n'.join(plain)):
        return EXIT_VIEW_OPEN  # Its chosen row looks like a draft.
    # A nonempty parsed composer is sufficient even if the command picker is
    # visible below it. Never expose the draft itself in an API error.
    if (view.editor and view.draft and not view.waiting and not view.scrolled
            and not view.draft_continues and not view.dsh_clipped and not view.bottom_clipped):
        return EXIT_DRAFT_PRESENT
    if view.editor and view.selected:
        return EXIT_VIEW_OPEN
    return None


def terminal_exit_state(command, pane, activity):
    """Read the pane once: ready, working, waiting, draft, typed, typed-later or unknown. Sends nothing.

    typed is an input of only /exit outside a turn, on a screen where its Enter can still be guarded.
    typed-later is the same text while Enter has to wait.
    """
    submission = module_api('pane_submission')
    seen = []
    view = submission['capture'](command, pane, on_frame=lambda _metadata, lines: seen.extend(lines))
    plain = [submission['SGR'].sub('', line) for line in seen]
    state = activity('\n'.join(plain))
    if state in ('ask', 'question') or module_api('terminal_state')['current_modal_activity'](
            [submission['OSC8'].sub('', line) for line in plain]):
        return 'waiting'
    # A limit menu of Codex looks like a draft. Exit itself knows how to leave it.
    if view is None or not view.editor or module_api('terminal_state')['codex_limit_menu']('\n'.join(plain)):
        return 'unknown'
    working = _exit_running(view, state)
    if view.empty:
        return 'working' if working else 'ready'
    if view.draft != '/exit':
        return 'draft'
    return ('typed' if submission['left_draft'](view, '/exit') and not working
            and (view.has_output_generation or view.selected) else 'typed-later')


def submit_terminal_exit(command, admit, pane, *, interrupt_key=None, activity=None, on_refusal=None,
                         on_submit_key=None, own_draft=False, on_typed=None):
    """Authorize the submission key before dispatch and report a proven guard refusal.

    ``on_typed(left)`` hears that /exit was typed and its Enter was not sent. ``left`` holds only
    when tmux took the text, Exit did not take it back, and no later look showed the input without it.
    """
    submission = module_api('pane_submission')
    modal_activity = module_api('terminal_state')['current_modal_activity']
    entered = interrupted = prepared = running = False
    typed = left = shown = False
    reason = 'input_not_found'
    last_capture = refused_capture = None
    last_view_has_generation = last_view_editor = None
    refused_has_generation = refused_editor = None
    last_diagnostic = refused_diagnostic = None
    guard = None

    def guarded_command(*args, **kwargs):
        nonlocal entered, running, last_capture, guard, typed, left, shown
        nonlocal last_view_has_generation, last_view_editor, last_diagnostic
        if args[0] == 'display-message':
            last_capture = None
            last_diagnostic = None
        key = None
        if len(args) == 4 and args[:3] == ('send-keys', '-t', pane):
            key = args[3]
        elif (len(args) == 7 and args[:4] == ('if-shell', '-F', '-t', pane)
              and args[6] == f"display-message -p {submission['KEY_REFUSED']}"):
            if args[5] in (f'send-keys -t {pane} C-m', f'send-keys -t {pane} Tab'):
                key = args[5].rsplit(' ', 1)[1]
        there, erases = left, args[0] == 'if-shell' and ' BSpace' in args[5]
        if args[0] == 'paste-buffer' or erases:
            typed, left = True, False  # Without an answer nobody can tell whose text comes next.
        result = command(*args, **kwargs)
        if args[0] == 'paste-buffer':
            left = not result.returncode
        elif erases and (result.stdout or '').strip() == submission['KEY_REFUSED']:
            left = there  # tmux proved that these keys never ran.
        if not result.returncode and key in ('C-m', 'Tab'):
            if (result.stdout or '').strip() == submission['KEY_REFUSED']:
                if on_submit_key is not None and args[0] == 'if-shell':
                    on_submit_key(False)
            elif key == 'C-m':
                entered = True
        if args[0] == 'display-message' and not result.returncode:
            capture = submission['capture_text'](result.stdout or '', verify=args.count(';') == 2)
            if capture is None:
                return subprocess.CompletedProcess(args, 1, '', '')
            metadata, screen = capture
            fields = metadata.split('\t')
            # Record the raw refusal frame before parsing, so a parser failure
            # cannot lose the evidence that was just captured.
            if on_refusal and len(fields) in (11, 12, 13, 14):
                width, height = fields[10:12] if len(fields) >= 13 else fields[-2:]
                if (fields[2] == pane
                        and all(value.isdigit() for value in (width, height, fields[4], fields[5], fields[6]))):
                    last_capture = dict(pane=pane, width=int(width), height=int(height),
                                        cursor_x=int(fields[6]), cursor_y=int(fields[4]),
                                        pane_in_mode=int(fields[5]), ansi=screen)
            lines = screen.splitlines()
            view = submission['frame'](metadata, lines, pane, agy_paste='/exit' if left else '')
            last_view_has_generation = (bool(view.has_output_generation)
                                        if view is not None else None)
            last_view_editor = view.editor if view is not None else None
            if left and view is not None and view.draft is not None:
                left = view.draft == '/exit' or not shown  # Not drawn yet, or somebody took it away.
                shown = shown or view.draft == '/exit'
            plain = [submission['SGR'].sub('', line) for line in lines]
            state = activity('\n'.join(plain)) if activity else None
            last_diagnostic = lambda: exit_input_diagnostic(  # Asked only once Exit is refused.
                view, [submission['OSC8'].sub('', line) for line in plain], modal_activity, state=state)
            running = _exit_running(view, state)
            refused = terminal_exit_guard(
                view, plain, activity=activity, modal_activity=modal_activity,
                interrupt_key=interrupt_key, prepared=prepared, running=running, state=state)
            guard = refused
            if refused:
                return subprocess.CompletedProcess(args, 1, '', '')
        return result

    def admitted():
        nonlocal interrupted, prepared
        if not admit():
            return False
        if interrupt_key and not prepared:
            view = submission['capture'](guarded_command, pane)
            if not view or not view.empty:
                return False
            prepared = True
            if running:
                if command('send-keys', '-t', pane, interrupt_key).returncode:
                    return False
                interrupted = True
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    idle = submission['capture'](guarded_command, pane)
                    if idle and idle.identity == view.identity and idle.empty:
                        return True
                    time.sleep(submission['POLL'])
                return False
        return True

    def on_wait(value):
        nonlocal reason, refused_capture, refused_has_generation, refused_editor, refused_diagnostic
        reason = value
        refused_capture = last_capture
        refused_has_generation = last_view_has_generation
        refused_editor = last_view_editor
        refused_diagnostic = last_diagnostic

    def prepare_submit_key():
        return on_submit_key(True)

    def server_version():
        try:
            observed = command('display-message', '-p', '-t', pane, '#{version}')
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return None
        if observed is None or observed.returncode:
            return None
        return tmux_version_at_least_38(observed.stdout)

    status = submission['submit'](guarded_command, admitted, pane, '/exit', on_wait=on_wait,
                                  discard_unsubmitted=True, own_draft=own_draft,
                                  before_submit_key=prepare_submit_key if on_submit_key is not None else None)
    if entered:
        return None, interrupted
    if typed and on_typed:
        on_typed(left)
    if on_refusal:
        # The submission only sees a failed capture. Record why it was withheld.
        on_refusal(guard if reason == 'input_not_found' and guard in {'agent-working', 'agent-waiting', 'modal-open'}
                   else reason, refused_capture)
    if status == 'unknown':
        return EXIT_COMMAND_UNCONFIRMED, interrupted
    if reason == 'pane_locked':
        return EXIT_INPUT_BUSY, interrupted
    if (status == 'refused' and reason in {'input_not_found', 'editor_not_empty', 'editor_waiting'}
            and refused_diagnostic and (explained := refused_diagnostic())):
        return explained, interrupted
    if running:
        return EXIT_AGENT_WORKING, interrupted
    if (reason == 'completion_generation_unavailable'
            and refused_has_generation is False
            and refused_editor in {'agy', 'claude', 'codex', 'hermes'}):
        version = server_version()
        if version is False:
            return EXIT_NEEDS_TMUX_38, interrupted
        # A missing field is not proof of an old tmux: the version may be new,
        # or unreadable, or the generation may have been lost in transport.
        return EXIT_GENERATION_UNREADABLE, interrupted
    return EXIT_INPUT_UNCONFIRMED, interrupted

def _text_refusal(reason, what='effort'):
    if reason in ('agent_working', 'agent-working'):
        if what == 'speed':
            return 'You can switch speed after the current turn ends.'
        return 'The agent is busy. Wait for its input prompt and try again.'
    if reason in ('agent-waiting', 'modal-open', 'editor_waiting', 'editor_compacting'):
        return 'The agent is waiting for an answer. Finish that first.'
    if reason in ('editor_not_empty', 'draft-continues', 'draft_not_confirmed', 'editor_changed',
                  'screen_changed_before_key'):
        return 'The agent has an unsent draft. Clear it and try again.'
    if reason in ('pane_locked',):
        return 'The agent input is in use. Try again.'
    if reason in ('pane_changed', 'input_not_found', 'input-not-found', 'editor-scrolled'):
        return "The agent's terminal changed. Try again."
    return f'The {what} command could not be sent. Try again.'


def submit_terminal_text(command, admit, pane, text, *, activity=None, deadline=None,
                         what='effort', while_working=False):
    """Send one non-Mail line (an effort or speed command) without bypassing the guard.

    The pane submission protocol refuses a working agent, an approval or question
    prompt, an existing draft, a slash picker that cannot be verified, and a
    pane whose launch changed. ``admit`` re-checks the same launch immediately
    before any key is sent. Returns ``None`` only when the editor confirmed the
    submission; otherwise a short reason the dashboard can show as-is.

    ``what`` names the command in that reason. ``while_working`` lets a command
    Codex runs at once during a turn through while it is working; approvals,
    questions, drafts and a changed pane still refuse it.
    """
    submission = module_api('pane_submission')
    modal_activity = module_api('terminal_state')['current_modal_activity']
    entered = False
    reason = 'input_not_found'

    # The submission guard intentionally sends Mail while a turn is running.
    # An effort command must not: check the existing modal/screen parser first,
    # before any paste can land in an approval prompt.
    observed = {}

    def remember(metadata, lines):
        observed.update(metadata=metadata, lines=lines)

    try:
        view = submission['capture'](command, pane, on_frame=remember)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        view = None
    if observed:
        plain = [submission['SGR'].sub('', line) for line in observed['lines']]
        state = activity('\n'.join(plain)) if activity else None
        runs_now = while_working and bool(view) and view.editor == 'codex'
        refused = terminal_exit_guard(
            view, plain, activity=activity, modal_activity=modal_activity,
            running=not runs_now and (bool(view and view.running) or state == 'work'), state=state)
        if refused:
            return _text_refusal(refused, what)

    def guarded_command(*args, **kwargs):
        nonlocal entered
        result = command(*args, **kwargs)
        key = None
        if len(args) == 4 and args[:3] == ('send-keys', '-t', pane):
            key = args[3]
        elif (len(args) == 7 and args[:4] == ('if-shell', '-F', '-t', pane)
              and args[6] == f"display-message -p {submission['KEY_REFUSED']}"):
            if args[5] in (f'send-keys -t {pane} C-m', f'send-keys -t {pane} Tab'):
                key = args[5].rsplit(' ', 1)[1]
        if (not result.returncode and key in ('C-m', 'Tab')
                and (result.stdout or '').strip() != submission['KEY_REFUSED']):
            entered = True
        return result

    def on_wait(value):
        nonlocal reason
        reason = value

    status = submission['submit'](guarded_command, admit, pane, text,
                                  agy_proof=view.agy_idle_proof if view else None,
                                  require_idle=True, discard_unsubmitted=True,
                                  on_wait=on_wait, deadline=deadline, while_working=while_working)
    if status == 'accepted':
        return None
    if status == 'unknown' and entered:
        return f'The {what} command was sent, but the agent did not confirm it. Check its prompt.'
    return _text_refusal(reason, what)


def LegacyConsumer(*args,**kwargs):
    return module_api('legacy_consumer')['LegacyConsumer'](*args,transport_api=globals(),**kwargs)

if __name__ == '__main__':
    raise SystemExit(main())
