"""Standard launcher handoff and cleanup evidence; synthetic identities only."""
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'hooks'))
import child_resume
import harness_child as child


pytestmark = pytest.mark.usefixtures('isolated_native_mcp_sources')


def private(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) if not isinstance(value, str) else value)
    path.chmod(0o600)


def staged(tmp_path, program='dsh'):
    runtime = tmp_path / 'runtime'
    token = tmp_path / 'handoff-token'
    private(token, 'dummy-owner')
    private(Path(str(token) + '.binding.json'), dict(agent_id=7, agent_name='FixtureChild',
        project_key='/fixture/project', program=program))
    generation = 'a' * 32
    child_resume.stage_registration(runtime, 'FixtureChild', project_key='/fixture/project',
        program=program, generation=generation, source=token, binding=Path(str(token)+'.binding.json'))
    child_resume.prepare_active_state(runtime, 'FixtureChild', project_key='/fixture/project',
        program=program, generation=generation, parent_agent='')
    mcp = tmp_path / 'mcp.json'
    private(mcp, {'mcpServers': {'orrery-mail': {'env': {
        'AGENTSTACK_PROXY_AGENT_NAME':'FixtureChild', 'AGENTSTACK_MCP_URL':'http://127.0.0.1:9/mcp',
        'AGENTSTACK_MAIL_HTTP_BEARER_MODE':'disabled'}}}})
    prompt = tmp_path / 'prompt.txt'; prompt.write_text('Literal `task` $(no shell evaluation)')
    return SimpleNamespace(runtime_dir=str(runtime),agent_name='FixtureChild',project_key='/fixture/project',
        generation=generation,harness=program,backend='strata',model='formal-model',cwd=str(tmp_path),
        parent_agent='',mcp_config=str(mcp),manifest=str(tmp_path/'manifest.json'),
        prompt_file=str(prompt),effort=None,tools='{"base":"default","tools":{}}')


def test_isolated_harness_loads_codex_browser_source(tmp_path):
    config = tmp_path / 'config.toml'
    config.write_text('[mcp_servers.chrome-devtools]\ncommand="npx"\n'
                      'args=["chrome-devtools-mcp@latest", "--autoConnect"]\n')
    code = ('import runpy,sys; ns=runpy.run_path(sys.argv[1]); '
            'config=ns["child_tools"]._defaults_codex_config(sys.argv[2], ""); '
            'print(sorted(config["mcp_servers"]))')
    result = subprocess.run([sys.executable, '-I', '-B', '-c', code,
        str(ROOT / 'hooks/harness_child.py'), str(config)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "['chrome-devtools']"


@pytest.mark.parametrize(('permission', 'expected'), [
    ('workspace-write', True),
    ('danger-full-access', False),
])
def test_hermes_permission_selects_the_terminal_backend(tmp_path, monkeypatch, permission, expected):
    mail = tmp_path / 'mail.json'
    private(mail, {'mcpServers': {}})
    generator = tmp_path / 'generator.py'
    generator.write_text('import argparse,json\n'
        'p=argparse.ArgumentParser();p.add_argument("--input");p.add_argument("--out");'
        'a=p.parse_args();d=json.load(open(a.input));'
        'json.dump({"argv":["/bin/true"],"env":{},"cwd":d["cwd"]},open(a.out,"w"))\n')
    monkeypatch.setattr(child, 'config_generator', lambda *args: generator)
    monkeypatch.setenv('AGENTSTACK_HERMES_PERMISSION', permission)
    document = dict(state_dir=str(tmp_path), cwd=str(tmp_path), program='hermes',
                    mcp_config=str(mail), tools={'base': 'default', 'tools': {}})
    child.generate_plan(document, {'python': sys.executable})
    saved = child.read(tmp_path / 'input.json')
    assert saved['child_sandbox'] is expected


def test_hermes_permission_survives_a_resume_without_the_launcher_env(tmp_path, monkeypatch):
    mail = tmp_path / 'mail.json'
    private(mail, {'mcpServers': {}})
    generator = tmp_path / 'generator.py'
    generator.write_text('import argparse,json\n'
        'p=argparse.ArgumentParser();p.add_argument("--input");p.add_argument("--out");'
        'a=p.parse_args();d=json.load(open(a.input));'
        'json.dump({"argv":["/bin/true"],"env":{},"cwd":d["cwd"]},open(a.out,"w"))\n')
    monkeypatch.setattr(child, 'config_generator', lambda *args: generator)
    monkeypatch.setenv('AGENTSTACK_CHILD_SANDBOX', 'off')
    monkeypatch.setenv('AGENTSTACK_HERMES_PERMISSION', 'workspace-write')
    document = dict(state_dir=str(tmp_path), cwd=str(tmp_path), program='hermes',
                    mcp_config=str(mail), tools={'base': 'default', 'tools': {}})
    child.generate_plan(document, {'python': sys.executable})
    first = child.read(tmp_path / 'input.json')
    assert first['child_sandbox'] is True and first['hermes_permission'] == 'workspace-write'

    monkeypatch.delenv('AGENTSTACK_HERMES_PERMISSION')
    child.generate_plan(first, {'python': sys.executable})
    resumed = child.read(tmp_path / 'input.json')
    assert resumed['child_sandbox'] is True and resumed['hermes_permission'] == 'workspace-write'


@pytest.mark.parametrize(('permission', 'parented', 'child_sandbox', 'expected'), [
    ('workspace-write', False, 'off', 'inherit'),
    ('danger-full-access', False, 'off', 'inherit'),
    ('workspace-write', True, 'off', 'inherit'),
    ('danger-full-access', True, 'on', 'local'),
    ('danger-full-access', True, 'off', 'local'),
])
def test_hermes_resume_uses_the_same_local_backend_rule_as_the_picker(
        monkeypatch, permission, parented, child_sandbox, expected):
    monkeypatch.delenv('AGENTSTACK_HERMES_PERMISSION', raising=False)
    document = {'program': 'hermes', 'child_sandbox': False,
                'hermes_permission': permission}
    if parented:
        document['parent_agent'] = 'Parent'
    monkeypatch.setattr(child.child_tools, 'check_ego_launch',
                        lambda tools, provider, sandbox, managed_resume: sandbox)
    assert child.check_ego_resume(document, {}, child_sandbox=child_sandbox) == expected


@pytest.mark.parametrize('program', ['dsh', 'hermes'])
@pytest.mark.parametrize('change', ['disable', 'remove', 'rename', 'mail-only'])
def test_regeneration_replaces_previous_browser_selection(tmp_path, monkeypatch, program, change):
    codex = tmp_path / 'codex'
    codex.mkdir()
    config = codex / 'config.toml'
    definition = '[mcp_servers.chrome-devtools]\ncommand="npx"\nargs=["chrome-devtools-mcp@latest"]\n'
    config.write_text(definition)
    mail = tmp_path / 'mail.json'
    original_mail = {'mcpServers': {'orrery-mail': {'command': '/fixture/proxy'}}}
    private(mail, original_mail)
    generator = tmp_path / 'generator.py'
    generator.write_text('import argparse,json\n'
        'p=argparse.ArgumentParser();p.add_argument("--input");p.add_argument("--out");'
        'a=p.parse_args();d=json.load(open(a.input));'
        'json.dump({"argv":["/bin/true"],"env":{},"cwd":d["cwd"]},open(a.out,"w"))\n')
    monkeypatch.setattr(child, 'config_generator', lambda *args: generator)
    document = dict(state_dir=str(tmp_path), cwd=str(tmp_path), program=program,
                    mcp_config=str(mail), tools={'base': 'default', 'tools': {}})
    child.generate_plan(document, {'python': sys.executable})
    assert set(child.read(document['mcp_config'])['mcpServers']) == {'orrery-mail', 'chrome-devtools'}
    # Exercise the saved input used for dynamic prelaunch, not only one in-memory selection.
    document = child.read(tmp_path / 'input.json')
    if change == 'disable':
        config.write_text(definition + 'enabled=false\n')
    elif change == 'remove':
        config.write_text('')
    elif change == 'rename':
        config.write_text(definition.replace('chrome-devtools]', 'renamed-browser]'))
    else:
        document['tools']['base'] = 'mail-only'
    child.generate_plan(document, {'python': sys.executable})
    expected = {'orrery-mail', 'renamed-browser'} if change == 'rename' else {'orrery-mail'}
    assert set(child.read(document['mcp_config'])['mcpServers']) == expected
    assert child.read(mail) == original_mail


@pytest.mark.parametrize('platform', ['darwin', 'linux'])
def test_personal_skill_home_follows_claude_resolution(tmp_path, monkeypatch, platform):
    monkeypatch.setattr(sys, 'platform', platform)
    home = tmp_path / 'home'
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.delenv('CLAUDE_CONFIG_DIR', raising=False)
    # Without a personal skills directory, nothing is added.
    assert child.personal_skill_home('dsh') == (None, None)
    (home / '.claude/skills/log').mkdir(parents=True)
    assert child.personal_skill_home('dsh') == (str(home / '.claude'), None)
    assert child.personal_skill_home('hermes') == (None, None)
    # An explicit Claude profile replaces the default, as for the Claude CLI.
    configured = tmp_path / 'claude-profile'
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(configured))
    assert child.personal_skill_home('dsh') == (None, None)
    (configured / 'skills').mkdir(parents=True)
    assert child.personal_skill_home('dsh') == (str(configured), None)
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', '')
    assert child.personal_skill_home('dsh') == (str(home / '.claude'), None)
    # A directory that cannot be resolved leaves the product skills only.
    for unresolved in ('relative-profile', '~no-such-user-for-orrery/claude'):
        monkeypatch.setenv('CLAUDE_CONFIG_DIR', unresolved)
        assert child.personal_skill_home('dsh') == (None, 'claude_config_dir_unresolved')


@pytest.mark.skipif(os.geteuid() == 0, reason='file modes do not restrict root')
@pytest.mark.parametrize('entry', ['log/SKILL.md', 'log', 'notes.md'])
def test_unreadable_personal_skill_keeps_the_product_skills(tmp_path, monkeypatch, entry):
    # One unreadable entry would make dsh drop every skill, the product ones too.
    configured = tmp_path / 'claude-profile'
    (configured / 'skills/log').mkdir(parents=True)
    (configured / 'skills/log/SKILL.md').write_text('---\nname: log\ndescription: personal\n---\n')
    (configured / 'skills/notes.md').write_text('---\nname: notes\ndescription: personal\n---\n')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(configured))
    target = configured / 'skills' / entry
    target.chmod(0)
    try:
        assert child.personal_skill_home('dsh') == (None, 'unreadable_skill: ' + entry)
    finally:
        target.chmod(0o755)


@pytest.mark.parametrize('program', ['dsh', 'hermes'])
def test_generation_reads_personal_skills_at_each_launch(tmp_path, monkeypatch, program):
    mail = tmp_path / 'mail.json'
    private(mail, {'mcpServers': {'orrery-mail': {'command': '/fixture/proxy'}}})
    generator = tmp_path / 'generator.py'
    generator.write_text('import argparse,json\n'
        'p=argparse.ArgumentParser();p.add_argument("--input");p.add_argument("--out");'
        'a=p.parse_args();d=json.load(open(a.input));'
        'json.dump({"argv":["/bin/true"],"env":{},"cwd":d["cwd"]},open(a.out,"w"))\n')
    monkeypatch.setattr(child, 'config_generator', lambda *args: generator)
    skills = tmp_path / 'claude-config/skills'
    (skills / 'log').mkdir(parents=True)
    document = dict(state_dir=str(tmp_path), cwd=str(tmp_path), program=program,
                    mcp_config=str(mail), tools={'base': 'default', 'tools': {}})
    child.generate_plan(document, {'python': sys.executable})
    expected = str(skills.parent) if program == 'dsh' else None
    assert child.read(tmp_path / 'input.json')['personal_skills_home'] == expected
    # A resume regenerates from saved input and follows the current directory.
    (skills / 'log').rmdir()
    skills.rmdir()
    document = child.read(tmp_path / 'input.json')
    child.generate_plan(document, {'python': sys.executable})
    assert child.read(tmp_path / 'input.json')['personal_skills_home'] is None


@pytest.mark.parametrize('program', ['dsh','hermes'])
@pytest.mark.parametrize('parent', ['', 'FixtureParent'])
def test_prepare_stops_before_starting_with_a_locked_keyring(tmp_path, monkeypatch, program, parent):
    args = staged(tmp_path, program)
    args.parent_agent = parent
    ref = dict(store='secret-service', attributes={'service': 'synthetic-reference'})
    monkeypatch.setattr(child, 'sys', SimpleNamespace(platform='linux'))
    monkeypatch.setattr(child, 'selection', lambda *a: {'credential_ref': ref})
    monkeypatch.setattr(child.llm_secret_reader, 'ref_state', lambda candidate: 'locked' if candidate == ref else 'unknown')
    monkeypatch.setattr(child.llm_secret_reader, 'warn_default_collection',
                        lambda *a, **k: pytest.fail('warning for a locked item'))
    monkeypatch.setattr(child, 'generate_plan', lambda *a: pytest.fail('launch plan for locked credentials'))
    with pytest.raises(ValueError, match='^credential_keyring_locked$'):
        child.prepare(args)
    assert not (Path(args.runtime_dir) / 'child-agents' / 'FixtureChild.harness').exists()


@pytest.mark.parametrize('program', ['dsh','hermes'])
def test_prepare_names_a_missing_keyring_item_before_starting(tmp_path, monkeypatch, program):
    args = staged(tmp_path, program)
    ref = dict(store='secret-service', attributes={'service': 'synthetic-reference'})
    warnings = []
    monkeypatch.setattr(child, 'sys', SimpleNamespace(platform='linux'))
    monkeypatch.setattr(child, 'selection', lambda *a: {'credential_ref': ref})
    monkeypatch.setattr(child.llm_secret_reader, 'ref_state', lambda candidate: 'missing' if candidate == ref else 'unknown')
    monkeypatch.setattr(child.llm_secret_reader, 'warn_default_collection',
                        lambda candidate, *, item_state: warnings.append(item_state) or True)
    monkeypatch.setattr(child, 'generate_plan', lambda *a: pytest.fail('launch plan for a missing item'))
    with pytest.raises(ValueError, match='^credential_item_missing$'):
        child.prepare(args)
    assert warnings == ['missing']
    assert not (Path(args.runtime_dir) / 'child-agents' / 'FixtureChild.harness').exists()


@pytest.mark.parametrize('program', ['dsh','hermes'])
def test_prepare_keeps_the_child_state_when_the_keyring_item_is_unlocked(tmp_path, monkeypatch, program):
    # The credential probe must not replace the child state that the launch
    # expectation and the saved record still need.
    args = staged(tmp_path, program)
    args.parent_agent = "ParentAgent"
    monkeypatch.setattr(child.child_tools, "native_codex_config", lambda: {
        "mcp_servers": {"chrome-devtools": {"command": "/fixture/bin/browser", "args": ["--autoConnect"]}},
    })
    ref = dict(store='secret-service', attributes={'service': 'synthetic-reference'})
    monkeypatch.setattr(child, 'sys', SimpleNamespace(platform='linux'))
    monkeypatch.setattr(child, 'selection', lambda *a: {'python': sys.executable, 'credential_ref': ref})
    monkeypatch.setattr(child.llm_secret_reader, 'ref_state', lambda candidate: 'unlocked' if candidate == ref else 'unknown')
    monkeypatch.setattr(child.llm_secret_reader, 'warn_default_collection',
                        lambda *a, **k: pytest.fail('warning for an unlocked item'))
    generator = tmp_path / 'generator.py'
    generator.write_text('import argparse,json\n'
        'p=argparse.ArgumentParser();p.add_argument("--input");p.add_argument("--out");'
        'a=p.parse_args();d=json.load(open(a.input));'
        'json.dump({"argv":["/bin/true"],"env":{},"cwd":d["cwd"]},open(a.out,"w"))\n')
    monkeypatch.setattr(child, 'config_generator', lambda *a: generator)
    state_dir = child.prepare(args)
    saved = child.read(Path(args.runtime_dir) / 'child-agents' / 'FixtureChild.json')
    assert saved['agent_id'] == 7 and saved['harness_state_dir'] == str(state_dir)
    assert saved["spawn_tools"] == {"base": "default", "tools": {}, "browser_forwarded": True}
    source = child.read(state_dir / 'input.json')
    assert source['program'] == program and source['agent_name'] == 'FixtureChild'
    if program == 'dsh':
        assert source['history_binding']['agent_id'] == 7
        assert child.read(Path(args.runtime_dir) / 'dsh-history' / 'FixtureChild.json')['agent_id'] == 7


@pytest.mark.parametrize('program', ['dsh','hermes'])
@pytest.mark.parametrize('helper', [None,'same','alternate'])
def test_native_generation_keeps_identity_prompt_and_shared_instructions(tmp_path, program, helper, monkeypatch):
    args = staged(tmp_path, program)
    args.helper_model = helper
    codex = tmp_path / 'codex'
    codex.mkdir()
    (codex / 'config.toml').write_text('[mcp_servers.chrome-devtools]\ncommand = "npx"\n'
        'args = ["-y", "chrome-devtools-mcp@latest", "--autoConnect", "--no-usage-statistics"]\n'
        '[mcp_servers.chrome-devtools.env]\nnpm_config_cache = "/fixture/cache"\n')
    generator = tmp_path / 'generator.py'
    generator.write_text("""import argparse,json,sys,os
p=argparse.ArgumentParser();p.add_argument('--input');p.add_argument('--out');a=p.parse_args()
s=json.load(open(a.input));prompt=open(s['prompt_file']).read()
with open(a.out,'w') as f:json.dump({'argv':[sys.executable,'-c','import json,sys; print(json.dumps(sys.argv[1:]))',prompt], 'env':{'FIXTURE_REF':s['mcp_config']},'cwd':s['cwd']},f)
os.chmod(a.out,0o600)
""")
    monkeypatch.setattr(child, 'selection', lambda *a: {'python':sys.executable})
    monkeypatch.setattr(child, 'config_generator', lambda *a: generator)
    state = child.prepare(args)
    source = child.read(state / 'input.json')
    selected = child.read(source['mcp_config'])['mcpServers']
    assert set(selected) == {'orrery-mail', 'chrome-devtools'}
    assert selected['chrome-devtools']['command'] == 'npx'
    assert selected['chrome-devtools']['args'][-2:] == ['--autoConnect', '--no-usage-statistics']
    assert selected['chrome-devtools']['env'] == {'npm_config_cache': '/fixture/cache'}
    assert source['program'] == program and source['backend_id'] == 'strata'
    assert source['parent_agent'] is None
    assert not ({'effort','task_timeout_seconds','task','allowed_paths','expected'} & source.keys())
    assert Path(source['prompt_file']).read_text() == Path(args.prompt_file).read_text()
    spec=importlib.util.spec_from_file_location('expected_instruction_renderer', ROOT/'bin/lib/instruction_blocks.py')
    renderer=importlib.util.module_from_spec(spec);spec.loader.exec_module(renderer)
    assert Path(source['instructions_file']).read_bytes() == renderer.render(
        'harness',(ROOT/'codex/AGENTS.md').read_bytes(),str(ROOT),args.project_key)
    instructions = Path(source['instructions_file']).read_text()
    assert 'end your turn and keep the session open' in instructions
    assert 'Do not wait in a sleep loop.' in instructions
    assert not any(word in instructions.lower() for word in ('codex', 'claude-code'))
    invocation = child.command(state, 'FixtureChild').split('; native_rc=$?',1)[0]
    assert f"PATH={ROOT / 'bin'}:" in invocation
    result=child.subprocess.run(['/bin/bash','-c',invocation],capture_output=True,text=True,cwd=tmp_path,check=True)
    assert json.loads(result.stdout)==[Path(args.prompt_file).read_text()]
    assert source.get('helper_model') == (helper if helper=='alternate' else None)
    assert 'pane_entry.py' not in invocation and '--import' not in invocation
    assert (state/'input.json').stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError): child.command(state,'OtherChild')


def test_old_generator_not_admitted_by_file_presence(tmp_path):
    entry=tmp_path/'integrations/dsh/thin_config.py';entry.parent.mkdir(parents=True)
    for code in ['# old generator','THIN_CONFIG_CONTRACT = 0','THIN_CONFIG_CONTRACT = True']:
        entry.write_text(code)
        with pytest.raises(ValueError,match='thin_config_unavailable'):child.config_generator(tmp_path,'dsh')
    entry.write_text('THIN_CONFIG_CONTRACT = 1')
    assert child.config_generator(tmp_path,'dsh')==entry


def test_keyless_catalog_and_spawn_skip_secret_service(tmp_path, monkeypatch):
    from dashboard import managed_catalog
    from test_dsh_thin_config import ThinTests
    fixture = ThinTests()
    fixture.setUp()
    try:
        manifest = child.read(fixture.manifest)
        manifest['backends']['strata']['credential_ref'] = {'store': 'none'}
        private(fixture.manifest, manifest)
        path = fixture.root / 'backends.json'
        backends = child.read(path)
        del backends['backends']['strata']['keychain']
        private(path, backends)
        monkeypatch.setattr(child.llm_secret_reader, 'ref_state', lambda *_: pytest.fail('keyring touched'))
        for mode in ('legacy', 'fresh'):
            rows = managed_catalog.standard_catalog(fixture.manifest, mode=mode)
            assert any(h['id'] == 'dsh' and h['available'] for h in rows[0]['models'][0]['harnesses'])
        args = staged(tmp_path)
        args.manifest, args.model = str(fixture.manifest), 'a'
        private(Path(args.mcp_config), {'mcpServers': {}})
        assert child.prepare(args).is_dir()
    finally:
        fixture.doCleanups()


def test_shared_dynamic_prelaunch_leaves_fixed_models_without_io(monkeypatch):
    document={'model':'fixed-model'}
    monkeypatch.setattr(child.native_connections,'read_manifest',lambda *a:pytest.fail('fixed model looked up a manifest'))
    monkeypatch.setattr(child.native_server_models,'require_model',lambda *a:pytest.fail('fixed model performed HTTP'))
    assert child.dynamic_prelaunch(document) is None
    assert document=={'model':'fixed-model'}


@pytest.mark.parametrize('program,status,meta,spec,expected', [
    ('dsh', 'unloaded', None, {}, 32768),
    ('dsh', 'loaded', None, {}, 64000),
    ('dsh', None, None, {}, 64000),
    ('dsh', 'unloaded', {'n_ctx': 131072}, {}, 131072),
    ('dsh', 'unloaded', {'n_ctx': 16384}, {}, 16384),
    ('dsh', 'unloaded', None, {'context_override': 96000}, 96000),
    ('hermes', 'unloaded', None, {}, 64000),
])
def test_only_an_unloaded_model_without_a_window_starts_small(program, status, meta, spec, expected):
    models = child.native_server_models
    value = {'id': 'sample-chat', **({'status': {'value': status}} if status else {}), **({'meta': meta} if meta else {})}
    row = models.parse_models({'data': [value]})[0]
    assert models.context(spec, {'meta': models.launch_context(spec, row, program)})[0] == expected


@pytest.mark.parametrize('identity,context', [('deepseek-v4.1-flash', 131072), ('glm-5.3-flash', 262144)])
@pytest.mark.parametrize('modalities,expected', [(['text', 'image'], ['text', 'image']),
    (['text'], ['text']), (['text', 'image', 'video'], ['text', 'image'])])
def test_real_dynamic_prepare_and_command_selected_endpoint_once(tmp_path, monkeypatch, identity, context, modalities, expected):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from test_dsh_thin_config import ThinTests
    fixture = ThinTests(); fixture.setUp()
    calls, payload = [], {'data': [{'id': identity, 'meta': {'n_ctx': context},
                                   'architecture': {'input_modalities': modalities}}]}
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(payload).encode())
        def log_message(self, *args):
            pass
    http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=http.serve_forever, daemon=True); worker.start()
    try:
        base = 'http://127.0.0.1:' + str(http.server_port)
        manifest = child.read(fixture.manifest)
        manifest['backends']['strata'] = {'model_source': 'server', 'urls': ['https://unused.invalid/v1', base]}
        manifest['harnesses']['dsh']['python'] = sys.executable
        private(fixture.manifest, manifest)
        args = staged(tmp_path)
        args.manifest, args.model, args.url_index = str(fixture.manifest), identity, 1
        args.url_key = child.native_server_models.url_key(base)
        mcp = child.read(args.mcp_config)
        mcp['mcpServers']['orrery-mail']['command'] = '/synthetic/mail-proxy'
        private(Path(args.mcp_config), mcp)
        monkeypatch.setattr(child.native_server_models, 'read_key', lambda *a: 'synthetic-key')
        state = child.prepare(args)
        assert calls == []
        source = child.read(state / 'input.json')
        assert (source['backend_id'], source['url_index'], source['server_url'], source['model']) == ('strata', 1, base, identity)
        invocation = child.command(state, args.agent_name)
        assert calls == ['/v1/models'] and 'synthetic-key' not in invocation
        overlay = child.read(state / 'dsh-config/native.patch.json')
        route = next(r['config'] for r in overlay if r.get('id') == 'llm-deepseek')
        assert route['baseURL'] == base and route['models'][0]['id'] == identity
        assert route['models'][0]['contextWindow'] == context
        assert route['models'][0]['maxTokens'] == min(65536, context // 4)
        assert route['models'][0].get('inputModalities', ['text']) == expected
        runtime = Path(args.runtime_dir)
        child_resume.finish_registration(runtime, args.agent_name, generation=args.generation, rollback=False)
        private(state / 'native-session.json', {'harness': 'dsh', 'agent_name': args.agent_name,
            'native_session_id': 'exact-native-id', 'created_at': '2026-10-19T00:00:00Z'})
        assert child_resume.mark_retired(runtime, args.agent_name, retention_days=30)
        child_resume.begin_resume(runtime, args.agent_name, agent_id=7, project_key=args.project_key, program='dsh')
        assert child.prepare_resume(runtime, args.agent_name) == state
        assert len(calls) == 1
        del payload['data'][0]['architecture']
        invocation = child.resume_command(runtime, args.agent_name)
        assert '--resume exact-native-id' in invocation and len(calls) == 2
        overlay = child.read(state / 'dsh-config/native.patch.json')
        route = next(r['config'] for r in overlay if r.get('id') == 'llm-deepseek')
        assert route['models'][0].get('inputModalities', ['text']) == ['text']
        retained = child.read(state / 'input.json')
        assert (retained['backend_id'], retained['url_index'], retained['server_url'], retained['model']) == ('strata', 1, base, identity)
        payload['data'][0]['id'] = 'replacement-model'
        with pytest.raises(ValueError, match='model_not_served'):
            child.command(state, args.agent_name)
        assert len(calls) == 3
        payload['data'][0] = {'id': identity, 'status': {'value': 'unloaded'}}
        invocation = child.command(state, args.agent_name)
        assert invocation
        overlay = child.read(state / 'dsh-config/native.patch.json')
        route = next(r['config'] for r in overlay if r.get('id') == 'llm-deepseek')
        assert (route['baseURL'], route['models'][0]['id']) == (base, identity)
        assert route['models'][0]['contextWindow'] == 32768
        assert len(calls) == 4
        from dashboard import server
        captured = []
        # ThinTests supplies a macOS keychain route. Scope that platform to the
        # catalog alone so the real launcher and model requests still run here.
        if sys.platform == 'linux':
            monkeypatch.setattr(server._standard_catalog_module(), 'sys',
                                SimpleNamespace(platform='darwin', modules=sys.modules))
        monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(fixture.manifest))
        monkeypatch.setattr(server, '_project_key', lambda: '/fixture/project')
        monkeypatch.setattr(server, 'spawn_with_launch_spec', lambda payload, spec: captured.append(spec) or {'ok': True})
        request = dict(standalone=True, task='Synthetic task', dir=str(tmp_path),
            provider='strata', harness='dsh', model=identity, url_index=1, url_key=args.url_key)
        assert server.do_spawn(request)['ok']
        assert captured[0].provider_args[:8] == ('--harness', 'dsh', '--backend', 'strata',
            '--url-index', '1', '--url-key', args.url_key)
        assert len(calls) == 4  # POST is static; command owns the one lookup.
        assert not server.do_spawn({**request, 'url_key': '0' * 64})['ok']
        assert len(captured) == 1 and len(calls) == 4
        manifest['backends']['strata']['urls'][1] = 'https://replacement.invalid/v1'
        private(fixture.manifest, manifest)
        with pytest.raises(ValueError, match='server_url_changed'):
            child.command(state, args.agent_name)
        assert len(calls) == 4
    finally:
        http.shutdown(); http.server_close(); worker.join(); fixture.doCleanups()


def test_launch_checks_the_cli_and_writes_its_config_once(tmp_path, monkeypatch, capsys):
    """The two steps of a new child in one process: the same command, without repeating the slow checks."""
    from test_dsh_thin_config import ThinTests
    fixture = ThinTests(); fixture.setUp()
    try:
        manifest = child.read(fixture.manifest)
        url = 'https://selected.invalid/v1'
        manifest['backends']['strata'] = {'model_source': 'server', 'urls': [url]}
        manifest['harnesses']['dsh']['python'] = sys.executable
        private(fixture.manifest, manifest)
        monkeypatch.setattr(child.native_server_models, 'read_key', lambda *a: 'synthetic-key')
        asked, runs, real = [], [], subprocess.run
        served = [{'id': 'fixture-model', 'meta': {'n_ctx': 32768}}]

        def require_model(server, model, key):
            asked.append(server)
            if not served:
                raise ValueError('model_not_served')
            return served[0]

        def run(argv, *args, **kwargs):
            runs.append('check' if '-I' in argv else 'config')
            return real(argv, *args, **kwargs)
        monkeypatch.setattr(child.native_server_models, 'require_model', require_model)
        monkeypatch.setattr(child.subprocess, 'run', run)

        def launch(folder, *actions):
            folder.mkdir()
            child._VALIDATION_CACHE.clear(); asked.clear(); runs.clear()
            args = staged(folder)
            mcp = child.read(args.mcp_config)
            mcp['mcpServers']['orrery-mail']['command'] = '/synthetic/mail-proxy'
            private(Path(args.mcp_config), mcp)
            state, code = None, 0
            for action in actions:
                given = {'runtime-dir': args.runtime_dir, 'agent-name': args.agent_name, 'project-key': args.project_key,
                         'harness': 'dsh', 'backend': 'strata', 'model': 'fixture-model', 'generation': args.generation,
                         'cwd': args.cwd, 'mcp-config': args.mcp_config, 'manifest': str(fixture.manifest),
                         'prompt-file': args.prompt_file, 'url-index': '0', 'url-key': child.native_server_models.url_key(url)}
                if action == 'command':
                    given = {'state': state, 'agent-name': args.agent_name, 'runtime-dir': args.runtime_dir}
                monkeypatch.setattr(sys, 'argv', ['harness_child.py', action, *[x for k, v in given.items() for x in ('--' + k, str(v))]])
                code = child.main()
                out = capsys.readouterr()
                state, _, invocation = out.out.rstrip('\n').partition('\n') if action != 'command' else (state, '', out.out.rstrip('\n'))
            document = child.read(Path(state) / 'input.json') if state else {}
            return code, invocation.replace(str(folder), ''), document.get('server_context'), list(asked), list(runs), out.err

        apart = launch(tmp_path / 'apart', 'prepare', 'command')
        joined = launch(tmp_path / 'joined', 'launch')
        assert apart[:4] == joined[:4] and joined[0] == 0 and joined[1] and len(joined[3]) == 1
        assert sorted(apart[4]) == ['check', 'check', 'config', 'config'] and sorted(joined[4]) == ['check', 'config']
        # The model that left the server is still refused before a terminal starts.
        served.clear()
        code, invocation, _, _, _, said = launch(tmp_path / 'gone', 'launch')
        assert code == 1 and not invocation and 'Harness prepare failed: model_not_served' in said
    finally:
        fixture.doCleanups()


def test_hermes_ca_evidence_is_required_without_running_native_code(tmp_path, monkeypatch):
    monkeypatch.setattr(child, 'config_generator', lambda *args: tmp_path / 'generator.py')
    executable = tmp_path / 'hermes'
    executable.write_text('#!/bin/sh\n')
    executable.chmod(0o700)
    source = tmp_path / 'source'
    source.mkdir()
    managed = tmp_path / 'managed'
    managed.mkdir()
    details = dict(hermes_executable=str(executable), hermes_source=str(source), managed_root=str(managed))
    receipt = dict(harness='hermes', complete=True, variant='plain', thin_config_contract=1, details=details)
    monkeypatch.setattr(child.subprocess, 'run', lambda *args, **kwargs: pytest.fail('static check ran a subprocess'))
    assert child.static_check(receipt, details, harness='hermes')['available'] is False


def test_real_shell_passes_dynamic_url_selection_to_real_prepare(tmp_path):
    import subprocess
    from test_spawn_child_harness import fixture, SPAWN
    env, work, token = fixture(tmp_path)
    helper = tmp_path / 'harness-fixture.py'
    code = helper.read_text().replace('raise SystemExit(m["main"]())',
        'g["dynamic_prelaunch"]=lambda *a:None\nraise SystemExit(m["main"]())')
    code = code.replace('{"python":sys.executable}',
        '{"python":sys.executable,"connection_kind":"strata","url_index":a[5],"url_key":a[7],"server_url":"https://selected.invalid/v1"}')
    helper.write_text(code)
    env['AGENTSTACK_CHILD_RESUME_RETENTION_DAYS'] = '0'
    fingerprint = 'a' * 64
    result = subprocess.run(['/bin/bash', str(SPAWN), '--pre-registered', 'HarnessChild',
        '--child-token-file', str(token), '--harness', 'dsh', '--backend', 'strata',
        '--url-index', '2', '--url-key', fingerprint, '--model', 'same-model',
        '--standalone', '', str(work)], env=env, cwd=ROOT, text=True, capture_output=True, timeout=25)
    assert result.returncode == 0, result.stderr
    state = child.read(Path(env['AGENTSTACK_RUNTIME_DIR']) / 'child-agents/HarnessChild.json')
    document = child.read(Path(state['harness_state_dir']) / 'input.json')
    assert (document['backend_id'], document['url_index'], document['url_key'], document['model']) == ('strata', 2, fingerprint, 'same-model')


@pytest.mark.parametrize('patch', [
    {'argv':['relative-node','entry']}, {'argv':['/node','bad\0arg']},
    {'cwd':'/different'}, {'env':{'DEEPSEEK_API_KEY':'dummy'}},
    {'env':{'CHILD_REGISTRATION_TOKEN':'dummy'}}, {'env':{'BAD-NAME':'ref'}},
])
def test_invalid_native_plan_stops_before_launch(patch):
    plan={'argv':['/fixed/node','/native/entry'], 'cwd':'/fixture','env':{}}
    plan.update(patch)
    with pytest.raises(ValueError):child.validate_plan(plan,'/fixture')


def test_plain_generation_check_does_not_admit_old_receipts(tmp_path,monkeypatch):
    monkeypatch.setattr(child,'config_generator',lambda *args:tmp_path/'generator.py')
    executable=tmp_path/'hermes';executable.write_text('#!/bin/sh\n');executable.chmod(0o755)
    source=tmp_path/'source';source.mkdir()
    root=tmp_path/'managed';root.mkdir()
    config={'hermes_executable':str(executable),'hermes_source':str(source),'managed_root':str(root)}
    receipt={'harness':'hermes','complete':True,'details':config.copy()}
    assert child.static_check(receipt,config,harness='hermes')['reason']=='plain_generation_required'
    receipt.update(variant='plain',thin_config_contract=1)
    # Plain alone is no longer sufficient: it must bind the owned CA inputs.
    assert child.static_check(receipt,config,harness='hermes')['available'] is False
    config['hermes_source']=str(tmp_path/'missing')
    assert child.static_check(receipt,config,harness='hermes')['available'] is False


def selection_fixture(tmp_path, monkeypatch):
    from test_managed_harness_install import CAFixture, fixture_stamp
    with CAFixture(None, tmp_path) as ca:
        managed = tmp_path / 'managed'
        source = managed / 'source'
        ca.source(source)
        ca.ca.apply(ca.repo, source)
        stamp = fixture_stamp(source)
        key = __import__('hashlib').sha256(str(source.resolve()).encode()).hexdigest()[:16]
        generation = managed / 'installs' / key / 'environments/fixture'
        executable = generation / 'bin/hermes'
        executable.parent.mkdir(parents=True)
        executable.write_text('#!/bin/sh\n')
        executable.chmod(0o700)
        (generation / 'pyvenv.cfg').write_text('fixture')
        paths = ca.material(managed, source, generation)
        details = dict(hermes_executable=str(executable), hermes_source=str(source), managed_root=str(managed),
                       ca_recipe=ca.ca.load(ca.repo)[2], ca_evidence=ca.ca.runtime_evidence(ca.repo, managed, source, generation, ca.target, paths), **stamp)
        product = ca.repo
    monkeypatch.setattr(child,'ROOT',product)
    child._VALIDATION_CACHE.clear()
    generator=product/'integrations/hermes/thin_config.py'
    generator.write_text("THIN_CONFIG_CONTRACT = 1\ndef validate_input(document):\n if document.get('effort') == 'bad': raise ValueError('invalid_effort')\n")
    receipt=tmp_path/'receipt.json';private(receipt,{'harness':'hermes','variant':'plain','thin_config_contract':1,'complete':True,'details':details})
    config=tmp_path/'template.json';private(config,{**details,'generation_receipt':str(receipt)})
    manifest=tmp_path/'manifest.json';private(manifest,{'enabled':True,'backends':{'strata':{'model':'main','models':['main','alternate']}},'harnesses':{'hermes':{'python':sys.executable,'config_file':str(config)}}})
    return manifest,generator


def test_static_hermes_ca_checks_bundle_without_native_code(tmp_path, monkeypatch):
    manifest, _ = selection_fixture(tmp_path, monkeypatch)
    template = child.read(child.read(manifest)['harnesses']['hermes']['config_file'])
    receipt = child.read(template['generation_receipt'])
    monkeypatch.setattr(child.subprocess, 'run', lambda *a, **k: pytest.fail('native code executed'))
    assert child.static_check(receipt, template, harness='hermes')['available'] is True
    Path(receipt['details']['ca_evidence']['bundle']).write_text('stale bundle')
    assert child.static_check(receipt, template, harness='hermes')['available'] is False


def test_selection_checks_alternate_model_and_fixed_integration_reason(tmp_path,monkeypatch):
    manifest,generator=selection_fixture(tmp_path,monkeypatch)
    assert child.selection(str(manifest),'hermes','strata','alternate')['python']==sys.executable
    with pytest.raises(ValueError,match='model_mismatch'):
        child.selection(str(manifest),'hermes','strata','unlisted')
    with pytest.raises(ValueError,match='invalid_effort'):
        child.selection(str(manifest),'hermes','strata','main','bad')


def test_picker_skips_timed_out_batch_for_fifteen_seconds(tmp_path, monkeypatch):
    manifest, _ = selection_fixture(tmp_path, monkeypatch)
    now, calls = [0], []
    monkeypatch.setattr(child, 'time', SimpleNamespace(monotonic=lambda: now[0]))

    def run(command, **kwargs):
        if 'input' in kwargs:
            calls.append('batch')
            now[0] += 5
            raise subprocess.TimeoutExpired(command, 5)
        calls.append('single')
        return subprocess.CompletedProcess(command, 0, '')

    monkeypatch.setattr(subprocess, 'run', run)
    for model in ('main', 'alternate'):
        assert child.catalog_selection(manifest, 'hermes', 'strata', model)
    assert calls == ['batch', 'single', 'single']
    now[0] += 15
    assert child.catalog_selection(manifest, 'hermes', 'strata', 'main')
    assert calls[-2:] == ['batch', 'single']


def test_picker_validates_all_fixed_models_in_one_process(tmp_path, monkeypatch):
    from dashboard import managed_catalog
    manifest, generator = selection_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(managed_catalog, 'thin_launcher', lambda: child)
    generator.write_text("THIN_CONFIG_CONTRACT = 1\ndef validate_input(doc):\n"
                         " if doc['model'] == 'alternate': raise ValueError('invalid_route')\n")
    run, calls = subprocess.run, []

    def count(*args, **kwargs):
        calls.append(1)
        return run(*args, **kwargs)

    monkeypatch.setattr(subprocess, 'run', count)

    def choose(model):
        return managed_catalog._thin_selection(manifest, 'hermes', 'strata', model)

    assert choose('main')['python'] == sys.executable
    with pytest.raises(ValueError, match='invalid_route'):
        choose('alternate')
    assert len(calls) == 1
    generator.write_text(generator.read_text().replace('alternate', 'main'))
    assert choose('alternate')['python'] == sys.executable
    with pytest.raises(ValueError, match='invalid_route'):
        choose('main')
    assert len(calls) == 2
    # A partial reply cannot establish availability for either model.
    child._VALIDATION_CACHE.clear()
    def partial(*args, **kwargs):
        if 'input' in kwargs:
            return subprocess.CompletedProcess(args[0], 0, '[null]')
        return run(*args, **kwargs)

    monkeypatch.setattr(subprocess, 'run', partial)
    with pytest.raises(ValueError, match='invalid_route'):
        choose('main')
    spec = child.read(manifest)
    spec['backends']['strata']['models'] = ['main']
    private(manifest, spec)
    with pytest.raises(ValueError, match='model_mismatch'):
        choose('alternate')


def test_static_validation_cache_covers_models_failure_and_file_changes(tmp_path,monkeypatch):
    manifest,generator=selection_fixture(tmp_path,monkeypatch)
    clock=[100.0]; calls=[]
    monkeypatch.setattr(child,'time',SimpleNamespace(monotonic=lambda:clock[0]))
    def run(*args,**kwargs):
        calls.append(args[0]);assert kwargs['timeout']==5
        return SimpleNamespace(returncode=0,stdout='')
    monkeypatch.setattr(child.subprocess,'run',run)
    for model in ('main','alternate'):
        child.selection(str(manifest),'hermes','strata',model)
        child.selection(str(manifest),'hermes','strata',model)
    assert len(calls)==2
    generator.write_text(generator.read_text()+'# changed\n')
    child.selection(str(manifest),'hermes','strata','main')
    assert len(calls)==3
    clock[0]+=16
    child.selection(str(manifest),'hermes','strata','main')
    assert len(calls)==4
    def timeout(*args,**kwargs):
        calls.append(args[0]);raise child.subprocess.TimeoutExpired('fixture',5)
    monkeypatch.setattr(child.subprocess,'run',timeout)
    child._VALIDATION_CACHE.clear()
    for _ in range(2):
        with pytest.raises(ValueError,match='validate_timeout'):
            child.selection(str(manifest),'hermes','strata','main')
    assert len(calls)==5
    generator.write_text(generator.read_text()+'# next\n')
    def invalid(*args,**kwargs):
        calls.append(args[0]);return SimpleNamespace(returncode=2,stdout='invalid_effort\n')
    monkeypatch.setattr(child.subprocess,'run',invalid)
    for _ in range(2):
        with pytest.raises(ValueError,match='invalid_effort'):
            child.selection(str(manifest),'hermes','strata','main')
    assert len(calls)==6


@pytest.fixture
def darwin_tmux():
    if sys.platform != "darwin":
        pytest.skip("macOS tmux cwd reproduction")
    binary = shutil.which("tmux")
    if not binary:
        pytest.skip("real tmux required")
    with tempfile.TemporaryDirectory(prefix="ags-cwd-", dir="/tmp") as directory:
        root = Path(directory).resolve()
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        env.update(HOME=str(root), TMUX_TMPDIR=str(root), SHELL="/bin/bash")
        command = [binary, "-L", "cwd-regression", "-f", os.devnull]

        def tmux(*args, cwd=root, check=True):
            return subprocess.run(
                [*command, *args], cwd=cwd, env=env, text=True,
                capture_output=True, check=check, timeout=10,
            ).stdout

        try:
            yield root, tmux
        finally:
            tmux("kill-server", check=False)


def test_native_harness_starts_in_workspace_on_tmux_server_with_deleted_cwd(darwin_tmux, monkeypatch):
    root, tmux = darwin_tmux
    stale = root / "deleted worktree"
    stale.mkdir()
    workspace = root / "child's $worktree"
    workspace.mkdir()
    tmux("new-session", "-d", "-s", "seed", "-c", str(stale), "exec /bin/sleep 30", cwd=stale)
    stale.rmdir()

    state = root / "state"
    observed = root / "native-cwd"
    private(state / "input.json", {"agent_name": "FixtureChild", "cwd": str(workspace)})
    probe = (
        'cwd=$(/bin/pwd -P) || cwd="getcwd failed"; '
        'printf "%s\n" "$cwd" > "$1.pending"; /bin/mv "$1.pending" "$1"; exec /bin/sleep 30'
    )
    private(state / "launch.json", {
        "argv": ["/bin/sh", "-c", probe, "cwd-probe", str(observed)], "env": {}, "cwd": str(workspace),
    })
    private(root / "hooks" / "cleanup-child-agent.sh", "exit 0\n")
    monkeypatch.setattr(child, "ROOT", root)
    command = child.command(state, "FixtureChild")
    tmux("new-session", "-d", "-s", "harness", "-c", str(workspace), "unset NO_COLOR; " + command)

    deadline = time.monotonic() + 5
    while not observed.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert observed.is_file(), tmux("capture-pane", "-p", "-t", "harness:")
    assert observed.read_text().rstrip("\n") == str(workspace)
    assert tmux("display-message", "-p", "-t", "harness:", "#{pane_current_path}").rstrip("\n") == str(workspace)


def test_native_harness_does_not_launch_when_workspace_is_missing(tmp_path, monkeypatch):
    state = tmp_path / "state"
    workspace = tmp_path / "deleted worktree"
    marker = tmp_path / "native-ran"
    private(state / "input.json", {"agent_name": "FixtureChild", "cwd": str(workspace)})
    private(state / "launch.json", {
        "argv": ["/usr/bin/touch", str(marker)], "env": {}, "cwd": str(workspace),
    })
    private(tmp_path / "hooks" / "cleanup-child-agent.sh", "exit 0\n")
    monkeypatch.setattr(child, "ROOT", tmp_path)

    result = subprocess.run(
        ["/bin/bash", "-c", child.command(state, "FixtureChild")],
        cwd=tmp_path, capture_output=True, text=True, timeout=5,
    )
    assert result.returncode != 0 and str(workspace) in result.stderr
    assert not marker.exists()


@pytest.mark.parametrize('cleanup_exit', [0, 7])
def test_failed_exit_marker_write_still_runs_cleanup_and_returns_failure(tmp_path, monkeypatch, cleanup_exit):
    import subprocess
    product = tmp_path / 'product'; (product / 'hooks').mkdir(parents=True)
    called = tmp_path / 'cleanup-called'
    cleanup = product / 'hooks/cleanup-child-agent.sh'
    cleanup.write_text('#!/bin/bash\ntouch ' + str(called) + '\nexit ' + str(cleanup_exit) + '\n')
    state = tmp_path / 'state'; state.mkdir()
    private(state / 'input.json', {'agent_name': 'FixtureChild', 'cwd': str(tmp_path)})
    # Native exits successfully after making its state directory read-only.
    # Obstructing the marker itself also makes the failure deterministic as root.
    (state / 'native-exit.status').mkdir()
    private(state / 'launch.json', {'argv': ['/bin/chmod', '500', str(state)],
                                   'env': {}, 'cwd': str(tmp_path)})
    monkeypatch.setattr(child, 'ROOT', product)
    try:
        result = subprocess.run(['/bin/bash', '-c', child.command(state, 'FixtureChild')],
                                cwd=tmp_path, capture_output=True, text=True, timeout=10)
        assert called.exists()
        assert result.returncode == (cleanup_exit or 1)
        assert 'native-exit.status' in result.stderr
    finally:
        state.chmod(0o700)


def test_tools_failure_keeps_stable_code_and_logs_the_detail(monkeypatch, capsys):
    def fail(_args):
        raise child.child_tools.ToolsError(
            "This My Browser choice has not been verified on this OS.")

    monkeypatch.setattr(child, 'prepare', fail)
    monkeypatch.setattr(sys, 'argv', ['harness_child.py', 'prepare', '--harness', 'hermes',
        '--runtime-dir', '/fixture/runtime', '--agent-name', 'FixtureChild',
        '--generation', 'a' * 32])
    assert child.main() == 1
    assert capsys.readouterr().err.splitlines() == [
        'Harness prepare failed: unsupported_mcp_selection',
        'Detail: This My Browser choice has not been verified on this OS.',
    ]


@pytest.mark.parametrize("program", ["dsh", "hermes"])
def test_long_native_prompt_through_tmux(darwin_tmux, monkeypatch, program):
    root, tmux = darwin_tmux
    state = root / "state"
    prompt = "検証" * 10000 + "' $(false)\n\n"
    task = state / "initial-prompt.txt"
    private(task, prompt)
    observed = root / "observed"
    private(state / "input.json", {"agent_name": "FixtureChild", "cwd": str(root), "program": program})
    # Match the two native generators' distinct prompt transports.
    args = ["--", prompt] if program == "dsh" else ["--query-file", str(task)]
    probe = 'if [ "$1" = -- ]; then printf %s "$2"; else cat "$2"; fi > "$3.tmp"; mv "$3.tmp" "$3"'
    private(state / "launch.json", {
        "argv": ["/bin/sh", "-c", probe, "probe", *args, str(observed)], "env": {}, "cwd": str(root),
    })
    private(root / "hooks" / "cleanup-child-agent.sh", "exit 0\n")
    monkeypatch.setattr(child, "ROOT", root)
    tmux("new-session", "-d", "-s", "seed", "exec /bin/sleep 30")
    tmux("new-session", "-d", "-s", "harness", child.command(state, "FixtureChild"))
    deadline = time.monotonic() + 5
    while not observed.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert observed.read_text() == prompt
