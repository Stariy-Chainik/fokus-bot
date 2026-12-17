'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../miniapp/app.js'), 'utf8');
function part(start, end) {
  const pos = source.indexOf(start), next = source.indexOf(end, pos);
  assert.ok(pos >= 0 && next > pos);
  return source.slice(pos, next);
}
const nodes = { 'ovr-s': { value: '' }, 'ovr-months': {}, 'ovr-a': { value: '0' } };
const months = () => nodes['ovr-months'].innerHTML;
const input = nodes['ovr-a'];
function select(sid) {
  nodes['ovr-s'].value = sid;
  nodes['ovr-s'].onchange();
}
let payload, sent, notice;
const ctx = {
  SCREENS: {}, ACT: {}, state: { ui: {} }, MODE: {}, document: { getElementById: k => nodes[k] },
  val: k => nodes[k].value, toast: msg => { notice = msg; },
  btn: (label, action, data) => { if (action === 'ovrForm') payload = data; return label; },
  list: items => items.join(''), field: () => '', sheet: () => {}, closeSheet: () => {}, render: () => {},
  api: async (url, opts) => {
    if (opts) { sent = { url, ...opts }; return {}; }
    assert.equal(url, '/groups/G?billing=1');
    return {
      mode: 'subscription', priceFull: 5500,
      members: [
        { id: 'S', name: 'Ученица', unpaidPast: { '2024-12': 5000, '2025-11': 5500 } },
        { id: 'P', name: 'Оплачено', unpaidPast: {} },
        { id: 'L', name: 'Ушла из группы', left: '2025-01', unpaidPast: { '2024-10': 4600 } },
      ],
      overrides: [{ periodMonth: '2025-11', studentId: 'P', amount: 3500, locked: true }],
    };
  },
};
vm.runInNewContext([
  ...['const MON_NOM =', 'const fmt =', 'const esc =', 'function lastPeriods('].map(x => part(x, '\n')),
  part('const modeLabel =', "SCREENS['a.branches']"),
  part('function renderOverrideMonths(', "SCREENS['a.member']"),
  'Object.assign(ACT, {' + part('  ovrForm: (', '  nsGroup: (') + '});',
].join('\n'), ctx);

async function run() {
  const page = await ctx.SCREENS['a.billing']({ id: 'G' });
  assert.doesNotMatch(page.html, /ovrDelete/);
  const a = ctx.ACT;
  a.ovrForm(payload);
  assert.doesNotMatch(months(), /Неоплаченные/);
  select('S');
  assert.match(months(), /Ноябрь 2025.*Декабрь 2024/);
  a.ovrMonth({ v: '2025-11' });
  assert.equal(input.value, '5500');
  input.value = '4125';
  select('P');
  assert.doesNotMatch(months(), /Неоплаченные/);
  assert.equal(input.value, '');
  await a.ovrSave();
  assert.equal(sent, undefined);
  select('L');
  assert.match(months(), /Октябрь 2024/);
  assert.doesNotMatch(months(), /постоянно/);
  select('S');
  a.ovrMonth({ v: '2025-11' });
  input.value = '4125';
  await a.ovrSave();
  assert.deepEqual(JSON.parse(JSON.stringify(sent)), {
    url: '/groups/G/overrides', method: 'PUT', body: { periodMonth: '2025-11', studentId: 'S', amount: 4125 },
  });
  ctx.api = async () => { throw { status: 409, data: { message: 'Уже оплачено' } }; };
  await a.ovrSave();
  assert.equal(notice, 'Уже оплачено');
}
run().catch(e => { console.error(e); process.exitCode = 1; });
