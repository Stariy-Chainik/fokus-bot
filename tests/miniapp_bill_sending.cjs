'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const miniapp = path.join(__dirname, '..', 'miniapp');
const app = fs.readFileSync(path.join(miniapp, 'app.js'), 'utf8');
const teacher = fs.readFileSync(path.join(miniapp, 'teacher.js'), 'utf8');
function between(source, first, last) {
  const start = source.indexOf(first);
  const end = source.indexOf(last, start);
  assert.ok(start >= 0 && end > start, `missing source section ${first}`);
  return source.slice(start, end);
}

// Execute the actual render functions and actions, keeping browser/transport details out.
const notices = [];
let refreshed = 0;
const ctx = {
  SCREENS: {}, ACT: {}, state: { ui: {}, me: {} },
  api: async () => { throw Error('API fixture not set'); },
  fmt: n => String(n || 0), esc: s => String(s), fmon: s => s,
  fdate: s => s, plural: (n, forms) => `${n} ${forms[2]}`,
  initials: s => s[0], kpi: () => '', pill: () => '',
  list: rows => rows.join(''), cell: row => row.t,
  chipsAct: () => '', monthChips: () => '', billAllChip: () => '',
  periodsSince: () => ['2026-11'], lastPeriods: () => ['2026-11'],
  LESSONS_SINCE: '2026-09', MON_NOM: Array(12).fill('Месяц'), METHOD: {},
  abillTotal: () => 0, tbillTotal: () => 0,
  btn: (label, action, payload) => `<button data-act="${action}" data-p='${JSON.stringify(payload)}'>${label}</button>`,
  toast: text => notices.push(text), render: () => { refreshed++; },
  closeSheet: () => {}, sheet: () => {},
};
vm.createContext(ctx);
const chunks = [
  app.match(/^class ApiError .*$/m)[0],
  between(app, 'const ERR_TEXT =', '/* ── форматирование'),
  between(app, "SCREENS['a.bill'] =", '/* Должники с фильтрами'),
  'Object.assign(ACT, {' + between(app, '  sendBill: async', '\n};') + '\n});',
  between(app, 'async function aGroupPay(', 'ACT.freqAsk ='),
  between(teacher, 'async function tGroupPay(', '/* «Сколько должен ученик всего»'),
  between(teacher, "SCREENS['t.bill'] =", '/* «Абонемент за этот месяц»'),
  between(teacher, 'ACT.tBillSend =', 'ACT.tDelLesson ='),
  'globalThis.makeApiError = (status, code, data) => new ApiError(status, code, data);',
  'globalThis.aGroupPay = aGroupPay; globalThis.tGroupPay = tGroupPay;',
];
vm.runInContext(chunks.join('\n'), ctx);

function button(html, action) {
  const match = html.match(new RegExp(`<button data-act="${action}" data-p='([^']*)'>([^<]*)</button>`));
  return match && { payload: JSON.parse(match[1]), label: match[2] };
}
const ym = '2026-11';
const group = { name: 'Группа', branchName: 'Филиал', students: [], pairs: [], soloists: [] };
function bill(rest, canSendBill = rest > 0, hasParent = true) {
  return {
    student: { name: 'Ученица', hasParent }, period: ym, groups: [],
    rows: [{ key: 'SUB:GRP-1', name: 'Абонемент', subscription: true, total: 100, paid: 100 - rest, rest }],
    total: 100, paid: 100 - rest, rest, directRows: [], canSendBill,
  };
}
function reset() { notices.length = 0; refreshed = 0; ctx.state.ui = {}; }

async function run() {
  const students = [
    { id: 'paid', name: 'А', total: 100, paid: 100, rest: 0, hasParent: true, canSendBill: false },
    { id: 'partial', name: 'Б', total: 100, paid: 60, rest: 40, hasParent: true, canSendBill: true },
    { id: 'unpaid', name: 'В', total: 100, paid: 0, rest: 100, hasParent: true, canSendBill: true },
    { id: 'no-parent', name: 'Г', total: 100, paid: 0, rest: 100, hasParent: false, canSendBill: true },
    { id: 'empty', name: 'Д', total: 0, paid: 0, rest: 0, hasParent: true, canSendBill: false },
  ];
  ctx.api = async () => ({ students });
  const adminGroup = await ctx.aGroupPay(group, 'GRP-1', ym, '');
  assert.deepEqual(button(adminGroup.html, 'aGroupBills').payload.ids, ['partial', 'unpaid', 'no-parent']);
  assert.match(button(adminGroup.html, 'aGroupBills').label, /\(3\)/);
  const teacherGroup = await ctx.tGroupPay(group, 'GRP-1', ym);
  assert.equal(button(teacherGroup.html, 'tBillGroupAsk').payload.count, 3);

  // Teacher visibility may show no own debt while another direction is still due.
  ctx.api = async () => ({ students: [{ ...students[0], canSendBill: true }] });
  assert.equal(button((await ctx.tGroupPay(group, 'GRP-1', ym)).html, 'tBillGroupAsk').payload.count, 1);
  ctx.api = async () => ({ students: [{ ...students[1], canSendBill: false }] });
  assert.equal(button((await ctx.tGroupPay(group, 'GRP-1', ym)).html, 'tBillGroupAsk'), null);

  ctx.api = async () => ({ students: students.filter(s => s.rest === 0) });
  assert.equal(button((await ctx.aGroupPay(group, 'GRP-1', ym, '')).html, 'aGroupBills'), null);
  assert.equal(button((await ctx.tGroupPay(group, 'GRP-1', ym)).html, 'tBillGroupAsk'), null);

  for (const rest of [0, -5, 40]) {
    reset(); ctx.api = async () => bill(rest);
    assert.equal(!!button((await ctx.SCREENS['a.bill']({ sid: 'STU-1', ym })).html, 'sendBill'), rest > 0);
    assert.equal(!!button((await ctx.SCREENS['t.bill']({ sid: 'STU-1', ym })).html, 'tBillSend'), rest > 0);
  }
  ctx.api = async () => bill(0, true);
  assert.ok(button((await ctx.SCREENS['t.bill']({ sid: 'STU-1', ym })).html, 'tBillSend'));
  ctx.api = async () => bill(40, false);
  assert.equal(button((await ctx.SCREENS['t.bill']({ sid: 'STU-1', ym })).html, 'tBillSend'), null);
  ctx.api = async () => bill(40, true, false);
  const noParent = (await ctx.SCREENS['t.bill']({ sid: 'STU-1', ym })).html;
  assert.equal(button(noParent, 'tBillSend'), null);
  assert.match(noParent, /Родитель не привязан/);

  // A payment may be confirmed after the screen or confirmation sheet was opened.
  for (const action of ['sendBill', 'tBillSendDo', 'tBillGroupDo']) {
    for (const message of [undefined, 'Счёт уже оплачен']) {
      reset();
      ctx.api = async () => { throw ctx.makeApiError(409, 'nothing_to_send', { message }); };
      await ctx.ACT[action]({ sid: 'STU-1', gid: 'GRP-1', ym });
      assert.equal(notices.at(-1), message || 'Начислений нет — отправлять нечего.');
      assert.equal(refreshed, 1);
    }
  }

  // Both paid and empty 409s are skipped; neither is a missing parent or failure.
  reset();
  ctx.api = async path => {
    if (path.includes('/paid/')) throw ctx.makeApiError(409, 'nothing_to_send', { message: 'Счёт уже оплачен' });
    if (path.includes('/empty/')) throw ctx.makeApiError(409, 'nothing_to_send', {});
    return { recipients: 1, sentTo: 1 };
  };
  await ctx.ACT.aGroupBillsDo({ ids: ['paid', 'empty', 'unpaid'], ym });
  assert.equal(notices.at(-1), 'Счета отправлены: 1');
  assert.equal(refreshed, 1);
  reset();
  await ctx.ACT.aGroupBillsDo({ ids: ['paid', 'empty'], ym });
  assert.equal(notices.at(-1), 'Счета отправлены: 0');

  reset();
  ctx.api = async () => ({ sent: 0, noParent: 0, failed: 0, skipped: 2 });
  await ctx.ACT.tBillGroupDo({ gid: 'GRP-1', ym });
  assert.equal(notices.at(-1), 'Отправлено: 0');
  reset();
  ctx.api = async () => ({ sent: 1, noParent: 1, failed: 1, skipped: 2 });
  await ctx.ACT.tBillGroupDo({ gid: 'GRP-1', ym });
  assert.equal(notices.at(-1), 'Отправлено: 1, без родителя: 1, не дошло: 1');
}

run().catch(error => { console.error(error); process.exitCode = 1; });
