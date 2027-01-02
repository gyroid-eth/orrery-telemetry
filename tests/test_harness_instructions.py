"""Native instructions share coordination rules without borrowing an identity."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('neutral_instruction_blocks', ROOT / 'bin/lib/instruction_blocks.py')
renderer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(renderer)
SHARED = (ROOT / 'codex/AGENTS.md').read_bytes()


def render(template=SHARED):
    return renderer.render('harness', template, '/fixture/install', '/fixture/project')


def test_rendered_helper_commands_use_installed_executables():
    catalog = json.loads((ROOT / 'bin/lib/instruction_templates.json').read_bytes())
    for provider in ('claude', 'codex', 'gemini', 'harness'):  # dsh and Hermes share harness
        template = (ROOT / 'claude/CLAUDE.md').read_bytes() if provider == 'claude' else SHARED
        if provider in ('claude', 'codex'):
            template = renderer._instance_provider_template(catalog, provider, template)
        block = renderer.render(provider, template, str(ROOT), '', instance=True).decode()
        assert ('After reserving, prefer `apply_patch`' in block) == (provider == 'codex')
        assert f'`"{ROOT}/bin/agentstack-protected-roots" status --json --check-path "<file>"`' in block
        for match in re.finditer(r'\bagentstack-[\w-]+(?="? )', block):
            command = ROOT / 'bin' / match.group()
            assert block[:match.end()].endswith(str(command)), match.group()
            assert command.is_file() and os.access(command, os.X_OK)


@pytest.mark.parametrize('instance', [False, True], ids=['project', 'instance'])
@pytest.mark.parametrize('provider', ['claude', 'codex', 'gemini', 'harness'])  # dsh and Hermes share harness
def test_every_agent_gets_mail_and_task_title_guidance(provider, instance):
    template = (ROOT / 'claude/CLAUDE.md').read_bytes() if provider == 'claude' else SHARED
    if instance and provider in ('claude', 'codex'):
        catalog = json.loads((ROOT / 'bin/lib/instruction_templates.json').read_bytes())
        template = renderer._instance_provider_template(catalog, provider, template)
    block = renderer.render(provider, template, '/fixture/install', '/fixture/project', instance=instance)
    reservations = block.lower().split(b'## file reservations', 1)[1].split(b'\n## ', 1)[0]
    assert block.count(renderer._TASK_TITLE) == 1 and renderer._TASK_TITLE.lower() in reservations
    assert b"shared, no paths or secrets" in block and b"tell children which language" in block
    assert block.count(b'\nWhen starting a task from Mail, call `acknowledge_message` once.\n') == 1


def test_native_task_rules_are_short_and_omit_orrery_child_creation_procedures():
    output = render()
    # A compact launch document, without changing native helper capabilities.
    # Keep the original budget plus the single shared title sentence.
    assert len(renderer.before_task_titles(output).split()) < 1000
    assert not any(command in output for command in (
        b'agentstack-preregister-child', b'spawn_child.sh', b'### 3. Raw/direct connection after shell registration',
        b'## Deterministic daemon development'))
    for rule in (b'private scratch', b'outside the project', b'ttl_seconds', b'600',
                 b'reserve_files', b'renew_reservations', b'release_reservations',
                 b'caller identity', b'fetch_inbox', b'polling', b'exact failure'):
        assert rule in output


def test_native_rendered_reservation_guidance_matches_managed_guard():
    output = render()
    reservations = output.split(b'## File reservations', 1)[1].split(b'## Messaging Other Agents', 1)[0]
    for guidance in (b'workspace-v1', b'physical absolute paths',
                     b'resolve symlinks first', b'same paths',
                     b'renew_reservations', b'release_reservations',
                     b'relative paths and globs', b'unchanged',
                     b'namespace', b'protected roots'):
        assert guidance in reservations
    assert b'project-relative paths' not in reservations


@pytest.mark.parametrize('program', ['dsh', 'hermes'])
@pytest.mark.parametrize('instance', [False, True], ids=['project', 'instance'])
def test_native_harnesses_render_auto_release_guidance(tmp_path, monkeypatch, program, instance):
    from hooks import harness_child

    install = tmp_path / 'install'
    for relative in ('bin/lib/instruction_blocks.py', 'bin/lib/harness_instructions.md',
                     'bin/lib/instance_scope.py', 'codex/AGENTS.md'):
        target = install / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / relative).read_bytes())
    if instance:
        descriptor = install / 'connections/local.json'
        descriptor.parent.mkdir()
        descriptor.write_text('{"scope_mode":"instance","canonical_project_key":"/fixture/project",'
                              '"expected_server_instance_id":"fixture"}', encoding='utf-8')
    monkeypatch.setattr(harness_child, 'ROOT', install)

    output = harness_child.write_instructions(
        tmp_path, '/fixture/project', tools={'base':'default', 'tools':{}}, program=program).read_bytes()
    assert output.count(b'`send_sticker`') == 1
    assert b'Always ask in chat. Decisions/actions: `send_sticker` once (non-sensitive).' in output
    assert b'Raw/direct only, if missing or requiring `sender_token`, never as retry:' in output
    assert b'/bin/agentstack-sticker" --request-id=ID --question="TEXT"' in output
    assert b'Answered elsewhere? Reuse `request_id`: `close=true`/`--close`.' in output
    assert b'__AGENTSTACK_HOME__' not in output
    reservations = output.split(b'## File reservations', 1)[1].split(b'## Messaging Other Agents', 1)[0]
    assert (b'agentstack-protected-roots' in reservations) == instance
    guidance = b' '.join(reservations.split())
    assert b"automatically releases a file's reservation" in guidance
    assert b'about 90 seconds after the last successful `Write` or `Edit` regardless of TTL' in guidance
    assert b'reserve the file again before editing it after a pause' in guidance
    assert (b'releases the entire legacy glob reservation covering that file' in guidance) == (not instance)
    assert output.count(renderer._TASK_TITLE) == 1
    assert len(renderer.before_task_titles(output).split()) < 1000


def test_neutral_identity_and_all_shared_sections_are_kept_byte_for_byte():
    output = render()
    assert not any(word in output.lower() for word in (b'codex', b'claude-code', b'claude code'))
    assert b'__ORRERY_' not in output and b'<!-- include:' not in output
    assert not any(message.encode() in output for message in renderer.MESSAGES.values())
    template = (ROOT / 'bin/lib/harness_instructions.md').read_bytes()
    includes = re.findall(rb'^<!-- include: (.+) UNTIL (.+) -->$', template, re.M)
    # Keep the common startup, fail-closed, pointer and notification rules.
    # Recovery and ORRERY child-creation procedures are outside this document.
    assert len(includes) == 4
    expanded = renderer.render('codex', SHARED, '/fixture/install', '/fixture/project')
    for start, end in includes:
        section = expanded[expanded.index(start + b'\n'):expanded.index(end + b'\n')]
        assert section in output
    for heading in (b'## Coordination (ORRERY Mail)', b'## File reservations', b'## Waiting For Replies',
                    b'## Reading Notifications', b'## Canonical coordination paths are fail-closed'):
        assert heading in output
    assert b'`FetchInboxMessage` reads the Remote Control `session-inbox`' in output
    assert b'Call the ORRERY Mail fetch_inbox tool to read the rest.' in output
    assert renderer.parse(output)[2] == 'harness'


def test_all_harnesses_receive_the_same_refusal_rule(tmp_path):
    from hooks import gemini_interactive, harness_child

    rule = b'Do not use another tool, a shell command, or another application to carry out\nthe refused action.'
    shared = renderer.tool_refusal_block()
    assert shared in render()
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    gemini_interactive.write_tool_refusal_rule(workspace)
    agy_rule = workspace / gemini_interactive.TOOL_REFUSAL_RULE
    assert agy_rule.read_bytes() == gemini_interactive.RULE_HEADER + shared
    assert agy_rule.read_bytes().startswith(b'---\ntrigger: always_on\n---\n')
    assert shared.count(rule) == 1
    assert (ROOT / 'claude/CLAUDE.md').read_bytes().count(rule) == 1
    assert (ROOT / 'codex/AGENTS.md').read_bytes().count(rule) == 1


@pytest.mark.parametrize('start,end', re.findall(
    rb'^<!-- include: (.+) UNTIL (.+) -->$',
    (ROOT / 'bin/lib/harness_instructions.md').read_bytes(), re.M))
@pytest.mark.parametrize('mutation', ['missing', 'duplicate', 'reversed'])
def test_shared_boundary_changes_fail_instead_of_silently_dropping_rules(mutation, start, end):
    if mutation == 'missing':
        broken = SHARED.replace(start, b'### Renamed embedded task')
    elif mutation == 'duplicate':
        broken = SHARED + b'\n' + start + b'\n'
    else:
        broken = SHARED.replace(start, b'__SWAP__').replace(end, start).replace(b'__SWAP__', end)
    with pytest.raises(renderer.Refused, match='INSTRUCTION_SHARED_SECTION_INVALID'):
        render(broken)


@pytest.mark.parametrize('provider,name', [('claude', 'CLAUDE.md'), ('codex', 'AGENTS.md')])
def test_managed_blocks_omit_identity_diagnostics(provider, name):
    template = (ROOT / provider / name).read_bytes()
    output = renderer.render(provider, template, '/fixture/install', '/fixture/project')
    assert b'__ORRERY_IDENTITY_' not in template
    assert all(message.encode() not in output for message in renderer.MESSAGES.values())


@pytest.mark.parametrize('provider,digest', [
    ('claude', 'cc20a3f62868e27e031f1214f1d4fbba900a8009302ce62c8229a8735d889d35'),
    ('codex', 'c6eaf2267db1e23adfb0187c108c3c637f7c1d15f36e8a90030c21e002127594'),
])
def test_archived_program_output_matches_scope_adjusted_baseline(provider, digest):
    # Reviewed against af1e33d0: each provider template adds exactly four lines
    # requiring physical absolute paths in managed workspace-v1 sessions,
    # the same paths for renew/release, unchanged legacy paths/globs, and no
    # inferred cwd. Then each adds the eight-line "## Showing Files" section
    # (show_files before the final message). #607 adds the shared tool-refusal
    # rule, and #611 tells agents to end their turn after a completion report
    # or a blocking question. #393 keeps both identity diagnostics in hooks.
    # #791 makes raw token reads conditional on the provided tool schema.
    catalog = json.loads((ROOT / 'bin/lib/instruction_templates.json').read_bytes())
    entry = next(item for item in catalog if item['provider'] == provider and 'base_template_id' in item)
    project, _ = renderer._archived_coordination_templates(catalog, entry)
    output = renderer.render(provider, project['template'].encode(), '/fixture/install', '/fixture/project')
    assert hashlib.sha256(output).hexdigest() == digest


def test_shared_skills_section_names_every_harness_and_keeps_codex_syntax_local():
    text = (ROOT / 'codex/AGENTS.md').read_text(encoding='utf-8')
    assert 'child Claude/Codex agent' not in text
    assert 'child agent on any supported harness' in text
    shared, codex_only = text.split('## Skills', 1)[1].split('### Codex', 1)
    assert '$delegate' not in shared and '$log' not in shared
    assert '$delegate' in codex_only and '$log' in codex_only


@pytest.mark.parametrize('provider,name', [('claude', 'CLAUDE.md'), ('codex', 'AGENTS.md')])
def test_raw_registration_guidance_requires_the_provided_token_argument(provider, name):
    template = (ROOT / provider / name).read_bytes()
    output = renderer.render(provider, template, '/fixture/install', '/fixture/project')
    route = output.split(b'### 3. Raw/direct', 1)[1].split(b'### 4. Recovering', 1)[0]
    assert b'raw `fetch_inbox` or `whois`' in route
    assert b'legacy ORRERY Mail tools do not accept `registration_token`' in route
    assert b'call the tool without it and leave the\ntoken file unread' in route
    assert b'Only if the provided raw tool schema accepts `registration_token`, read\n' in route
    assert b'/agent_token_<name>` once\nand pass its value as `registration_token` on the first such call' in route


def test_installed_layout_can_render_without_the_source_checkout(tmp_path):
    from test_gemini_core_install_boundary import _run_install_payload

    install = tmp_path / 'install'
    result = _run_install_payload(install)
    assert result.returncode == 0, result.stderr
    home = tmp_path / 'home'
    home.mkdir()
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    code = '''import importlib.util,sys
from pathlib import Path
spec=importlib.util.spec_from_file_location('installed_harness',sys.argv[1])
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
output=module.write_instructions(Path(sys.argv[2]),'/fixture/project')
sys.stdout.buffer.write(output.read_bytes())
'''
    result = subprocess.run([sys.executable, '-I', '-B', '-c', code,
        str(install / 'hooks/harness_child.py'), str(state)], cwd='/',
        env={'HOME':str(home),'PATH':'/usr/bin:/bin'}, stdin=subprocess.DEVNULL,
        capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout == renderer.render('harness', SHARED, str(install), '/fixture/project')
    assert (state / 'instructions.md').stat().st_mode & 0o777 == 0o600
