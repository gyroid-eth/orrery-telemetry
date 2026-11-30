"""Private legacy adapter: resolve once, re-admit actual target before effects."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import stat
import sys
import tempfile
import time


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


class _NotificationHandoff:
    """Persist the watcher handoff before sending bytes to the editor."""

    def __init__(self, path, identity, key):
        self.signal = Path(path)
        self.identity = identity
        self.key = key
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
        try:
            st = self.signal.lstat()
        except FileNotFoundError:
            return False
        return (stat.S_ISREG(st.st_mode)
                and f'{st.st_dev}:{st.st_ino}:{st.st_mtime_ns}:{st.st_size}' == self.identity)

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

    def claim(self, *, resuming):
        with self._entry() as (state, entry):
            if not self._active(entry):
                return False
            if entry.get('editor_submit_attempted'):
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
            self._save(state)
            return resuming or not old_failure

    def rearm(self):
        """Allow one fresh paste when the Mail is unread and the editor is empty."""
        with self._entry() as (state, entry):
            if not self._active(entry) or entry.get('editor_submit_attempted'):
                return False
            entry.pop('editor_handoff_epoch', None)
            entry['editor_rearmed'] = True
            self._save(state)
            return True

    def enter_attempted(self):
        with self._entry() as (_, entry):
            return bool(entry.get('editor_submit_attempted'))

    def mark_enter_attempted(self):
        with self._entry() as (state, entry):
            if (not self._active(entry) or not entry.get('editor_handoff_epoch')
                    or entry.get('editor_submit_attempted')):
                return False
            # Commit before tmux, including when the subprocess is interrupted.
            entry['editor_submit_attempted'] = True
            self._save(state)
            return True


def main(argv):
    api=runpy.run_path(str(Path(__file__).with_name('runtime_tmux.py')))
    try:
        home=Path(os.environ.get('AGENTSTACK_HOME',str(Path.home()/'.agentstack')))
        factory=runpy.run_path(str(Path(__file__).with_name('legacy_consumer.py')))['LegacyConsumer']
        consumer=factory(home,transport_api=api)
        if argv and argv[0]=='stop-group':consumer.stop_group(argv[1]);return 0
        if argv and argv[0]=='submit-input':
            notice = None
            retry_pending = False
            prepare_mcp = (len(argv) == 4 and argv[3] == '--prepare-agy-mcp'
                           and argv[1] == os.environ.get('TMUX_PANE'))
            if argv[3:4] == ['--notice'] and argv[7:] in ([], ['--retry-pending']) and len(argv) >= 7:
                notice = _NotificationHandoff(*argv[4:7])
                retry_pending = len(argv) == 8
            elif len(argv) != 3 and not prepare_mcp:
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
                message_id = _signal_message_id(argv[4])
                if message_id is not None:
                    receipts = runpy.run_path(str(Path(__file__).with_name('mail_read_state.py')))
                    agent = argv[6].rsplit(':', 1)[0]
                    message_read = lambda: receipts['read_state'](agent, message_id)
            result = consumer.submit_text(argv[1], text, on_wait=lambda reason: print(reason, file=sys.stderr),
                                          notice=notice, message_read=message_read, **diagnostics,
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
        print(api['target_reason'](exc),file=sys.stderr)
        return 2
    except (OSError,RuntimeError,ValueError,KeyError,TypeError):
        # Do not print the command/input or credentials in exception diagnostics.
        print('GLOBAL_TARGET_OWNERSHIP_UNKNOWN',file=sys.stderr)
        return 2

if __name__=='__main__':raise SystemExit(main(sys.argv[1:]))
