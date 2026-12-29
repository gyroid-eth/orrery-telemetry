#!/usr/bin/env python3
"""Non-secret config helpers for the standard native harness launcher."""
from __future__ import annotations

import argparse
import ast
import functools
import importlib
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time
import types
import uuid

if __package__:
    from . import child_resume, child_tools, llm_secret_reader, native_connections, native_server_models, opencode_go_models
else:
    # Isolated Python excludes the script directory from sys.path. Load only
    # product siblings through a private package, independent of cwd/PYTHONPATH.
    package = types.ModuleType('_orrery_thin_cli_hooks')
    package.__path__ = [str(Path(__file__).resolve().parent)]
    sys.modules[package.__name__] = package
    child_resume = importlib.import_module(package.__name__ + '.child_resume')
    child_tools = importlib.import_module(package.__name__ + '.child_tools')
    llm_secret_reader = importlib.import_module(package.__name__ + '.llm_secret_reader')
    native_connections = importlib.import_module(package.__name__ + '.native_connections')
    native_server_models = importlib.import_module(package.__name__ + '.native_server_models')
    opencode_go_models = importlib.import_module(package.__name__ + '.opencode_go_models')

ROOT = Path(__file__).resolve().parents[1]
HARNESSES = {'dsh', 'hermes'}
_VALIDATION_CACHE = {}
VALIDATION_CACHE_SECONDS = 15
VALIDATION_CACHE_ENTRIES = 128
CATALOG_BATCH_SIZE = 32


def read(path):
    return json.loads(Path(path).read_text())


def save(path, value):
    child_resume._atomic_json(Path(path), value)


def prepare_dsh_history(document, state, *, publish=True):
    """Issue a non-secret launch expectation; old callbacks cannot claim a resume."""
    if document.get('program') != 'dsh':
        document.pop('history_binding', None)
        return
    runtime = Path(document['runtime_dir'])
    name = document['agent_name']
    expectation = dict(schema_version=1, provider='dsh', program='dsh',
        agent_name=name, agent_id=state['agent_id'], project_key=document['project_key'],
        launch_id=uuid.uuid4().hex, state_dir=document['state_dir'],
        native_home=str(runtime / 'native/dsh' / name))
    document['history_binding'] = expectation
    if publish:
        save(runtime / 'dsh-history' / (name + '.json'), expectation)


@functools.lru_cache(maxsize=2)
def _declares_thin_config(source):
    return any(isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id == 'THIN_CONFIG_CONTRACT'
        for target in node.targets) and isinstance(node.value, ast.Constant)
        and type(node.value.value) is int and node.value.value == 1 for node in ast.parse(source).body)


def config_generator(root, harness):
    file = Path(root) / 'integrations' / harness / 'thin_config.py'
    try:
        declared = _declares_thin_config(file.read_text())
    except (OSError, SyntaxError):
        declared = False
    if not declared:
        raise ValueError('thin_config_unavailable')
    return file


def static_check(receipt, config, *, harness):
    """Shared catalog/launcher check; no provider imports, key reads or RPC."""
    try:
        if (receipt.get('variant') not in (('plain', 'plain-datadir') if harness == 'dsh' else ('plain',)) or type(receipt.get('thin_config_contract')) is not int or receipt['thin_config_contract'] != 1
                or receipt.get('harness') != harness or receipt.get('complete') is not True):
            return dict(available=False, reason='plain_generation_required')
        config_generator(ROOT, harness)
        details = receipt['details']
        required = ('node','runtime') if harness == 'dsh' else ('hermes_executable','hermes_source','managed_root')
        for key in required:
            value = config[key]
            if value != details[key] or not Path(value).is_absolute() or not Path(value).exists():
                return dict(available=False, reason='runtime_not_prepared')
        executable = config['node' if harness == 'dsh' else 'hermes_executable']
        if not os.access(executable, os.X_OK):
            return dict(available=False, reason='runtime_not_prepared')
        if harness == 'dsh':
            if config.get('patch_receipt'):
                return dict(available=False, reason='plain_generation_required')
            pins = read(ROOT / 'integrations/dsh/runtime-pins.json')
            for pin in pins:
                metadata = Path(config['runtime']) / 'node_modules' / pin['name'] / 'package.json'
                if read(metadata).get('version') != pin['version']:
                    return dict(available=False, reason='runtime_version_mismatch')
        else:
            helper = ROOT / 'integrations/hermes/ca_recipe.py'
            spec = importlib.util.spec_from_file_location('_static_hermes_ca', helper)
            ca = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ca)
            ca.validate_static(ROOT, details)
        return dict(available=True, reason=None)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return dict(available=False, reason='runtime_not_prepared')


def catalog_selection(manifest, harness, backend, model):
    return selection(manifest, harness, backend, model, _catalog=True)


def _catalog_checks(python, generator, document, models):
    """Share the isolated interpreter, never a verdict, across fixed models."""
    code = """
import importlib.util, json, re, sys
spec = importlib.util.spec_from_file_location("orrery_thin_validation", sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
document, models = json.load(sys.stdin)
validate = m.catalog_validator() if hasattr(m, 'catalog_validator') else m.validate_input
results = []
for model in models:
    try:
        validate(dict(document, model=model))
    except ValueError as error:
        results.append(str(error) if re.fullmatch(r"[a-z_]+", str(error)) else "invalid_runtime")
    else:
        results.append(None)
print(json.dumps(results))
"""
    try:
        result = subprocess.run([python, '-I', '-B', '-c', code, str(generator)],
                                input=json.dumps([document, models]), capture_output=True,
                                text=True, check=True, timeout=5)
        reasons = json.loads(result.stdout)
        if (isinstance(reasons, list) and len(reasons) == len(models)
                and all(r is None or isinstance(r, str) and re.fullmatch('[a-z_]+', r) for r in reasons)):
            return reasons
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None  # Fall back to the individual check.


def selection(manifest, harness, backend, model, effort=None, url_index=None, server_url=None, url_key=None,
              dsh_approval_mode=None, *, _catalog=False):
    if harness not in HARNESSES or not model:
        raise ValueError('invalid_harness_selection')
    if dsh_approval_mode is not None:
        if harness != 'dsh':
            raise ValueError('invalid_dsh_approval_mode')
        native_connections.validate_dsh_approval_mode(dsh_approval_mode)
    config_generator(ROOT, harness)
    if not manifest:
        raise ValueError('harness_not_enabled')
    data = native_connections.read_manifest(manifest)
    if data.get('enabled') is not True:
        raise ValueError('harness_not_enabled')
    kind, backend_spec = native_connections.resolve_connection(data, backend)
    route = {}
    batch = ()
    if native_server_models.dynamic(backend_spec):
        route = native_server_models.selection(backend_spec, dict(model=model, url_index=url_index,
            **({'server_url': server_url} if server_url is not None else {}),
            **({'url_key': url_key} if url_key is not None else {})))
    else:
        if url_index is not None or server_url is not None or url_key is not None:
            raise ValueError('unexpected_url_selection')
        if backend_spec.get('model_source') == native_connections.GO_MODEL_SOURCE:
            native_server_models.model_id(model)
            if effort is not None:
                levels, _ = native_connections.declared_efforts(backend_spec, model)
                if effort not in (levels or ()):
                    raise ValueError('invalid_effort')
        else:
            models = backend_spec.get('models', [backend_spec.get('model')])
            if not isinstance(models,list) or not models or not all(isinstance(v,str) and v for v in models):
                raise ValueError('invalid_model_catalog')
            if model not in models:
                raise ValueError('model_mismatch')
            if _catalog and len(models) > 1:
                start = models.index(model) // CATALOG_BATCH_SIZE * CATALOG_BATCH_SIZE
                batch = models[start:start + CATALOG_BATCH_SIZE]
    runner = data['harnesses'][harness]
    if not Path(runner['python']).is_absolute() or not Path(runner['config_file']).is_absolute():
        raise ValueError('runtime_not_prepared')
    template = read(runner['config_file'])
    check = static_check(read(template['generation_receipt']), template, harness=harness)
    if not check['available']:
        raise ValueError(check['reason'])
    document = dict(manifest_file=str(Path(manifest).resolve()), product_root=str(ROOT),
                    backend_id=backend, model=model, **route)
    if effort is not None:
        document['effort'] = effort
    if dsh_approval_mode is not None:
        document['dsh_approval_mode'] = dsh_approval_mode
    code = ('import importlib.util,json,sys,re; '
            's=importlib.util.spec_from_file_location("orrery_thin_validation",sys.argv[1]); '
            'm=importlib.util.module_from_spec(s); s.loader.exec_module(m); '
            '\ntry:m.validate_input(json.loads(sys.argv[2]))'
            '\nexcept ValueError as e: print(str(e) if re.fullmatch(r"[a-z_]+",str(e)) else "invalid_runtime");sys.exit(2)')
    generator = config_generator(ROOT,harness)
    files = [manifest,runner['config_file'],template['generation_receipt'],generator,
             runner['python'], template.get('node'),
             template.get('backend_file'),template.get('profiles',{}).get(backend,{}).get('template'),
             ROOT / 'integrations' / harness / ('orrery_tools.mjs' if harness=='dsh' else 'thin_guard.py')]
    if dsh_approval_mode == 'auto-review':
        files.extend(native_connections.dsh_auto_review_files(template['runtime']))
    fingerprints = []
    for file in files:
        if not file:
            continue
        try:
            info=Path(file).stat()
            fingerprints.append((str(file),info.st_mtime_ns,info.st_ctime_ns,info.st_size))
        except OSError:
            fingerprints.append((str(file),None,None))
    signature = tuple(fingerprints)
    key = (str(manifest),harness,backend,model,effort,url_index,server_url,dsh_approval_mode)
    cached = _VALIDATION_CACHE.get(key)
    if cached and cached[0] == signature and time.monotonic()-cached[1] < VALIDATION_CACHE_SECONDS:
        reason = cached[2]
    else:
        reasons = None
        if len(batch) > 1:
            group = (*key[:3], tuple(batch))
            failed = _VALIDATION_CACHE.get(group)
            if not failed or failed[0] != signature or time.monotonic() - failed[1] >= VALIDATION_CACHE_SECONDS:
                reasons = _catalog_checks(runner['python'], generator, document, batch)
                if reasons is None:  # Don't pay the batch timeout again for each model.
                    _VALIDATION_CACHE[group] = (signature, time.monotonic(), None)
        if reasons is None:
            try:
                result = subprocess.run([runner['python'], '-I', '-B', '-c', code,
                    str(generator), json.dumps(document)], capture_output=True, text=True, timeout=5)
                reason = None
                if result.returncode:
                    text = result.stdout.strip()
                    reason = text if re.fullmatch(r'[a-z_]+', text) else 'runtime_not_prepared'
            except subprocess.TimeoutExpired:
                reason = 'validate_timeout'
            batch, reasons = [model], [reason]
        # These fixed models differ only by ID. Each lookup still checks
        # its own launcher, files and model-specific result.
        checked = time.monotonic()
        for candidate, verdict in zip(batch, reasons):
            _VALIDATION_CACHE[(*key[:3], candidate, *key[4:])] = (signature, checked, verdict)
        reason = reasons[batch.index(model)]
        while len(_VALIDATION_CACHE) > VALIDATION_CACHE_ENTRIES:
            _VALIDATION_CACHE.pop(next(iter(_VALIDATION_CACHE)))
    if reason:
        raise ValueError(reason)
    return {**runner, 'connection_kind': kind, **route,
            'workspace_restricted': 'allowed_workspaces' in backend_spec,
            'credential_ref': None if native_connections.keyless(backend_spec) else backend_spec.get('credential_ref')}


def write_instructions(state_dir, project_key, *, tools=None, program=None):
    spec = importlib.util.spec_from_file_location('harness_instruction_blocks', ROOT / 'bin/lib/instruction_blocks.py')
    renderer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(renderer)
    instructions = state_dir / 'instructions.md'
    body = renderer.render(
        'harness', (ROOT / 'codex/AGENTS.md').read_bytes(), str(ROOT), project_key,
        instance=renderer.instance_scope_active(ROOT))
    if tools is not None:
        body += ("\n\n" + child_tools.prompt_text(tools, program) + "\n").encode()
    child_resume._atomic_bytes(instructions, body)
    return instructions


def _unreadable_skill_entry(skills):
    """The first entry dsh could not read, relative to the skills root, or None.

    dsh's skill-filesystem fails a whole listing on one unreadable entry, which
    would hide the product skills as well, so such a root is not offered.
    """
    try:
        entries = sorted(os.scandir(skills), key=lambda entry: entry.name)
    except OSError:
        return '.'
    for entry in entries:
        try:
            if entry.is_dir():
                if not os.access(entry.path, os.R_OK | os.X_OK):
                    return entry.name
                skill = Path(entry.path) / 'SKILL.md'
                if (skill.exists() or skill.is_symlink()) and not os.access(skill, os.R_OK):
                    return entry.name + '/SKILL.md'
            elif entry.name.endswith('.md') and not os.access(entry.path, os.R_OK):
                return entry.name
        except OSError:
            return entry.name
    return None


def personal_skill_home(program):
    """(Claude config directory, reason) for the personal skills a dsh child reads.

    A Claude child reads $CLAUDE_CONFIG_DIR/skills, or ~/.claude/skills when that
    variable is unset. The installer links product skills there only under
    names the user does not already own, so a same-named personal skill wins.
    The directory is None whenever the personal skills cannot be used; the
    child then starts with the product skills only, as before.
    """
    if program != 'dsh':
        return None, None
    configured = os.environ.get('CLAUDE_CONFIG_DIR', '').strip()
    try:
        home = Path(os.path.expanduser(configured)) if configured else Path.home() / '.claude'
    except (KeyError, RuntimeError):
        return None, 'claude_config_dir_unresolved'
    if not home.is_absolute():
        return None, 'claude_config_dir_unresolved'
    if not (home / 'skills').is_dir():
        # dsh falls back to ~/.agents/skills when no Claude config exists.
        fallback = Path.home() / '.agents'
        if (fallback / 'skills').is_dir():
            home = fallback
        else:
            return None, None
    problem = _unreadable_skill_entry(home / 'skills')
    return (None, 'unreadable_skill: ' + problem) if problem else (str(home), None)


def ego_sandbox(document, *, full_access=False):
    """The effective terminal policy used for the ego lite launch check.

    Standalone Hermes needs an explicit local terminal policy for ego lite.
    """
    if document['program'] == 'dsh':
        return document.get('dsh_approval_mode') or native_connections.DSH_DEFAULT_APPROVAL_MODE
    if document['program'] == 'hermes' and not document.get('parent_agent'):
        return 'local' if full_access and document.get('hermes_permission') == 'danger-full-access' else 'inherit'
    return 'local' if document.get('child_sandbox') is False else 'inherit'


def check_ego_resume(document, tools, *, child_sandbox, full_access=False):
    policy = dict(document)
    if policy['program'] == 'hermes':
        permission = ('danger-full-access' if full_access else
                      os.environ.get('AGENTSTACK_HERMES_PERMISSION') or policy.get('hermes_permission'))
        if permission in ('workspace-write', 'danger-full-access'):
            policy['hermes_permission'] = permission
            policy['child_sandbox'] = permission == 'workspace-write'
        elif policy.get('parent_agent'):
            policy['child_sandbox'] = child_sandbox == 'on'
    elif policy.get('parent_agent'):
        policy['child_sandbox'] = child_sandbox == 'on'
    return child_tools.check_ego_launch(tools, provider=policy['program'],
                                       sandbox=ego_sandbox(policy, full_access=full_access), managed_resume=True)


def generate_plan(document, runner, *, tools=None, child_sandbox=None, full_access=False):
    """One generator path for initial launch and exact-ID resume."""
    if runner.get('workspace_restricted'):
        native_connections.require_workspace(native_connections.read_manifest(document['manifest_file']),
                                             document['backend_id'], document['cwd'])
        document['workspace_restricted'] = True
    state_dir = Path(document['state_dir'])
    tools = document['tools'] if tools is None else tools
    # Re-evaluate against authenticated Mail, never the previous merged output.
    # Keep the source in saved input for dynamic prelaunch regeneration as well.
    document.setdefault('mcp_base_config', document['mcp_config'])
    # Re-read at every launch and resume, like the Claude CLI does. Only dsh
    # children get it; Hermes keeps its product skill links unchanged.
    home, reason = personal_skill_home(document.get('program'))
    document['personal_skills_home'], document['personal_skills_reason'] = home, reason
    if document.get('parent_agent') and document['program'] != 'dsh':
        effective_sandbox = os.environ.get('AGENTSTACK_CHILD_SANDBOX') if child_sandbox is None else child_sandbox
        document['child_sandbox'] = effective_sandbox == 'on'
    if document['program'] == 'hermes':
        # Persist the New Agent choice so a resume does not fall back to the
        # global child sandbox (which could widen Workspace to local).
        permission = ('danger-full-access' if full_access else
                      os.environ.get('AGENTSTACK_HERMES_PERMISSION') or document.get('hermes_permission'))
        if permission in ('workspace-write', 'danger-full-access'):
            document['hermes_permission'] = permission
            document['child_sandbox'] = permission == 'workspace-write'
    managed_ego = bool(document.get('project_key'))
    ego = managed_ego and tools['tools'].get('browser_mode') == 'ego'
    if ego and child_tools.ego_on_wsl():
        managed_resume = bool(document.get('resume_session_id'))
        reason = child_tools.ego_harness_reason(document['program'],
                                               sandbox=ego_sandbox(document, full_access=full_access),
                                               legacy_new_spawn=not managed_resume,
                                               managed_resume=managed_resume)
        if reason:
            raise child_tools.ToolsError(reason)
    if managed_ego:
        document['instructions_file'] = str(write_instructions(
            state_dir, document['project_key'], tools=tools if ego else None, program=document['program']))
    managed_screen = None
    if 'project_key' in document:
        generation = document.setdefault('screen_generation', uuid.uuid4().hex)
        managed_screen = child_tools.screen_definition(tools, document['runtime_dir'],
            document['project_key'], document['agent_name'], generation)
    elif child_tools.screen_mode(tools) is not None:
        raise child_tools.ToolsError('orrery-screen requires the standard child launcher')
    document['mcp_selection'] = child_tools.native_plan(tools, cwd=document['cwd'],
        managed_screen=managed_screen,
        claude_json=os.environ.get('AGENTSTACK_CLAUDE_JSON',str(Path.home()/'.claude.json')),
        codex_config=child_tools.native_codex_config(), managed_ego=managed_ego)
    merged_mcp = read(document['mcp_base_config'])
    merged_mcp['mcpServers'].update(document['mcp_selection']['servers'])
    selected_mcp = state_dir / 'selected-mcp.json'
    save(selected_mcp, merged_mcp)
    document['mcp_config'] = str(selected_mcp)
    source, output = state_dir / 'input.json', state_dir / 'launch.json'
    save(source, document)
    result = subprocess.run([runner['python'], '-B', str(config_generator(ROOT,document['program'])),
        '--input', str(source), '--out', str(output)], capture_output=True, text=True)
    if result.returncode:
        reason = re.search(r'^(?:DSH|HERMES)_THIN_CONFIG_ERROR=([a-z_]+)$', result.stderr.strip())
        raise ValueError(reason[1] if reason else 'thin_config_generation_failed')
    plan = read(output)
    validate_plan(plan, document['cwd'])
    profile = {key: str(Path(plan['env'][key]).resolve()) for key in ('DSH_HOME', 'HERMES_HOME')
               if key in plan.get('env', {})}
    expected_profile = {key: str(Path(value).resolve())
                        for key, value in document.get('native_profile_env', profile).items()}
    if expected_profile != profile:
        raise ValueError('native_resume_profile_changed')
    document['native_profile_env'] = profile
    save(source, document)
    return state_dir


def proxy_environment(runtime, name, state):
    """The proxy env for a resumed dsh/Hermes child.

    Parent lineage wins.  The wider Mail surface is enabled only when the
    launcher recorded an explicit standalone launch; a state without that
    field stays narrow.
    """

    parent = state.get('parent_agent')
    if parent and not child_resume.PROXY_PARENT_AGENT.fullmatch(parent):
        raise ValueError('invalid_parent_identity')
    proxy_env = dict(AGENTSTACK_PROXY_AGENT_NAME=name,
        AGENTSTACK_PROXY_TOKEN_FILE=str(runtime / ('agent_token_' + name)),
        AGENTSTACK_PROXY_PROGRAM=state['program'], AGENTSTACK_PROJECT_KEY=state['project_key'],
        AGENTSTACK_RUNTIME_DIR=str(runtime),
        AGENTSTACK_MCP_URL=os.environ.get('AGENTSTACK_MCP_URL', 'http://127.0.0.1:18765/mcp'),
        AGENTSTACK_MAIL_ENV=os.environ.get('AGENTSTACK_MAIL_ENV', str(Path.home()/'.agentstack/mail/.env')),
        AGENTSTACK_MAIL_HTTP_BEARER_MODE=os.environ.get('AGENTSTACK_MAIL_HTTP_BEARER_MODE','auto'),
        AGENTSTACK_PYTHON=os.environ.get('AGENTSTACK_PYTHON') or sys.executable)
    if parent:
        proxy_env['AGENTSTACK_PROXY_PARENT_AGENT'] = parent
    elif state.get('standalone') is True:
        proxy_env['AGENTSTACK_PROXY_STANDALONE'] = '1'
    return not parent and state.get('standalone') is True, proxy_env


def prepare_resume(runtime_dir, name, project_key=None, *, child_sandbox=None):
    if not isinstance(name, str) or not child_resume.SAFE_NAME.fullmatch(name):
        raise ValueError('invalid_agent_name')
    runtime = Path(runtime_dir).resolve()
    state = child_resume._load_state(runtime / 'child-agents' / (name + '.json'))
    child_resume._validate_identity(state, agent_name=name, project_key=project_key)
    if not state.get('resume_in_progress_at'):
        raise ValueError('native_resume_not_prepared')
    document = child_resume.native_resume_input(runtime, state)
    tools = child_resume.native_tools_selection(runtime, state, document)
    runner = selection(document['manifest_file'], document['program'], document['backend_id'],
                       document['model'], document.get('effort'),
                       document.get('url_index'), document.get('server_url'), document.get('url_key'),
                       document.get('dsh_approval_mode'))
    if runner.get('connection_kind', document['backend_kind']) != document['backend_kind']:
        raise ValueError('connection_kind_changed')
    state_dir = Path(document['state_dir'])
    previous = read(state_dir / 'launch.json')
    document.setdefault('native_profile_env', {key: previous.get('env', {}).get(key)
        for key in ('DSH_HOME', 'HERMES_HOME') if key in previous.get('env', {})})
    if document['program'] == 'hermes':
        # Use the generator's HOME/pin policy before rewriting the saved prompt,
        # Mail configuration, instructions or input for this attempt.
        generator = runpy.run_path(str(config_generator(ROOT, 'hermes')))
        try:
            generator['child_home'](document)
        except ValueError as error:
            reason = str(error)
            if reason in {'native_resume_profile_changed', 'native_resume_profile_missing',
                          'native_resume_legacy_profile', 'native_resume_home_missing',
                          'native_resume_history_missing'}:
                raise child_resume.ResumeStateError(reason, 'Native resume HOME prerequisites are unavailable') from None
            raise
    prompt = state_dir / 'resume-prompt.txt'
    child_resume._atomic_bytes(prompt, b'')
    parent = state.get('parent_agent')
    standalone, proxy_env = proxy_environment(runtime, name, state)
    proxy = dict(command=os.environ.get('AGENTSTACK_MCP_PROXY') or str(
        ROOT / 'integrations/codex_app/plugin/scripts/run-mcp.sh'), args=[], env=proxy_env)
    mcp = state_dir / 'resume-mail.json'
    save(mcp, child_tools.claude_config(proxy, claude_json=os.environ.get(
        'AGENTSTACK_CLAUDE_JSON', str(Path.home()/'.claude.json'))))
    document['env'].update(AGENT_NAME=name, AGENTSTACK_HOME=str(ROOT),
        AGENTSTACK_RUNTIME_DIR=str(runtime), AGENTSTACK_PROJECT_KEY=state['project_key'])
    document.update(product_root=str(ROOT), parent_agent=parent, standalone=standalone,
                    mcp_config=str(mcp), mcp_base_config=str(mcp),
                    prompt_file=str(prompt),
                    screen_generation=uuid.uuid4().hex,
                    resume_attempt_at=state['resume_in_progress_at'])
    prepare_dsh_history(document, state, publish=False)
    full = child_resume.full_access_bound(runtime, state, document['resume_session_id'], native=document)
    generate_plan(document, runner, tools=tools, child_sandbox=child_sandbox, full_access=full)
    (state_dir / 'native-exit.status').unlink(missing_ok=True)
    return state_dir


def resume_command(runtime_dir, name, project_key=None):
    if not isinstance(name, str) or not child_resume.SAFE_NAME.fullmatch(name):
        raise ValueError('invalid_agent_name')
    runtime = Path(runtime_dir).resolve()
    state = child_resume._load_state(runtime / 'child-agents' / (name + '.json'))
    child_resume._validate_identity(state, agent_name=name, project_key=project_key)
    document = child_resume.native_resume_input(runtime, state)
    source = read(Path(document['state_dir']) / 'input.json')
    if (not state.get('resume_in_progress_at')
            or source.get('resume_attempt_at') != state['resume_in_progress_at']
            or source.get('resume_session_id') != document['resume_session_id']):
        raise ValueError('native_resume_not_prepared')
    full = child_resume.full_access_bound(runtime, state, document['resume_session_id'], native=document)
    invocation = command(document['state_dir'], name, full_access=full,
                         tools=child_resume.native_tools_selection(runtime, state, document), runtime_dir=runtime_dir)
    child_resume.prepare_active_state(runtime, name, project_key=state['project_key'],
                                     program=state['program'])
    if document.get('history_binding'):
        save(runtime / 'dsh-history' / (name + '.json'), document['history_binding'])
    return invocation


def prepare(args, *, launching=False):
    approval_mode = getattr(args, 'dsh_approval_mode', None)
    if approval_mode is not None and args.harness != 'dsh':
        raise ValueError('invalid_dsh_approval_mode')
    if args.harness == 'dsh':
        approval_mode = native_connections.resolve_dsh_approval_mode(approval_mode)
    if not re.fullmatch(r'[0-9a-f]{32}', args.generation):
        raise ValueError('invalid_registration_generation')
    runtime = Path(args.runtime_dir).resolve()
    child_file = runtime / 'child-agents' / (args.agent_name + '.json')
    state = child_resume._load_state(child_file)
    child_resume._validate_identity(state, agent_name=args.agent_name,
                                   project_key=args.project_key, program=args.harness)
    if not child_resume._registration_matches(
            child_file.with_name('.' + args.agent_name + '.registration-pending.json'), args.generation):
        raise ValueError('registration_attempt_changed')
    url_index = getattr(args, 'url_index', None)
    url_key = getattr(args, 'url_key', None)
    if url_index is not None and not url_key:
        raise ValueError('url_selection_required')
    runner = selection(args.manifest, args.harness, args.backend, args.model, args.effort,
                       url_index, None, url_key, approval_mode)
    if runner.get('workspace_restricted'):
        native_connections.require_workspace(native_connections.read_manifest(args.manifest), args.backend, args.cwd)
    if sys.platform == 'linux':
        ref = runner.get('credential_ref')
        if ref is not None:
            item_state = llm_secret_reader.ref_state(ref)
            if item_state == 'locked':
                raise ValueError('credential_keyring_locked')
            if item_state == 'missing':
                # Only a missing item needs a save destination; an item already
                # saved is readable even when ReadAlias is '/'.
                llm_secret_reader.warn_default_collection(ref, item_state=item_state)
                raise ValueError('credential_item_missing')
    state_dir = child_file.parent / (args.agent_name + '.harness') / args.generation
    state_dir.mkdir(parents=True, mode=0o700)
    os.chmod(state_dir, 0o700)
    prompt = state_dir / 'initial-prompt.txt'
    child_resume._atomic_bytes(prompt, Path(args.prompt_file).read_bytes())
    kind = runner.get('connection_kind') or native_connections.connection_kind(args.backend)
    document = dict(agent_name=args.agent_name, program=args.harness, backend_id=args.backend,
        backend_kind=kind,
        model=args.model, project_key=args.project_key, cwd=str(Path(args.cwd).resolve()),
        screen_generation=args.generation,
        parent_agent=args.parent_agent or None,
        # Only the launcher's explicit flag may widen this launch.
        standalone=getattr(args, "standalone", None) == "1",
        product_root=str(ROOT), runtime_dir=str(runtime),
        state_dir=str(state_dir), mcp_config=str(Path(args.mcp_config).resolve()),
        prompt_file=str(prompt),
        manifest_file=str(Path(args.manifest).resolve()), tools=json.loads(args.tools),
        env=dict(AGENT_NAME=args.agent_name, AGENTSTACK_HOME=str(ROOT),
                 AGENTSTACK_RUNTIME_DIR=str(runtime), AGENTSTACK_PROJECT_KEY=args.project_key))
    document.update({key: runner[key] for key in ('url_index', 'server_url', 'url_key') if key in runner})
    if getattr(args,'helper_model',None) not in (None,'','same'):
        document['helper_model'] = args.helper_model
    if getattr(args, 'web_search', None):
        document['web_search'] = args.web_search
    if approval_mode is not None:
        document['dsh_approval_mode'] = approval_mode
    if args.effort is not None:
        document['effort'] = args.effort
    prepare_dsh_history(document, state)
    if launching:  # The selection above has just checked this CLI and this connection.
        dynamic_prelaunch(document, runner)
    generate_plan(document, runner, full_access=launching and getattr(args, 'full_access', False))
    state.update(harness=args.harness, harness_backend=args.backend,
                 harness_backend_kind=kind, harness_state_dir=str(state_dir),
                 standalone=getattr(args, "standalone", None) == "1")
    if args.parent_agent:
        servers = document["mcp_selection"]["servers"]
        state["spawn_tools"] = {
            **document["tools"],
            "browser_forwarded": any(child_tools._codex_chrome_server(name, definition)
                                     for name, definition in servers.items()),
        }
    save(child_file, state)
    return state_dir


def validate_plan(plan, cwd):
    argv, env = plan.get('argv'), plan.get('env', {})
    if (not isinstance(argv, list) or not argv or
            not all(isinstance(arg, str) and '\0' not in arg for arg in argv) or
            not Path(argv[0]).is_absolute() or plan.get('cwd') != cwd):
        raise ValueError('invalid_native_launch_plan')
    if not isinstance(env, dict) or not all(isinstance(k,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',k)
            and isinstance(v,str) and '\0' not in v for k,v in env.items()):
        raise ValueError('invalid_native_environment')
    # Config generators return references only. Credentials are acquired by the CLI.
    if any(k.endswith(('_API_KEY','_REGISTRATION_TOKEN')) or k in ('CHILD_REGISTRATION_TOKEN','MCP_AGENT_MAIL_TOKEN') for k in env):
        raise ValueError('credential_value_in_launch_plan')


def dynamic_prelaunch(source, runner=None):
    """Verify a discovered model and record its runtime metadata before launching."""
    if source.get('backend_id') == native_connections.GO_MODEL_SOURCE:
        data = native_connections.read_manifest(source['manifest_file'])
        _, spec = native_connections.resolve_connection(data, source['backend_id'])
        if spec.get('model_source') == native_connections.GO_MODEL_SOURCE:
            native_connections.require_workspace(data, source['backend_id'], source['cwd'])
            runner = runner or selection(source['manifest_file'], source['program'], source['backend_id'],
                               source['model'], source.get('effort'), None, None, None,
                               source.get('dsh_approval_mode'))
            model = opencode_go_models.require_model(spec, source['model'], source['program'])
            source['server_context'] = {'n_ctx': model['context']}
            if model.get('output') is not None:
                source['server_output'] = model['output']
            source['server_input_modalities'] = ['text', 'image'] if model['vision'] else ['text']
            source.pop('server_efforts', None)
            if 'efforts' in model:
                source['server_efforts'] = model['efforts']
            return runner
    if 'url_index' in source:
        manifest = native_connections.read_manifest(source['manifest_file'])
        _, spec = native_connections.resolve_connection(manifest, source['backend_id'])
        if not native_server_models.dynamic(spec):
            raise ValueError('server_url_changed')
        route = native_server_models.selection(spec, source)
        runner = runner or selection(source['manifest_file'], source['program'], source['backend_id'],
            source['model'], source.get('effort'), route['url_index'], route['server_url'], route['url_key'],
            source.get('dsh_approval_mode'))
        generator = runpy.run_path(str(config_generator(ROOT, source['program'])))
        facts = generator['validate_input'](source)
        key = native_server_models.read_key(facts, source['program'])
        row = native_server_models.require_model(route['server_url'], source['model'], key)
        if source.get('effort') is not None:
            levels, _, _ = native_connections.local_spawn_efforts(spec, source['model'], row.get('efforts'))
            if source['effort'] not in (levels or ()):
                raise ValueError('effort_not_declared')
        source['server_context'] = native_server_models.launch_context(spec, row, source['program'])
        source['server_input_modalities'] = row.get('architecture', {}).get('input_modalities')
        source.pop('server_efforts', None)
        if 'efforts' in row:
            source['server_efforts'] = row['efforts']
        return runner
    return None


def command(state_dir, name, *, tools=None, runtime_dir=None, prepared=False, full_access=False):
    import shlex
    source = read(Path(state_dir) / 'input.json')
    if source['agent_name'] != name:
        raise ValueError('native_identity_mismatch')
    manifest_file = source.get('manifest_file')
    if source.get('workspace_restricted') or (manifest_file and Path(manifest_file).is_file()):
        manifest = native_connections.read_manifest(manifest_file)
        entries = manifest.get('backends') if isinstance(manifest, dict) else None
        # A legacy launch may carry an empty manifest. Enforce the recorded
        # restriction, or a connection the manifest declares.
        if source.get('workspace_restricted') or (
                isinstance(entries, dict) and source['backend_id'] in entries):
            native_connections.require_workspace(manifest, source['backend_id'], source['cwd'])
    runner = None if prepared else dynamic_prelaunch(source)
    if runner is not None:
        generate_plan(source, runner, tools=tools)
    plan = read(Path(state_dir) / 'launch.json')
    validate_plan(plan, source['cwd'])
    env = dict(plan.get('env', {}))
    if full_access:
        policy = 'dsh_approval_mode' if source['program'] == 'dsh' else 'hermes_permission'
        if (not source.get('standalone') or source.get('parent_agent')
                or source.get(policy) != 'danger-full-access'):
            raise ValueError('invalid_access_mode')
        if prepared and not source.get('resume_session_id'):
            env['AGENTSTACK_NATIVE_FULL_ACCESS'] = str(state_dir)
        if source['program'] == 'hermes':
            # Reconstruct from verified state, never a persisted argv.
            plan['argv'].append('--yolo')
    # PATH stays in the pane's shell (ego_shell_environment), never in `env`:
    # an env PATH would overwrite the WSL ego shim and the pane's login PATH.
    invocation = shlex.join(['env', *[k+'='+v for k,v in env.items()], *plan['argv']])
    # dsh takes the entire prompt as one argument. Keep large quoted plans
    # out of tmux's command message, preserving argv and native exit status.
    if len(invocation.encode()) > 8192:
        script = Path(state_dir) / 'native-launch.sh'
        child_resume._atomic_bytes(script, ('exec ' + invocation + '\n').encode())
        invocation = shlex.join(['/bin/sh', str(script)])
    cleanup = shlex.join(['/bin/bash', str(ROOT / 'hooks/cleanup-child-agent.sh'), name])
    # Same lifetime and exit cleanup as native Codex; no ORRERY runtime wrapper.
    # Record native termination before slow/unreachable Mail cleanup can keep
    # its pane shell alive. This is not a task or turn completion receipt.
    marker = shlex.quote(str(Path(state_dir) / 'native-exit.status'))
    selected_tools = source.get('tools') if tools is None else tools
    environment = child_tools.ego_shell_environment(selected_tools)
    if selected_tools and selected_tools['tools'].get('browser_mode') == 'ego' and child_tools.ego_on_wsl():
        ego_prefix = child_tools.ego_shell_prefix(selected_tools, runtime_dir or source['runtime_dir'],
                                                 provider=source['program'],
                                                 sandbox=ego_sandbox(source, full_access=full_access),
                                                 managed_resume=bool(source.get('resume_session_id')))
        invocation = f"({ego_prefix}{invocation})"
    # A tmux server started in a deleted worktree can ignore new-session -c.
    # Keep a failed cd on the same exit-record and cleanup path as the CLI.
    workspace = shlex.quote(source['cwd'])
    launch = f'cd -- {workspace} && {{ {environment}{invocation}; }}'
    return (launch + '; native_rc=$?; marker_rc=0; printf "%s\\n" "$native_rc" > ' + marker +
            ' || marker_rc=1; ' + cleanup +
            ' || exit $?; test "$marker_rc" = 0 || exit "$marker_rc"; exit "$native_rc"')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('validate', 'prepare', 'command', 'launch', 'resume-prepare', 'resume'))
    for key in ('harness', 'backend', 'model', 'effort', 'manifest', 'runtime-dir', 'agent-name',
                'project-key', 'generation', 'cwd', 'parent-agent', 'standalone', 'mcp-config', 'prompt-file', 'state', 'helper-model', 'url-key'):
        parser.add_argument('--' + key)
    parser.add_argument('--tools', default='{"base":"default","tools":{}}')
    parser.add_argument('--url-index', type=int)
    parser.add_argument('--web-search', choices=('exa', 'searxng'))
    parser.add_argument('--dsh-approval-mode', choices=native_connections.DSH_APPROVAL_MODES)
    parser.add_argument('--full-access', action='store_true')
    args = parser.parse_args()
    try:
        if args.action == 'validate':
            selection(args.manifest, args.harness, args.backend, args.model, args.effort,
                      args.url_index, None, args.url_key, args.dsh_approval_mode)
        elif args.action == 'prepare':
            print(prepare(args))
        elif args.action == 'launch':  # Both steps of a new child in one process: its folder, then its command.
            state_dir = prepare(args, launching=True)
            invocation = command(state_dir, args.agent_name, runtime_dir=args.runtime_dir,
                                 prepared=True, full_access=args.full_access)
            print(state_dir, invocation, sep='\n')
        elif args.action == 'resume-prepare':
            print(prepare_resume(args.runtime_dir, args.agent_name, args.project_key))
        elif args.action == 'resume':
            print(resume_command(args.runtime_dir, args.agent_name, args.project_key))
        else:
            print(command(args.state, args.agent_name, runtime_dir=args.runtime_dir))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        reason = str(error) if re.fullmatch(r'[a-z_]+', str(error)) else type(error).__name__
        if reason == 'credential_keyring_locked':
            print('Error: ' + llm_secret_reader.LOCKED_MESSAGE, file=sys.stderr)
            return 1
        detail = ''
        if isinstance(error, child_tools.ToolsError):
            if str(error).startswith(('ego_', 'ego lite ')):
                reason = str(error)
            else:
                # Keep the stable code the dashboard maps to tools_unavailable,
                # but leave the actual selection error in the launcher log.
                reason = 'unsupported_mcp_selection'
                detail = str(error)
        message = 'Harness ' + ('prepare' if args.action == 'launch' else args.action) + ' failed: ' + reason
        if (args.harness in HARNESSES and reason in {'runtime_not_prepared', 'plain_generation_required',
                'runtime_version_mismatch', 'thin_config_unavailable', 'harness_not_enabled', 'FileNotFoundError'}):
            message += (f'. Install or repair {args.harness}. '
                        'See https://github.com/gyroid-eth/orrery/blob/master/docs/native-setup.md')
        print(message, file=sys.stderr)
        if detail:
            print('Detail: ' + detail, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
