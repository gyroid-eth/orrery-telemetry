"""One consumer adapter over the existing transport/admission API, including older helpers."""
from collections import defaultdict
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import uuid


MAIL_TARGET = '#{pid}|#{session_id}|#{session_name}|#{session_created}|#{pane_id}|#{pane_pid}'
MAIL_TARGET_VALUE = re.compile(r'[1-9][0-9]*\|\$[0-9]+\|[A-Za-z0-9_.-]+\|[1-9][0-9]*\|%[0-9]+\|[1-9][0-9]*')
MAIL_TARGET_CHANGED = 'orrery-mail-target-changed'


def lstat_if_present(path):
    """Only ENOENT proves absence; permission/IO errors remain unknown."""
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def server_absent(result):
    """Only tmux's explicit empty-server replies prove an empty inventory."""
    diagnostic = (result.stderr or '').strip()
    return result.returncode == 1 and (
        diagnostic == 'no sessions'
        or re.fullmatch(r'no server running on .+', diagnostic) is not None
        or re.fullmatch(r'error connecting to .+ \(No such file or directory\)', diagnostic) is not None)


class LegacyConsumer:
    """One explicit legacy endpoint and one admission for each target effect."""
    def __init__(self,client_home,*,transport=None,api=None,proof_reader=None,transport_api=None):
        self.tmux=transport_api
        if self.tmux is None:raise RuntimeError("GLOBAL_TARGET_HELPER_UNAVAILABLE")
        self.home=Path(client_home)
        self.transport=self.tmux['legacy_transport']() if transport is None else transport
        self.api=(self.tmux['runtime_api_view']() if 'runtime_api_view' in self.tmux else self.tmux['module_api']('process_observation')) if api is None else api
        self.proof_reader=proof_reader

    def admission(self,target,operation):
        if target.startswith('='):target=target[1:]
        selector={'pane':target} if re.fullmatch(r'%[0-9]+',target) else ({'window':target} if re.fullmatch(r'@[0-9]+',target) else {'session':target.split(':',1)[0]})
        return self.tmux['legacy_admission'](self.transport,self.home,operation=operation,api=self.api,proof_reader=self.proof_reader,**selector)

    def _dashboard_reads(self, commands, deadline, *, parent_environment=False):
        if len(commands) > 1:
            marker = 'orrery-read-' + uuid.uuid4().hex
            args = []
            for command in commands.values():
                if args:
                    args.append(';')
                if parent_environment:
                    # A missing local variable is a normal reply. An if-shell
                    # subcommand can fail without aborting the outer command list.
                    command = ('if-shell', '-F', '1', shlex.join(command))
                args.extend((*command, ';', 'display-message', '-p', marker))
            result = self.transport.command(*args, deadline=deadline)
            parts = re.split(rf'(?m)^{marker}\n', result.stdout)
            if len(parts) == len(commands) + 1 and parts[-1] == '':
                missing = result.stderr.splitlines()
                if (result.returncode == 0 and not (parent_environment and missing)) or (
                    parent_environment and missing
                    and missing == ['unknown variable: PARENT_AGENT'] * parts[:-1].count('')
                ):
                    return dict(zip(commands, parts[:-1]))
            # A deleted target can break the list. Retry each read separately
            # so it cannot hide the other targets' data.
        reads = {}
        for name, command in commands.items():
            result = self.transport.command(*command, deadline=deadline)
            if parent_environment and result.returncode and result.stderr.strip().lower() == 'unknown variable: parent_agent':
                reads[name] = ''
            else:
                reads[name] = result.stdout if result.returncode == 0 else None
        return reads

    def dashboard_inventory(self, session_format, pane_format, client_format):
        """Read the same pinned endpoint without spawning three tmux clients."""
        commands = {
            "list-sessions": ("list-sessions", "-F", session_format),
            "list-panes": ("list-panes", "-a", "-F", pane_format),
            "list-clients": ("list-clients", "-F", client_format),
        }
        return self._dashboard_reads(commands, time.monotonic() + 5)

    def _pane_births(self, pids, *, deadline):
        # Compare fresh observations on both sides of the read. Linux stat
        # field 22 is start time in ticks; the command can itself contain ')'.
        if sys.platform == 'linux' and os.path.isdir('/proc/self'):
            births = {}
            for pid in pids:
                if time.monotonic() >= deadline:
                    return None
                try:
                    stat = Path(f'/proc/{pid}/stat').read_bytes()
                    ticks = stat.rsplit(b')', 1)[1].split()[19]
                    if ticks.isdigit():
                        births[pid] = ticks
                except (OSError, IndexError):
                    continue
            return births
        snapshot = self.tmux['module_api']('process_observation')['process_snapshot']
        rows = snapshot(deadline=deadline)
        return {pid: rows[pid][2] for pid in pids if pid in rows} if rows else None

    def dashboard_observations(self, sessions, captures, variables):
        """Cards only use positive matches. Unknown values cannot verify a parent."""
        screens, environment = self.monitor_observations(sessions, captures, variables)
        return screens, {name: {'PARENT_AGENT': value['PARENT_AGENT'] or ''}
                         for name, value in environment.items()}

    def monitor_observations(self, sessions, captures, variables):
        """Keep a failed parent observation (None) distinct from an unset parent ('')."""
        if (any(options not in {('-J', '-S', '-45'), ('-J',), ('-J', '-e')} for options in captures.values())
                or any(key != 'PARENT_AGENT' for keys in variables.values() for key in keys)):
            return {}, {}
        names = captures.keys() | variables.keys()
        deadline = time.monotonic() + 5

        def observe_panes():
            groups = defaultdict(list)
            for row in self.tmux['panes'](self.transport, all_panes=True, deadline=deadline):
                if row['session'] in names:
                    groups[row['session']].append(row)
            return groups

        before = observe_panes()
        targets = {}
        for name in names:
            rows = before.get(name, ())
            if len(rows) != 1:
                continue  # Preserve the ordinary selector for multi-pane sessions.
            row, session = rows[0], sessions[name]
            if (str(self.transport.server_pid), row['session_id'], row['pid']) == (
                    session.get('server_pid'), session.get('session_id'), session.get('pane_pid')):
                targets[name] = row
        if not targets:
            return {}, {}
        pids = {row['pid'] for row in targets.values()}
        births = self._pane_births(pids, deadline=deadline)
        if not births:
            return {}, {}
        commands = {name: ('capture-pane', '-p', '-t', row['pane_id'], *captures[name])
                    for name, row in targets.items() if name in captures and row['pid'] in births}
        parent_commands = {name: ('show-environment', '-t', row['session_id'], 'PARENT_AGENT')
                           for name, row in targets.items()
                           if variables.get(name) and row['pid'] in births}
        screens = self._dashboard_reads(commands, deadline)
        environment = {name: {'PARENT_AGENT': value.rstrip('\n') if value is not None else None}
                       for name, value in self._dashboard_reads(
                           parent_commands, deadline, parent_environment=True).items()}

        after = observe_panes()
        current = self._pane_births(pids, deadline=deadline)
        if current is None:
            return {}, {}
        for name, row in targets.items():
            pid = row['pid']
            if (before[name] == after.get(name)
                    and pid in current and pid in births and current[pid] == births[pid]):
                continue
            # Do not publish data from a pane that changed during the reads.
            if name in captures:
                screens[name] = None
            if name in variables:
                environment[name] = dict.fromkeys(variables[name])
        return screens, environment

    def _session_flag(self, session_id, name):
        result = self.transport.command('show-environment', '-t', session_id, name)
        return not result.returncode and result.stdout.rstrip('\n') == f'{name}=1'

    def _exit_pending(self, session_id):
        """The dashboard closes this agent after its turn: leave new Mail unread."""
        result = self.transport.command('show-options', '-qv', '-t', session_id, '@orrery-exit')
        end = (result.stdout or '').strip().rpartition('|')[2]
        return not result.returncode and end.isdigit() and int(end) > time.time()

    def mail_preflight(self, session):
        """Inspect the exact legacy target once before the watcher prepares input."""
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', session):
            raise self.tmux['TargetError']('TMUX_TARGET_INPUT_INVALID')
        target = self.admission(session, 'capture')['panes'][0]
        session_id, pane = target['session_id'], target['pane_id']

        if self._session_flag(session_id, 'AGENTSTACK_MAIL_DISABLED') or self._exit_pending(session_id):
            return 'disabled'
        result = self.transport.command('display-message', '-p', '-t', pane, MAIL_TARGET)
        identity = result.stdout.strip()
        if result.returncode or not MAIL_TARGET_VALUE.fullmatch(identity):
            raise self.tmux['TargetError']('TMUX_TARGET_CHANGED')
        _, observed_id, observed_name, _, observed_pane, process = identity.split('|')
        if (observed_id, observed_name, observed_pane, int(process)) != (session_id, session, pane, target['pid']):
            raise self.tmux['TargetError']('TMUX_TARGET_CHANGED')
        gemini = self._session_flag(session_id, 'AGENTSTACK_GEMINI_INTERACTIVE')
        try:
            screen = self.transport.command('capture-pane', '-t', pane, '-p', '-S', '-5')
        except self.tmux['TargetError']:
            return f'1|{int(gemini)}|{identity}'
        return f'{int(bool(screen.returncode))}|{int(gemini)}|{identity}\n{screen.stdout or ""}'

    def submit_text(self,pane,text,*,on_wait=None,notice=None,prepare_mcp=False,on_owned_draft=None,on_trace=None,
                    on_draft_failure=None,retry_pending=False,message_read=None,mail_target=None):
        if not re.fullmatch(r'%[0-9]+',pane):
            return 'refused'
        target_changed = False

        def report_wait(reason):
            if on_wait is not None:
                on_wait('pane_changed' if target_changed else reason)

        initial = self.admission(pane,'input')
        if mail_target is not None:
            if not MAIL_TARGET_VALUE.fullmatch(mail_target) or mail_target.split('|')[4] != pane:
                report_wait('pane_changed')
                return 'refused'
            observed = self.transport.command('display-message', '-p', '-t', pane, MAIL_TARGET)
            if observed.returncode or (observed.stdout or '').strip() != mail_target:
                report_wait('pane_changed')
                return 'refused'
            # The watcher may have inspected the editor before Mail was disabled.
            target_id = mail_target.split('|')[1]
            if self._session_flag(target_id, 'AGENTSTACK_MAIL_DISABLED') or self._exit_pending(target_id):
                report_wait('mail_disabled')
                return 'refused'

        def admitted():
            current = self.admission(pane,'input')
            return (bool(current)
                    and (mail_target is None or current['state_sha256'] == initial['state_sha256'])
                    and (notice is None or notice.current()))

        def command(*args, **kwargs):
            nonlocal target_changed
            if args[0] in {'paste-buffer', 'send-keys', 'if-shell'}:
                if notice is not None and not notice.current():
                    return subprocess.CompletedProcess(args, 1, '', '')
                if mail_target is not None:
                    # Check membership in the tmux server at the effect. A pane
                    # can move after admission without changing its ID or PID.
                    condition = f'#{{==:{MAIL_TARGET},{mail_target}}}'
                    result = self.transport.command('if-shell', '-F', '-t', pane, condition,
                                                    shlex.join(args), f'display-message -p {MAIL_TARGET_CHANGED}',
                                                    **kwargs)
                    if (result.stdout or '').strip() == MAIL_TARGET_CHANGED:
                        target_changed = True
                        if notice is not None:
                            notice.refused_effect(args[0])
                        return subprocess.CompletedProcess(args, 1, '', '')
                    return result
            return self.transport.command(*args, **kwargs)

        return self.tmux['module_api']('pane_submission')['submit'](
            command,admitted,pane,text,on_wait=report_wait if mail_target is not None else on_wait,
            claim_handoff=notice.claim if notice is not None else None,
            **({'enter_handoff': notice} if notice is not None else {}),
            **({'recovery_target': mail_target}
               if notice is not None and mail_target else {}),
            **({'on_owned_draft': on_owned_draft} if on_owned_draft is not None else {}),
            **({'on_trace': on_trace} if on_trace is not None else {}),
            **({'on_draft_failure': on_draft_failure} if on_draft_failure is not None else {}),
            **({'retry_pending': True} if retry_pending else {}),
            **({'prepare_mcp': True} if prepare_mcp else {}),
            **({'message_read': message_read} if message_read is not None else {}))

    def recover_drafts(self, root, now, blocked=(), registered=None):
        """Called by the existing dashboard monitor. Never enumerate other panes."""
        waiting, resolved = {}, {}
        api = self.tmux['module_api']('pane_submission')
        core = api['_core']
        directory = Path(root)/'draft-recovery-v1'
        if directory.is_symlink() or not directory.is_dir():
            return waiting, resolved
        info = directory.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            return waiting, resolved
        for path in directory.glob('*.json'):
            try:
                info = path.lstat()
                if (not path.is_file() or path.is_symlink() or info.st_size > 4096
                        or info.st_uid != os.getuid() or info.st_mode & 0o077):
                    continue
                raw = path.read_bytes()
                row = json.loads(raw)
                if not isinstance(row, dict) or not MAIL_TARGET_VALUE.fullmatch(row['target']):
                    continue
                name = row['target'].split('|')[2]
                since, tries = row['since'], row['tries']
                due = row.get('due', since + 10)
                if (type(tries) is not int or not 0 <= tries <= 2
                        or type(since) not in (float, int) or not 0 < since <= now
                        or type(due) not in (float, int) or not since <= due <= now+60):
                    continue
                try:
                    if now >= due:
                        receipt = core.DraftReceipt(path, row)
                        if self._recover_one(api, receipt, raw, now, name in blocked, registered):
                            resolved[name] = now
                finally:
                    if now >= since + 60 and path.exists():
                        waiting[name] = since
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, OverflowError, subprocess.TimeoutExpired):
                # A disappearing pane or a transient observation failure cannot
                # authorize an effect, or prevent inspection of another pane.
                continue
        return waiting, resolved

    def _recover_one(self, api, receipt, raw, now, blocked, registered):
        row = receipt.data
        target = row['target']
        server, _, name, _, pane, process = target.split('|')
        command = self.transport.command
        capture = api['capture']
        expired = now - row['since'] >= 600
        try:
            initial = capture(command, pane, verify=True)
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            initial = None
        if not initial:
            if expired:
                receipt.discard(raw)
                return True
            return False
        if (str(initial.server), str(initial.process)) != (server, process):
            receipt.discard(raw)
            return True
        core = api['_core']
        fd = core.try_lock(initial)
        if fd is None:
            return False
        try:
            if receipt.path.read_bytes() != raw:
                return False  # Replaced or completed by the sender.
            current = command('display-message', '-p', '-t', pane, MAIL_TARGET)
            if current.returncode or not MAIL_TARGET_VALUE.fullmatch(current.stdout.strip()):
                return False
            if current.stdout.strip() != target:
                receipt.discard(raw)
                return True
            view = capture(command, pane, verify=True)
            if not view or view.identity != initial.identity:
                return False
            if view.draft is None and view.foreground_command != row['command']:
                if now - row.setdefault('away', now) >= 600:
                    receipt.path.unlink()
                    return True
            else:
                row.pop('away', None)
            if (view.empty and initial.empty and view.editor == initial.editor == row['editor']
                    and not view.redrawing and not view.scrolled and not view.draft_continues):
                receipt.path.unlink()
                return True
            # Once another draft has been observed, a later matching draft
            # could have been typed by a person. Monitor it but never send it.
            if any(v.draft and not v.scrolled and core._surface(v) != row.get('surface')
                   for v in (initial, view)):
                row['tries'] = 2
            send = (not blocked and not expired and row['tries'] < 2
                    and receipt.matches(view) and receipt.matches(initial)
                    and (row.get('registration') is None or
                         isinstance(row['registration'], dict) and registered and registered(name, row['registration'])))
            row['due'] = now + (10 if send or row['tries'] < 2 and not expired else 60)
            if send:
                if row.get('notice'):
                    handoff = self.tmux['module_api']('runtime_tmux_consumer')['_NotificationHandoff']
                    if handoff.recovery_attempt(row['notice']):
                        # A normal watcher retry may have won the pane lock first.
                        row['tries'] = max(1, row['tries'])
                row['tries'] += 1
            receipt.save()  # Count even a crash or a lost response as an attempt.
            if send:
                args = api['observed_key_command'](pane, view, 'C-m')
                if args and args[0] == 'if-shell':
                    condition = f'#{{==:{MAIL_TARGET},{target}}}'
                    command('if-shell', '-F', '-t', pane, condition, shlex.join(args),
                            f'display-message -p {MAIL_TARGET_CHANGED}')
            return False
        finally:
            os.close(fd)

    def admitted_argv(self,args,*,_creation=None):
        args=list(args)
        if not args:raise self.tmux['TargetError']('TMUX_TARGET_INPUT_INVALID')
        command=args[0]
        if command=='new-session' and self.transport.identity is None:
            # Absence at bootstrap is not permission to adopt a server which
            # appeared before this admission. Use the existing socket/target
            # checks for both command() and the interactive CLI handoff.
            if lstat_if_present(self.transport.path) is not None:
                self.transport.identity=self.tmux['validate_socket'](self.transport.path)
                server=self.transport.command('display-message','-p','#{pid}')
                if server.returncode or not server.stdout.strip().isdigit() or int(server.stdout.strip())<1:
                    raise self.tmux['TargetError']('LEGACY_TMUX_TRANSPORT_UNAVAILABLE')
                self.transport.server_pid=int(server.stdout.strip())
        if command=='new-session' and '-s' in args and self.transport.identity is not None:
            name_index=args.index('-s')+1
            if name_index>=len(args):raise self.tmux['TargetError']('TMUX_TARGET_INPUT_INVALID')
            existing=self.transport.command('list-sessions','-F','#{session_name}')
            if existing.returncode:
                if not server_absent(existing) or (existing.stdout or '').strip():
                    raise self.tmux['TargetError']('TMUX_TARGET_UNAVAILABLE')
                # Keep this observation local to command(); an interactive
                # handoff only needs the admitted argv. Transport.command()
                # has checked the same safe socket before and after inventory.
                if _creation is not None:_creation['recreating']=True
            if args[name_index] in existing.stdout.splitlines():
                # -A may attach an existing session. Creation is not permission
                # to bypass the same current-target guard.
                self.admission(args[name_index],'attach' if '-A' in args else 'capture')
        operation={'send-keys':'input','paste-buffer':'input','split-window':'split','kill-pane':'close','kill-window':'close','kill-session':'kill-session','attach':'attach','attach-session':'attach'}.get(command,'capture')
        if '-t' in args:
            index=args.index('-t')+1
            if index>=len(args):raise self.tmux['TargetError']('TMUX_TARGET_INPUT_INVALID')
            target=args[index]
            # Exact spelling before admission eliminates tmux prefix aliases.
            proof=self.admission(target,operation)
            if target.startswith(('%','@')):pinned=target
            elif operation=='kill-session':pinned=proof['panes'][0]['session_id']
            elif command in ('has-session','show-environment','attach','attach-session','list-panes','rename-session'):
                pinned=proof['panes'][0]['session_id']
            else:pinned=proof['panes'][0]['pane_id']
            args[index]=pinned
        elif command in ('send-keys','paste-buffer','kill-session','kill-pane','kill-window','split-window','attach','attach-session'):
            raise self.tmux['TargetError']('TMUX_TARGET_INPUT_INVALID')
        return [*self.transport.argv,*args]

    def command(self,args,**kwargs):
        # Absence needs no target/process admission, but must be proved on the
        # same pinned endpoint. Existing targets still pass every normal gate.
        # Do not turn arbitrary pane/socket/permission failures into absence.
        if len(args) == 3 and args[:2] == ['has-session', '-t']:
            target = args[2].removeprefix('=')
            if (args[2].startswith(('=', '$'))
                    and re.fullmatch(r'[A-Za-z0-9_.-]+|\$[0-9]+', target)):
                def names():
                    reply = self.command(['list-sessions', '-F', '#{session_id}\t#{session_name}'])
                    if reply.returncode:
                        raise self.tmux['TargetError']('TMUX_TARGET_UNAVAILABLE')
                    rows = []
                    for line in reply.stdout.splitlines():
                        fields = line.split('\t')
                        if len(fields) != 2 or re.fullmatch(r'\$[0-9]+', fields[0]) is None or not fields[1]:
                            raise self.tmux['TargetError']('TMUX_TARGET_UNAVAILABLE')
                        rows.append(tuple(fields))
                    return rows
                before = names()
                if not any(target in row for row in before):
                    if names() != before:
                        raise self.tmux['TargetError']('TMUX_TARGET_CHANGED')
                    return subprocess.CompletedProcess(self.transport.argv + list(args), 1, '',
                                                       "can't find session: " + target + '\n')
        inventory = bool(args) and args[0] in ('list-sessions', 'list-panes') and '-t' not in args
        if inventory:
            # Read the pinned destination afresh. ENOENT is a known empty
            # inventory, including a server which ended after bootstrap.
            # A newly appeared/substituted or unsafe socket is never adopted.
            current = self.tmux['Transport'](self.transport.path, binary=self.transport.binary,
                                             run=self.transport.run, allow_absent=True)
            if current.identity is None:
                return subprocess.CompletedProcess(self.transport.argv + list(args), 0, '', '')
            if current.identity != self.transport.identity:
                raise self.tmux['TargetError']('TMUX_SOCKET_CHANGED')
        creation={}
        argv=self.admitted_argv(args,_creation=creation) if args and args[0]=='new-session' else self.admitted_argv(args)
        creating=args and args[0]=='new-session' and self.transport.identity is None
        if creating:self.tmux['private_directory'](self.transport.path.parent,create=True)
        elif self.transport.identity is None:raise self.tmux['TargetError']('TMUX_TARGET_UNAVAILABLE')
        if not creating and self.tmux['validate_socket'](self.transport.path)!=self.transport.identity:raise self.tmux['TargetError']('TMUX_SOCKET_CHANGED')
        env=kwargs.pop('env',None) or os.environ
        env={k:v for k,v in env.items() if k not in ('TMUX','TMUX_PANE')}
        if not args or args[0]!='new-session':
            # As in Transport.command: a C-locale client gets TAB (and every
            # non-ASCII screen character) back as "_". Creation keeps the
            # caller's locale, which a newly started server would inherit.
            env.pop('LC_ALL',None)
            env['LC_CTYPE']='C.UTF-8'
        kwargs.setdefault('capture_output',True);kwargs.setdefault('text',True);kwargs.setdefault('timeout',5)
        result=self.transport.run(argv,env=env,**kwargs)
        if inventory and server_absent(result):
            current = self.tmux['Transport'](self.transport.path, binary=self.transport.binary,
                                             run=self.transport.run, allow_absent=True)
            if current.identity is not None and current.identity != self.transport.identity:
                raise self.tmux['TargetError']('TMUX_SOCKET_CHANGED')
            return subprocess.CompletedProcess(argv, 0, '', '')
        if (creating or creation.get('recreating')) and result.returncode==0:
            # tmux may replace its stale socket when starting a new server.
            # Re-pin only after a successful creation, never an unknown error.
            self.transport.identity=self.tmux['validate_socket'](self.transport.path)
            if creation.get('recreating'):self.transport.server_pid=None
        return result

    def stop_group(self,target):
        proof=self.admission(target,'signal')
        for row in proof['panes']:
            result=subprocess.run(['ps','-o','pgid=','-p',str(row['pid'])],capture_output=True,text=True,timeout=3)
            pgid=result.stdout.strip()
            if result.returncode or not pgid.isdigit():raise self.tmux['TargetError']('TMUX_TARGET_UNAVAILABLE')
            current=self.admission(target,'signal')
            if current['state_sha256']!=proof['state_sha256']:raise self.tmux['TargetError']('TMUX_TARGET_CHANGED')
            if self.api['process_start'](row['pid'])!=row['process_start']:raise self.tmux['TargetError']('TMUX_TARGET_CHANGED')
            os.killpg(int(pgid),__import__('signal').SIGSTOP)
