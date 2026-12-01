import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {apply} from '../integrations/dsh/orrery_tools.mjs';

function fixture() {
  const handlers = new Map();
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-effort-'));
  apply({on: (name, fn) => handlers.set(name, fn)},
        {hooks_dir: root, cwd: root, state_dir: root, env: {}});
  return {root, request: handlers.get('agent/request'), stream: handlers.get('llm/stream'),
          clean: () => fs.rmSync(root, {recursive: true, force: true})};
}

const frozenSeed = (value) => Object.freeze({provider: 'p', model: 'm',
  ...(value === undefined ? {} : {reasoningEffort: value})});

test('agent/request returns a new config; the frozen seed is never rewritten', async () => {
  const f = fixture();
  try {
    fs.writeFileSync(path.join(f.root, 'effort.json'), JSON.stringify({value: 'high', revision: 2}));
    const seed = frozenSeed('low');
    const answer = await f.request({}, () => Promise.resolve(seed));
    assert.notEqual(answer, seed);
    assert.equal(answer.reasoningEffort, 'high');
    assert.equal(seed.reasoningEffort, 'low');
    assert.equal(answer.provider, 'p');
    assert.equal(fs.existsSync(path.join(f.root, 'effort-capability.json')), true);
  } finally { f.clean(); }
});

test('a null value removes the override and keeps the rest of the config', async () => {
  const f = fixture();
  try {
    fs.writeFileSync(path.join(f.root, 'effort.json'), JSON.stringify({value: null, revision: 3}));
    const answer = await f.request({}, () => Promise.resolve(frozenSeed('high')));
    assert.equal(Object.hasOwn(answer, 'reasoningEffort'), false);
    assert.equal(answer.model, 'm');
  } finally { f.clean(); }
});

test('a missing or malformed file leaves the seed untouched', async () => {
  const f = fixture();
  try {
    const seed = frozenSeed('medium');
    assert.equal(await f.request({}, () => Promise.resolve(seed)), seed);
    fs.writeFileSync(path.join(f.root, 'effort.json'), JSON.stringify({value: 'HACK', revision: 1}));
    assert.equal(await f.request({}, () => Promise.resolve(seed)), seed);
    assert.equal(fs.existsSync(path.join(f.root, 'effort-applied.json')), false);
  } finally { f.clean(); }
});

test('llm/stream only records the value the frozen request actually carries', async () => {
  const f = fixture();
  try {
    fs.writeFileSync(path.join(f.root, 'effort.json'), JSON.stringify({value: 'high', revision: 4}));
    const request = Object.freeze({reasoningEffort: 'high'});
    assert.equal(await f.stream(request, () => 'NATIVE'), 'NATIVE');
    const applied = JSON.parse(fs.readFileSync(path.join(f.root, 'effort-applied.json'), 'utf8'));
    assert.equal(applied.value, 'high');
    assert.equal(applied.revision, 4);

    fs.writeFileSync(path.join(f.root, 'effort.json'), JSON.stringify({value: 'max', revision: 5}));
    const stale = Object.freeze({reasoningEffort: 'high'});
    await f.stream(stale, () => 'NATIVE');
    assert.equal(JSON.parse(fs.readFileSync(path.join(f.root, 'effort-applied.json'))).revision, 4);
  } finally { f.clean(); }
});
