import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {apply} from '../integrations/dsh/orrery_tools.mjs';

function fixture() {
  const handlers = new Map();
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-effort-'));
  apply({on: (name, fn) => handlers.set(name, fn)}, {hooks_dir: root, cwd: root, state_dir: root, env: {}});
  return {root, run: handlers.get('llm/stream'), clean: () => fs.rmSync(root, {recursive: true, force: true})};
}

test('llm/stream applies the next-request effort and records what it sent', async () => {
  const f = fixture();
  try {
    fs.writeFileSync(path.join(f.root, 'effort.json'), JSON.stringify({value: 'high', revision: 2}));
    const options = {reasoningEffort: 'low'};
    const sent = await f.run(options, () => 'NATIVE');
    assert.equal(sent, 'NATIVE');
    assert.equal(options.reasoningEffort, 'high');
    const applied = JSON.parse(fs.readFileSync(path.join(f.root, 'effort-applied.json'), 'utf8'));
    assert.equal(applied.value, 'high');
    assert.equal(applied.revision, 2);
    assert.ok(applied.at > 0);
  } finally { f.clean(); }
});

test('a null value removes the override and falls back to the launch route', async () => {
  const f = fixture();
  try {
    fs.writeFileSync(path.join(f.root, 'effort.json'), JSON.stringify({value: null, revision: 3}));
    const options = {reasoningEffort: 'high'};
    await f.run(options, () => 'NATIVE');
    assert.equal(Object.hasOwn(options, 'reasoningEffort'), false);
    assert.equal(JSON.parse(fs.readFileSync(path.join(f.root, 'effort-applied.json'))).value, null);
  } finally { f.clean(); }
});

test('a missing or malformed file leaves the launch effort alone', async () => {
  const f = fixture();
  try {
    const first = {reasoningEffort: 'medium'};
    await f.run(first, () => 'NATIVE');
    assert.equal(first.reasoningEffort, 'medium');
    fs.writeFileSync(path.join(f.root, 'effort.json'), JSON.stringify({value: 'HACK', revision: 1}));
    const second = {reasoningEffort: 'medium'};
    await f.run(second, () => 'NATIVE');
    assert.equal(second.reasoningEffort, 'medium');
    assert.equal(fs.existsSync(path.join(f.root, 'effort-applied.json')), false);
  } finally { f.clean(); }
});
