// Normal native tools call the same ORRERY hooks as Claude/Codex.
// Mistaken credential reads or unreserved edits can leak keys or overwrite work;
// the common hooks own those decisions, without a second policy implementation.
import {execFile} from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

export const name = 'orrery-tools';
export const inject = ['tools', 'workingDirectory', 'systemPrompt'];

// All callbacks for one native CLI launch share this latch. It prevents a
// contender's failed marker write from being forgotten by the lock owner.
// The owner leaves its on-disk lock behind, so failure survives process exit.
const failedHistoryLaunches = new Set();

export async function saveHistoryBinding(agent, config, persistence) {
  const env = {...process.env, ...config.env};
  const launch = config.history_binding;
  if (!launch || agent?.session?.header?.parentSession) return;
  const id = agent?.session?.id;
  if (typeof id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,255}$/.test(id)
      || agent.session.header?.id !== id) return;
  const receipt = path.join(config.state_dir, 'dsh-history.json');
  const lock = path.join(config.state_dir, 'dsh-history-' + launch.launch_id + '.lock');
  const conflict = path.join(config.state_dir, 'dsh-history-' + launch.launch_id + '.conflict');
  const observed = path.join(config.state_dir, 'dsh-history-' + launch.launch_id + '.root.json');
  const index = path.join(path.dirname(path.dirname(path.dirname(config.state_dir))), 'dsh-history', launch.agent_name + '.json');
  const currentLaunch = () => JSON.stringify(JSON.parse(fs.readFileSync(index, 'utf8'))) === JSON.stringify(launch);
  let temporary;
  let locked = false;
  let observationRecorded = false;
  const markConflict = () => {
    // Publish failure in memory before attempting I/O: the callback that owns
    // the lock may be awaiting flush and must also stop publication/cleanup.
    failedHistoryLaunches.add(lock);
    fs.writeFileSync(conflict, '', {mode: 0o600});
  };
  try {
    if (failedHistoryLaunches.has(lock) || !currentLaunch()) return; // Old nonces cannot poison new ones.
    try {
      fs.closeSync(fs.openSync(lock, 'wx', 0o600));
      locked = true;
    } catch (error) {
      if (error.code === 'EEXIST') markConflict();
      return;
    }
    if (!currentLaunch() || fs.existsSync(conflict)) return;
    let previous, first;
    try { previous = JSON.parse(fs.readFileSync(receipt, 'utf8')); }
    catch (error) { if (error.code !== 'ENOENT') {markConflict();return;} }
    if (previous?.launch_id === launch.launch_id && (previous.conflicted || previous.session_id !== id)) {
      markConflict();return;
    }
    try { first = JSON.parse(fs.readFileSync(observed, 'utf8')); }
    catch (error) { if (error.code !== 'ENOENT') {markConflict();return;} }
    if (first && (first.launch_id !== launch.launch_id || first.session_id !== id)) {
      markConflict();return;
    }
    if (!first) fs.writeFileSync(observed, JSON.stringify({launch_id:launch.launch_id,session_id:id})+'\n',
      {mode:0o600,flag:'wx'});
    observationRecorded = true;
    // Once issued, keep the descriptor identity and timestamp fixed. Retrying
    // must never rebind a replaced artifact. Different roots still conflict
    // above, even when the original root already has its receipt.
    if (previous?.launch_id === launch.launch_id) return;
    // Root identity is now recorded independently of locator/flush/receipt I/O.
    // locate() is the native JSONL backend's exact address, not a cwd scan.
    if (typeof persistence?.locate !== 'function' || typeof persistence?.flush !== 'function') return;
    const location = persistence.locate(agent.session.header);
    if (location?.kind !== 'jsonl' || !path.isAbsolute(location.path)) return;
    await persistence.flush(); // The native owner may still defer publication until activity.
    const info = fs.lstatSync(location.path);
    if (!info.isFile() || info.size === 0) return;
    if (!currentLaunch() || failedHistoryLaunches.has(lock) || fs.existsSync(conflict)) return;
    const claim = {...launch, session_id: id, transcript_path: location.path,
      device: info.dev, inode: info.ino, conflicted: false,
      created_at: new Date().toISOString()};
    temporary = receipt + '.' + process.pid + '.tmp';
    fs.writeFileSync(temporary, JSON.stringify(claim) + '\n', {mode: 0o600});
    fs.renameSync(temporary, receipt);
  } catch {
    // Optional legacy display proof cannot prevent native execution.
  } finally {
    if (temporary) { try { fs.unlinkSync(temporary); } catch { /* Renamed or absent. */ } }
    // An unrecorded observation cannot be treated as no observation. In both
    // failure cases retain the durable lock until a new formal launch nonce.
    if (locked && !observationRecorded) failedHistoryLaunches.add(lock);
    if (locked && observationRecorded && !failedHistoryLaunches.has(lock)) {
      try { fs.unlinkSync(lock); } catch { /* Remain unbound if cleanup fails. */ }
    }
  }
}

export function payloadFor(exec, config) {
  const names = {bash: 'Bash', pwsh: 'Bash', read: 'Read', read_file: 'Read',
    write: 'Write', write_file: 'Write', edit: 'Edit'};
  return {session_id: exec.agent?.session?.id ?? '',
    cwd: exec.agent?.options?.cwd ?? config.cwd,
    tool_name: names[exec.name] ?? exec.name, tool_input: exec.arguments ?? {}};
}

export function callHook(file, payload, env = process.env) {
  return new Promise(resolve => {
    const child = execFile(file, [], {env, cwd: payload.cwd, maxBuffer: 1024 * 1024}, (error, stdout, stderr) => {
      // A normal warn-open outage must remain visible, without exposing the
      // hook's private diagnostics. Only its public success schema is shown.
      if (!error) {
        let warning;
        try { warning = JSON.parse(stdout); } catch { /* Non-JSON output is private. */ }
        if (warning && !Array.isArray(warning) && typeof warning === 'object' &&
            typeof warning.systemMessage === 'string' && warning.systemMessage)
          process.stderr.write(warning.systemMessage + '\n');
      }
      let reason = 'ORRERY hook denied: ' + path.basename(file);
      if (error?.code === 2 && !error.killed && !error.signal) {
        // Match Hermes thin_guard._denial_reason and Claude's public schema.
        // execFile decodes UTF-8 with replacement, as the Hermes adapter does.
        let publicOutput;
        try { publicOutput = JSON.parse(stdout); } catch { /* Arbitrary stdout is private. */ }
        let detail = publicOutput && !Array.isArray(publicOutput) ? publicOutput.reason : undefined;
        if (typeof detail !== 'string' || !detail.trim())
          detail = publicOutput?.hookSpecificOutput?.permissionDecisionReason;
        if (typeof detail !== 'string' || !detail.trim()) detail = stderr || '';
        detail = detail.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, '');
        if (!/^\s*(?:Traceback \(|File ".*", line \d+|\w*(?:Error|Exception):)|: line \d+:/m.test(detail)) {
          detail = detail.trim();
          detail = Array.from(detail).filter(c => !/[\p{C}\p{Z}]/u.test(c) || ' \n\t'.includes(c)).slice(0, 2000).join('');
          if (detail) reason += '\n' + detail;
        }
      }
      resolve(error ? {ok: false, reason} : {ok: true});
    });
    child.stdin.on('error', () => {});
    child.stdin.end(JSON.stringify(payload));
  });
}

export async function saveSession(agent, config, runHook = callHook) {
  const id = agent?.session?.id;
  if (typeof id !== 'string' || !id || agent.session.header?.parentSession) return;
  try {
    fs.writeFileSync(path.join(config.state_dir, 'native-session.json'), JSON.stringify({
      harness: 'dsh', native_session_id: id, created_at: new Date().toISOString(),
    }) + '\n', {mode: 0o600});
    if (process.env.AGENTSTACK_NATIVE_FULL_ACCESS === config.state_dir) {
      fs.writeFileSync(path.join(config.state_dir, 'full-access.sid'), id, {flag: 'wx', mode: 0o600});
    }
  } catch (error) {
    return; // Legacy native resume metadata remains optional.
  }
}

function decodeObserver(stateDir) {
  const evidenceFile = path.join(stateDir, 'decode.json');
  const totalsFile = path.join(stateDir, 'decode-totals.json');
  const windowSeconds = 2, writeInterval = 500, minSpan = 0.2, defaultRatio = 1 / 3.5;
  const minRatio = 0.1, maxRatio = 1;
  let sessionId, timer, lastFinal;
  let live = false;
  let epoch = 0, chain = Promise.resolve();
  let totals = {tokens: 0, seconds: 0, ratio: defaultRatio};
  const positive = value => Number.isFinite(value) && value > 0;
  const clampRatio = value => Math.min(maxRatio, Math.max(minRatio, value));

  async function write(file, data) {
    const temporary = file + '.' + process.pid + '.tmp';
    try {
      await fs.promises.writeFile(temporary, JSON.stringify(data), {mode: 0o600, flag: 'wx'});
      await fs.promises.rename(temporary, file);
    }
    finally { await fs.promises.rm(temporary, {force: true}); }
  }
  function publish(stream, data, saved) {
    chain = chain.then(async () => {
      if (stream !== epoch) return;
      if (data) await write(evidenceFile, data);
      else await fs.promises.rm(evidenceFile, {force: true});
      if (saved) await write(totalsFile, saved);
    }).catch(() => {});
    return chain;
  }
  function clearPending() {
    clearTimeout(timer);
    timer = undefined;
  }
  function setSession(agent) {
    const id = agent?.session?.id;
    if (typeof id !== 'string' || !id || agent.session.header?.parentSession || id === sessionId)
      return;
    const first = sessionId === undefined;
    sessionId = id;
    lastFinal = undefined;
    live = false;
    clearPending();
    epoch++;
    totals = {tokens: 0, seconds: 0, ratio: defaultRatio};
    if (!first) {
      publish(epoch);
      return;
    }
    try {
      const saved = JSON.parse(fs.readFileSync(totalsFile, 'utf8'));
      if (saved?.session_id === id && positive(saved.tokens) && positive(saved.seconds)
          && positive(saved.ratio))
        totals = {tokens: saved.tokens, seconds: saved.seconds, ratio: clampRatio(saved.ratio)};
    } catch {}
  }

  const textOf = value => typeof value === 'string' ? value : '';
  const serializedLength = value => {
    if (typeof value === 'string') return value.length;
    if (value === undefined || value === null) return 0;
    try {
      const text = JSON.stringify(value);
      return typeof text === 'string' ? text.length : 0;
    } catch {
      return 0;
    }
  };
  // The SDK uses `id` on tool deltas and blocks. Older final calls may use `toolCallId`.
  const toolKey = chunk => {
    const key = chunk?.toolCallId ?? chunk?.id ?? chunk?.tool_call_id;
    return key === undefined ? undefined : String(key);
  };

  function observe(options, source) {
    // The SDK tags compaction and title calls separately. The empty tools
    // form is also used for auxiliary requests in the supported dsh build.
    if (!sessionId || options?.sessionId !== sessionId || options.purpose
        || (Array.isArray(options.tools) && options.tools.length === 0))
      return source;
    clearPending();
    const id = sessionId, stream = ++epoch;
    if (live) {
      live = false;
      publish(stream, lastFinal);
    }
    return (async function* () {
      const marks = [];
      const streamedCalls = new Set();
      let start, last, lastWrite = -Infinity, chars = 0, output, engine;
      let toolDeltaSeen = false;
      let complete = false, failed = false;
      // Every model-output delta advances the same span: text, reasoning and
      // streamed tool arguments all consume decode time and output tokens.
      const extend = (length, now) => {
        if (!(length > 0)) return false;
        start ??= now;
        last = now;
        chars += length;
        marks.push({at: now, chars: length});
        while (marks.length && now - marks[0].at > windowSeconds) marks.shift();
        return true;
      };
      const ready = at => marks.length > 1 && start !== undefined && at - start >= minSpan;
      const estimate = at => {
        const span = Math.max(minSpan, at - marks[0].at);
        const windowChars = marks.reduce((sum, mark) => sum + mark.chars, 0);
        return {session_id: id, tps: engine ?? windowChars * totals.ratio / span,
                avg_tps: totals.seconds ? totals.tokens / totals.seconds : null,
                at: Date.now() / 1000, active: true,
                source: engine === undefined ? 'stream' : 'engine', estimated: engine === undefined};
      };
      const flush = at => {
        if (stream !== epoch || !ready(at)) return;
        lastWrite = at;
        live = true;
        publish(stream, estimate(at));
      };
      // Leading edge when window and interval are both ready; otherwise keep
      // the earliest trailing flush for the rest of the interval.
      const plan = at => {
        if (stream !== epoch) return;
        const edge = writeInterval / 1000;
        if (ready(at) && at - lastWrite >= edge) {
          clearTimeout(timer);
          timer = undefined;
          flush(at);
          return;
        }
        if (timer) return;
        const wait = ready(at) ? Math.max(0, edge - (at - lastWrite))
          : Math.max(0, minSpan - (at - start));
        timer = setTimeout(() => {
          timer = undefined;
          if (stream !== epoch) return;
          const when = performance.now() / 1000;
          if (ready(when)) flush(when);
        }, wait * 1000);
      };
      try {
        for await (const chunk of source) {
          const now = performance.now() / 1000;
          if (positive(chunk?.timings?.predicted_per_second))
            engine = chunk.timings.predicted_per_second;
          const type = chunk?.type;
          if (type === 'text-delta' || type === 'reasoning-delta') {
            const text = textOf(chunk.text) || textOf(chunk.delta);
            if (extend(text.length, now)) plan(now);
          } else if (type === 'tool-input-delta' || type === 'tool-call-delta') {
            const text = [chunk.argumentsDelta, chunk.delta, chunk.argsTextDelta, chunk.text, chunk.input]
              .map(textOf).find(Boolean) ?? '';
            if (extend(text.length, now)) {
              const key = toolKey(chunk);
              if (key !== undefined) streamedCalls.add(key);
              toolDeltaSeen = true;
              plan(now);
            }
          } else if (type === 'tool-call' || (type === 'block-end' && chunk.block?.type === 'tool-call')) {
            const call = type === 'block-end' ? chunk.block : chunk;
            const key = toolKey(call);
            // A completed block repeats streamed arguments and supplies the
            // full arguments when no argument text was streamed.
            if (!(key !== undefined ? streamedCalls.has(key) : toolDeltaSeen)) {
              const length = serializedLength(call.arguments ?? call.input ?? call.args);
              if (extend(length, now)) plan(now);
            }
          }
          if (chunk?.type === 'usage' && Number.isSafeInteger(chunk.usage?.outputTokens)
              && chunk.usage.outputTokens > 0)
            output = chunk.usage.outputTokens;
          if (chunk?.type === 'error' || chunk?.type === 'abort'
              || (chunk?.type === 'finish'
                  && ['error', 'abort', 'aborted', 'cancelled'].includes(chunk.reason?.kind)))
            failed = true;
          yield chunk;
        }
        complete = !failed;
      } finally {
        if (stream === epoch) {
          clearPending();
          if (complete && start !== undefined) {
            const seconds = Math.max(0.2, last - start);
            if (output !== undefined) {
              totals.tokens += output;
              totals.seconds += seconds;
              if (chars >= 20 && output > 0) totals.ratio = clampRatio(output / chars);
            }
            lastFinal = {session_id: id, tps: engine ?? (output ?? chars * totals.ratio) / seconds,
                         avg_tps: totals.seconds ? totals.tokens / totals.seconds : null,
                         at: Date.now() / 1000, active: false,
                         source: engine === undefined ? 'stream' : 'engine',
                         estimated: engine === undefined && output === undefined,
                         tokens: output ?? null, seconds};
            const saved = output === undefined ? undefined : {session_id: id, ...totals};
            await publish(stream, lastFinal, saved);
          } else if (live) {
            await publish(stream, lastFinal);
          }
          if (stream === epoch) live = false;
        }
      }
    })();
  }
  return {setSession, observe};
}

function autoReviewPolicy(ctx, exec) {
  const permissions = ctx.get('permissionPresets');
  const sandboxPolicy = ctx.get('sandboxPolicy');
  const approval = ctx.get('approval');
  if (!permissions?.names.includes('auto') || !sandboxPolicy || !approval) {
    return {reason: 'The configured dsh approval mode is unavailable'};
  }
  const session = exec.agent?.session;
  const sandbox = sandboxPolicy.resolve({session}).mode;
  const policy = session ? approval.effectivePolicy(session) : (approval.config.policy ?? 'ask');
  if (!['read-only', 'workspace-write', 'danger-full-access'].includes(sandbox)
      || !['ask', 'never'].includes(policy)) {
    return {reason: 'The effective dsh sandbox or approval policy is unavailable'};
  }
  // Auto uses the wide sandbox only while the native reviewer owns the preset.
  if (sandbox === 'danger-full-access' && (!session || permissions.current(session) !== 'auto')) {
    return {reason: 'Select Workspace or Auto review to continue'};
  }
  return {session, sandbox, policy};
}

export function apply(ctx, config, runHook = callHook) {
  // Keep the same user role as workspace instructions, outside their byte
  // budget. dsh restores required context on resume and after compaction.
  if (config.instructions) ctx.systemPrompt.context({
    name: 'orrery:instructions', order: 0, required: true,
    interpolate: false, text: config.instructions,
  });
  const env = {...process.env, ...config.env};
  const hook = name => path.join(config.hooks_dir, name);
  const approvalMode = config.dsh_approval_mode;
  const autoReview = approvalMode === 'auto-review';
  const authorizedPolicy = new WeakMap();
  let permissions;
  if (approvalMode) {
    const initialized = new WeakSet();
    ctx.inject(['permissionPresets'], inner => {
      permissions = inner.permissionPresets;
      inner.on('agent/created', ({agent: {session}}) => {
        if (session.header?.parentSession || initialized.has(session)) return;
        // Native resume folds existing permission events before agent creation.
        // Auto can resume with its reviewer, but can only be selected in-session.
        if (approvalMode !== 'auto-review') {
          permissions.set(session, approvalMode);
        } else if (permissions.current(session) !== 'auto') {
          permissions.set(session, 'workspace-write');
        }
        initialized.add(session);
      });
    });
  }
  // One small file per child holds the effort the next request should use.
  // The agent loop builds the request config in the `agent/request` waterfall
  // and deep-freezes it right after; `llm/stream` only ever sees that frozen
  // object. So the override is applied here, before prepareCall(), and the
  // stream listener only records what was actually sent.
  const effortFile = config.state_dir ? path.join(config.state_dir, 'effort.json') : null;
  const appliedFile = config.state_dir ? path.join(config.state_dir, 'effort-applied.json') : null;
  let effortSeen = {mtimeMs: -1, value: undefined, revision: 0};
  const currentEffort = () => {
    if (!effortFile) return undefined;
    try {
      const stat = fs.statSync(effortFile);
      if (stat.mtimeMs !== effortSeen.mtimeMs) {
        const data = JSON.parse(fs.readFileSync(effortFile, 'utf8'));
        const value = data?.value;
        const valid = value === null || (typeof value === 'string'
          && /^[a-z][a-z0-9_-]{0,31}$/.test(value));
        effortSeen = {mtimeMs: stat.mtimeMs, value: valid ? value : undefined,
                      revision: Number.isInteger(data?.revision) ? data.revision : 0};
      }
      return effortSeen.value;
    } catch {
      return undefined;
    }
  };
  if (config.state_dir) {
    try {
      fs.writeFileSync(path.join(config.state_dir, 'effort-capability.json'),
                       JSON.stringify({version: 1}), {mode: 0o600});
    } catch {
      // A child without a marker stays read-only in the dashboard.
    }
  }
  ctx.on('agent/request', (payload, next) => {
    const value = currentEffort();
    if (value === undefined) return next();
    return Promise.resolve(next()).then(config => {
      if (!config || typeof config !== 'object') return config;
      const answer = {...config};
      if (value === null) delete answer.reasoningEffort;
      else answer.reasoningEffort = value;
      return answer;
    });
  });
  // dsh resumes on the model its own log records, whatever the launch selects.
  // After a model switch, replace that recorded model until one request has
  // carried the new one. From then on the log itself records it, so a later
  // resume is left alone. Within this launch the recorded model stays replaced:
  // /model in the terminal can pick any other model, but not that one.
  const switched = config.model_switch;
  const switchedFile = switched && config.state_dir ? path.join(config.state_dir, 'model-switch-applied.json') : null;
  let supersededModel, switchApplied = !switchedFile;
  if (switchedFile) {
    try { switchApplied = JSON.parse(fs.readFileSync(switchedFile, 'utf8'))?.id === switched.id; }
    catch { /* Not applied yet. */ }
    if (!switchApplied) {
      ctx.on('agent/created', ({agent}) => {
        const recorded = agent.options?.model;
        if (!agent.session?.header?.parentSession && recorded && recorded !== switched.model)
          supersededModel = recorded;
      });
      ctx.on('agent/request', (payload, next) => Promise.resolve(next()).then(answer =>
        supersededModel && answer?.model === supersededModel ? {...answer, model: switched.model} : answer));
    }
  }
  const decode = config.state_dir ? decodeObserver(config.state_dir) : null;
  ctx.on('llm/stream', (options, next) => {
    if (!switchApplied && options?.model === switched.model) {
      try {
        fs.writeFileSync(switchedFile, JSON.stringify(switched), {mode: 0o600});
        switchApplied = true;
      } catch { /* Try again with the next request. */ }
    }
    // Read-only evidence: the frozen request is what prepareCall() accepted.
    const value = currentEffort();
    const matches = value === null ? !(options && 'reasoningEffort' in options)
      : value !== undefined && options && options.reasoningEffort === value;
    if (matches && appliedFile) {
      const target = appliedFile;
      const temporary = target + '.tmp';
      try {
        fs.writeFileSync(temporary, JSON.stringify({value, at: Date.now() / 1000,
          revision: effortSeen.revision}), {mode: 0o600});
        fs.renameSync(temporary, target);
      } catch {}
    }
    const source = next();
    return decode ? decode.observe(options, source) : source;
  });
  ctx.on('agent/created', ({agent}) => {
    decode?.setSession(agent);
    return saveSession(agent, config, runHook);
  });
  if (config.history_binding) {
    // Native creation listeners are serial. Observe every root even while the
    // optional persistence service is absent; its injected listener publishes
    // only after the same observation and a successful materialization.
    // The TUI defers its writer's first flush until real activity. Creation
    // can therefore observe the root before there is any physical artifact.
    // Check again at durability checkpoints and turn completion. Include the
    // independent observer in this queue: the projection cache checkpoints on
    // session/created before agent/created, without awaiting the first flush.
    // Different Sessions retain the normal launch-lock conflict behavior.
    const pending = new WeakMap();
    const retry = (session, persistence) => {
      const next = (pending.get(session) ?? Promise.resolve()).then(() =>
        saveHistoryBinding({session}, config, persistence));
      pending.set(session, next);
      return next;
    };
    ctx.on('agent/created', ({agent}) => retry(agent.session));
    ctx.inject(['sessionPersistence'], inner => {
      inner.on('agent/created', ({agent}) => retry(agent.session, inner.sessionPersistence));
      inner.on('session/flush', session => retry(session, inner.sessionPersistence));
      inner.on('session/event', (session, event) => {
        if (event.type === 'turn/end') return retry(session, inner.sessionPersistence);
      });
    });
  }
  ctx.on('tools/pre-execute', async (exec, next) => {
    if (autoReview) {
      const policy = autoReviewPolicy(ctx, exec);
      if (policy.reason) return {kind: 'deny', reason: policy.reason};
      authorizedPolicy.set(exec, policy);
    } else if (approvalMode && !permissions) {
      return {kind: 'deny', reason: 'The configured dsh approval mode is unavailable'};
    }
    const payload = payloadFor(exec, config);
    if (exec.agent) payload.cwd = await ctx.workingDirectory.ensure(exec.agent, exec.signal);
    if (payload.tool_name === 'Bash' && typeof payload.tool_input.workdir === 'string')
      payload.cwd = path.resolve(payload.cwd, payload.tool_input.workdir);
    const hooks = ['deny-llm-key-read.py'];
    if (['Bash', 'Write', 'Edit'].includes(payload.tool_name)) hooks.push('check-agent-registered.sh');
    if (['Write', 'Edit'].includes(payload.tool_name)) hooks.push('check-file-reservation.sh');
    for (const file of hooks) {
      const result = await runHook(hook(file), payload, env);
      if (!result.ok) return {kind: 'deny', reason: result.reason};
    }
    return next();
  });
  if (autoReview) {
    // dsh calls this after pre-execute, approval prompts and scheduler waits.
    // Append after the bundled checkpoint and timeout listeners.
    ctx.on('tools/execute', (exec, next) => {
      const current = autoReviewPolicy(ctx, exec);
      if (current.reason) throw new Error(current.reason);
      const before = authorizedPolicy.get(exec);
      if (!before || before.session !== current.session || before.sandbox !== current.sandbox
          || before.policy !== current.policy) {
        throw new Error('The dsh sandbox or approval policy changed. Retry the tool call.');
      }
      return next();
    });
  }
  ctx.on('tools/result', async (exec, result) => {
    const payload = payloadFor(exec, config);
    if (exec.agent) payload.cwd = await ctx.workingDirectory.ensure(exec.agent, exec.signal);
    if (!result.isError && ['Write', 'Edit'].includes(payload.tool_name)) {
      // No tool content is needed by the release hook; only success and path.
      await runHook(hook('release-file-reservation.sh'), {...payload, tool_result: {success: true}}, env);
    }
  });
}
