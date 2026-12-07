/* Four graph tools fold into one goo origin; the buttons keep their handlers. */
(() => {
  'use strict';
  if (location.pathname === '/reader-pane') return;
  const actions = document.querySelector('.graph-toolbar-actions');
  const buttons = actions ? [...actions.querySelectorAll(':scope > button')] : [];
  if (buttons.length < 2) return;
  document.querySelector('.icon-library')?.insertAdjacentHTML('beforeend',
    '<filter id="goo-filter" x="-50%" y="-50%" width="200%" height="200%" color-interpolation-filters="sRGB">' +
    '<feGaussianBlur in="SourceGraphic" stdDeviation="5" result="b"/>' +
    '<feColorMatrix in="b" mode="matrix" values="1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 22 -10" result="g"/>' +
    '<feComposite in="SourceGraphic" in2="g" operator="atop"/></filter>');
  const trigger = document.createElement('button');
  trigger.type = 'button';
  trigger.className = 'icon-button goo-trigger';
  trigger.title = 'Graph tools';
  trigger.setAttribute('aria-label', 'Graph tools');
  trigger.setAttribute('aria-expanded', 'false');
  trigger.setAttribute('aria-controls', 'graph-goo-items');
  trigger.innerHTML = '<svg class="mobile-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 12h.01M12 12h.01M18 12h.01" stroke-width="4.4"/></svg>';

  const blobs = document.createElement('span');
  blobs.className = 'goo-blobs';
  blobs.setAttribute('aria-hidden', 'true');
  for (let index = 0; index < buttons.length; index++) {
    const blob = document.createElement('i');
    blob.dataset.i = index;
    blobs.append(blob);
  }
  const items = document.createElement('div');
  items.className = 'goo-items';
  items.id = 'graph-goo-items';
  items.inert = true;
  for (const button of buttons) {
    button.classList.add('goo-item');
    items.append(button);
  }
  actions.classList.add('goo');
  actions.append(items);
  actions.insertBefore(trigger, items);
  actions.insertBefore(blobs, trigger);
  let open = false;
  function layout() {
    const visible = buttons.filter(button => !button.hidden);
    for (const button of buttons) delete button.dataset.i;
    for (const [index, button] of visible.entries()) button.dataset.i = index;
    for (const [index, blob] of [...blobs.children].entries()) {
      blob.hidden = index >= visible.length;
      blob.dataset.i = index;
    }
  }
  function setOpen(next, restore) {
    if (next === open) return;
    if (next && !document.querySelector('#graph-search').hidden) document.querySelector('#graph-search-toggle').click();
    if (next) layout();
    open = next;
    actions.classList.toggle('is-open', open);
    trigger.setAttribute('aria-expanded', String(open));
    items.inert = !open;
    if (!open && restore) trigger.focus({preventScroll: true});
  }
  trigger.onclick = event => { event.stopPropagation(); setOpen(!open, true); };
  items.addEventListener('click', event => {
    if (event.target.closest('.goo-item')) setOpen(false);
  });
  items.addEventListener('click', event => {
    if (event.target.closest('.goo-item')) trigger.focus({preventScroll: true});
  }, true);
  document.addEventListener('pointerdown', event => {
    if (open && !actions.contains(event.target)) setOpen(false);
  }, true);
  document.addEventListener('keydown', event => {
    if (!open || event.key !== 'Escape') return;
    event.preventDefault();
    setOpen(false, true);
  });
  actions.addEventListener('focusout', event => {
    if (!open || actions.contains(event.relatedTarget)) return;
    setTimeout(() => {
      if (open && !actions.contains(document.activeElement)) setOpen(false);
    }, 0);
  });
})();
