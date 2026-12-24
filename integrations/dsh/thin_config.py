"""Write an ordinary native dsh profile. No keys, model providers or requests.

Ordinary config mistakes can launch the wrong route or expose credentials;
validate references and representability before writing the launch plan.
"""
from __future__ import annotations
import argparse
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import sys
from urllib.parse import urlsplit

THIN_CONFIG_CONTRACT = 1
HELPER_MODEL_CONTRACT = 1
CONNECTIONS = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'hooks/native_connections.py'))
SERVER_MODELS = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'hooks/native_server_models.py'))
SKILL_LINKS = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'bin/lib/bundled_skill_links.py'))
AUTO_REVIEW_PACKAGE = CONNECTIONS['DSH_AUTO_REVIEW_PACKAGE']


def compaction_policy(model, context, output):
    """Budget the exact selected route, without assuming another model's capacity."""
    if (type(context) is not int or type(output) is not int or context < 16
            or output <= 0 or output >= context):
        return None
    headroom = context // 10
    threshold = min(context * 8 // 10, context - output - headroom)
    retained = (context - output) * 16 // 100
    if threshold <= retained or headroom < 1:
        return None
    return {'provider': 'deepseek-official', 'model': model,
            'thresholdRatio': 0.8, 'headroomTokens': headroom,
            'retainRatio': 0.16, 'maxTokens': min(output, headroom)}


def read(file):
    return CONNECTIONS['read_manifest'](file)


def save(file, value):
    file = Path(file)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(value, indent=2) + '\n')
    file.chmod(0o600)


def absolute(value, *, directory=False):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError('invalid_path')
    path = Path(value)
    if not (path.is_dir() if directory else path.is_file()):
        raise ValueError('missing_file')
    return path


def model_ids(metadata):
    values = metadata.get('models', [metadata.get('model')])
    if not isinstance(values, list):
        raise ValueError('model_mismatch')
    return [v if isinstance(v, str) else v.get('id') for v in values if isinstance(v, (str, dict))]


def mcp_rows(document):
    if 'mcp_config' not in document:
        return []
    selection = document.get('mcp_selection', {})
    if selection.get('approved') or selection.get('enabled_tools'):
        raise ValueError('unsupported_mcp_selection')
    servers = read(absolute(document['mcp_config'])).get('mcpServers')
    if not isinstance(servers, dict):
        raise ValueError('unsupported_mcp_selection')
    rows = []
    for name, value in servers.items():
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,32}', name) or not isinstance(value, dict):
            raise ValueError('unsupported_mcp_selection')
        if value.get('disabled') is True:
            continue
        config = {'serverName': name}
        if value.get('command') and value.get('type', 'stdio') == 'stdio':
            config.update(transport='stdio', command=value['command'], args=value.get('args', []),
                          env=value.get('env', {}), cwd=value.get('cwd', document.get('cwd', '')))
        elif value.get('type') in ('http', 'streamable-http') and value.get('url'):
            config.update(transport='streamable-http', url=value['url'], headers=value.get('headers', {}))
        else:
            raise ValueError('unsupported_mcp_selection')
        # Never silently discard tool filters or approval requirements.
        if set(value) - {'command', 'args', 'env', 'cwd', 'type', 'url', 'headers', 'disabled'}:
            raise ValueError('unsupported_mcp_selection')
        rows.append({'id': 'orrery-mcp-' + name, 'name': '@deepseek-ai/dsh-mcp-client', 'config': config})
    return rows


def catalog_validator():
    """Reuse the Node checksum only inside one isolated picker batch."""
    @functools.lru_cache(maxsize=1)
    def checksum(node, version):
        return hashlib.sha256(node.read_bytes()).hexdigest()

    def check(document):
        return validate_input(document, _checksum=checksum)

    return check


def validate_input(document, *, _checksum=None):
    """Read-only admission; callable with the shared selection subset."""
    try:
        approval_mode = None
        if 'dsh_approval_mode' in document:
            approval_mode = CONNECTIONS['validate_dsh_approval_mode'](document['dsh_approval_mode'])
        root = absolute(document['product_root'], directory=True)
        manifest = CONNECTIONS['read_manifest'](absolute(document['manifest_file']))
        backend_id = document['backend_id']
        kind, metadata = CONNECTIONS['resolve_connection'](manifest, backend_id)
        if 'cwd' in document:
            CONNECTIONS['require_workspace'](manifest, backend_id, document['cwd'])
        if 'backend_kind' in document and document['backend_kind'] != kind:
            raise ValueError('connection_kind_changed')
        dynamic = SERVER_MODELS['dynamic'](metadata)
        go = metadata.get('model_source') == CONNECTIONS['GO_MODEL_SOURCE']
        if go:
            SERVER_MODELS['model_id'](document['model'])
            selected_url = CONNECTIONS['GO_INFERENCE']['dsh']
        elif dynamic:
            selected_url = SERVER_MODELS['selection'](metadata, document)['server_url']
        elif document['model'] not in model_ids(metadata):
            raise ValueError('model_mismatch')
        helper = document.get('helper_model', 'same')
        if helper is None:
            helper = 'same'
        if helper != 'same' and (dynamic or go or helper not in model_ids(metadata)):
            raise ValueError('invalid_helper_model')
        template = read(absolute(manifest['harnesses']['dsh']['config_file']))
        owner = read(absolute(template['generation_receipt']))
        if (owner.get('variant') != 'plain-datadir' or owner.get('thin_config_contract') != 1
                or owner.get('harness') != 'dsh' or owner.get('complete') is not True
                or template.get('patch_receipt')):
            raise ValueError('plain_runtime_required')
        details = owner['details']
        node = absolute(template['node'])
        runtime = absolute(template['runtime'], directory=True)
        if str(node) != details['node'] or str(runtime) != details['runtime'] or not os.access(node, os.X_OK):
            raise ValueError('invalid_runtime')
        proof = read(runtime.parent / 'evidence/node-runtime.json')
        if _checksum is None:
            digest = hashlib.sha256(node.read_bytes()).hexdigest()
        else:
            info = node.stat()
            digest = _checksum(node, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        if digest != proof['sha256']:
            raise ValueError('invalid_runtime')
        version = re.fullmatch(r'v(\d+)\.(\d+)\.(\d+)', proof.get('version', ''))
        if not version or tuple(map(int, version.groups())) < (24, 2, 0) or Path(proof['execPath']).resolve() != node.resolve():
            raise ValueError('invalid_runtime')
        pins = read(root / 'integrations/dsh/runtime-pins.json')
        for pin in pins:
            if read(runtime / 'node_modules' / pin['name'] / 'package.json')['version'] != pin['version']:
                raise ValueError('runtime_version_mismatch')
        if approval_mode == 'auto-review':
            dsh_version = next((pin['version'] for pin in pins if pin['name'] == '@deepseek-ai/dsh'), None)
            review_metadata, review_entry = CONNECTIONS['dsh_auto_review_files'](runtime)
            try:
                review = read(review_metadata)
            except (OSError, ValueError):
                raise ValueError('auto_review_unavailable') from None
            if (not dsh_version or not isinstance(review, dict) or review.get('version') != dsh_version
                    or not review_entry.is_file() or not os.access(review_entry, os.R_OK)):
                raise ValueError('auto_review_unavailable')
        entry = absolute(str(runtime / 'node_modules/@deepseek-ai/dsh/lib/bin.js'))
        source = read(details['runtime_receipt'])
        if source.get('variant') != 'plain-datadir' or source.get('source_patch') != 'tui-datadir-v1':
            raise ValueError('plain_runtime_required')
        if source.get('recipe_sha256') != hashlib.sha256(
                (root / 'integrations/dsh/tui-datadir.patch.json').read_bytes()).hexdigest():
            raise ValueError('invalid_runtime')
        for row in source['files']:
            file = runtime / 'node_modules/@deepseek-harness-tui/dsh-tui' / row['file']
            if hashlib.sha256(file.read_bytes()).hexdigest() != row['sha256']:
                raise ValueError('invalid_runtime')
        backend_file = absolute(template['backend_file'])
        backend = read(backend_file)['backends'][backend_id]
        if dynamic or go:
            context, _ = SERVER_MODELS['context'](metadata, {'meta': document.get('server_context')})
            base = SERVER_MODELS['api_base'](selected_url)
            if context < 16:
                raise ValueError('invalid_compaction_context')
            output_cap = document.get('server_output')
            if output_cap is not None and (type(output_cap) is not int or not 1 <= output_cap <= 10000000):
                raise ValueError('invalid_server_output')
            output = min(SERVER_MODELS['DEFAULT_OUTPUT'], context // 4,
                         output_cap if output_cap is not None else SERVER_MODELS['DEFAULT_OUTPUT'])
            backend = {**backend, 'base_url': base.removesuffix('/v1'), 'model': document['model'],
                'model_definition': {'id': document['model'], 'contextWindow': context,
                                     'maxTokens': output}}
            inputs = SERVER_MODELS['input_modalities'](document.get('server_input_modalities'))
            if inputs is not None:
                backend['model_definition']['inputModalities'] = inputs
        url = urlsplit(backend['base_url'])
        if url.scheme not in ('https', 'http') or not url.hostname or url.username or url.password:
            raise ValueError('invalid_backend_url')
        effort = document.get('effort')
        # The dashboard checks the model's declared list; this layer accepts
        # the wire vocabulary the servers document (including medium/xhigh and
        # Qwen's off/minimal), not the old four-value test set.
        if effort is not None and effort not in ('none', 'off', 'minimal', 'low', 'medium',
                                                 'high', 'xhigh', 'max', 'ultra'):
            raise ValueError('invalid_effort')
        plugin = root / 'integrations/dsh/orrery_tools.mjs'
        credential_plugin = root / 'integrations/dsh/keychain_credentials.mjs'
        if not plugin.is_file():
            raise ValueError('guard_unavailable')
        if not credential_plugin.is_file():
            raise ValueError('credential_adapter_unavailable')
        credential_ref = metadata.get('credential_ref')
        reader_command = None
        credential_context = {}
        keyless = CONNECTIONS['keyless'](metadata)
        if keyless:
            if {'keychain', 'key_cmd', 'api_key', 'apiKeyEnv', 'credential_ref'} & backend.keys():
                raise ValueError('credential_reference_conflict')
            SERVER_MODELS['configured_url'](backend['base_url'])
        elif 'credential_ref' in metadata:
            if backend.get('keychain') is not None:
                raise ValueError('credential_reference_conflict')
            reader_file = root / 'hooks/llm_secret_reader.py'
            if not reader_file.is_file():
                raise ValueError('credential_reader_unavailable')
            reader = runpy.run_path(str(reader_file))
            reader['validate_ref'](credential_ref)
            reader['validate_environment'](credential_ref)
            reader_command = reader['command'](root, document['manifest_file'], backend_id, sys.executable)
            credential_context = reader['context']()
        else:
            selector = backend['keychain']
            if not all(isinstance(selector.get(k), str) and selector[k] for k in ('service', 'account')):
                raise ValueError('invalid_credential_selector')
        rows = mcp_rows(document)
        return dict(root=root, template=template, backend=backend, backend_file=backend_file,
                    node=node, runtime=runtime, entry=entry, plugin=plugin,
                    credential_plugin=credential_plugin, helper=helper, mcp_rows=rows,
                    credential_ref=credential_ref, keyless=keyless, reader_command=reader_command, opencode_go=go,
                    credential_context=credential_context, approval_mode=approval_mode)
    except (KeyError, TypeError, OSError, json.JSONDecodeError):
        raise ValueError('invalid_configuration') from None


def link(source, target):
    source, target = Path(source), Path(target)
    if target.is_symlink() and target.resolve() == source.resolve():
        return
    if target.exists() or target.is_symlink():
        raise ValueError('owned_link_conflict')
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(source, target_is_directory=source.is_dir())


def skill_root_stamp(root):
    info = root.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(root)
    return info.st_dev, info.st_ino, info.st_mtime_ns


def build_personal_farm(source_root, target_home, *, include_ego):
    """Symlink the personal skills into a private root, minus ego unless chosen.

    Only the caller-owned ``dsh-agents-home`` may be replaced.  An empty farm
    is still a farm: it keeps dsh from falling back to ~/.agents/skills.
    """
    target_home = Path(target_home)
    if target_home.name != 'dsh-agents-home' or not target_home.is_absolute():
        raise OSError('invalid personal skills farm')
    if target_home.exists():
        shutil.rmtree(target_home)
    target_skills = target_home / 'skills'
    target_skills.mkdir(parents=True, mode=0o700)
    if source_root is not None and Path(source_root).is_dir():
        for entry in sorted(Path(source_root).iterdir(), key=lambda item: item.name):
            if entry.name == 'ego-browser' and not include_ego:
                continue
            try:
                (target_skills / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
            except OSError:
                continue
    agents_md = Path.home() / '.agents' / 'AGENTS.md'
    if agents_md.is_file():
        try:
            (target_home / 'AGENTS.md').symlink_to(agents_md)
        except OSError:
            pass
    os.chmod(target_home, 0o700)
    return target_home

def instruction_context(source, cwd, home):
    text = source.read_text(encoding='utf-8')
    if not text.strip():
        raise ValueError('empty_harness_instructions')
    # Retire the old generated copy on resume without unlinking personal files.
    old = home / 'AGENTS.md'
    if old.is_file() and not old.is_symlink() and old.stat().st_size <= 1048576:
        previous = old.read_bytes()
        if previous == source.read_bytes() or (
                previous.startswith(b'<!-- >>> claude-agent-stack (managed: agentstack-harness-setup) -->\n')
                and previous.endswith(b'<!-- <<< claude-agent-stack -->\n')):
            old.unlink()
    # dsh reports omissions within its 64 KiB rendered budget, but drops
    # individual sources over 1 MiB before it builds that report.
    dirs = []
    for directory in (cwd, *cwd.parents):
        dirs.append(directory)
        if (directory / '.git').exists():
            break
    else:
        dirs = [cwd]
    files = [old, Path.home() / '.agents/AGENTS.md']
    files.extend(d / name for d in dirs for name in
                 ('AGENTS.md', 'CLAUDE.md', 'AGENTS.local.md', 'CLAUDE.local.md'))
    for file in files:
        try:
            if file.stat().st_size <= 1048576:
                continue
        except FileNotFoundError:
            continue
        except OSError:
            text += f'\ndsh could not check an instruction file: {json.dumps(str(file))}\n'
            continue
        text += f'\ndsh skipped an instruction file larger than 1 MiB: {json.dumps(str(file))}\n'
    return text


def personal_skills(document, facts, product_root):
    """Read the optional root and build the farm dsh will use as agents home."""
    personal = document.get('personal_skills_home')
    reason = document.get('personal_skills_reason')
    farm = None
    if document.get('program') == 'dsh':
        state = Path(document.get('state_dir', ''))
        if not state.is_absolute():
            raise ValueError('personal_skills_root_unavailable')
        farm = state / 'dsh-agents-home'
    if farm is not None:
        # The launch plan includes resume overrides. The original tools can be stale.
        selection = document.get('mcp_selection')
        if selection is None:
            spec = document.get('tools') or {}
            selection = spec.get('tools', spec)
        include_ego = selection.get('browser_mode') == 'ego'
        source = Path(personal) / 'skills' if isinstance(personal, str) and Path(personal).is_absolute() else None
        if source is not None and not source.is_dir():
            source, reason = None, 'personal_skills_root_unavailable'
        try:
            target_home = build_personal_farm(source, farm, include_ego=include_ego)
        except OSError as exc:
            raise ValueError('personal_skills_root_unavailable') from exc
        return str(target_home), reason, set()
    if personal is None:
        return None, reason, set()
    if not isinstance(personal, str) or '\0' in personal or not Path(personal).is_absolute():
        return None, 'claude_config_dir_unresolved', set()
    root = Path(personal) / 'skills'
    try:
        before = skill_root_stamp(root)
    except OSError:
        return None, 'personal_skills_root_unavailable', set()

    provider = facts['runtime'] / 'node_modules/@deepseek-ai/dsh-skill-filesystem/lib/index.js'
    inventory = Path(__file__).with_name('skill_inventory.mjs').resolve()
    try:
        result = subprocess.run(
            [str(facts['node']), str(inventory), str(provider), str(root), str(product_root)],
            env={}, capture_output=True, text=True, check=True, timeout=5,
        )
        shadowed = json.loads(result.stdout)
        if not isinstance(shadowed, list) or not all(isinstance(name, str) for name in shadowed):
            return None, 'personal_skills_scan_failed', set()
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, 'personal_skills_scan_failed', set()

    try:
        if skill_root_stamp(root) != before:
            return None, 'personal_skills_root_changed', set()
    except OSError:
        return None, 'personal_skills_root_unavailable', set()
    return personal, None, set(shadowed)

def generate(document):
    facts = validate_input(document)
    approval_mode = facts['approval_mode']
    permission_pin = approval_mode
    if approval_mode == 'auto-review':
        permission_pin = CONNECTIONS['DSH_DEFAULT_APPROVAL_MODE']
    elif approval_mode is None and 'child_sandbox' in document:
        permission_pin = 'workspace-write' if document['child_sandbox'] else 'danger-full-access'
    manifest = read(document['manifest_file'])
    search = None
    if document.get('web_search') or manifest.get('web_search', {}).get('provider'):
        web = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'hooks/native_web_search.py'))
        search = web['select'](document, manifest)
    elif facts['opencode_go'] and document.get('parent_agent'):
        # Go credentials cover inference only. Never retry an explicitly
        # selected provider's failed request with a different service.
        search = {'provider': 'exa-free'}
    name = document['agent_name']
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', name):
        raise ValueError('invalid_agent_name')
    cwd = absolute(document['cwd'], directory=True)
    state = absolute(document['state_dir'], directory=True)
    home = absolute(document['runtime_dir'], directory=True) / 'native/dsh' / name
    # Resume after a changed runtime root is ordinary configuration drift;
    # reject before writing into a different persistent native profile.
    if 'native_profile_env' in document and document['native_profile_env'] != {'DSH_HOME': str(home)}:
        raise ValueError('native_resume_profile_changed')
    # Home-level native patches are inherited after profile patches. A
    # mail-only selection cannot promise to suppress unknown plugin clients.
    inherited = home / 'cordis.patch.yml'
    selection = document.get('mcp_selection', {})
    strict = (selection.get('inherit') is False or selection.get('managed_screen')
              or selection.get('browser_mode') is not None)
    if strict and inherited.exists():
        if inherited.read_text().strip() not in ('', '[]'):
            raise ValueError('inherited_mcp_conflict')
    config_dir = state / 'dsh-config'
    # A new launch starts with its own effort and decode evidence.
    for stale in ('effort.json', 'effort-pending.json', 'effort-applied.json',
                  'effort-capability.json', 'decode.json', 'decode-totals.json'):
        (state / stale).unlink(missing_ok=True)
    profile = home / 'profiles/orrery'
    profile.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)
    profile.chmod(0o700)
    save(profile / 'package.json', {'name': 'orrery-native-dsh', 'private': True,
        'dsh': {'profile': {'bundles': ['@deepseek-ai/dsh-base', '@deepseek-harness-tui/dsh-tui']}}})
    link(facts['runtime'] / 'node_modules', profile / 'node_modules')
    # An owned explicit profile has no user/plugin MCP client rows. dsh-base's
    # mcp-resources row consumes existing clients; it does not discover servers.
    save(profile / 'cordis.patch.yml', [])
    instructions = instruction_context(absolute(document['instructions_file']), cwd, home)
    skill_roots = document.get('skill_roots', [])
    if not isinstance(skill_roots, list):
        raise ValueError('invalid_skill_roots')
    for skill in skill_roots:
        absolute(skill, directory=True)
    # The personal skills a Claude child reads (harness_child.personal_skill_home).
    # dsh-tui's preset owns skill discovery and ignores host patch rows, so they
    # are offered as $DSH_AGENTS_HOME/skills, searched after DSH_HOME/skills.
    skills = facts['root'] / 'skills'
    personal, personal_reason, personal_shadows = personal_skills(document, facts, skills)
    shadowed = []
    if skills.is_dir():
        # Native scanner walks one level <name>/SKILL.md: link each skill.
        for skill in skills.iterdir():
            if skill.is_dir() and (skill / 'SKILL.md').is_file():
                target = home / 'skills' / skill.name
                if skill.name in personal_shadows:
                    # As the installer does for Claude, leave the name to the
                    # personal skill; drop only the link an earlier launch made.
                    if SKILL_LINKS['points_to'](target, skill):
                        target.unlink()
                    shadowed.append(skill.name)
                    continue
                SKILL_LINKS['ensure_native'](facts['root'], target, skill)
    if personal or personal_reason:
        save(state / 'personal-skills.json', {'agents_home': personal,
            'reason': personal_reason, 'shadowed_product_skills': sorted(shadowed)})
    else:
        (state / 'personal-skills.json').unlink(missing_ok=True)
    backend = facts['backend']
    ref = 'ORRERY_DSH_PROVIDER_KEY'
    provider = {'apiKeyEnv': ref, 'baseURL': backend['base_url']}
    if backend.get('model_definition'):
        provider['models'] = [backend['model_definition']]
    route = {'provider': 'deepseek-official', 'model': document['model']}
    tui = {**route, 'cwd': str(cwd)}
    if document.get('effort') is not None:
        route['reasoningEffort'] = document['effort']
        tui['effort'] = document['effort']
    guard_config = {'cwd': str(cwd), 'state_dir': str(state), 'hooks_dir': str(facts['root'] / 'hooks'),
                    'instructions': instructions, 'env': document.get('env', {})}
    if approval_mode is not None:
        guard_config['dsh_approval_mode'] = approval_mode
    if 'history_binding' in document:
        guard_config['history_binding'] = document['history_binding']
    if 'model_switch' in document:
        guard_config['model_switch'] = document['model_switch']
    # In native patches, `name` is a match predicate, not a replacement.
    # Disable the bundled file/env source and insert our credentials service.
    # Go's translated Messages routes reject DeepSeek-specific telemetry.
    # Native Messages and thinking blocks still go through the pinned adapter.
    rows = [
        {'id': 'credentials', 'disabled': True},
        {'id': 'working-activity', 'disabled': True},
        *({'id': plugin, 'config': {'enabled': False}}
          for plugin in ('session-log-deepseek', 'plugin-package-inventory-deepseek') if facts['opencode_go']),
        {'id': 'llm-deepseek', 'inject': ['llm', 'credentials'], 'config': provider},
        {'id': 'agent-default-model', 'config': route},
        {'id': 'dsh-tui', 'config': tui},
        {'insert': [
            {'id': 'orrery-keychain-credentials', 'name': str(facts['credential_plugin']),
             'config': {'ref': ref, 'runtime': str(facts['runtime']), 'dshHome': str(home),
                        **({'keyless': True} if facts['keyless']
                           else {'reader_command': facts['reader_command']} if facts['reader_command']
                           else backend['keychain'])}},
            {'id': 'orrery-tools', 'name': str(facts['plugin']), 'config': guard_config}, *facts['mcp_rows']]},
    ]
    if approval_mode == 'auto-review':
        rows.append({'insert': [{'id': 'auto-review', 'name': AUTO_REVIEW_PACKAGE}]})
    if skill_roots:
        rows.append({'id': 'skill-filesystem', 'config': {'customSkillDirs': skill_roots}})
    if facts['helper'] != 'same':
        rows.append({'id': 'tool-subagent', 'config': {'agentOptions': {
            'provider': 'deepseek-official', 'model': facts['helper']}}})
    definition = backend.get('model_definition') or {}
    policy = None
    policy_reason = 'missing_model_definition'
    if isinstance(definition, dict) and definition.get('id') == document['model']:
        policy = compaction_policy(document['model'], definition.get('contextWindow'), definition.get('maxTokens'))
        if policy:
            policy_reason = 'selected_model_budget'
            rows.append({'insert': [
                {'id': 'orrery-compaction-' + preset,
                 'name': '@deepseek-harness-tui/dsh-tui/preset-patch',
                 'config': {'preset': preset, 'config': {'compaction-basic': {'modelPolicies': [policy]}}}}
                for preset in ('standard', 'ptc', 'cordis')
            ]})
        else:
            policy_reason = 'missing_or_invalid_budget'
    elif definition:
        policy_reason = 'model_definition_mismatch'
    tui_data = state / 'tui'
    save(tui_data / 'model.json', {'provider': 'deepseek-official', 'model': document['model']})
    language = 'en'
    save(tui_data / 'lang.json', {'lang': language})
    save(tui_data / 'onboarding.json', {'completed': True, 'version': 1})
    overlay = config_dir / 'native.patch.json'
    save(overlay, rows)
    argv = [str(facts['node']), str(facts['entry']), '--profile', 'orrery', '--patch', str(overlay)]
    if 'resume_session_id' in document:
        session = document['resume_session_id']
        if not isinstance(session, str) or not session or session.startswith('-'):
            raise ValueError('invalid_resume_session_id')
        argv += ['--resume', session]
    prompt = absolute(document['prompt_file']).read_text()
    if prompt:
        argv += ['--', prompt]
    protected = [str(overlay), str(home / '.credentials.yaml'), str(facts['backend_file'])]
    definitions = facts['backend_file']
    if facts['reader_command']:
        definitions = state / 'credential-references.json'
        save(definitions, {'backends': {document['backend_id']: {
            'credential_ref': facts['credential_ref'], 'auth_command': facts['reader_command']}}})
        protected.extend([str(definitions), str(Path(document['manifest_file']).resolve())])
    if search and search['provider'] != 'exa-free':
        settings_file = state / 'web-search.json'
        save(settings_file, search)
        reader = web['command'](facts['root'], settings_file, sys.executable)
        entries = read(definitions)
        entries.setdefault('backends', {})['web-search'] = web['definition'](search, reader)
        definitions = state / 'credential-references.json'
        save(definitions, entries)
        protected.extend([str(settings_file), str(definitions)])
        search = {**search, 'runtime': str(facts['runtime']), 'reader_command': reader}
    if search:
        rows.extend([
            {'id': 'web', 'config': {'searchProvider': 'orrery-' + search['provider']}},
            {'insert': [{'id': 'orrery-web-search', 'name': str(facts['root'] / 'integrations/dsh/web_search.mjs'),
                         'config': search}]},
        ])
        save(overlay, rows)
    return {'argv': argv, 'cwd': str(cwd), 'config_dir': str(config_dir),
            'env': {'DSH_HOME': str(home), 'DSH_TUI_DATA_DIR': str(tui_data), 'DSH_TUI_LANG': language,
                    **({'DSH_PERMISSION_MODE': permission_pin} if permission_pin else {}),
                    **({'DSH_AGENTS_HOME': str(personal)} if personal else {}),
                    **facts['credential_context'],
                    'AGENTSTACK_LLM_KEY_FILES': json.dumps(protected),
                    'AGENTSTACK_LLM_KEY_DEFINITIONS': str(definitions)},
            'guard': {'plugin': str(facts['plugin']), 'contract': 1},
            'compaction': {'policy': 'selected_route' if policy else 'native_default',
                           'reason': policy_reason}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()
    try:
        save(args.out, generate(read(args.input)))
        return 0
    except (ValueError, OSError, TypeError, KeyError) as error:
        reason = str(error) if type(error) is ValueError and re.fullmatch('[a-z_]+', str(error)) else 'invalid_configuration'
        print('DSH_THIN_CONFIG_ERROR=' + reason, file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
