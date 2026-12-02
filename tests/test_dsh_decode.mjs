import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';
import {apply} from '../integrations/dsh/orrery_tools.mjs';

function fixture(t) {
  const handlers = new Map();
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-decode-'));
  t.after(() => fs.rmSync(root, {recursive: true, force: true}));
  apply({on: (name, fn) => handlers.set(name, fn)},
        {hooks_dir: root, cwd: root, state_dir: root, env: {}});
  return {
    start: id => handlers.get('agent/created')({agent: {session: {id}}}),
    stream: handlers.get('llm/stream'),
    read: (name = 'decode.json') => JSON.parse(fs.readFileSync(path.join(root, name), 'utf8')),
  };
}

async function* chunks(output, timings) {
  yield {type: 'text-delta', text: 'fixture'};
  yield {type: 'reasoning-delta', text: 'fixture'};
  if (output !== undefined) yield {type: 'usage', usage: {outputTokens: output}};
  yield {type: 'finish', reason: {kind: 'stop'}, timings};
}

async function consume(source) {
  const chunks = [];
  for await (const chunk of source) chunks.push(chunk);
  return chunks;
}

test('records confirmed output and the time-weighted average for the session', async t => {
  const f = fixture(t);
  await f.start('session');
  const payload = await consume(f.stream({sessionId: 'session'}, () => chunks(10)));
  assert.equal(payload.at(-1).type, 'finish');
  const first = f.read();
  assert.equal(first.session_id, 'session');
  assert.equal(first.active, false);
  assert.equal(first.source, 'stream');
  assert.equal(first.estimated, false);
  assert.ok(first.tps > 0 && first.tps < 1000);
  assert.equal(first.avg_tps, first.tps);

  await consume(f.stream({sessionId: 'session'}, () => chunks(20)));
  const second = f.read();
  const totals = f.read('decode-totals.json');
  assert.equal(totals.session_id, 'session');
  assert.equal(totals.tokens, 30);
  assert.equal(totals.seconds, first.seconds + second.seconds);
  assert.equal(second.avg_tps, 30 / totals.seconds);
});

test('records a live estimate and serializes it ahead of final usage', async t => {
  const f = fixture(t);
  await f.start('session');
  let live;
  async function* slow() {
    yield {type: 'text-delta', text: 'fixture'};
    yield {type: 'text-delta', text: 'fixture'};
    const deadline = Date.now() + 4000;
    while (Date.now() < deadline) {
      try { live = f.read(); break; } catch (error) {
        if (error.code !== 'ENOENT') throw error;
      }
      await delay(20);
    }
    yield {type: 'usage', usage: {outputTokens: 20}};
  }
  await consume(f.stream({sessionId: 'session', tools: [{}]}, () => slow()));
  assert.equal(live?.active, true);
  assert.equal(live.estimated, true);
  assert.equal(live.avg_tps, null);
  const final = f.read();
  assert.equal(final.active, false);
  assert.equal(final.estimated, false);
  assert.equal(final.tokens, 20);
});

test('isolates session changes, auxiliary requests and late chunks', async t => {
  const f = fixture(t);
  await f.start('first');
  await consume(f.stream({sessionId: 'first'}, () => chunks(10)));
  const before = f.read();
  for (const options of [{}, {sessionId: 'other'}, {sessionId: 'first', purpose: 'session-title'},
                         {sessionId: 'first', tools: []}]) {
    await consume(f.stream(options, () => chunks(60)));
    assert.deepEqual(f.read(), before);
  }

  const previous = f.stream({sessionId: 'first'}, () => chunks(60));
  await previous.next();
  await f.start('second');
  await consume(f.stream({sessionId: 'second'}, () => chunks(undefined)));
  const next = f.read();
  await consume(previous);
  assert.deepEqual(f.read(), next);
  assert.equal(next.session_id, 'second');
  assert.equal(next.estimated, true);
  assert.equal(next.tokens, null);
  assert.equal(next.avg_tps, null);
  await consume(f.stream({sessionId: 'second'}, () => chunks(7)));
  assert.equal(f.read('decode-totals.json').tokens, 7);
});

test('prefers an engine rate while leaving missing usage out of the average', async t => {
  const f = fixture(t);
  await f.start('session');
  await consume(f.stream({sessionId: 'session'}, () => chunks(undefined, {predicted_per_second: 23})));
  const final = f.read();
  assert.equal(final.source, 'engine');
  assert.equal(final.tps, 23);
  assert.equal(final.estimated, false);
  assert.equal(final.avg_tps, null);
});

test('an aborted stream restores the previous finished measurement', async t => {
  const f = fixture(t);
  await f.start('session');
  await consume(f.stream({sessionId: 'session'}, () => chunks(10)));
  const prior = f.read();
  async function* aborting() {
    yield {type: 'text-delta', text: 'fixture'};
    yield {type: 'text-delta', text: 'fixture'};
    const deadline = Date.now() + 4000;
    while (Date.now() < deadline && !f.read().active) await delay(20);
    assert.equal(f.read().active, true);
    throw new Error('fixture abort');
  }
  await assert.rejects(consume(f.stream({sessionId: 'session'}, () => aborting())), /fixture abort/);
  assert.deepEqual(f.read(), prior);
});

test('an SDK aborted finish preserves the previous measurement and totals', async t => {
  const f = fixture(t);
  await f.start('session');
  await consume(f.stream({sessionId: 'session'}, () => chunks(10)));
  const prior = f.read();
  const totals = f.read('decode-totals.json');
  async function* aborted() {
    yield {type: 'text-delta', index: 0, text: 'partial output'};
    yield {type: 'usage', usage: {inputTokens: 10, outputTokens: 50}};
    yield {type: 'finish', reason: {kind: 'aborted', failure: {code: 'ABORTED', message: 'aborted'}}};
  }
  const payload = await consume(f.stream({sessionId: 'session'}, () => aborted()));
  assert.equal(payload.at(-1).reason.kind, 'aborted');
  assert.deepEqual(f.read(), prior);
  assert.deepEqual(f.read('decode-totals.json'), totals);
});

test('counts streamed tool arguments as output and spans their full decode time', async t => {
  const f = fixture(t);
  await f.start('session');
  let live;
  async function* toolOnly() {
    yield {type: 'tool-input-delta', id: 'call-1', delta: 'a'.repeat(30)};
    await delay(400);
    yield {type: 'tool-input-delta', id: 'call-1', delta: 'b'.repeat(30)};
    const deadline = Date.now() + 2000;
    while (Date.now() < deadline) {
      try { live = f.read(); break; } catch (error) {
        if (error.code !== 'ENOENT') throw error;
      }
      await delay(10);
    }
    yield {type: 'usage', usage: {outputTokens: 60}};
    yield {type: 'finish', reason: {kind: 'stop'}};
  }
  await consume(f.stream({sessionId: 'session'}, () => toolOnly()));
  assert.equal(live?.active, true);
  assert.equal(live.estimated, true);
  const final = f.read();
  assert.equal(final.active, false);
  assert.equal(final.tokens, 60);
  assert.ok(final.seconds >= 0.35, String(final.seconds));
  assert.ok(final.tps > 0 && final.tps < 1000, String(final.tps));
  assert.ok(f.read('decode-totals.json').ratio >= 0.1
    && f.read('decode-totals.json').ratio <= 1);
});

test('a streamed tool call is not counted twice when its final call follows', async t => {
  const f = fixture(t);
  await f.start('session');
  async function* streamedCall() {
    yield {type: 'reasoning-delta', text: 'r'};
    await delay(300);
    yield {type: 'tool-input-delta', id: 'call-2', delta: 'a'.repeat(99)};
    yield {type: 'tool-call', toolCallId: 'call-2', toolName: 'edit',
           input: {path: 'x'.repeat(80)}};
    yield {type: 'usage', usage: {outputTokens: 70}};
    yield {type: 'finish', reason: {kind: 'stop'}};
  }
  await consume(f.stream({sessionId: 'session'}, () => streamedCall()));
  const final = f.read();
  const totals = f.read('decode-totals.json');
  // The span reaches the tool delta, and 1 reasoning char + 99 delta chars are
  // counted once; the final tool-call repeats those args without adding chars.
  assert.ok(final.seconds >= 0.25, String(final.seconds));
  assert.equal(totals.ratio, 0.7);
});

test('counts a final tool call without deltas and advances the decode end', async t => {
  const f = fixture(t);
  await f.start('session');
  const input = {file: 'x'.repeat(60)};
  async function* finalCall() {
    yield {type: 'reasoning-delta', text: 'r'};
    await delay(300);
    yield {type: 'tool-call', toolCallId: 'call-3', toolName: 'edit', input};
    yield {type: 'usage', usage: {outputTokens: 40}};
    yield {type: 'finish', reason: {kind: 'stop'}};
  }
  await consume(f.stream({sessionId: 'session'}, () => finalCall()));
  const final = f.read();
  assert.ok(final.seconds >= 0.25, String(final.seconds));
  const chars = 1 + JSON.stringify(input).length;
  assert.equal(f.read('decode-totals.json').ratio, Math.min(1, 40 / chars));
});

test('counts SDK tool-call argument deltas once across a 300 ms decode span', async t => {
  const f = fixture(t);
  await f.start('session');
  let clock = 0;
  t.mock.method(performance, 'now', () => clock);
  const first = '{"value":"' + 'a'.repeat(40);
  const second = 'b'.repeat(40) + '"}';
  const block = {type: 'tool-call', id: 'call-1', name: 'example', arguments: first + second};
  async function* call() {
    yield {type: 'block-start', index: 0, blockType: 'tool-call'};
    yield {type: 'tool-call-delta', index: 0, id: block.id, name: block.name, argumentsDelta: first};
    clock = 300;
    yield {type: 'tool-call-delta', index: 0, id: block.id, argumentsDelta: second};
    clock = 550;
    yield {type: 'block-end', index: 0, block};
    yield {type: 'usage', usage: {inputTokens: 10, outputTokens: 45}};
    yield {type: 'finish', reason: {kind: 'tool-calls'}};
  }
  await consume(f.stream({sessionId: 'session'}, () => call()));
  const final = f.read();
  assert.equal(final.active, false);
  assert.equal(final.estimated, false);
  assert.equal(final.tokens, 45);
  assert.equal(final.seconds, 0.3);
  assert.equal(final.tps, 150);
  assert.equal(f.read('decode-totals.json').ratio, 45 / block.arguments.length);
});

test('estimates mixed SDK text and tool output including a complete arguments block', async t => {
  const f = fixture(t);
  await f.start('session');
  let clock = 0;
  t.mock.method(performance, 'now', () => clock);
  const content = 'Example output';
  const argumentsText = '{"value":"streamed"}';
  const block = {type: 'tool-call', id: 'call-2', name: 'example', arguments: '{"value":"complete"}'};
  async function* mixed() {
    yield {type: 'text-delta', index: 0, text: content};
    yield {type: 'block-end', index: 0, block: {type: 'text', text: content}};
    clock = 250;
    yield {type: 'tool-call-delta', index: 1, id: 'call-1', name: 'example', argumentsDelta: argumentsText};
    yield {type: 'block-end', index: 1, block: {type: 'tool-call', id: 'call-1', name: 'example',
                                               arguments: argumentsText}};
    yield {type: 'tool-call-delta', index: 2, id: block.id, name: block.name, argumentsDelta: ''};
    clock = 500;
    yield {type: 'block-end', index: 2, block};
    yield {type: 'finish', reason: {kind: 'tool-calls'}};
  }
  await consume(f.stream({sessionId: 'session'}, () => mixed()));
  const final = f.read();
  assert.equal(final.estimated, true);
  assert.equal(final.seconds, 0.5);
  const chars = content.length + argumentsText.length + block.arguments.length;
  assert.equal(final.tps, chars * (1 / 3.5) / final.seconds);
});

test('publishes the leading live write without waiting for a second interval', async t => {
  const f = fixture(t);
  await f.start('session');
  let elapsed;
  async function* paced() {
    yield {type: 'text-delta', text: 'a'};
    await delay(400);
    const before = performance.now();
    yield {type: 'text-delta', text: 'b'};
    while (performance.now() - before < 1500) {
      try {
        f.read();
        elapsed = performance.now() - before;
        break;
      } catch (error) {
        if (error.code !== 'ENOENT') throw error;
      }
      await delay(5);
    }
    yield {type: 'usage', usage: {outputTokens: 20}};
  }
  await consume(f.stream({sessionId: 'session'}, () => paced()));
  assert.ok(elapsed !== undefined && elapsed < 300, String(elapsed));
  assert.equal(f.read().active, false);
});

test('passes a genuine high engine rate through unchanged', async t => {
  const f = fixture(t);
  await f.start('session');
  await consume(f.stream({sessionId: 'session'},
    () => chunks(undefined, {predicted_per_second: 1500})));
  const final = f.read();
  assert.equal(final.source, 'engine');
  assert.equal(final.tps, 1500);
  assert.equal(final.estimated, false);
});
