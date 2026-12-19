// Runs web/buy.js against a tiny fake browser (no network, no real DOM) and prints what happened as JSON.
// usage: node buy_harness.js <scenario> ; the scenario is a JSON object on argv[2].
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const sc = JSON.parse(process.argv[2]);

class El {
  constructor(id, tag) { this.id = id || ''; this.tag = tag || 'div'; this.children = []; this.listeners = {}; this.hidden = false; this.value = ''; this.textContent = ''; this.checked = false; this.disabled = false; }
  append(...kids) { this.children.push(...kids); }
  addEventListener(t, f) { this.listeners[t] = f; }
  checkValidity() { return /.+@.+\..+/.test(this.value); }
  walk(out) { for (const c of this.children) { out.push(c); c.walk(out); } return out; }
  querySelector(sel) {
    // only the one selector the page uses: input[name="pack"]:checked, searched below the packs box
    return this.packs ? this.packs.walk([]).find((n) => n.tag === 'input' && n.name === 'pack' && n.checked) || null : null;
  }
}
const ids = ['status', 'buyform', 'result', 'result-title', 'result-text', 'keybox', 'keyvalue', 'copybtn', 'hidebtn', 'copymsg', 'again', 'againbtn', 'packs', 'email', 'topup', 'buybtn', 'formmsg'];
const els = {}; ids.forEach((i) => { els[i] = new El(i, ['email', 'topup'].includes(i) ? 'input' : 'div'); });
['buyform', 'result', 'keybox', 'again', 'formmsg'].forEach((i) => { els[i].hidden = true; });
els.buyform.packs = els.packs;

const calls = [], consoleCalls = [], assigned = [], events = [];
let clock = 1000;
const timers = [];
const store = new Map();
const session = sc.noStorage
  ? { getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); }, removeItem() {} }
  : { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => { store.set(k, String(v)); }, removeItem: (k) => { store.delete(k); } };
Object.entries(sc.preset || {}).forEach(([k, v]) => store.set(k, v));

let url = '/buy.html' + (sc.query || '');
const sandbox = {
  document: { getElementById: (i) => els[i], createElement: (t) => new El('', t) },
  window: { addEventListener: (t) => events.push('add:' + t), removeEventListener: (t) => events.push('remove:' + t) },
  console: new Proxy({}, { get: (_, k) => (...a) => consoleCalls.push(k) }),
  get localStorage() { throw new Error('localStorage must not be used'); },
  sessionStorage: session,
  location: { get search() { const i = url.indexOf('?'); return i < 0 ? '' : url.slice(i); }, get pathname() { return '/buy.html'; }, assign: (u) => assigned.push(u) },
  history: { replaceState: (a, b, u) => { url = u; } },
  navigator: { clipboard: { writeText: (t) => { events.push('copied'); sandbox.__copied = t; return Promise.resolve(); } } },
  URLSearchParams, Intl, JSON, Date: { now: () => clock }, Promise,
  setTimeout: (f, ms) => { timers.push({ f, ms }); return timers.length; },
  fetch: (u, opts) => {
    calls.push({ url: u, method: (opts && opts.method) || 'GET', headers: (opts && opts.headers) || {}, body: opts && opts.body ? JSON.parse(opts.body) : null });
    const route = sc.routes[u] || [];
    const r = Array.isArray(route) ? (route.length > 1 ? route.shift() : route[0]) : route;
    if (!r || r.network) return Promise.reject(new Error('net'));
    return Promise.resolve({ ok: r.status >= 200 && r.status < 300, status: r.status, json: () => (r.body === undefined ? Promise.reject(new Error('x')) : Promise.resolve(r.body)) });
  },
};
sandbox.window.localStorage = undefined;
const flush = async () => { for (let i = 0; i < 8; i++) await new Promise((r) => setImmediate(r)); };

(async () => {
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '..', '..', 'web', 'buy.js'), 'utf8'), sandbox);
  await flush();
  for (const act of sc.actions || []) {
    if (act === 'pick2') { els.packs.walk([]).filter((n) => n.tag === 'input').forEach((n, i) => { n.checked = i === 1; }); }
    if (act.email !== undefined) els.email.value = act.email;
    if (act.topup !== undefined) els.topup.value = act.topup;
    if (act === 'submit') { els.buyform.listeners.submit({ preventDefault() {} }); await flush(); }
    if (act === 'copy') { els.copybtn.listeners.click(); await flush(); }
    if (act === 'hide') { els.hidebtn.listeners.click(); await flush(); }
    if (act === 'again') { els.againbtn.listeners.click(); await flush(); }
    if (act === 'poll') { let n = 0; while (timers.length && n++ < 100) { const t = timers.shift(); clock += t.ms; t.f(); await flush(); } }
  }
  const packRows = els.packs.walk([]).filter((n) => n.tag === 'label').map((l) => l.children.map((c) => c.textContent).join('|'));
  console.log(JSON.stringify({
    status: els.status.textContent, statusHidden: els.status.hidden, formHidden: els.buyform.hidden, packRows, packValues: els.packs.walk([]).filter((n) => n.tag === 'input').map((n) => n.value),
    resultHidden: els.result.hidden, title: els['result-title'].textContent, text: els['result-text'].textContent,
    keyBoxHidden: els.keybox.hidden, keyShown: els.keyvalue.textContent, againHidden: els.again.hidden, formMsg: els.formmsg.textContent, copyMsg: els.copymsg.textContent,
    btnDisabled: els.buybtn.disabled, calls, assigned, consoleCalls, events, url, storage: [...store.entries()], copied: sandbox.__copied || null, pendingTimers: timers.length,
  }));
})().catch((e) => { console.error(e); process.exit(1); });
