import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import {apply} from '../integrations/dsh/orrery_tools.mjs';

function load(root, config = {}) {
  const handlers = new Map();
  const ctx = {on: (name, fn) => handlers.set(name, [...(handlers.get(name) || []), fn]),
    effect: () => {}, get: () => undefined, logger: () => ({warn() {}, info() {}})};
  apply(ctx, {state_dir: root, ...config}, async () => ({ok: true}));
  const run = (name, value, last) => {
    const chain = (handlers.get(name) || []).reduceRight((next, fn) => () => fn(value, next), last);
    return chain();
  };
  return {
    created: agent => (handlers.get('agent/created') || []).forEach(fn => fn({agent})),
    // The request dsh builds from the model its log records.
    request: model => run('agent/request', {}, async () => ({model, messages: []})),
    stream: model => run('llm/stream', {model, messages: []}, () => 'stream'),
  };
}
const folder = () => fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-switch-'));
const agent = model => ({options: {model}, session: {id: 'S', header: {}}});
const model_switch = {id: 'one', model: 'new'};

test('a switched session sends the new model, not the recorded one', async () => {
  const root = folder(), f = load(root, {model_switch});
  f.created(agent('old'));
  assert.equal((await f.request('old')).model, 'new');
  assert.equal((await f.request('other')).model, 'other');
  f.stream('new');
  assert.equal(JSON.parse(fs.readFileSync(path.join(root, 'model-switch-applied.json'))).id, 'one');
});

test('a later launch leaves the model to the session log', async () => {
  const root = folder(); load(root, {model_switch}).stream('new');
  const f = load(root, {model_switch});
  f.created(agent('old'));
  assert.equal((await f.request('old')).model, 'old');
});

test('an unused switch is still applied on the next launch', async () => {
  const root = folder(); load(root, {model_switch}).created(agent('old'));
  const f = load(root, {model_switch});
  f.created(agent('old'));
  assert.equal((await f.request('old')).model, 'new');
});

test('an ordinary launch changes nothing', async () => {
  const root = folder(), f = load(root);
  f.created(agent('old'));
  assert.equal((await f.request('old')).model, 'old');
  f.stream('old');
  assert.equal(fs.existsSync(path.join(root, 'model-switch-applied.json')), false);
});
