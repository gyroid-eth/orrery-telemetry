"""Exercise the documented request with a fake curl, without HTTP or registration."""
import ast
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills/delegate/SKILL.md'
START = '<!-- native-delegate:start -->\n'
END = '<!-- native-delegate:end -->\n'


def native_section():
    return SKILL.read_text().split(START, 1)[1].split(END, 1)[0]


def test_claude_and_codex_use_the_same_spawn_request_as_other_harnesses():
    skill = SKILL.read_text()
    body = native_section()
    assert '`provider: "claude"` with `harness: "claude-code"`' in body
    assert '`provider: "codex"` with `harness: "codex-cli"`' in body
    assert 'agentstack-preregister-child' not in skill
    assert 'spawn_child.sh' not in skill
    assert skill.count('-X POST "$dashboard/api/spawn"') == 1
    arguments = skill.split('## Usage', 1)[1].split('## Resume an existing child', 1)[0]
    for launcher_flag in ('--codex', '--claude-chrome', '--base', '--tools'):
        assert launcher_flag not in arguments


def test_child_completion_instructions_agree_across_harnesses():
    instruction = ("After sending your completion report or a question that blocks your work, "
                   "end your turn and keep the session open. Replies arrive as ORRERY Mail notifications. "
                   "Do not wait in a sleep loop.")
    for path in ("claude/CLAUDE.md", "codex/AGENTS.md", "bin/lib/harness_instructions.md",
                 "skills/delegate/SKILL.md"):
        assert instruction in (ROOT/path).read_text(), path
    gemini = (ROOT/"hooks/spawn_gemini_preregistered.sh").read_text()
    lines = re.findall(r'^\s*"(After sending[^"]+|Replies arrive[^"]+)"', gemini, re.M)
    assert ''.join(lines).strip() == instruction


def test_documented_request_uses_current_public_api_contract():
    skill = SKILL.read_text(encoding='utf-8')
    assert len(skill) <= 16957
    body = native_section()
    for value in ('DeepSeek', 'Local', 'Strata', 'dsh', 'Hermes',
                  '/api/spawn-names', '/api/spawn-status?name=', 'AGENT_NAME',
                  'launching', 'ready', 'failed', '0600'):
        assert value in body
    assert skill.index('## 2. Prepare The Child Task') < skill.index(START)
    script = re.search(r"<<'PY'\n(.*?)\nPY", body, re.S)[1]
    tree = ast.parse(script)
    payload = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == 'payload'
                           for target in node.targets))
    fields = {key.value for key in payload.keys}
    assert fields == {'provider', 'model', 'parent', 'dir', 'role', 'task', 'async', 'tools'}
    api = (ROOT / 'docs/api.md').read_text()
    for field in fields:
        assert f'`{field}`' in api
    # Route-specific and unified optional fields come from the documented inputs.
    for field in ('url_index', 'url_key', 'harness', 'effort', 'resources', 'group',
                  'worktree', 'worktree_base'):
        assert f'DELEGATE_{field.upper()}' in body and f'`{field}`' in api


@pytest.mark.parametrize('outcome', ['pending', 'role-missing', 'default-directory', 'dynamic', 'personal',
                                     'ego-public', 'ego-login', 'ego-profile', 'ego-missing',
                                     'worktree-true', 'worktree-false', 'worktree-invalid',
                                     'gemini-worktree-true', 'gemini-worktree-false',
                                     'antigravity', 'fixed-effort', 'refused', 'transport'])
def test_documented_curl_request_and_cleanup(tmp_path, outcome):
    tools = tmp_path / 'bin'
    tools.mkdir()
    # Use the same python3 name as the example, without requiring an ambient tool.
    python = shutil.which('python3')
    assert python
    (tools / 'python3').symlink_to(python)
    curl = tools / 'curl'
    curl.write_text('''#!/usr/bin/env python3
import json, os, pathlib, stat, sys
args = sys.argv[1:]
record = pathlib.Path(os.environ['RECORD'])
if '--data-binary' in args:
    request = pathlib.Path(args[args.index('--data-binary') + 1][1:])
    event = {'kind': 'post', 'payload': json.loads(request.read_text()),
             'mode': stat.S_IMODE(request.stat().st_mode), 'file': str(request), 'args': args}
    with record.open('a') as output:
        output.write(json.dumps(event) + '\\n')
    if os.environ['OUTCOME'] == 'transport':
        sys.exit(7)
    if os.environ['OUTCOME'] == 'refused':
        print(json.dumps({'ok': False, 'error': 'unavailable', 'registration_retained': True}))
    else:
        print(json.dumps({'ok': True, 'pending': True, 'child_name': 'BrightCurie'}))
else:
    with record.open('a') as output:
        output.write(json.dumps({'kind': 'status', 'args': args}) + '\\n')
    print(json.dumps({'ok': True, 'name': 'BrightCurie', 'state': 'ready'}))
''')
    curl.chmod(0o700)
    task = tmp_path / 'task.md'
    content = 'A "quoted" task\n`touch forbidden` $(touch forbidden)\n完了は親へ'
    task.write_text(content)
    requests = tmp_path / 'requests'
    requests.mkdir()
    explicit_dir = tmp_path / 'chosen workspace'
    explicit_dir.mkdir()
    record = tmp_path / 'events.jsonl'
    env = {**os.environ, 'PATH': f'{tools}:/usr/bin:/bin', 'AGENT_NAME': 'ParentTesla',
           'PARENT_AGENT': 'GrandparentTesla', 'DELEGATE_PROVIDER': 'strata',
           'DELEGATE_HARNESS': 'hermes', 'DELEGATE_MODEL': 'formal-model-id',
           'DELEGATE_ROLE': 'review-auth',
           'DELEGATE_BROWSER': 'off', 'DELEGATE_COMPUTER': 'off',
           'DELEGATE_DIR': str(explicit_dir), 'DELEGATE_TASK_FILE': str(task),
           'AGENTSTACK_PORT': '12345', 'TMPDIR': str(requests),
           'RECORD': str(record), 'OUTCOME': outcome}
    route = {'harness': 'hermes'}
    env.pop('DELEGATE_GROUP', None)
    if outcome == 'pending':
        env['DELEGATE_GROUP'] = route['group'] = 'api review'
    if outcome == 'role-missing':
        env.pop('DELEGATE_ROLE')
    if outcome == 'default-directory':
        env.pop('DELEGATE_DIR')
    if outcome == 'dynamic':
        env.update(DELEGATE_PROVIDER='strata-epyc', DELEGATE_URL_INDEX='0',
                   DELEGATE_URL_KEY='opaque-key', DELEGATE_BROWSER='temporary', DELEGATE_COMPUTER='view')
        route.update(url_index=0, url_key='opaque-key')
    if outcome == 'personal':
        env.update(DELEGATE_BROWSER='personal', DELEGATE_PERSONAL_BROWSER='brave')
    ego_options = {
        'ego-public': {'browser_auth': 'public'},
        'ego-login': {'browser_auth': 'login', 'browser_profile': 'Profile 7'},
        'ego-profile': {'browser_profile': 'Profile 5'},
        'ego-missing': {},
    }
    if outcome in ego_options:
        selection = ego_options[outcome]
        env.update(DELEGATE_BROWSER='ego', DELEGATE_EGO_AUTH=selection.get('browser_auth', ''),
                   DELEGATE_EGO_PROFILE=selection.get('browser_profile', ''))
    if outcome in ('worktree-true', 'gemini-worktree-true'):
        env.update(DELEGATE_WORKTREE='true', DELEGATE_WORKTREE_BASE='origin/master')
        route.update(worktree=True, worktree_base='origin/master')
    if outcome in ('worktree-false', 'gemini-worktree-false'):
        env['DELEGATE_WORKTREE'] = 'false'
        route['worktree'] = False
    if outcome == 'worktree-invalid':
        env['DELEGATE_WORKTREE'] = 'maybe'
    if outcome in ('antigravity', 'fixed-effort', 'gemini-worktree-true', 'gemini-worktree-false'):
        env.pop('DELEGATE_HARNESS')
        env.update(DELEGATE_PROVIDER='gemini', DELEGATE_RESOURCES='src,tests')
        route.pop('harness', None)
        route['resources'] = 'src,tests'
    if outcome == 'antigravity':
        env['DELEGATE_EFFORT'] = 'high'
        route['effort'] = 'high'
    script = re.search(r'```bash\n(.*?)\n```', native_section(), re.S)[1]
    result = subprocess.run(['/bin/bash', '-c', script], env=env, cwd=tmp_path,
                            capture_output=True, text=True, timeout=10)
    missing_errors = {'role-missing': 'initial role required',
                      'ego-missing': 'Choose an ego lite sign-in mode or profile',
                      'worktree-invalid': 'DELEGATE_WORKTREE must be true or false'}
    if outcome in missing_errors:
        assert result.returncode != 0
        assert missing_errors[outcome] in result.stderr
        assert not record.exists()
        assert not list(requests.iterdir())
        return
    assert record.exists(), result.stderr
    events = [json.loads(line) for line in record.read_text().splitlines()]
    post = events[0]
    assert post['mode'] == 0o600
    tools = {'browser_mode': 'temporary', 'screen': {'access': 'read', 'server': 'orrery-screen'}} \
        if outcome == 'dynamic' else {'browser_mode': 'off', 'screen_off': True}
    if outcome in ('antigravity', 'fixed-effort', 'gemini-worktree-true', 'gemini-worktree-false'):
        del tools['browser_mode']
    if outcome == 'personal':
        tools.update(browser_mode='personal', personal_browser='brave')
    if outcome in ego_options:
        tools.update(browser_mode='ego', **ego_options[outcome])
    assert post['payload'] == {'provider': env['DELEGATE_PROVIDER'],
                               'model': env['DELEGATE_MODEL'], 'parent': env['AGENT_NAME'],
                               'dir': env.get('DELEGATE_DIR', str(tmp_path.resolve())), 'task': content, 'async': True,
                               'role': 'review-auth', 'tools': tools, **route}
    assert 'http://127.0.0.1:12345/api/spawn' in post['args']
    assert not list(requests.iterdir())
    assert not (tmp_path / 'forbidden').exists()
    if outcome not in ('refused', 'transport'):
        assert result.returncode == 0, result.stderr
        assert [event['kind'] for event in events] == ['post', 'status']
        assert 'name=BrightCurie' in events[1]['args']
        assert events[1]['args'][-1] == 'http://127.0.0.1:12345/api/spawn-status'
    else:
        assert result.returncode != 0
        assert len(events) == 1  # No automatic replacement POST or false status lookup.


def test_task_template_omits_project_key_and_keeps_project_scope_note():
    skill = SKILL.read_text()
    section = skill.split('## 2. Prepare The Child Task', 1)[1].split(START, 1)[0]
    template = re.search(r'```markdown\n(.*?)\n```', section, re.S)[1]
    assert 'project_key' not in template
    assert 'PROJECT_KEY' not in template
    after_template = section.split('```', 2)[2]
    assert 'only in project scope' in after_template
    assert '$PROJECT_KEY' in after_template
    assert '$AGENTSTACK_PROJECT_KEY' in after_template
    assert 'In instance scope, omit it' in after_template
