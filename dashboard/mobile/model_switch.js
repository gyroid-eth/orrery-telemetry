/* Continue an agent on another model from the phone. The choice waits above the draft and goes with the next message. */
(() => {
  'use strict';
  const company = {claude:'Anthropic', codex:'OpenAI', gemini:'Google', deepseek:'DeepSeek', 'opencode-go':'OpenCode'};
  const loss = {no_approval:'No approval prompts', no_sandbox:'No sandbox'}, reloaded = 'orrery-switch-reloaded';
  const el = (tag, cls, text = '') => Object.assign(document.createElement(tag), {className:cls, textContent:text});
  const clock = since => {
    const seconds = Math.floor((Date.now() - since) / 1000);
    return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
  };
  function sentence({kept, total, family, provider}) {
    const place = family === 'local' ? 'a local model' : company[family] || provider;
    const count = total === null ? `Last ${kept} messages` : kept < total ? `Last ${kept} of ${total} messages`
      : total === 1 ? '1 message' : `All ${total} messages`;
    return kept ? `${count} ${kept === 1 && (total === null || total === 1) ? 'goes' : 'go'} to ${place}` : `Your next message goes to ${place}`;
  }

  // current() is the open agent: {key, name, relay, pane, epoch, asking}. pick() opens the model sheet for it.
  // leave() and landed() tell the open Reader that the agent's pane goes away and that it can look for the next one.
  function create({current, agentOf, request, pick, bubble, restore, refresh, leave, landed}) {
    const switches = new Map(), unsure = new Map();  // unsure: text that may already have arrived.
    let line = null, watch = 0, seconds = 0;
    const redraw = key => { if (current()?.key === key) refresh(); };
    const ready = key => {
      const state = switches.get(key);
      return state?.stage === 'next' && !state.checking && !state.queued ? state : null;
    };
    const doing = (key, ...states) => agentOf(key)?.running === true && states.includes(agentOf(key).act_state);
    const limited = key => agentOf(key)?.usage_limit === true;
    // The open conversation knows of a question before the roster does.
    const asking = key => !limited(key) && (doing(key, 'ask', 'question') || current()?.key === key && current().asking);
    const working = key => doing(key, 'work') || asking(key);
    async function ask(action, extra, target, timeout) {
      const result = await request('session', {epoch:target.epoch, action, ...extra}, new AbortController(), timeout, false, target.relay);
      if (result.ok !== true) throw Object.assign(new Error(result.error || 'This agent cannot switch right now'), {
        seen:result.count_only === true && result.seen,
        unknown:action==='reconfigure' && result.resume_confirmation_pending===true
      });
      return result;
    }
    async function ticket(target) {
      const view = await ask('view', {name:target.name, ...(target.viewIdentity||target.identity)}, target, 15000);  // The Cockpit waits up to 12 s for a slow roster.
      if (!view.ticket) throw new Error('This agent cannot switch from here');
      return view.ticket;
    }
    // Another pane can belong to another agent with the same name, so there the text can only be copied.
    const kept = (state, open) => !!state?.text && !(state.pane && state.pane === open?.pane);
    const readable = error => /unavailable$/.test(error.message) ? 'Could not check this session.' : error.message;

    function paint() {
      const open = current(), key = open?.key, state = switches.get(key), parts = [];
      // Only the shown time of a switch needs a clock. Everything else changes with the roster or the pane.
      if (!line?.isConnected || state?.stage !== 'switching') seconds = clearInterval(seconds);
      else seconds ||= setInterval(paint, 1000);
      if (!line?.isConnected) return;
      const button = (label, title, run) => {
        const node = el('button', 'switch-action', label);
        node.type = 'button'; node.title = title; node.setAttribute('aria-label', title); node.onclick = run;
        return node;
      };
      const copyOnly = kept(state, open);
      if (state?.text && !copyOnly && !state.returned) { state.returned = true; restore(state.text); }
      if (state?.stage === 'switching') {
        parts.push(el('span', 'switch-spin'), el('span', 'switch-say', `Switching to ${state.label}, ${clock(state.since)}`));
      } else if (state?.stage === 'failed') {
        const say = el('span', 'switch-say', state.error);
        if (copyOnly) say.append(el('div', 'switch-kept', state.text));
        parts.push(say, button('×', copyOnly ? 'Discard your message' : 'Dismiss', () => drop(key)));
      } else if (state) {
        const say = el('span', 'switch-say'), after = state.queued || working(key);
        say.append(el('b', '', state.label));
        if (state.checking) say.append(' …');
        else {
          const text = sentence(state);
          say.append(' ' + (after ? 'After this reply, ' + text[0].toLowerCase() + text.slice(1) : text));
          for (const {code, count} of state.changes) {
            say.append(' · ', el('span', loss[code] ? 'switch-warning' : '', loss[code] ? loss[code] : code === 'reservations' ? `Releases ${count} file reservation${count === 1 ? '' : 's'}` : 'Fewer tools'));
          }
        }
        parts.push(el('span', 'switch-next', 'Next'), say, button('↩', 'Keep ' + state.from, () => drop(key)));
      } else if (agentOf(key)?.usage_limit) {
        const open = button('Switch model', 'Switch model', () => pick());
        open.classList.add('switch-choose');
        parts.push(el('span', 'switch-say', 'Usage limit reached'), open);
      }
      const next = parts.map(node => node.outerHTML).join('');
      if (next === line.drawn) return;  // A redraw under a finger would lose the tap.
      line.drawn = next;
      line.hidden = !parts.length;
      line.replaceChildren(...parts);
    }
    function drop(key) {
      const queued = switches.get(key)?.queued;
      switches.delete(key);
      if (queued) restore(queued);
      refresh();
    }
    async function choose({value, label, family}) {
      const target = current(), state = {stage:'next', checking:true, value, label, family, provider:value.provider,
        from:agentOf(target.key)?.model || 'this model'};
      switches.set(target.key, state);
      refresh();
      try {
        Object.assign(state, await ask('switch', {ticket:await ticket(target), value:{...value, check_only:true}}, target, 30000), {checking:false});
      } catch (error) { Object.assign(state, {stage:'failed', error:readable(error)}); }
      if (switches.get(target.key) === state) redraw(target.key);
    }
    // A sleeping phone or a relay can lose the answer. The roster shows the model, never whether the message arrived.
    async function settled(target, state, text) {
      const now = () => agentOf(target.key), end = Date.now() + 240000;
      while (Date.now() < end && !(now()?.running === true && now().model && now().model !== state.from)) await new Promise(done => setTimeout(done, 2000));
      if (!text && [state.value.model, state.label].includes(now()?.model)) return;
      throw Object.assign(new Error('Could not confirm the switch. Check the agent before sending again.'), {unsure:true});
    }
    async function start(target, state, text) {
      const {model, harness} = agentOf(target.key) || {};
      let ok = false;
      Object.assign(state, {stage:'switching', since:Date.now(), queued:'', sending:text});
      leave(target.key);
      const pending = text && current()?.key === target.key ? bubble.begin(text) : null;
      redraw(target.key);
      try {
        // The machine compares seen with what is true now, and closes nothing when they differ.
        const go = async seen => {
          const pass = await ticket(target);
          return ask('switch', {ticket:pass, value:{...state.value, seen, ...(text ? {message:text} : {})}}, target, 240000).catch(error => {
            if (error.unknown || error.name !== 'Error' || error.status >= 500) return settled(target, state, text);
            throw error;
          });
        };
        const done = await go(state.seen).catch(error => { if (error.seen) return go(error.seen); throw error; });  // Only the count grew.
        ok = true;
        if (done?.changes?.some(item => item.code === 'message_unconfirmed')) {
          throw Object.assign(new Error(`Now on ${state.label}, but your message may not have arrived. Check before sending it again.`), {unsure:true});
        }
        switches.delete(target.key);
        bubble.finish(pending, true);
      } catch (error) {
        bubble.finish(pending, false);
        if (error.unsure && text) unsure.set(target.key, text);
        Object.assign(state, {stage:'failed', error:readable(error), text, sending:''});
      }
      landed(target, ok, {...state, from:{model, harness}});
      redraw(target.key);
    }
    // Runs only while a message waits, also for an agent that is not open.
    function tend() {
      const waiting = [...switches].filter(([, state]) => state.queued);
      for (const [key, state] of waiting) {
        const open = current();
        if (agentOf(key) && !working(key)) void start(open?.key === key ? open : state.target, state, state.queued);
      }
      if (!waiting.length) watch = clearInterval(watch);
    }
    // A reload ends the wait. Each message comes back to its own agent, and only the person sends it again.
    window.addEventListener('pagehide', () => {
      const kept = [...switches].map(([key, {queued, sending, text}]) => [key, queued || sending || text, !!sending || unsure.has(key)]).filter(([, text]) => text);
      try { sessionStorage.setItem(reloaded, JSON.stringify(kept)); } catch { /* storage unavailable */ }
    });
    try {
      for (const [key, text, sent] of JSON.parse(sessionStorage.getItem(reloaded) || '[]')) {
        if (sent) unsure.set(key, text);
        switches.set(key, {stage:'failed', text, error:'The page was reloaded before the switch ended. Check the agent before sending this again.'});
      }
      sessionStorage.removeItem(reloaded);
    } catch { /* storage unavailable */ }
    return {
      choose,
      async permissions() {
        const target = current();
        if (!target || target.relay) return {enabled:false,reason:'Only available on this computer'};
        const view = await ask('view', {name:target.name, ...(target.viewIdentity||target.identity),
          ...(agentOf(target.key)?.running===false?{resume:true}:{})}, target, 15000);
        const cap = view.reconfigure_v1;
        if (!cap?.enabled || !view.ticket) return cap;
        return {...cap, async run(value) {
          const now = current();
          if (!now || now.key !== target.key || now.epoch !== target.epoch || now.relay || now.asking
              || switches.has(target.key)) throw new Error('Session changed. Open settings again.');
          const payload = {ticket:view.ticket,value};
          if (value.check_only) return ask('reconfigure',payload,target,30000);
          switches.set(target.key,{stage:'switching',label:value.reconfigure.model||'new settings',since:Date.now()});
          leave(target.key);
          try {
            const result = await ask('reconfigure',payload,target,240000);
            if (result.action !== 'resumed') throw new Error('Check the session before retrying.');
            return result;
          } finally {
            switches.delete(target.key);
            landed(target,false,{});
            redraw(target.key);
          }
        }};
      },
      refresh: () => queueMicrotask(paint),
      line() { line = el('div', 'switch-line'); line.setAttribute('role', 'status'); queueMicrotask(paint); return line; },
      // A message sent during the switch would be lost, so that stays in the draft too.
      holds: () => { const key = current()?.key, stage = switches.get(key)?.stage; return stage === 'switching' || stage === 'next' && !asking(key); },
      busy: () => {
        const open = current(), state = switches.get(open?.key);
        return state?.stage === 'switching' || !!state?.queued || kept(state, open);
      },
      switching: key => switches.get(key)?.stage === 'switching',
      pending: () => [...switches.values()].some(s => ['switching', 'failed'].includes(s?.stage) || !!s?.queued || !!s?.text || !!s?.sending),
      // The same agent has a new pane, so its text can still go back into the draft.
      moved(from, to) { for (const state of switches.values()) if (state.pane && state.pane === from) state.pane = to; },
      // Without a new message it continues where it stopped.
      empty: () => Boolean(ready(current()?.key)) && !working(current().key),
      unsure: text => { const old = unsure.get(current()?.key); return !!old && text.includes(old.trim()); },
      send(text) {
        const target = current(), state = ready(target?.key);
        if (!state) return false;
        unsure.delete(target.key); state.pane = target.pane;
        if (working(target.key)) { Object.assign(state, {queued:text, target}); watch ||= setInterval(tend, 1000); refresh(); }
        else void start(target, state, text);
        return true;
      },
    };
  }
  window.OrreryMobileModelSwitch = Object.freeze({create});
})();
