"""Foreground native launch/resume using a prepared fresh owner context.

No registration, trust approval, settings import or background supervisor.
Preparation is manual. An unfinished launch remains unknown until the operator
checks/stops it; absence of a process is never guessed from old names or cwd.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
from uuid import UUID, uuid4

from .fresh_runtime import _directory, _read_private, _write_private
from .fresh_proxy import verified_owner
from .storage_origin_contract import B1Error, digest
from .fresh_end import read_run_end


def native_id(value):
    try:
        if str(UUID(value)) != value:raise ValueError
        return value
    except (ValueError, TypeError, AttributeError):
        raise B1Error('FRESH_NATIVE_SESSION_INVALID') from None


def layout(client):
    client._load()
    base = client.path.parent / 'launch'
    for folder in (base, base / 'runs', base / 'sessions'):
        folder.mkdir(mode=0o700, exist_ok=True)
        _directory(folder)
    return base


def identity(client):
    return {key: client.context[key] for key in ('mail_instance_id', 'mail_agent_id', 'credential_generation')}


def pinned(client, row):
    if row.get('context_digest') != client.context_digest or any(row.get(k) != v for k, v in identity(client).items()):
        raise B1Error('FRESH_LAUNCH_BINDING_MISMATCH')


@contextmanager
def operation(base):
    fd = os.open(base / 'operation.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):raise B1Error('FRESH_LAUNCH_LOCK_UNSAFE')
        try:fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:raise B1Error('FRESH_LAUNCH_BUSY') from None
        yield
    finally:
        os.close(fd)


def root_path(value):
    root = Path(value).resolve(strict=True)
    if not root.is_absolute() or not (root / 'bin/agentstack-runtime-client').is_file():
        raise B1Error('FRESH_WRAPPER_UNAVAILABLE')
    return root


def provider_setup(client, root, provider, *, persistent=None):
    if provider in {'dsh','hermes'}:
        from .fresh_harness import setup
        return setup(client, root, provider, persistent=persistent)
    from .fresh_child import provider_home
    home = provider_home(client, provider)
    for folder in (home.parent, home):_directory(folder)
    binary = shutil.which(os.environ.get('AGENTSTACK_' + provider.upper() + '_BIN', provider))
    if binary is None:raise B1Error('FRESH_PROVIDER_UNAVAILABLE')
    instructions = runpy.run_path(str(root / 'bin/lib/instruction_blocks.py'))
    try:instructions['provider_instructions'](home, provider, root, '', template_home=root / 'templates/fresh')
    except (OSError, ValueError, instructions['Refused']):
        raise B1Error('INSTRUCTION_PROVIDER_CONFIG_REQUIRED') from None
    plan = None
    if provider == 'codex':
        trust = runpy.run_path(str(root / 'scripts/codex_plugin_trust.py'))
        try:
            plan = _read_private(home / 'hook-plan.json')
            if (plan.get('shared_codex_home') != str(home) or plan.get('cwd') != client.context['root']
                    or plan.get('codex_binary') != binary):raise ValueError
            trust['verify_approved_plan'](plan)
            # A stale installed hook payload cannot silently keep the old route.
            installed = Path(plan['plugin_root'])
            current = root / 'integrations/codex_app/plugin'
            shell_runners = (
                'scripts/run-shell-reservation-guard.sh',
                'scripts/run-key-read-guard.sh',
            )
            for path in shell_runners:
                runner = installed / path
                mode = runner.lstat().st_mode
                if not stat.S_ISREG(mode) or not mode & 0o111 or not os.access(runner, os.X_OK):
                    raise ValueError
            required = (
                'hooks/hooks.json',
                'scripts/fresh-cli-env.sh',
                'scripts/run-hook.sh',
                'scripts/run-reservation-guard.sh',
                *shell_runners,
            )
            if any((installed / path).read_bytes() != (current / path).read_bytes()
                   for path in required):
                raise ValueError

            # These core files are imported, sourced, or invoked via an interpreter.
            for path in (
                'hooks/check-codex-file-reservation.py',
                'hooks/check-file-reservation.sh',
                'hooks/reservation-common.sh',
                'hooks/codex_shell_targets.py',
                'hooks/deny-llm-key-read.py',
                'hooks/tmux_server_guard.py',
                'bin/lib/global-client-loader.sh',
                'bin/lib/protected_roots.py',
            ):
                core_file = root / path
                mode = core_file.lstat().st_mode
                if not stat.S_ISREG(mode) or not mode & 0o444 or not os.access(core_file, os.R_OK):
                    raise ValueError
        except (OSError, ValueError, KeyError, TypeError, trust['TrustUnavailable']):
            raise B1Error('CODEX_HOOK_CONFIGURE_REQUIRED') from None
    return home, binary, plan


def _has_executable_node(directory):
    node = directory / 'node'
    return os.path.isfile(node) and os.access(node, os.X_OK)


def _uses_env_node(binary):
    """Recognize the npm entrypoint by its shebang without executing it."""
    try:
        with os.fdopen(os.open(binary, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return False
            shebang = stream.readline(256)
    except OSError:
        return False
    return re.fullmatch(rb'#![ \t]*/usr/bin/env[ \t]+node[ \t]*\n?', shebang) is not None


def _prepare_codex_node_path(binary, cwd, environment):
    """Select the paired nvm Node, or use the inherited PATH and a sibling fallback."""
    selected = cwd / binary
    try:
        target = selected.resolve(strict=True)
        shim_dir = selected.parent.resolve(strict=True)
    except (OSError, RuntimeError):
        return

    path = environment.get('PATH', os.defpath)
    path_dirs = (cwd / entry for entry in path.split(os.pathsep))
    inherited_node_dir = next((directory for directory in path_dirs if _has_executable_node(directory)), None)
    nvm_dir = environment.get('NVM_DIR')
    if not nvm_dir and environment.get('HOME'):
        nvm_dir = Path(environment['HOME']) / '.nvm'
    nvm_versions = Path(os.path.realpath(cwd / nvm_dir)) / 'versions/node' if nvm_dir else None

    # npm may put the resolved script under lib/node_modules and Node beside the shim.
    for directory in (target.parent, shim_dir):
        entry = str(directory)
        if os.pathsep in entry or not _has_executable_node(directory):
            continue
        if nvm_versions in directory.parents:
            if inherited_node_dir is None or os.path.realpath(inherited_node_dir) != entry:
                environment['PATH'] = os.pathsep.join((entry, path))
        elif inherited_node_dir is None:
            environment['PATH'] = os.pathsep.join((path, entry))
        return
    if inherited_node_dir is None and _uses_env_node(target):
        raise B1Error('FRESH_CODEX_NODE_UNAVAILABLE')


def command(root, home, binary, provider, plan, run, cwd, session_id, *,
            persistent=None, client=None, child=False):
    proxy = ['/bin/bash', str(root / 'bin/agentstack-runtime-client'), 'proxy']
    policy = runpy.run_path(str(root / 'hooks/child_tools.py'))
    child_sandbox = os.environ.get('AGENTSTACK_CHILD_SANDBOX') == 'on'
    if provider == 'claude':
        saved = policy['_load_claude_settings'](str(home / '.claude.json'))
        extra = {}
        for scope in (saved.get('mcpServers', {}), policy['_project_entry'](saved, str(cwd)).get('mcpServers', {})):
            for name in scope:
                if not policy['looks_like_agent_mail'](name):
                    extra[name] = policy['_copyable_definition'](name, saved, str(cwd))
        config = run / 'mcp.json'
        if persistent is None:
            _write_private(config, {'mcpServers': {**extra, 'orrery-mail': {'command': proxy[0], 'args': proxy[1:]}}})
        session_hook = shlex.join(['/bin/bash', str(root / 'bin/agentstack-runtime-client'), 'notifications'])
        guard = shlex.join(['/bin/bash', str(root / 'hooks/check-file-reservation.sh')])
        shell_guard = shlex.join([sys.executable, str(root / 'hooks/tmux_server_guard.py')])
        settings = run / 'hooks.json'
        hooks = {
            'SessionStart': [{'hooks': [{'type': 'command', 'command': session_hook}]}],
            'PostToolUse': [{'hooks': [{'type': 'command', 'command': session_hook}]}],
            'PreToolUse': [{'matcher': 'Edit|Write|MultiEdit|NotebookEdit|Delete|MoveSource',
                           'hooks': [{'type': 'command', 'command': guard}]},
                           {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': shell_guard}]}]}
        if persistent is not None:
            from .fresh_persistent import claude_command
            api = runpy.run_path(str(root / 'bin/agentstack-persistent'))
            args = claude_command(api, client, root, home, binary, run, cwd, persistent)
            _write_private(settings, {'hooks': hooks})
            return [*args, '--settings', str(settings)]
        values = {'hooks': hooks}
        if child:
            values['sandbox'] = {'enabled': child_sandbox}
            values.update(policy['claude_child_web_settings'](cwd, config_dir=home))
        _write_private(settings, values)
        args = [binary, '--mcp-config', str(config), '--strict-mcp-config', '--settings', str(settings)]
        if session_id is not None:args += ['--resume', session_id]
        return args
    config = home / 'config.toml'  # verify_approved_plan already required private native config.
    import tomllib
    values = tomllib.loads(config.read_text())
    # CLI overrides merge into the existing table: env_vars does not erase env.
    # Accept only fields replaced below, plus explicitly safe empty/defaults.
    mail = values.get('mcp_servers', {}).get('orrery-mail', {})
    if (not isinstance(mail, dict)
            or set(mail) - {'command', 'args', 'env_vars', 'env', 'enabled'}
            or not isinstance(mail.get('env', {}), dict) or mail.get('env', {})
            or mail.get('enabled', True) is not True):
        raise B1Error('FRESH_CODEX_MCP_CONFIG_UNSUPPORTED')
    # -c splits a literal dotted key path; TOML quoting is only for values.
    # provider_setup verified this plugin ID before command construction.
    plugin_id = plan['plugin_id']
    if not isinstance(plugin_id, str) or not re.fullmatch(r'agentstack-codex-app@[a-z0-9-]+', plugin_id):
        raise B1Error('CODEX_HOOK_CONFIGURE_REQUIRED')
    # Codex 0.163 drops root -c values when resume also has -c overrides.
    # Keep every native option at the same level, including later skills.
    args = [binary] + (['resume', session_id] if session_id is not None else [])
    sandbox = os.environ.get('AGENTSTACK_CODEX_SANDBOX', 'workspace-write')
    if child:
        sandbox = 'workspace-write' if child_sandbox else 'danger-full-access'
    args += ['-C', str(cwd), '-c', 'check_for_update_on_startup=false',
            '--sandbox', sandbox,
            '--ask-for-approval', os.environ.get('AGENTSTACK_CODEX_APPROVAL', 'on-request'),
            '-c', 'mcp_servers.orrery-mail.command=' + json.dumps(proxy[0]),
            '-c', 'mcp_servers.orrery-mail.args=' + json.dumps(proxy[1:]),
            # Native stdio MCP does not inherit the provider's entire environment.
            # Forward only the fresh selection and its already selected Python;
            # owner credentials remain in the protected client context.
            '-c', 'mcp_servers.orrery-mail.env_vars=' + json.dumps([
                'AGENTSTACK_RUNTIME_MODE', 'AGENTSTACK_FRESH_CLIENT_CONTEXT',
                'AGENTSTACK_PYTHON']),
            '-c', 'plugins.' + plugin_id + '.mcp_servers.agentstack.enabled=false']
    # Match the existing child launcher: network is on unless explicitly off.
    if os.environ.get('AGENTSTACK_CODEX_NETWORK', '1') not in {'0', 'off', 'false', 'no'}:
        args += ['-c', 'sandbox_workspace_write.network_access=true']
    for name in values.get('mcp_servers', {}):
        if name != 'orrery-mail' and policy['looks_like_agent_mail'](name):
            if not re.fullmatch(r'[A-Za-z0-9_-]+', name):
                raise B1Error('FRESH_CODEX_MCP_CONFIG_UNSUPPORTED')
            args += ['-c', 'mcp_servers.' + name + '.enabled=false']
    vault = os.environ.get('AGENTSTACK_VAULT')
    if vault and Path(vault).is_dir():args += ['--add-dir', vault]
    return args


def codex_effective_overrides(root, home, binary, plan, cwd, args, environment):
    """Read native layering once; never log config or fall back to HOME alone."""
    trust = runpy.run_path(str(root / 'scripts/codex_plugin_trust.py'))
    try:
        with trust['AppServer'](binary, home, cwd, timeout=20,
                argv=[*args, 'app-server'], environment=environment) as server:
            result = server.request('config/read', {'includeLayers': False, 'cwd': str(cwd)})
            overrides = codex_config_overrides(root, plan, result['config'])
            try:
                hooks = trust['scoped_hooks'](server, cwd, plan['plugin_id'], Path(plan['plugin_root']))
                if (not plan.get('hooks') or [trust['identity'](h) for h in hooks] != plan['hooks']
                        or any(h.get('trustStatus') != 'trusted' or h.get('enabled') is not True for h in hooks)):
                    raise B1Error('CODEX_HOOK_CONFIGURE_REQUIRED')
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
                raise B1Error('CODEX_HOOK_CONFIGURE_REQUIRED') from None
        return overrides
    except B1Error:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, subprocess.SubprocessError):
        raise B1Error('FRESH_CODEX_MCP_CONFIG_UNSUPPORTED') from None


def codex_config_overrides(root, plan, config):
    """Supported effective local stdio shape, distinct from raw HOME TOML."""
    def refuse():raise B1Error('FRESH_CODEX_MCP_CONFIG_UNSUPPORTED')
    plugins = config.get('plugins') if isinstance(config, dict) else None
    plugin = plugins.get(plan['plugin_id']) if isinstance(plugins, dict) else None
    bundled = plugin.get('mcp_servers') if isinstance(plugin, dict) else None
    agentstack = bundled.get('agentstack') if isinstance(bundled, dict) else None
    if (not isinstance(plugin, dict) or plugin.get('enabled') is not True
            or not isinstance(agentstack, dict) or agentstack.get('enabled') is not False):
        raise B1Error('CODEX_HOOK_CONFIGURE_REQUIRED')
    if not isinstance(config, dict) or not isinstance(config.get('mcp_servers'), dict):refuse()
    servers = config['mcp_servers']
    mail = servers.get('orrery-mail')
    allowed = {'command', 'args', 'env_vars', 'env', 'enabled', 'environment_id',
               'tool_timeout_sec', 'startup_timeout_sec', 'cwd'}
    if (not isinstance(mail, dict) or set(mail) - allowed
            or mail.get('command') != '/bin/bash'
            or mail.get('args') != [str(root / 'bin/agentstack-runtime-client'), 'proxy']
            or mail.get('env_vars') != ['AGENTSTACK_RUNTIME_MODE', 'AGENTSTACK_FRESH_CLIENT_CONTEXT', 'AGENTSTACK_PYTHON']
            or mail.get('environment_id') != 'local' or mail.get('enabled') is not True
            or mail.get('env') is not None and (not isinstance(mail['env'], dict) or mail['env'])
            or any(mail.get(k) is not None for k in ('cwd', 'tool_timeout_sec', 'startup_timeout_sec'))):refuse()
    policy = runpy.run_path(str(root / 'hooks/child_tools.py'))
    overrides = []
    for name in servers:
        if name != 'orrery-mail' and policy['looks_like_agent_mail'](name):
            if not re.fullmatch(r'[A-Za-z0-9_-]+', name):refuse()
            overrides += ['-c', 'mcp_servers.' + name + '.enabled=false']
    # Native 0.160 reports skills:null when there are no overrides.
    if 'skills' not in config:refuse()
    skills = config['skills']
    if skills is None:entries = []
    elif isinstance(skills, dict) and isinstance(skills.get('config'), list):entries = skills['config']
    else:refuse()
    target = Path(plan['plugin_root']) / 'skills/coordinate/SKILL.md'
    if (not target.is_absolute() or not target.is_file()
            or any(p.is_symlink() for p in (target, *target.parents))):refuse()
    target = target.resolve(strict=True)
    copied, matched = [], False
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {'path', 'enabled'}
                or not isinstance(entry['path'], str) or type(entry['enabled']) is not bool
                or '\0' in entry['path']):refuse()
        path = Path(entry['path'])
        if not path.is_absolute():refuse()  # Bounded compatibility, not a native safety claim.
        resolved = path.resolve()
        row = dict(entry)
        if resolved == target:
            if matched or any(p.is_symlink() for p in (path, *path.parents)):refuse()
            row['enabled'] = False
            matched = True
        copied.append(row)
    if not matched:copied.append({'path': str(target), 'enabled': False})
    value = '[' + ','.join('{path=' + json.dumps(e['path'], ensure_ascii=False)
                          + ',enabled=' + str(e['enabled']).lower() + '}' for e in copied) + ']'
    import tomllib
    # This restricted TOML encoder must preserve exact path strings.
    if tomllib.loads('skills.config=' + value)['skills']['config'] != copied:refuse()
    return [*overrides, '-c', 'skills.config=' + value]


def launch(client, wrapper_root, provider, cwd, *, session_id=None, persistent=None):
    root = root_path(wrapper_root)
    cwd = Path(cwd).resolve(strict=True)
    if not cwd.is_dir() or provider not in {'claude', 'codex', 'dsh', 'hermes'}:raise B1Error('FRESH_LAUNCH_ARGUMENTS_INVALID')
    managed = provider in {'dsh','hermes'}
    owner = asyncio.run(verified_owner(client))
    from .fresh_child import family, launch_task
    task, prompt = launch_task(client)
    child = task is not None and not task.get('standalone')
    if persistent is not None and (task is not None or provider not in {'claude', 'hermes'} or session_id is not None):
        raise B1Error('FRESH_PERSISTENT_PROFILE_INVALID')
    if task is not None and (task['provider'] != provider or task['cwd'] != str(cwd) or task['wrapper_root'] != str(root)):
        raise B1Error('FRESH_CHILD_INTENT_CONFLICT')
    base = layout(client)
    with operation(base):
        current = base / 'current.json'
        if current.exists() or current.is_symlink():
            previous = _read_private(current)
            previous_run = base / 'runs' / native_id(previous.get('launch_id'))
            _directory(previous_run)
            if read_run_end(client, previous_run) is None:
                raise B1Error('FRESH_LAUNCH_OUTCOME_UNKNOWN', launch_id=previous_run.name)
        home, binary, plan = provider_setup(client, root, provider, persistent=persistent)
        if session_id is not None:
            if managed:
                from .fresh_harness import native_session_id
                session_id = native_session_id(session_id)
            else:session_id = native_id(session_id)
            receipt = _read_private(base / 'sessions' / (session_id + '.json'))
            pinned(client, receipt)
            if receipt.get('provider') != provider or receipt.get('native_session_id') != session_id:
                raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
            transcript = Path(receipt['transcript_path'])
            expected_root = client.path.parent if managed else home
            if not transcript.resolve(strict=True).is_relative_to(expected_root):raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
            if managed:
                previous_native = _read_private(transcript)
                if previous_native.get('harness') != provider or previous_native.get('native_session_id') != session_id:
                    raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
            if provider == 'codex':
                reader = runpy.run_path(str(root / 'hooks/prepare-codex-session-binding.py'))
                if reader['_transcript_header_session_id'](transcript) != session_id:
                    raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
        launch_id = str(uuid4())
        run = base / 'runs' / launch_id
        run.mkdir(mode=0o700);_directory(run)
        intent = dict(kind='orrery-fresh-launch-v1', launch_id=launch_id, provider=provider, cwd=str(cwd),
                      context_digest=client.context_digest, wrapper_root=str(root),
                      resume_session_id=session_id, nonce=secrets.token_hex(32), **identity(client))
        if persistent is not None:intent['persistent'] = True
        managed_plan = None
        if managed:
            from .fresh_harness import plan as native_plan
            managed_plan = native_plan(client, root, provider, plan, run, cwd,
                                       prompt if session_id is None else '', session_id,
                                       persistent=persistent, child=child)
            args = managed_plan['argv']
        else:args = command(root, home, binary, provider, plan, run, cwd, session_id,
                           persistent=persistent, client=client, child=child)
        config_args = [args[0], *args[3:]] if provider == 'codex' and session_id is not None else list(args)
        if task is not None:
            _, _, child_record = family(client)
            if binary != task['binary']:raise B1Error('FRESH_CHILD_INTENT_CONFLICT')
            if not managed:
                model_args = ['--model', child_record['model']]
                effort = child_record.get('effort')
                if effort:
                    model_args += (['--effort', effort] if provider == 'claude' else
                             ['-c', 'model_reasoning_effort=' + json.dumps(effort)])
                args += model_args
                config_args += model_args
            intent['child_spawn_id'] = task['spawn_id']
        environment = dict(os.environ)
        if persistent is not None:environment.update(persistent.get('environment', {}))
        if persistent is not None:
            from .fresh_persistent import SECRET_ENV
            environment = {key: value for key, value in environment.items() if not SECRET_ENV.search(key)}
        for key in list(environment):
            if (key in {'AGENTSTACK_PROJECT_KEY', 'PROJECT_KEY', 'PARENT_AGENT', 'CHILD_REGISTRATION_TOKEN',
                        'AGENTSTACK_RESERVED_IDENTITY', 'MCP_URL', 'MCP_AGENT_MAIL_TOKEN', 'OPENAI_API_KEY', 'NO_COLOR',
                        'AGENTSTACK_CLIENT_CONFIG', 'AGENTSTACK_GLOBAL_SERVER_CONFIG', 'AGENTSTACK_MCP_URL',
                        'AGENTSTACK_MAIL_ENV', 'AGENTSTACK_MANAGED_AGENTS_FILE',
                        'AGENTSTACK_CODEX_LAUNCH_BINDING', 'AGENTSTACK_CODEX_LAUNCH_ID', 'AGENTSTACK_CODEX_LAUNCH_KIND'}
                    or key.startswith(('AGENTSTACK_LOOKUP_', 'AGENTSTACK_PROXY_'))):environment.pop(key)
        environment.update(AGENTSTACK_RUNTIME_MODE='fresh', AGENTSTACK_FRESH_CLIENT_CONTEXT=str(client.path),
            AGENTSTACK_FRESH_LAUNCH_ID=launch_id, AGENTSTACK_FRESH_LAUNCH_NONCE=intent['nonce'],
            AGENTSTACK_HOME=str(root), AGENTSTACK_PYTHON=sys.executable, AGENT_NAME=owner['agent_name'],
            AGENTSTACK_AGENT_ID=str(owner['mail_agent_id']))
        runtime = base / 'runtime'
        runtime.mkdir(mode=0o700, exist_ok=True);_directory(runtime)
        environment.update(AGENTSTACK_RUNTIME_DIR=str(runtime), AGENTSTACK_HOOKS_DIR=str(root / 'hooks'))
        if managed:environment.update(managed_plan['env'])
        else:environment['CODEX_HOME' if provider == 'codex' else 'CLAUDE_CONFIG_DIR'] = str(home)
        if provider == 'codex':
            if (not os.path.isabs(sys.executable) or not os.path.isfile(sys.executable)
                    or not os.access(sys.executable, os.X_OK)):
                raise B1Error('FRESH_CODEX_PYTHON_UNAVAILABLE')
            # Login shells can reload legacy env.sh and replace AGENTSTACK_PYTHON.
            environment['AGENTSTACK_FRESH_PYTHON'] = sys.executable
            environment.update(AGENTSTACK_FRESH_WRAPPER_ROOT=str(root),
                AGENTSTACK_FRESH_RUNTIME_DIR=str(runtime), AGENTSTACK_FRESH_CODEX_HOME=str(home),
                AGENTSTACK_FRESH_CODEX_BIN=binary)
            _prepare_codex_node_path(binary, cwd, environment)
            args += codex_effective_overrides(root, home, binary, plan, cwd, config_args, environment)
        if task is not None and not managed:args += ['--', prompt]
        from .fresh_delivery import capture, publish
        captured = capture(client, root, launch_id)
        _write_private(run / 'intent.json', intent)
        # A pointer is only an index: previous immutable runs/receipts stay put.
        temporary = base / ('.current-' + launch_id)
        _write_private(temporary, {'launch_id': launch_id})
        os.replace(temporary, current)
        process = None
        try:
            process = subprocess.Popen(args, cwd=cwd, env=environment)
            publish(run, captured, process, root)
            restarted = False
            if persistent is not None:
                from .fresh_persistent import wait_provider
                code, restarted = wait_provider(process, run, wrapper_root=root if provider == 'hermes' else None)
            else:code = process.wait()
        except BaseException as error:
            if process is not None and process.poll() is None:
                process.terminate()
                try:process.wait(timeout=5)
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
            # Leave current as unknown; recovery is a documented operator action.
            if isinstance(error, B1Error) and error.code == 'FRESH_LAUNCH_OUTCOME_UNKNOWN':
                error.details['launch_id'] = launch_id
            raise
        # Lifecycle closure does not imply native readiness. A missing receipt
        # must not strand a run whose actual wait/required child checks finished.
        _write_private(run / 'ended.json', {'launch_id': launch_id, 'exit_code': code})
        if code == 0:
            observed = _read_private(run / 'session.json')
            pinned(client, observed)
        if restarted:raise B1Error('FRESH_BOT_RESTART_REQUIRED')
        return code


def session_state(client, payload):
    """Re-read the launch gates for each native callback/publication."""
    base = layout(client)
    launch_id = native_id(os.environ.get('AGENTSTACK_FRESH_LAUNCH_ID'))
    run = base / 'runs' / launch_id
    _directory(run)
    intent = _read_private(run / 'intent.json')
    pinned(client, intent)
    if (intent.get('launch_id') != launch_id or intent.get('nonce') != os.environ.get('AGENTSTACK_FRESH_LAUNCH_NONCE')
            or read_run_end(client, run) is not None):raise B1Error('FRESH_LAUNCH_RECEIPT_MISMATCH')
    current = _read_private(base / 'current.json')
    if current != {'launch_id': launch_id}:raise B1Error('FRESH_LAUNCH_RECEIPT_MISMATCH')
    managed = intent['provider'] in {'dsh','hermes'}
    if managed:
        from .fresh_harness import native_session_id
        session_id = native_session_id(payload.get('session_id'))
    else:session_id = native_id(payload.get('session_id'))
    if intent['resume_session_id'] is not None and intent['resume_session_id'] != session_id:
        raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
    return base, run, intent, session_id


def same_session_file(path, value):
    try:_write_private(path, value)
    except FileExistsError:
        if _read_private(path) != value:raise B1Error('FRESH_NATIVE_SESSION_MISMATCH') from None


def session_candidate(client, run, intent, session_id, transcript, home):
    # Non-strict resolution admits a candidate only; it never proves readiness.
    resolved = transcript.resolve()
    if not transcript.is_absolute() or not resolved.is_relative_to(home):
        raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
    return dict(kind='orrery-fresh-session-start-v1', launch_id=run.name,
        provider='claude', context_digest=client.context_digest, **identity(client),
        native_session_id=session_id, transcript_path=str(transcript),
        resolved_transcript_path=str(resolved), provider_home=str(home), intent_digest=digest(intent))


def publish_session(client, payload, state, transcript):
    base, run, intent, session_id = state
    checked = session_state(client, payload)
    if checked != state:raise B1Error('FRESH_LAUNCH_RECEIPT_MISMATCH')
    receipt = dict(kind='orrery-fresh-native-session-v1', context_digest=client.context_digest,
                   provider=intent['provider'], native_session_id=session_id,
                   transcript_path=str(transcript), **identity(client))
    for path, value in ((base / 'sessions' / (session_id + '.json'), receipt),
                        (run / 'session.json', dict(receipt, launch_id=run.name))):
        same_session_file(path, value)


async def record_session(client, payload, *, defer_transcript=False):
    if not isinstance(payload, dict):raise B1Error('FRESH_SESSION_EVENT_INVALID')
    if payload.get('hook_event_name') != 'SessionStart':return
    await verified_owner(client)
    state = session_state(client, payload)
    base, run, intent, session_id = state
    if intent.get('persistent') and any((run / name).exists() for name in ('session.json', 'session-start.json')):
        from .fresh_persistent import request_restart
        request_restart(client, payload)
    managed = intent['provider'] in {'dsh','hermes'}
    from .fresh_child import provider_home
    if managed:
        from .fresh_harness import session_reference
        transcript = session_reference(client, intent, session_id)
    else:
        home = provider_home(client, intent['provider'])
        transcript = Path(payload.get('transcript_path', ''))
        if not transcript.is_absolute():raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
        candidate = None
        path = run / 'session-start.json'
        if intent['provider'] == 'claude' and (defer_transcript or path.exists() or path.is_symlink()):
            candidate = session_candidate(client, run, intent, session_id, transcript, home)
            if (path.exists() or path.is_symlink()) and _read_private(path) != candidate:
                raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
        try:resolved = transcript.resolve(strict=True)
        except FileNotFoundError:
            if (not defer_transcript or candidate is None or (run / 'session.json').exists()
                    or (run / 'session.json').is_symlink()):raise
            if session_state(client, payload) != state:raise B1Error('FRESH_LAUNCH_RECEIPT_MISMATCH')
            same_session_file(path, candidate)
            return False
        if (not resolved.is_relative_to(home)
                or (candidate is not None and str(resolved) != candidate['resolved_transcript_path'])):
            raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
    if intent['provider'] == 'codex':
        root = root_path(intent['wrapper_root'])
        reader = runpy.run_path(str(root / 'hooks/prepare-codex-session-binding.py'))
        if reader['_transcript_header_session_id'](transcript) != session_id:
            raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
    publish_session(client, payload, state, transcript.resolve() if managed else resolved)
    return True


async def complete_pending_session(client, payload):
    """A PostToolUse can complete only an admitted Claude SessionStart."""
    base = layout(client)
    run = base / 'runs' / native_id(os.environ.get('AGENTSTACK_FRESH_LAUNCH_ID'))
    _directory(run)
    if read_run_end(client, run) is not None:raise B1Error('FRESH_LAUNCH_RECEIPT_MISMATCH')
    if (run / 'session.json').exists() or (run / 'session.json').is_symlink():return True
    await verified_owner(client)
    state = session_state(client, payload)
    base, run, intent, session_id = state
    if intent['provider'] != 'claude':raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
    saved = _read_private(run / 'session-start.json')
    if not isinstance(saved.get('transcript_path'), str):raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
    from .fresh_child import provider_home
    home = provider_home(client, 'claude')
    transcript = Path(saved['transcript_path'])
    if ('transcript_path' in payload and payload['transcript_path'] != str(transcript)):
        raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
    if saved != session_candidate(client, run, intent, session_id, transcript, home):
        raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
    try:resolved = transcript.resolve(strict=True)
    except FileNotFoundError:return False
    if not resolved.is_relative_to(home) or str(resolved) != saved['resolved_transcript_path']:
        raise B1Error('FRESH_NATIVE_SESSION_MISMATCH')
    publish_session(client, payload, state, resolved)
    return True
