'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const miniapp = path.join(__dirname, '..', 'miniapp');
const html = fs.readFileSync(path.join(miniapp, 'index.html'), 'utf8');
const loader = html.match(/<script id="miniapp-loader">([\s\S]*?)<\/script>/)[1];

async function openPage(hash, storage, failures = {}) {
  const scripts = [], preloads = [], events = [], listeners = new Map(), content = {};
  const root = 'https://test.invalid/app/';
  const window = {
    addEventListener(name, fn) {
      if (!listeners.has(name)) listeners.set(name, new Set());
      listeners.get(name).add(fn);
    },
    removeEventListener(name, fn) { listeners.get(name)?.delete(fn); },
    dispatchEvent(event) { listeners.get(event.type)?.forEach(listener => listener(event)); },
  };
  const document = {
    referrer: '',
    getElementById(id) { return id === 'content' ? content : { addEventListener() {} }; },
    createElement(tag) {
      return { tag, set src(src) { this._src = new URL(src, root).href; }, get src() { return this._src; } };
    },
    head: {
      appendChild(el) {
        if (el.tag === 'link') { preloads.push(el.href); return; }
        const url = new URL(el.src);
        const file = url.pathname.substring('/app/'.length);
        const failure = failures[file];
        scripts.push([file, url.search]);
        if (failure === 'pending') return;
        queueMicrotask(() => {
          if (failure === 'request') { el.onerror(); return; }
          if (failure === 'script') {
            window.dispatchEvent({ type: 'error', filename: el.src });
            el.onload();
            return;
          }
          if (file === 'vendor/max-web-app.js') window.WebApp = { ready() { events.push('ready'); } };
          if (file === 'vendor/telegram-web-app.js') window.Telegram = { WebApp: {} };
          if (file === 'app.js' && failure !== 'incomplete') window.__startCabinet = async () => { events.push('start'); };
          el.onload();
        });
      },
    },
  };
  const context = {
    window, document, URL, URLSearchParams, Event,
    performance: { getEntriesByType: () => [] },
    navigator: { userAgent: 'test' },
    location: { hash, search: '', reload() { events.push('reload'); } },
    sessionStorage: {
      getItem: key => storage.get(key),
      setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key),
    },
    setTimeout: (callback, ms) => setTimeout(callback, ms / 100),
    clearTimeout,
  };
  vm.createContext(context);
  vm.runInContext(loader, context);
  await window.__loadMiniapp();
  return { scripts, preloads, events, content };
}

async function run() {
  const max = '#WebAppData=signed-fixture';
  const telegram = '#tgWebAppData=signed-fixture';
  const maxOrder = ['vendor/max-web-app.js', 'app.js', 'parent.js', 'athlete.js'];
  const tgOrder = ['vendor/telegram-web-app.js', 'app.js', 'teacher.js', 'parent.js', 'athlete.js'];
  const names = page => page.scripts.map(([file]) => file);

  const normal = await openPage(max, new Map());
  assert.deepEqual(normal.events, ['ready', 'start']);
  assert.deepEqual(names(normal), maxOrder);
  const noBridge = await openPage(max, new Map(), { [maxOrder[0]]: 'pending' });
  assert.deepEqual(noBridge.events, ['start']);
  assert.deepEqual(names(noBridge), maxOrder);
  assert.ok(noBridge.preloads.every(file => !file.startsWith('teacher.js')));

  const tg = await openPage(telegram, new Map([['WebAppData', 'stale-fixture']]));
  assert.deepEqual(tg.events, ['start']);
  assert.deepEqual(names(tg), tgOrder);

  for (const failure of ['script', 'request', 'incomplete']) {
    const storage = new Map();
    const first = await openPage(max, storage, { 'app.js': failure });
    assert.deepEqual(first.events, ['ready', 'reload']);
    const outcome = await openPage(max, storage);
    assert.deepEqual(outcome.events, ['ready', 'start']);
    assert.deepEqual(names(outcome), maxOrder);
    assert.ok(outcome.scripts.every(([, query]) => /^\?r=\d+$/.test(query)));
    assert.equal(storage.size, 0);
  }

  const once = new Map([['fokusBootRetry', '123456']]);
  const stillBroken = await openPage(max, once, { 'parent.js': 'request' });
  assert.deepEqual(stillBroken.events, ['ready']);
  assert.match(stillBroken.content.innerHTML, /Кабинет не загрузился.*Обновить/);
}

run().catch(error => { console.error(error); process.exitCode = 1; });
