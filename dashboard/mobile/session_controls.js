(() => {
  'use strict';

  const modes = {
    computer_use: {off:'Off', view:'View', control:'Control'},
    browser_use: {off:'Off', temporary:'Temporary', personal:'My Browser', ego:'ego lite'},
  };
  const labels = {computer_use:'Computer use', browser_use:'Browser use'};
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const button = (label, cls, click) => {
    const element = el('button', cls, label);
    element.type = 'button';
    element.onclick = click;
    return element;
  };
  const glyph = name => {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    const use = document.createElementNS(ns, 'use');
    svg.setAttribute('class', 'mobile-icon');
    svg.setAttribute('aria-hidden', 'true');
    use.setAttribute('href', '#icon-' + name);
    svg.append(use);
    return svg;
  };

  function create(request) {
    const sheet = el('dialog', 'reader-session-sheet');
    sheet.setAttribute('aria-labelledby', 'reader-session-title');
    let trigger, subject, catalog, triggerButton = null;
    let running = false;
    let offered = '';  // An open approval that the last answer offered to decline.
    const again = () => ['working', 'waiting'].includes(catalog.exit_after_turn) ? catalog.exit_after_turn : offered;
    let revision = 0;
    const mask = value => window.OrreryDemo?.mask?.(value) ?? value;
    const call = (target, payload, timeout) =>
      request('session', {epoch:target.epoch, ...payload}, new AbortController(), timeout);
    const close = (force = false) => {
      if (!sheet.open) return false;
      if (!running || force) {
        revision++;
        running = false;
        offered = '';
        sheet.close();
        sheet.replaceChildren();
        if (trigger?.isConnected && !force) trigger.focus({preventScroll:true});
      }
      return true;
    };

    function frame(title, dismissible = true) {
      const heading = el('h2', '', title);
      heading.id = 'reader-session-title';
      heading.tabIndex = -1;
      const top = el('div', 'reader-session-heading');
      top.append(heading);
      if (dismissible) {
        const dismiss = button('', 'reader-session-close', () => close());
        dismiss.setAttribute('aria-label', 'Close session controls');
        dismiss.append(glyph('close'));
        top.append(dismiss);
      }
      const body = el('div', 'reader-session-body');
      sheet.replaceChildren(top, body);
      queueMicrotask(() => { if (heading.isConnected) heading.focus({preventScroll:true}); });
      return body;
    }

    function notice(title, message, action = null) {
      const body = frame(title, !running);
      const messageBox = el('p', 'reader-session-message', mask(message));
      messageBox.setAttribute('role', 'status');
      body.append(messageBox);
      if (action) body.append(button(action.label, 'reader-session-submit', action.run));
    }

    function settings(staged = {}) {
      const body = frame('Session controls');
      const combined = catalog.permission_batch === true;
      const controls = Object.values(catalog.controls);
      const offHelp = window.OrreryMobileProfile.offHelp;
      if (controls.some(setting => setting.value === 'off')) body.append(el('p', 'reader-session-help', offHelp));
      const resumeChoices = controls.filter(setting => setting.action === 'resume').length;
      const resumeWithSettings = combined ? resumeChoices > 0 : catalog.can_resume && resumeChoices === 1;
      const stagePermissions = combined || resumeWithSettings;
      const effect = resumeWithSettings ? 'resume' : catalog.controls.computer_use.action;
      const canRestart = catalog.controls.computer_use.action === 'restart'
        && Object.hasOwn(modes.computer_use, catalog.controls.computer_use.value);
      let submit;
      const reasons = controls.map(setting => setting.reason);
      const sharedReason = reasons[0] && reasons.every(reason => reason === reasons[0]) ? reasons[0] : '';
      for (const [key, options] of Object.entries(modes)) {
        const setting = catalog.controls[key];
        const group = el('section', 'reader-session-setting');
        const heading = el('h3');
        heading.id = 'reader-session-' + key;
        heading.append(glyph(key === 'computer_use' ? 'launch-computer' : 'launch-browser'), labels[key]);
        const current = options[setting.value] || (setting.value === 'on' ? 'On' : 'Unknown');
        const status = el('span', 'reader-session-current', current);
        heading.append(status);
        group.append(heading);
        if (setting.value === null || setting.observation) {
          group.append(el('p', 'reader-session-reason', mask(setting.observation || 'Current permission could not be verified.')));
        }
        if (setting.reason && setting.reason !== sharedReason) {
          group.append(el('p', 'reader-session-reason', mask(setting.reason)));
        } else if (!setting.reason) {
          const choices = el('div', 'reader-session-options');
          choices.setAttribute('role', 'group');
          choices.setAttribute('aria-labelledby', heading.id);
          for (const [value, label] of Object.entries(options)) {
            const action = key === 'browser_use' ? 'browser_mode' : key;
            const choice = button(label, '', () => {
              if (!stagePermissions) {
                if (setting.value !== value) review({action, value, label, setting:key, effect:setting.action});
                return;
              }
              if (setting.value === value || staged[action] === value) delete staged[action];
              else staged[action] = value;
              for (const option of choices.children) {
                option.setAttribute('aria-pressed', String(option.value === (staged[action] ?? setting.value)));
              }
              submit.disabled = !(resumeWithSettings && catalog.can_resume) && !Object.keys(staged).length && !canRestart;
            });
            if (value === 'off') {
              choice.title = labels[key] + ': ' + label + '. ' + offHelp;
              choice.setAttribute('aria-label', choice.title);
            }
            choice.value = value;
            choice.setAttribute('aria-pressed', String((staged[action] ?? setting.value) === value));
            choice.disabled = !setting.options.includes(value);
            choices.append(choice);
          }
          group.append(choices);
          const unavailable = Object.entries(setting.unavailable).filter(([, reason]) => reason);
          if (unavailable.length) {
            const list = el('ul', 'reader-session-reason');
            const reasons = [...new Set(unavailable.map(([, reason]) => mask(reason)))];
            if (reasons.length === 1) {
              list.append(el('li', '', unavailable.map(([value]) => options[value]).join(' / ') + ' · ' + reasons[0]));
            } else {
              for (const [value, reason] of unavailable) list.append(el('li', '', options[value] + ' · ' + mask(reason)));
            }
            group.append(list);
          }
        }
        body.append(group);
      }
      if (sharedReason) body.append(el('p', 'reader-session-reason', mask(sharedReason)));
      if (stagePermissions) {
        const verb = effect === 'restart' ? 'Restart' : 'Resume';
        const name = mask(subject.name);
        const interruption = effect === 'restart' ? ' Any work in progress will be interrupted.' : '';
        const managed = catalog.managed_launch ? ' This session will move to an ORRERY-managed launch.' : '';
        if (!resumeWithSettings) {
          body.append(el('p', 'reader-session-help',
            verb + ' ' + name + ' in the same conversation with the selected permissions.' + interruption + managed));
        }
        submit = button(verb, 'reader-session-submit ' + (resumeWithSettings ? 'reader-session-resume' : 'reader-session-apply-permissions'), () => {
          const entries = Object.entries(staged);
          const [action, value] = entries[0] || (canRestart
            ? ['computer_use', catalog.controls.computer_use.value] : ['resume']);
          const change = entries.length === 2 ? {action:'permissions', value:{...staged}, effect} : {action, value, effect};
          if (resumeWithSettings) {
            const selected = entries.map(([key, mode]) => {
              const setting = key === 'browser_mode' ? 'browser_use' : key;
              return labels[setting] + ' will be set to ' + modes[setting][mode];
            });
            review(change, selected, () => settings(staged));
          } else if (canRestart && !entries.length) {
            review({...change, sameValue:true}, [], () => settings(staged));
          } else {
            apply(change);
          }
        });
        if (resumeWithSettings) submit.prepend(glyph('forward'));
        submit.disabled = !(resumeWithSettings && catalog.can_resume) && !Object.keys(staged).length && !canRestart;
        body.append(submit);
      } else if (controls.some(setting => setting.action === 'restart')) {
        if (canRestart) {
          body.append(button('Restart', 'reader-session-submit', () => review(
            {action:'computer_use', value:catalog.controls.computer_use.value, effect:'restart', sameValue:true},
            [], settings)));
        }
        body.append(el('p', 'reader-session-help', 'Permission changes restart this session.'));
      }
      if (catalog.can_exit) {
        const note = {working:'Closes when the work is done · Exit again to stop now', booked:'Closes when the work is done',
          waiting:'Waiting for your answer. Exit again to decline it and close'}[again() || catalog.exit_after_turn];
        if (note) body.append(el('p', 'reader-session-help', note));
        body.append(button('Exit agent', 'reader-session-exit', () => review({action:'exit', effect:'exit'})));
      }
      if (catalog.can_resume && !resumeWithSettings) {
        const resume = button('Resume', 'reader-session-submit reader-session-resume', () => review({action:'resume', effect:'resume'}));
        resume.prepend(glyph('forward'));
        body.append(resume);
      } else if (catalog.resume_reason) {
        body.append(el('p', 'reader-session-reason', mask(catalog.resume_reason)));
      }
    }

    function review(change, selected = [], back = settings) {
      const {action, setting, label, effect} = change;
      const exit = action === 'exit';
      const resume = action === 'resume';
      const verb = exit ? 'Exit' : effect === 'restart' ? 'Restart' : 'Resume';
      const body = frame(verb + ' ' + mask(subject.name) + '?');
      const text = exit ? {working:'This stops the work now and closes the agent.', waiting:'This declines the request and closes the agent.'}[again()]
          || (catalog.exit_after_turn ? 'The agent closes when its work is done.' : 'This stops the current session.')
        : resume ? 'The same conversation will resume with its saved permissions.'
        : change.sameValue ? 'The same conversation will restart with its current permissions.'
        : selected.length ? selected.join('. ') + '. The same conversation will resume.'
        : labels[setting] + ' will be set to ' + label + '. The same conversation will resume.';
      body.append(el('p', 'reader-session-message', text));
      if (!exit && !resume && catalog.managed_launch) {
        body.append(el('p', 'reader-session-help', 'This session will move to an ORRERY-managed launch.'));
      }
      const actions = el('div', 'reader-session-actions' + (exit || effect === 'resume' ? ' reader-session-exit-review' : ''));
      const cancel = button('Cancel', '', () => back());
      actions.append(cancel,
        button(exit ? 'Confirm Exit' : effect === 'resume' ? 'Confirm Resume' : verb, exit ? 'reader-session-exit' : 'reader-session-submit', () => apply(change)));
      body.append(actions);
      queueMicrotask(() => cancel.focus({preventScroll:true}));
    }

    async function apply(change) {
      if (running || !catalog.ticket) return;
      const displayed = revision;
      const {action, value, effect} = change;
      const target = subject;
      const owner = target.settingsOwner?.();
      const payload = {action, ticket:catalog.ticket};
      if (value !== undefined) payload.value = value;
      if (action === 'exit' && catalog.exit_after_turn) Object.assign(payload, {after_turn:true}, again() && {stop_now:again()});
      catalog = null;
      running = true;
      notice({exit:'Exiting…', restart:'Restarting…', resume:'Resuming…'}[effect],
        'Waiting for Telemetry to confirm the result.');
      let reply;
      try {
        reply = await call(target, payload, 240000);
      } catch (error) {
        reply = {ok:false, error:error.session ? error.message : 'Connection lost before the result arrived. Check the session before trying again.'};
      }
      if (revision !== displayed) return;
      running = false;
      offered = !reply.ok && reply.stop_now || '';
      if (reply.ok) {
        const title = action === 'resume' ? 'Agent resumed' : {exited:'Agent exited', booked:'Exit accepted', restarted:'Permissions updated', resumed:'Permissions updated'}[reply.result];
        const message = action === 'resume' ? 'The same conversation resumed.' : {exited:(reply.interrupted === 'waiting' ? 'Declined the request. ' : '') + 'The roster confirmed that the session stopped.',
          booked:'Closes when the work is done.',
          restarted:'The conversation resumed with the new permissions.',
          resumed:'The conversation resumed with the new permissions.'}[reply.result];
        notice(title, [message, reply.warning].filter(Boolean).join(' '), {label:'Done', run:() => close()});
        if (reply.result !== 'booked') target.refresh?.(effect, change, owner);
      } else {
        notice(reply.stopped ? 'Session stopped' : offered ? 'Waiting for your answer' : 'Action could not be confirmed',
          offered ? 'Exit again to decline it and close.' : reply.error, {label:'Refresh controls', run:load});
      }
    }

    async function load() {
      const displayed = ++revision;
      catalog = null;
      notice('Session controls', 'Checking current permissions…');
      try {
        const {name, identity} = subject;
        const reply = await call(subject, {action:'view', name, ...identity, ...(subject.resume && {resume:true})}, 15000);
        if (displayed !== revision) return;
        if (!reply.ok) throw Error(reply.error);
        catalog = reply;
        settings();
      } catch (error) {
        if (displayed === revision) notice('Session controls', error.message === 'unavailable'
          ? 'Could not verify the session in Telemetry.' : error.message, {label:'Refresh controls', run:load});
      }
    }

    sheet.addEventListener('cancel', event => { event.preventDefault(); close(); });
    sheet.addEventListener('click', event => { if (event.target === sheet) close(); });

    function enhance(box, paint, target) {
      if (!target.epoch) return;
      const entry = button('', 'reader-session-trigger', () => {
        trigger = entry;
        subject = target;
        if (!sheet.isConnected) document.body.append(sheet);
        sheet.showModal();
        load();
      });
      entry.disabled = target.inputBusy;
      entry.setAttribute('aria-haspopup', 'dialog');
      entry.dataset.label = 'Session controls for ' + mask(target.name);
      box.sessionControl = entry; triggerButton = entry;
      delete box.dataset.signature;
      paint(box);
    }

    // The bar's detail card opens the same sheet the trigger opens; nothing
    // about the review/restart path is duplicated there.
    function open() {
      if (!triggerButton?.isConnected || triggerButton.disabled) return false;
      triggerButton.click();
      return true;
    }

    return {enhance, close, open};
  }
  window.OrreryMobileSessionControls = {create};
})();
