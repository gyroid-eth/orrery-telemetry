const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor(id) {
    this.id = id;
    this.children = [];
    this.attributes = new Map();
    this.dataset = {};
    this.style = {setProperty() {}};
    this.classList = {add() {}, toggle() {}};
    this.value = '';
    this.textContent = '';
  }
  get options() { return this.children; }
  get selectedIndex() { return this.options.findIndex(option => option.value === this.value); }
  get childElementCount() { return this.children.length; }
  get lastElementChild() { return this.children.at(-1); }
  addEventListener() {}
  focus() {}
  closest() { return this; }
  contains() { return false; }
  matches() { return false; }
  toggleAttribute(name, enabled) {
    if (enabled) this.setAttribute(name, '');
    else this.removeAttribute(name);
  }
  getAttribute(name) { return this.attributes.get(name) ?? null; }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  removeAttribute(name) { this.attributes.delete(name); }
  append(...children) { this.children.push(...children); }
  add(option) { this.append(option); }
  replaceChildren(...children) {
    this.children = children;
    this.value = children[0]?.value ?? '';
  }
  showModal() { this.open = true; }
  close() { this.open = false; }
}

async function smoke() {
  const [script, demoMask] = process.argv.slice(2);
  const {catalog, browse, account, literalTilde} = JSON.parse(fs.readFileSync(0, 'utf8'));
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, new Element(id));
    return elements.get(id);
  };
  const document = {
    documentElement: new Element('html'),
    getElementById: id => id === 'spawn-ego-auth' ? null : element(id),
    createElement: tag => new Element(tag),
    createElementNS: (namespaceURI, tag) => Object.assign(new Element(tag), {namespaceURI}),
    createDocumentFragment: () => new Element('fragment'),
    addEventListener() {},
  };
  const fetched = [];
  vm.runInNewContext(fs.readFileSync(script, 'utf8'), {
    document,
    window: {OrreryMobileTerminal: {inputAvailable: () => true}, addEventListener() {}},
    location: {pathname: '/'},
    innerHeight: 640,
    Option: class { constructor(label, value) { this.textContent = label; this.value = String(value); } },
    ResizeObserver: class { observe() {} },
    setTimeout, clearTimeout, AbortController, URLSearchParams,
    fetch: async url => {
      fetched.push(url);
      let data;
      if (url === '/view/spawn') data = catalog;
      else if (url.startsWith('/view/spawn/dir-search?')) data = {directories:browse.directories};
      else if (url.endsWith('&directory=0')) data = browse;
      else data = {...browse, breadcrumbs: [...browse.breadcrumbs, browse.directories[0]], directories: []};
      return {ok: true, json: async () => data};
    },
  }, {filename: script});
  element('mobile-new-agent').onclick();
  await new Promise(setImmediate);
  assert.equal(element('spawn-editor').hidden, false, element('spawn-notice').textContent);
  element('spawn-folder-chip').onclick();
  await new Promise(setImmediate);
  assert.equal(fetched.at(-1), '/view/spawn/dirs?catalog=' + catalog.catalog + '&directory=0');
  assert.equal(element('spawn-folder-use').disabled, false);
  const trail = element('spawn-folder-crumbs');
  const list = element('spawn-folder-list');
  if (literalTilde) {
    assert.equal(list.children[0].title, 'Browse ' + literalTilde.path);
    const search = element('spawn-folder-search');
    search.value = '~';
    search.oninput();
    await new Promise(resolve => setTimeout(resolve, 250));
    const label = list.children[0].children[1];
    assert.equal(label.textContent, '~');
    assert.equal(label.lastElementChild.textContent, literalTilde.parent);
    list.children[0].onclick();
    await new Promise(setImmediate);
    assert.equal(trail.lastElementChild.textContent, '~');
    element('spawn-folder-use').onclick();
    assert.equal(element('spawn-folder-chip').title, literalTilde.path);
    return;
  }
  if (!account) {
    assert.equal(trail.lastElementChild.textContent, catalog.directories[0].label);
    return;
  }

  const mask = require(demoMask).create({users: [account]});
  assert.equal(mask.mask('/' + ['Users', account].join('/')), '/' + ['Users', '*'.repeat(account.length)].join('/'));
  assert.equal(mask.mask(element('spawn-folder-name').textContent), '~');
  assert.equal(mask.mask(element('spawn-folder-chip').title), '~');
  assert.equal(mask.mask(trail.lastElementChild.textContent), '~');
  assert.equal(mask.mask(element('spawn-folder-list').children[0].children[1].textContent), 'Field notes');

  element('spawn-folder-list').children[0].onclick();
  await new Promise(setImmediate);
  assert.deepEqual(trail.children.filter(child => child.id !== 'svg').map(child => mask.mask(child.textContent)),
    ['~', 'Field notes']);
  element('spawn-folder-use').onclick();
  assert.equal(mask.mask(element('spawn-folder-name').textContent), 'Field notes');
}

smoke().catch(error => { process.stderr.write(error.stack + '\n'); process.exitCode = 1; });
