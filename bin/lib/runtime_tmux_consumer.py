"""Private legacy adapter: resolve once, re-admit actual target before effects."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import runpy
import stat
import sys
import tempfile
import time


MESSAGE_KEY = re.compile(r'[1-9][0-9]{0,18}')


def _signal_message_id(path):
    """Read the message id from our own signal, never from an inbox."""
    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
        value = (data.get('message') or {}).get('id')
        if str(value).isdigit():
            return int(value)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    try:
        stem = Path(path).stem
        if stem.isdigit():
            return int(stem)
    except (OSError, ValueError):
        pass
    return None


def _signal_identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return f'{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_size}'


class _NotificationHandoff:
    """Persist the watcher handoff before sending bytes to the editor."""

    def __init__(self, path, identity, key):
        self.signal = Path(path)
        self.identity = identity
        self.key = key
        self.pasted_here = False
        runtime = Path(os.environ.get('AGENTSTACK_RUNTIME_DIR', str(Path.home()/'.agentstack/runtime')))
        self.state = runtime / 'notify-state.json'

    def record_draft_failure(self, metadata, lines):
        """Replace the private sample with the viewport used by the failed check."""
        fields = metadata.split('\t')
        sample = {
            'key': self.key,
            'epoch': time.time(),
            'pane': fields[2],
            'cursor_x': int(fields[6]),
            'cursor_y': int(fields[4]),
            'first_row': max(0, len(lines) - 20),
            'lines': [line[:1024] for line in lines[-20:]],
        }
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.state.parent,
                                             prefix='.notify-last-draft-', delete=False) as handle:
                tmp = Path(handle.name)
                json.dump(sample, handle)
            tmp.replace(self.state.with_name('notify-last-draft.json'))
        except OSError:
            # A diagnostic write must leave delivery and retry decisions intact.
            pass
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def current(self):
        identity = _signal_identity(self.signal)
        # fetch_inbox can unlink the signal while the editor draws our paste.
        # Only the call that actually pasted may finish without that signal.
        if self.pasted_here and identity is None and not os.path.lexists(self.signal):
            return True
        return identity is not None and identity == self.identity

    @contextmanager
    def _entry(self):
        import fcntl

        with open(str(self.state) + '.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                state = json.loads(self.state.read_text(encoding='utf-8'))
            except FileNotFoundError:
                state = {}
            if not isinstance(state, dict):
                raise ValueError('invalid watcher state')
            entry = state.setdefault(self.key, {})
            if not isinstance(entry, dict):
                raise ValueError('invalid watcher entry')
            yield state, entry

    def _save(self, state):
        tmp = self.state.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(self.state)

    def _active(self, entry):
        return self.current() and entry.get('last_result') != 'success' and not entry.get('terminal')

    def claim_codex(self, view, text):
        agent, _, key = self.key.rpartition(':')
        if (not MESSAGE_KEY.fullmatch(key) or self.signal.name != f'{key}.signal'
                or self.signal.parent.name != agent or self.signal.parent.parent.name != 'agents'):
            return self.claim(resuming=False)
        paste = {'pane': [str(view.socket), view.server, view.pane, view.process],
                 'signal': self.identity, 'observed': int(time.time()), 'observation_ttl': 120,
                 'chars': len(text)}
        return self.claim(resuming=False, codex_paste=paste)

    def _prior_codex_paste(self, state, candidate):
        agent = self.signal.parent.name
        for key, previous in state.items():
            if key == self.key or not isinstance(previous, dict) or previous.get('agent') != agent:
                continue
            if previous.get('terminal') or previous.get('last_result') == 'success':
                continue
            paste = previous.get('codex_paste')
            previous_key = previous.get('msg_key')
            if (not isinstance(paste, dict) or paste.get('pane') != candidate['pane']
                    or not isinstance(previous_key, str) or not MESSAGE_KEY.fullmatch(previous_key)):
                continue
            signal = _signal_identity(self.signal.with_name(f'{previous_key}.signal'))
            if signal is not None and signal == paste.get('signal'):
                observed, ttl = paste.get('observed'), paste.get('observation_ttl')
                recent = (type(observed) is int and type(ttl) is int
                          and 0 <= candidate['observed'] - observed <= ttl)
                # A late capsule with the same count would still be ambiguous
                # after the observation expires. Leave that attempt pending.
                if recent or paste.get('chars') == candidate['chars']:
                    return True
        return False

    def claim(self, *, resuming, codex_paste=None):
        with self._entry() as (state, entry):
            if not self._active(entry):
                return False
            if entry.get('editor_submit_attempted'):
                return False
            if codex_paste is not None and not resuming and self._prior_codex_paste(state, codex_paste):
                return False
            if entry.get('editor_handoff_epoch'):
                return resuming
            old_failure = (entry.get('last_result') == 'submit_failed'
                           and entry.get('wait_reason') in {
                               'draft_not_confirmed', 'enter_not_confirmed', 'enter_failed', 'paste_failed',
                           }
                           and not entry.get('editor_rearmed'))
            if resuming and not old_failure:
                return False
            entry['editor_handoff_epoch'] = int(time.time())
            entry.pop('editor_rearmed', None)
            if codex_paste is not None and not old_failure:
                agent, _, key = self.key.rpartition(':')
                entry.update(agent=agent, msg_key=key, codex_paste=codex_paste)
            self._save(state)
            return resuming or not old_failure

    def rearm(self):
        """Allow one fresh paste when the Mail is unread and the editor is empty."""
        with self._entry() as (state, entry):
            if not self._active(entry) or entry.get('editor_submit_attempted'):
                return False
            # The watcher records the attempt only after its short retries.
            # Until then an empty frame can still precede our first paste.
            if entry.get('editor_handoff_epoch', 0) > entry.get('last_attempt_epoch', 0):
                return False
            entry.pop('editor_handoff_epoch', None)
            entry['editor_rearmed'] = True
            self._save(state)
            return True

    def enter_attempted(self):
        with self._entry() as (_, entry):
            return bool(entry.get('editor_submit_attempted'))

    @classmethod
    def recovery_attempt(cls, key):
        """Share the attempt with the watcher even if fetch_inbox removed the signal."""
        handoff = cls('.', None, key)
        with handoff._entry() as (state, entry):
            if entry.get('editor_submit_attempted'):
                return True
            if entry.get('editor_handoff_epoch'):
                entry['editor_submit_attempted'] = True
                handoff._save(state)
            return False

    def mark_enter_attempted(self):
        with self._entry() as (state, entry):
            if (not self._active(entry) or not entry.get('editor_handoff_epoch')
                    or entry.get('editor_submit_attempted')):
                return False
            # Commit before tmux, including when the subprocess is interrupted.
            entry['editor_submit_attempted'] = True
            self._save(state)
            return True

    def refused_effect(self, operation):
        """Release only the intent whose tmux server guard proved it never ran."""
        with self._entry() as (state, entry):
            if not self._active(entry):
                return
            if operation == 'paste-buffer' and not entry.get('editor_submit_attempted'):
                entry.pop('editor_handoff_epoch', None)
                entry.pop('codex_paste', None)
            elif operation == 'send-keys':
                entry.pop('editor_submit_attempted', None)
            else:
                return
            self._save(state)


def main(argv):
    api=runpy.run_path(str(Path(__file__).with_name('runtime_tmux.py')))
    try:
        home=Path(os.environ.get('AGENTSTACK_HOME',str(Path.home()/'.agentstack')))
        factory=runpy.run_path(str(Path(__file__).with_name('legacy_consumer.py')))['LegacyConsumer']
        consumer=factory(home,transport_api=api)
        if argv and argv[0]=='stop-group':consumer.stop_group(argv[1]);return 0
        if len(argv) == 2 and argv[0] == 'mail-preflight':
            print(consumer.mail_preflight(argv[1]))
            return 0
        if argv and argv[0]=='submit-input':
            notice = None
            retry_pending = False
            mail_target = None
            options = argv[3:]
            if options[:1] == ['--mail-target'] and len(options) >= 2:
                mail_target = options[1]
                options = options[2:]
            prepare_mcp = (mail_target is None and options == ['--prepare-agy-mcp']
                           and argv[1] == os.environ.get('TMUX_PANE'))
            if options[:1] == ['--notice'] and len(options) >= 4 and options[4:] in ([], ['--retry-pending']):
                notice = _NotificationHandoff(*options[1:4])
                retry_pending = len(options) == 5
            elif options == ['--retry-pending'] and mail_target is None and argv[1] == os.environ.get('TMUX_PANE'):
                retry_pending = True  # Press Enter on our own draft; never paste.
            elif len(argv) < 3 or (options and not prepare_mcp):
                return 2
            with Path(argv[2]).open(encoding='utf-8') as handle:
                text=handle.read(262145)
            if not text.strip() or len(text.encode('utf-8'))>262144:return 2
            def pending_draft(view):
                print(f'owned_draft:{view.server}:{view.process}', file=sys.stderr)

            def trace(stage, result):
                print(f'submission:{stage}:{result}', file=sys.stderr, flush=True)

            diagnostics = {'on_owned_draft': pending_draft, 'on_trace': trace,
                           'on_draft_failure': notice.record_draft_failure} if notice else {}
            message_read = None
            if notice is not None:
                message_id = _signal_message_id(notice.signal)
                if message_id is not None:
                    receipts = runpy.run_path(str(Path(__file__).with_name('mail_read_state.py')))
                    agent = notice.key.rsplit(':', 1)[0]
                    message_read = lambda: receipts['read_state'](agent, message_id)
            result = consumer.submit_text(argv[1], text, on_wait=lambda reason: print(reason, file=sys.stderr),
                                          notice=notice, message_read=message_read, **diagnostics,
                                          **({'mail_target': mail_target} if mail_target is not None else {}),
                                          **({'retry_pending': True} if retry_pending else {}),
                                          **({'prepare_mcp': True} if prepare_mcp else {}))
            return {'accepted':0,'refused':3,'unknown':4}[result]
        if argv and (argv[0] in ('attach','attach-session') or (argv[0]=='new-session' and '-A' in argv)):
            if argv[0]=='new-session' and consumer.transport.identity is None:
                api['private_directory'](consumer.transport.path.parent,create=True)
            admitted=consumer.admitted_argv(argv)
            checked=consumer.admitted_argv(argv)
            if admitted!=checked:raise api['TargetError']('TMUX_TARGET_CHANGED')
            env={k:v for k,v in os.environ.items() if k not in ('TMUX','TMUX_PANE')}
            os.execvpe(admitted[0],admitted,env)
        result=consumer.command(argv)
        sys.stdout.write(result.stdout or '');sys.stderr.write(result.stderr or '')
        return result.returncode
    except api['TargetError'] as exc:
        reason=str(exc)
        print(reason if reason in api['REASONS'] else 'TMUX_HELPER_FAILED',file=sys.stderr)
        return 2
    except (OSError,RuntimeError,ValueError,KeyError,TypeError):
        # Do not print the command/input or credentials in exception diagnostics.
        print('GLOBAL_TARGET_OWNERSHIP_UNKNOWN',file=sys.stderr)
        return 2

if __name__=='__main__':raise SystemExit(main(sys.argv[1:]))
