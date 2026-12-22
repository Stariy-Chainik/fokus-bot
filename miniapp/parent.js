/* Фокус · Mini App — кабинет родителя (экраны p.*).
   Грузится после app.js и пользуется его каркасом: api(), SCREENS, ACT, cell/list/kpi.
   Данные — /api/parent/*: родитель видит только своих детей, суммы считает сервер. */
'use strict';

/* Выбранный ребёнок: в кабинете с одним ребёнком переключателя нет. */
const kid = () => state.ui.kid || (state.me && state.me.children && state.me.children[0] || {}).id || '';
const kidName = id => ((state.me && state.me.children) || []).find(c => c.id === id)?.name || '';
const kidChips = (screen, extra = {}) => {
  const kids = (state.me && state.me.children) || [];
  if (kids.length < 2) return '';
  return `<div class="chips scroll">${kids.map(c => `<button class="chip" aria-pressed="${kid() === c.id}" data-act="pKid" data-p='${esc(JSON.stringify({ v: c.id, screen, extra }))}'>${esc(c.name.split(' ')[0])}</button>`).join('')}</div>`;
};
ACT.pKid = ({ v, screen, extra }) => { state.ui.kid = v; state.stack.pop(); go(screen, extra || {}); };

/* ── Сводка ──────────────────────────────────────────────────────────── */
/* «Мои дети» — как у администратора и педагога: что требует внимания (оплатить, ждёт
   подтверждения, новые оценки) → занятия (месяц и сегодня) → месяц по ребёнку. */
const firstName = n => plainName(n).split(' ')[1] || plainName(n);   // «Иванов Иван» → «Иван»
const pHours = m => `${Math.floor(m / 60)} ч${m % 60 ? ` ${m % 60} мин` : ''}`;
const receiptMismatchSummary = a => {
  if (!a.receiptGrouped) return `В чеке ${fmt(a.receiptAmount)} · в заявке ${fmt(a.amount)}`;
  const claimed = a.receiptClaimed != null ? `в заявках за несколько месяцев ${fmt(a.receiptClaimed)}` : `в заявке за этот месяц ${fmt(a.amount)}`;
  return `В чеке за несколько месяцев ${fmt(a.receiptAmount)} · ${claimed}`;
};
SCREENS['p.home'] = async () => {
  const h = await api('/home');
  const unpaidCount = h.children.reduce((n, c) => n + c.unpaid.length, 0);
  const gradesCount = h.children.reduce((n, c) => n + c.grades.length, 0);
  setBadges({ 'p.bills': unpaidCount, 'p.diary': gradesCount ? { n: gradesCount, cls: 'acc' } : 0 });
  const mon = ym => MON_NOM[+ym.slice(5) - 1];
  const many = h.children.length > 1;
  const who = c => many ? ` · ${esc(firstName(c.name))}` : '';   // имя ребёнка — только если детей несколько
  const attention = [];
  h.children.forEach(c => {
    c.unpaid.forEach(m => attention.push(cell({
      lead: m.ym < h.period ? '⚠️' : '💳', plain: true,
      t: `${m.ym < h.period ? 'Долг за' : 'Оплатить за'} ${mon(m.ym).toLowerCase()}${who(c)}`,
      s: m.paid ? `оплачено ${fmt(m.paid)}, к доплате ${fmt(m.rest)}` : `начислено ${fmt(m.accrued)}`,
      r: `<b class="bad">${fmt(m.rest)}</b>`, act: 'pOpen', p: { id: c.id, screen: 'p.bill', p: { ym: m.ym } },
    })));
    c.pending.forEach(a => {
      const mismatch = a.receiptAmount != null;
      attention.push(cell({
        lead: mismatch ? '⚠️' : '⏳', plain: true, cls: mismatch ? 'wrap' : '',
        t: `${mismatch ? 'Сумма в чеке отличается' : 'Ждёт подтверждения школы'}${who(c)}`,
        s: mismatch ? `${mon(a.ym)} · ${receiptMismatchSummary(a)}`
          : `${a.kind === 'cash' ? 'наличные' : 'чек'} · ${fmt(a.amount)}${a.ym ? ` за ${mon(a.ym).toLowerCase()}` : ''}`,
        r: pill('на проверке', 'warn'),
      }));
    });
    if (c.kindergarten && !c.kgroup) attention.push(cell({
      lead: '🏫', plain: true, t: `Укажите группу в детском саду${who(c)}`,
      s: 'номер или название — педагог забирает детей по группам', act: 'pKgAsk', p: { id: c.id, name: c.name, value: '' },
    }));
    c.grades.forEach(g => attention.push(cell({
      lead: '⭐', plain: true, cls: 'wrap', t: `${g.homework ? 'Оценка за задание' : 'Новая оценка'}${who(c)}`,
      s: `${fdate(g.date)}${g.topics.length ? ` · ${esc(g.topics.join(', '))}` : ''}${g.teacher ? ` · ${esc(g.teacher)}` : ''}${g.comment ? `<br>📝 ${esc(g.comment)}` : ''}`,
      r: `<b>${g.grade}/${g.scale || 5}</b>`, act: 'pOpen', p: { id: c.id, screen: 'p.diary' },
    })));
  });
  const lessonRows = h.children.map(c => {
    const l = c.lessons;
    if (!l.month) return cell({ lead: '📋', plain: true, t: `Занятий за ${mon(h.period).toLowerCase()} пока нет${who(c)}`, act: 'pOpen', p: { id: c.id, screen: 'p.lessons' } });
    return cell({
      lead: '📋', plain: true, t: `${plural(l.month, ['занятие', 'занятия', 'занятий'])} за ${mon(h.period).toLowerCase()}${who(c)}`,
      s: l.today.length ? `сегодня: ${l.today.map(x => `${esc(x.group || x.teacher)} · ${x.durationMin} мин`).join(', ')}` : `${pHours(l.minutes)}${l.last ? ` · последнее ${fdate(l.last)}` : ''}`,
      act: 'pOpen', p: { id: c.id, screen: 'p.lessons' },
    });
  });
  const monthRows = h.children.map(c => {
    const m = c.thisMonth;
    const pct = m && m.accrued ? Math.min(100, Math.round(m.paid * 100 / m.accrued)) : 0;
    return `<button class="cell nolead wrap" data-act="pOpen" data-p='${esc(JSON.stringify({ id: c.id, screen: 'p.bills' }))}'><span><div class="t">${esc(c.name)}</div>${m
      ? `<div class="bar"><i class="${m.rest ? '' : 'ok'}" style="width:${pct}%"></i></div><div class="s">${m.rest ? `оплачено ${fmt(m.paid)} из ${fmt(m.accrued)}` : `начислено ${fmt(m.accrued)} · всё оплачено`}</div>`
      : '<div class="s">начислений пока нет</div>'}</span><span class="r">${m ? (m.rest ? `<b class="bad">${fmt(m.rest)}</b>` : pill('✓ оплачено', 'ok')) : ''}<span class="chev">›</span></span></button>`;
  });
  return { title: 'Мои дети', html: `
    ${hero(`Кабинет родителя · ${fdate(h.today)}`)}
    <div class="eyebrow">Требует внимания</div>
    ${attention.length ? list(attention) : '<div class="calm">✓ Всё оплачено, школа ничего не ждёт</div>'}
    <div class="eyebrow">Занятия</div>
    ${list(lessonRows)}
    <div class="eyebrow">${mon(h.period)}</div>
    <div class="list">${monthRows.join('')}</div>
    <p class="hint" style="margin-top:12px">Суммы считает школа по отмеченным занятиям. Вопросы по счёту — администратору в чате бота.</p>
    ${h.children.some(c => c.kindergarten) ? `<div class="eyebrow">Детский сад</div>${list(h.children.filter(c => c.kindergarten).map(c => cell({
      lead: '🏫', plain: true, t: `Группа в саду${who(c)}`, s: c.kgroup ? esc(c.kgroup) : 'не указана',
      r: '✏️', act: 'pKgAsk', p: { id: c.id, name: c.name, value: c.kgroup || '' },
    })))}` : ''}
    <div class="eyebrow">Доступ к кабинету</div>
    ${list([cell({
      lead: '👥', plain: true, t: `Кто привязан к ${many ? 'детям' : 'ребёнку'}`,
      s: many ? h.children.map(c => `${esc(firstName(c.name))}: ${c.parents}`).join(' · ') : (h.children[0].parents > 1 ? plural(h.children[0].parents, ['родитель', 'родителя', 'родителей']) + ' · лишних можно отвязать' : 'только вы'),
      go: 'p.family', p: {},
    })])}
    <div class="eyebrow">Руководитель студии</div>
    ${list([cell({ lead: '💬', plain: true, t: 'Написать руководителю', s: 'пожелание, замечание, благодарность или вопрос — лично руководителю', go: 'p.feedback', p: {} })])}
    <div style="margin-top:14px">${h.children.map(c => btn(`↩️ ${many ? esc(firstName(c.name)) + ' — ' : ''}это не мой ребёнок`, 'pUnlinkAsk', { id: c.id, name: c.name }, 'ghost')).join('')}</div>` };
};
/* «💬 Написать руководителю» (решение владельца 11.11.2026): вид обращения чипом, текст, при нескольких детях —
   о ком. Уходит лично руководителю студии, ответ приходит в чат бота и виден здесь же, в «Моих обращениях». */
SCREENS['p.feedback'] = async () => {
  const d = await api('/feedback');
  const kids = (state.me && state.me.children) || [];
  const ui = state.ui.fb = state.ui.fb || { kind: 'wish', sid: kids[0] ? kids[0].id : '' };
  if (!kids.some(c => c.id === ui.sid)) ui.sid = kids[0] ? kids[0].id : '';
  const names = Object.fromEntries(kids.map(c => [c.id, c.name]));
  return { title: 'Написать руководителю', html: `
    <div class="card pad"><div class="hint">Сообщение уйдёт лично руководителю студии — педагоги и администраторы его не увидят. Ответ придёт в чат бота и появится ниже.</div>
      ${kids.length > 1 ? `<div class="eyebrow">О ком</div><div class="chips">${kids.map(c => `<button class="chip" aria-pressed="${c.id === ui.sid}" data-act="pFbSet" data-p='${esc(JSON.stringify({ sid: c.id }))}'>${esc(firstName(c.name))}</button>`).join('')}</div>` : ''}
      <div class="eyebrow">О чём</div><div class="chips">${d.kinds.map(k => `<button class="chip" aria-pressed="${k.id === ui.kind}" data-act="pFbSet" data-p='${esc(JSON.stringify({ kind: k.id }))}'>${k.icon} ${esc(k.label)}</button>`).join('')}</div>
      <textarea id="fb-text" class="search" rows="5" maxlength="${d.maxLen}" placeholder="Напишите, что хотите передать руководителю" style="margin-top:10px;width:100%;resize:vertical">${esc(ui.text || '')}</textarea>
      <div style="margin-top:10px">${btn('📨 Отправить руководителю', 'pFbSend', {})}</div></div>
    ${d.items.length ? `<div class="eyebrow">Мои обращения</div>${list(d.items.map(x => cell({
      lead: x.icon, plain: true, cls: 'wrap', t: `${esc(x.kindLabel)}${kids.length > 1 && names[x.studentId] ? ` · ${esc(firstName(names[x.studentId]))}` : ''} · ${fdate(x.ts.slice(0, 10))}`,
      s: `${esc(x.text)}${x.answered ? `<br><b>Ответ руководителя${x.repliedAt ? ' · ' + fdate(x.repliedAt.slice(0, 10)) : ''}:</b> ${esc(x.reply)}` : ''}`,
      r: x.answered ? pill('✓ ответ', 'ok') : pill('отправлено', 'mute'),
    })))}` : ''}` };
};
ACT.pFbSet = p => { const ui = state.ui.fb || {}; ui.text = val('fb-text'); Object.assign(ui, p); state.ui.fb = ui; render(); };
ACT.pFbSend = async () => {
  const ui = state.ui.fb || {}; const text = val('fb-text').trim();
  if (!text) { toast('Напишите текст обращения'); return; }
  try {
    await api('/feedback', { method: 'POST', body: { studentId: ui.sid, kind: ui.kind || 'wish', text } });
    state.ui.fb = { kind: ui.kind, sid: ui.sid }; toast('Отправлено руководителю'); render();
  } catch (e) { toast(e && e.status === 429 ? 'Вы писали меньше десяти минут назад — подождите' : errText(e)); }
};
/* Ошибочная привязка: родитель снимает её сам, администратору уходит сообщение. */
ACT.pUnlinkAsk = ({ id, name }) => sheet(`<h3>Отвязаться от ученика?</h3><div class="hint">${esc(name)}. Вы перестанете видеть его счета и занятия. Если привязались по ошибке — после этого откройте ссылку своей группы ещё раз и выберите правильного ребёнка. Администратор получит сообщение.</div>
  <div style="margin-top:12px">${btn('↩️ Да, это не мой ребёнок', 'pUnlinkDo', { id }, 'danger')}${btn('Отмена', 'closeSheet', {}, 'ghost')}</div>`);
ACT.pUnlinkDo = async ({ id }) => {
  try {
    const r = await api(`/children/${id}`, { method: 'DELETE' });
    closeSheet();
    if (!r.left) { document.getElementById('content').innerHTML = `<div class="empty" style="margin-top:40px"><div>Привязка снята.</div><p class="hint">Чтобы подключиться к своему ребёнку, откройте ссылку вашей группы из родительского чата.</p></div>`; return; }
    state.me = await api('/me'); state.ui.kid = ''; render(); toast('Привязка снята');
  } catch (e) { closeSheet(); toast(errText(e)); }
};
ACT.pOpen = ({ id, screen, p }) => { state.ui.kid = id; go(screen, p || {}); };

/* Группа ребёнка в детском саду — номер или название (решение владельца 10.10.2026). */
ACT.pKgAsk = ({ id, name, value }) => sheet(`<h3>Группа в детском саду</h3><div class="hint">${esc(name)}. Номер или название группы в саду — по нему педагог забирает детей на занятие.</div>
  ${field('kg-v', 'Номер или название', value || '', 'maxlength="40" autocomplete="off" placeholder="например, 7 или «Солнышко»"')}
  <div style="margin-top:12px">${btn('💾 Сохранить', 'pKgDo', { id })}${btn('Отмена', 'closeSheet', {}, 'ghost')}</div>`);
ACT.pKgDo = async ({ id }) => {
  try {
    const r = await api(`/children/${id}/kgroup`, { method: 'PUT', body: { value: val('kg-v') } });
    closeSheet(); render(); toast(r.value ? `Группа в саду: ${r.value}` : 'Группа в саду стёрта');
  } catch (e) { toast(e.data && e.data.message ? e.data.message : errText(e)); }
};

/* ── Кто привязан к ребёнку ──────────────────────────────────────────── */
/* Все, кто видит счета и занятия ребёнка. Лишнего отвязывает администратор по заявке родителя
   (решение владельца 06.10.2026); себя родитель отвязывает сам — «это не мой ребёнок» на сводке. */
const pParentCell = (c, x) => {
  const title = x.me ? 'Вы' + (x.name ? ` · ${esc(x.name)}` : '') : esc(x.name || `Родитель в ${x.platform === 'max' ? 'MAX' : 'Telegram'}`);
  const sub = [x.username ? '@' + esc(x.username) : '', x.platform === 'max' ? 'MAX' : 'Telegram', x.since ? `привязан ${fdate(x.since)}` : ''].filter(Boolean).join(' · ');
  const right = x.me ? pill('это вы', 'ok') : x.pending ? pill('⏳ у администратора', 'warn')
    : `<button class="chip" style="padding:4px 10px" data-act="pFamUnlinkAsk" data-p='${esc(JSON.stringify({ sid: c.id, key: x.key, child: c.name, who: x.name || (x.platform === 'max' ? 'родителя в MAX' : 'родителя в Telegram') }))}'>Отвязать</button>`;
  return `<div class="cell static"><span class="lead${x.me ? ' plain' : ''}">${x.me ? '🙂' : x.name ? esc(initials(plainName(x.name)) || '👤') : '👤'}</span><span><div class="t">${title}</div><div class="s">${sub}</div></span><span class="r">${right}</span></div>`;
};
SCREENS['p.family'] = async () => {
  const d = await api('/family');
  const many = d.children.length > 1;
  return { title: 'Кто привязан', html: `
    <p class="hint" style="margin:0 0 10px">Эти люди видят счета и занятия ребёнка и получают уведомления школы.</p>
    ${d.children.map(c => `${many ? `<div class="eyebrow">${esc(c.name)}</div>` : `<div class="h2">${esc(c.name)}</div>`}${list(c.parents.map(x => pParentCell(c, x)))}`).join('')}
    <p class="hint" style="margin-top:12px">Лишнего отвязывает администратор школы: нажмите «Отвязать», заявка уйдёт ему на проверку. Если вы привязались к ребёнку по ошибке — кнопка «это не мой ребёнок» внизу главного экрана.</p>` };
};
ACT.pFamUnlinkAsk = ({ sid, key, child, who }) => sheet(`<h3>Отвязать ${esc(who)}?</h3><div class="hint">Ребёнок: ${esc(child)}. Заявка уйдёт администратору школы. После его подтверждения этот человек перестанет видеть счета и занятия ребёнка и получать уведомления.</div>
  ${field('fam-r', 'Причина (необязательно)', '', 'placeholder="не знаю этого человека, привязали по ошибке…" maxlength="300"')}
  <div style="margin-top:12px">${btn('📨 Отправить заявку администратору', 'pFamUnlinkDo', { sid, key }, 'danger')}${btn('Отмена', 'closeSheet', {}, 'ghost')}</div>`);
ACT.pFamUnlinkDo = async ({ sid, key }) => {
  try {
    await api(`/children/${sid}/unlink-request`, { method: 'POST', body: { key, reason: val('fam-r').trim() } });
    closeSheet(); render(); toast('Заявка отправлена администратору');
  } catch (e) {
    closeSheet();
    if (e.code === 'already') { render(); toast('Заявка уже у администратора'); return; }
    toast(errText(e));
  }
};

/* ── Счета ───────────────────────────────────────────────────────────── */
SCREENS['p.bills'] = async () => {
  const d = await api(`/bills?student=${kid()}`);
  // по умолчанию — только то, что нужно оплатить; закрытые месяцы прячем за кнопкой
  const open = d.months.filter(m => m.rest);
  const closed = d.months.filter(m => !m.rest);
  const showAll = !!state.ui.pAllBills;
  const shown = showAll ? d.months : open;
  const monthCell = m => cell({
    lead: m.rest ? (m.paid ? '⏳' : '⬜') : '✅', plain: true,
    t: `${MON_NOM[+m.ym.slice(5) - 1]} ${m.ym.slice(0, 4)}`,
    s: m.rest ? (m.paid ? `оплачено ${fmt(m.paid)}, к доплате ${fmt(m.rest)}` : `к оплате ${fmt(m.rest)}`) : 'оплачено полностью',
    r: `<b class="${m.rest ? 'bad' : 'ok'}">${fmt(m.rest || m.accrued)}</b>`,
    go: 'p.bill', p: { ym: m.ym },
  });
  return { title: 'Счета', html: `
    ${kidChips('p.bills')}
    <div class="h2">${esc(d.student.name)}</div>
    ${shown.length ? list(shown.map(monthCell))
      : d.months.length ? empty('Всё оплачено', '<p class="hint" style="margin:0">Новый счёт появится после следующих занятий</p>')
      : empty('Счетов пока нет', '<p class="hint" style="margin:0">Они появятся после первых занятий</p>')}
    ${open.length >= 2 ? `<div style="margin-top:12px">${btn(`💳 Оплатить всё · ${fmt(open.reduce((a, m) => a + m.rest, 0))} (${open.length} мес.)`, 'pPayAllAsk', { periods: open.map(m => m.ym), rest: open.reduce((a, m) => a + m.rest, 0) })}</div>` : ''}
    ${closed.length ? `<div style="margin-top:12px">${btn(showAll ? 'Скрыть оплаченные' : `📜 Оплаченные месяцы · ${closed.length}`, 'pAllBills', {}, 'ghost')}</div>` : ''}` };
};
ACT.pAllBills = () => { state.ui.pAllBills = !state.ui.pAllBills; render(); };

/* Счёт: позиции и занятия отмечаются прямо здесь, сумма считается на лету.
   По умолчанию отмечено всё неоплаченное — тогда это обычная оплата счёта целиком. */
const bsel = (sid, ym, rows) => {
  const id = `${sid}:${ym}`;
  const cur = state.ui.bsel;
  if (cur && cur.id === id) return cur;
  const sel = {};
  rows.filter(r => r.rest).forEach(r => { sel[r.key] = { all: true, lessons: new Set() }; });
  return (state.ui.bsel = { id, sel });
};
/* Сумма к оплате: позиция целиком — её остаток, иначе сумма отмеченных занятий. */
const bsum = (rows, sel) => rows.reduce((total, r) => {
  const pick = sel[r.key];
  if (!pick) return total;
  if (pick.all) return total + r.rest;
  return total + r.lessons.filter(l => !l.paid && pick.lessons.has(l.id)).reduce((a, l) => a + l.amount, 0);
}, 0);

SCREENS['p.bill'] = async ({ ym }) => {
  const b = await api(`/bill/${kid()}/${ym}`);
  const mismatches = (b.pending || []).filter(a => a.receiptAmount != null);
  const { sel } = bsel(kid(), ym, b.rows);
  state.ui.bsel.rows = b.rows;                       // действиям выбора нужен состав позиций
  const total = bsum(b.rows, sel);
  const mark = on => `<span class="mark ${on ? 'on' : ''}">${on ? '✓' : ''}</span>`;
  const line = (r, l) => {
    const pick = sel[r.key];
    const what = `${l.type === 'group' ? '👥' : '👤'} ${fdate(l.date)} · ${l.durationMin} мин`;
    // прямая оплата педагогу: выбирать нечего — школе за них не платят
    if (r.direct) return `<div class="lesson-line"><span>🤝</span><span>${what}<div class="d">Оплата напрямую педагогу</div></span><span class="amt">${fmt(l.amount)}</span></div>`;
    if (l.paid) return `<div class="lesson-line"><span class="mark paid">✓</span><span>${what}<div class="d">оплачено</div></span><span class="amt">${fmt(l.amount)}</span></div>`;
    const on = !!pick && (pick.all || pick.lessons.has(l.id));
    return `<button class="lesson-line pick" data-act="bPickLesson" data-p='${esc(JSON.stringify({ key: r.key, id: l.id }))}'>${mark(on)}<span>${what}</span><span class="amt">${fmt(l.amount)}</span></button>`;
  };
  const head = r => {
    const pick = sel[r.key];
    const on = !!pick && (pick.all || pick.lessons.size > 0);
    const money = `${fmt(r.accrued)}${r.direct || r.rest ? '' : ' ✓'}`;
    const icon = r.direct ? '🤝' : r.subscription ? '💳' : (r.lessons.some(l => l.type === 'group') ? '👥' : '👨‍🏫');
    if (!r.rest) return `<div class="grp"><span>${icon} ${esc(r.name)}</span><span class="money">${money}</span></div>`;
    return `<button class="grp pick" data-act="bPickRow" data-p='${esc(JSON.stringify({ key: r.key }))}'>
      <span>${mark(on)} ${icon} ${esc(r.name)}</span><span class="money">${money}</span></button>`;
  };
  // блок позиции: заголовок с галочкой, свёрнутые занятия, переплата
  const block = r => {
    const open = !!(state.ui.bopen || {})[r.key];
    const unpaid = r.lessons.filter(l => !l.paid).length;
    return `${head(r)}
      ${r.subscription ? `<div class="lesson-line"><span></span><span class="hint">абонемент за месяц, целиком</span><span></span></div>`
        : open ? r.lessons.map(l => line(r, l)).join('')
        : `<button class="lesson-line pick" data-act="bToggleRow" data-p='${esc(JSON.stringify({ key: r.key }))}'><span></span><span class="hint">${plural(r.lessons.length, ['занятие', 'занятия', 'занятий'])}${!r.direct && unpaid ? `, ${unpaid} не оплачено` : ''} — показать</span><span class="hint">▾</span></button>`}
      ${open && !r.subscription ? `<button class="lesson-line pick" data-act="bToggleRow" data-p='${esc(JSON.stringify({ key: r.key }))}'><span></span><span class="hint">свернуть</span><span class="hint">▴</span></button>` : ''}
      ${r.overpaid ? `<div class="lesson-line"><span></span><span class="hint">переплата ${fmt(r.overpaid)} — учтём в следующем месяце</span><span></span></div>` : ''}`;
  };
  // позиции раскладываем по смыслу: абонемент → группы → индивидуальные, у каждого раздела свой итог
  const kind = r => r.direct ? 'direct' : r.subscription ? 'sub'
    : (r.lessons.filter(l => l.type === 'group').length >= r.lessons.length / 2 ? 'group' : 'solo');
  const parts = [['sub', 'Абонемент'], ['group', 'Групповые занятия'], ['solo', 'Индивидуальные и парные'],
                 ['direct', 'Оплачивается педагогу напрямую']];
  // считаем только поштучные занятия: абонемент идёт строкой за месяц,
  // прямая оплата — мимо школы. Полное расписание — во вкладке «Занятия»
  const lessonsAll = b.rows.filter(r => !r.subscription && !r.direct).flatMap(r => r.lessons);
  const nGroup = lessonsAll.filter(l => l.type === 'group').length;
  const section = ([id, title]) => {
    const rows = b.rows.filter(r => kind(r) === id);
    if (!rows.length) return '';
    const sum = rows.reduce((a, r) => a + r.accrued, 0);
    return `<div class="eyebrow" style="display:flex;justify-content:space-between"><span>${title}</span><span class="money">${fmt(sum)}</span></div>
      <div class="card bill">${rows.map(block).join('')}</div>
      ${id === 'direct' ? '<p class="hint" style="margin:6px 2px 0">Эти занятия вы оплачиваете педагогу лично — в сумму «К оплате» они не входят.</p>' : ''}`;
  };
  return { title: `${MON_NOM[+ym.slice(5) - 1]} ${ym.slice(0, 4)}`, html: `
    <div class="card pad"><div style="font-weight:800;font-size:16px">${esc(b.student.name)}</div>
      <div class="hint">начислено ${fmt(b.accrued)}${b.paid ? ` · оплачено ${fmt(b.paid)}` : ''}</div>
      ${lessonsAll.length ? `<div class="hint">${plural(lessonsAll.length, ['занятие оплачивается', 'занятия оплачиваются', 'занятий оплачиваются'])} поштучно: ${nGroup} в группах, ${lessonsAll.length - nGroup} индивидуальных</div>` : ''}</div>
    ${mismatches.map(a => `<div class="card pad" style="border-color:var(--warn)">
      <div style="font-weight:700">⚠️ Сумма в чеке отличается</div><div>${receiptMismatchSummary(a)}</div>
      <div class="hint">Оплата ждёт подтверждения школы.</div></div>`).join('')}
    ${b.rows.length ? `${parts.map(section).join('')}
      <div class="card" style="margin-top:10px"><div class="total"><span>К оплате</span><span class="big ${total ? 'bad' : 'ok'}">${b.rest ? fmt(total) : '✓ оплачено'}</span></div></div>`
      : empty('За этот месяц начислений нет')}
    ${b.rest ? `<div style="margin-top:12px">${btn(total ? `💳 Оплатить ${fmt(total)}` : 'Отметьте, что оплачиваете', 'pPayAsk', { ym, rest: total, sel: true }, total ? '' : 'sec')}</div>
      <p class="hint" style="margin-top:8px">Снимите галочки с того, что платите позже — сумма пересчитается.</p>` : ''}` };
};

/* Раскрыть/свернуть занятия позиции: по умолчанию в счёте видны только суммы. */
ACT.bToggleRow = ({ key }) => {
  const o = (state.ui.bopen = state.ui.bopen || {});
  o[key] = !o[key];
  render();
};

/* Позиция целиком ⇄ снята. Занятие: первый тап переводит позицию в частичный выбор. */
ACT.bPickRow = ({ key }) => {
  const st = state.ui.bsel.sel;
  if (st[key] && (st[key].all || st[key].lessons.size)) delete st[key];
  else st[key] = { all: true, lessons: new Set() };
  render();
};
ACT.bPickLesson = ({ key, id }) => {
  const st = state.ui.bsel.sel;
  const row = (state.ui.bsel.rows || []).find(r => r.key === key);
  if (!st[key]) st[key] = { all: false, lessons: new Set([id]) };
  else if (st[key].all) { st[key] = { all: false, lessons: new Set((row ? row.lessons : []).filter(l => !l.paid).map(l => l.id)) }; st[key].lessons.delete(id); }
  else { st[key].lessons.has(id) ? st[key].lessons.delete(id) : st[key].lessons.add(id); }
  if (!st[key].all && !st[key].lessons.size) delete st[key];
  render();
};


/* ── Оплата ──────────────────────────────────────────────────────────── */
ACT.pPayAsk = ({ ym, rest, sel }) => {
  if (!rest) { toast('Отметьте, что оплачиваете'); return; }
  const m = (state.me && state.me.methods) || {};
  const part = sel && state.ui.bsel && bsum(state.ui.bsel.rows || [], state.ui.bsel.sel) < (state.ui.bsel.rows || []).reduce((a, r) => a + r.rest, 0);
  // тот же набор, что в боте: СБП онлайн → наличные → реквизиты (карта и СБП по чеку не показываются)
  const rows = [];
  // порядок способов: наличные → по реквизитам с чеком → СБП онлайн
  const child = (state.me.children || []).find(c => c.id === kid()) || {};
  const cashPreferred = child.cashPreferred;
  const cashOn = m.cash && child.cashAllowed !== false;     // в части групп наличные не принимают
  if (cashOn) rows.push(btn('💵 Наличные', 'pPayDo', { ym, rest, sel, method: 'cash' }));
  if (m.bank) rows.push(btn('🏦 По реквизитам', 'pPayDo', { ym, rest, sel, method: 'bank' }, 'ghost'));
  if (m.yookassa) rows.push(btn('📱 СБП онлайн', 'pPayDo', { ym, rest, sel, method: 'ysbp' }, 'ghost'));
  sheet(`<h3>Оплата ${fmt(rest)}</h3><div class="hint">${esc(kidName(kid()))} · ${MON_NOM[+ym.slice(5) - 1]}${part ? ' · за отмеченное' : ''}</div>
    <p class="hint" style="margin-top:10px">${cashPreferred ? 'В этой группе удобнее наличными — передайте администратору или педагогу. ' : ''}По реквизитам — после перевода пришлите чек в бот. СБП онлайн — оплата зачтётся сама, чек не нужен.</p>
    <div style="margin-top:12px">${rows.join('') || '<div class="hint">Способы оплаты не настроены — напишите администратору.</div>'}
    ${btn('Отмена', 'closeSheet', {}, 'ghost')}</div>`);
};
/* Чек из кабинета: файл уходит администраторам в Telegram и в очередь решений — как чек из бота. */
ACT.pReceipt = async ({ ym, method, amount, periods, force }) => {
  const input = document.getElementById('rc-file');
  const file = input && input.files && input.files[0];
  if (!file) { toast('Выберите фото чека или PDF'); return; }
  if (state.ui.paying) return;
  state.ui.paying = true;
  const b = document.querySelector('.sheet [data-act="pReceipt"]'); if (b) { b.disabled = true; b.textContent = 'Отправляем…'; }
  const form = new FormData();
  form.append('studentId', kid()); form.append('ym', ym); form.append('method', method); form.append('amount', String(amount || 0));
  form.append('file', file, file.name);
  if (periods && periods.length > 1) form.append('periods', periods.join(','));
  if (force) form.append('force', '1');
  try { const r = await apiForm('/receipt', form); closeSheet(); render(); toast(r.duplicate ? 'Этот чек уже у нас и ждёт подтверждения — второй раз отправлять не нужно' : r.notified ? 'Чек получен — администратор подтвердит оплату, вам придёт сообщение' : 'Чек принят, администраторы пока не получили уведомление'); }
  catch (e) {
    if (b) { b.disabled = false; b.textContent = '📎 Прикрепить чек'; }
    // чек сразу после СБП онлайн — скорее всего чек ЮКассы, платёж уже зачтён; настоящий перевод — повтор с force
    // вопрос — прямо в листе (там же выбранный файл): системный confirm() в MAX на Android может не показаться
    if (e.code === 'online_recent') {
      state.ui.paying = false;
      const sh = document.querySelector('.sheet');
      const q = `<div class="card pad" id="rc-online" style="margin-top:10px;border-color:var(--warn)"><div style="font-weight:700">Платёж ${fmt(e.data.amount)} за ${esc(e.data.periodLabel.toLowerCase())} через СБП онлайн уже зачтён автоматически — чек на него не нужен.</div><div class="hint" style="margin:4px 0 8px">Это другой перевод по реквизитам?</div>${btn('📎 Да, другой перевод — отправить чек', 'pReceipt', { ym, method, amount, periods, force: true }, 'sec')}</div>`;
      if (sh && !sh.querySelector('#rc-online')) sh.insertAdjacentHTML('beforeend', q);
      else toast('Этот платёж уже зачтён автоматически');
      return;
    }
    toast(errText(e));
  }
  finally { state.ui.paying = false; }
};
/* «Оплатить всё»: наличные или реквизиты сразу за все месяцы с остатком (СБП онлайн — по месяцам, ссылка одна на месяц). */
ACT.pPayAllAsk = ({ periods, rest }) => {
  const m = (state.me && state.me.methods) || {};
  const child = (state.me.children || []).find(c => c.id === kid()) || {};
  const rows = [];
  if (m.cash && child.cashAllowed !== false) rows.push(btn('💵 Наличные', 'pPayDo', { periods, ym: periods[0], method: 'cash' }));
  if (m.bank) rows.push(btn('🏦 По реквизитам', 'pPayDo', { periods, ym: periods[0], method: 'bank' }, 'ghost'));
  if (m.yookassa) rows.push(btn('📱 СБП онлайн', 'pPayDo', { periods, ym: periods[0], method: 'ysbp' }, 'ghost'));
  sheet(`<h3>Оплатить всё ${fmt(rest)}</h3><div class="hint">${esc(kidName(kid()))} · ${periods.map(p => MON_NOM[+p.slice(5) - 1]).join(' и ')}</div>
    <p class="hint" style="margin-top:10px">Сумма — остаток по каждому месяцу. Наличные: передайте администратору или педагогу. По реквизитам — переведите всю сумму и прикрепите один чек. СБП онлайн — один платёж на всю сумму, зачтётся сам по месяцам.</p>
    <div style="margin-top:12px">${rows.join('') || '<div class="hint">Способы оплаты не настроены — напишите администратору.</div>'}
    ${btn('Отмена', 'closeSheet', {}, 'ghost')}</div>`);
};
ACT.pPayDo = async ({ ym, method, sel, periods }) => {
  if (state.ui.paying) { toast('Отправляем, подождите…'); return; }
  state.ui.paying = true;
  // блокируем кнопки: запрос к таблицам может идти несколько секунд
  const sheetEl = document.querySelector('.sheet');
  if (sheetEl) sheetEl.querySelectorAll('.btn').forEach(b => { b.disabled = true; if (b.dataset.act === 'pPayDo') b.textContent = 'Отправляем…'; });
  const body = { studentId: kid(), ym, method };
  if (periods && periods.length > 1) body.periods = periods;      // «Оплатить всё»: сразу несколько месяцев
  if (sel && state.ui.bsel) {                        // что отмечено в счёте: позиции и занятия внутри них
    const st = state.ui.bsel.sel;
    body.keys = Object.keys(st);
    body.lessonIds = Object.values(st).flatMap(x => (x.all ? [] : [...x.lessons]));
  }
  try {
    const r = await api('/pay', { method: 'POST', body });
    closeSheet();
    if (r.url) { openExternal(r.url); toast('Открываю оплату…'); return; }
    if (r.details) { sheet(`<h3>Реквизиты · ${fmt(r.amount)}</h3>
    ${r.qr ? `<img src="${r.qr}" alt="QR для оплаты" style="display:block;width:180px;max-width:60%;margin:12px auto;border-radius:10px;background:#fff;padding:8px">` : ''}
    <pre class="hint" style="white-space:pre-wrap;margin:10px 0">${esc(r.details)}</pre><div class="hint">${esc(r.hint || '')}</div>
    <label class="hint" for="rc-file" style="display:block;margin:12px 0 4px">Чек об оплате (фото или PDF)</label>
    <input class="search" id="rc-file" type="file" accept="image/*,application/pdf" style="margin:0">
    <div style="margin-top:12px">${btn('📎 Прикрепить чек', 'pReceipt', { ym, method, amount: r.amount, periods: r.periods })}${btn('Прикреплю позже', 'closeSheet', {}, 'ghost')}</div>`); return; }
    if (r.ok) { render(); toast(r.duplicate ? 'Уведомление уже отправлено' : 'Администратор получил уведомление'); return; }
  } catch (e) { closeSheet(); toast(errText(e)); }
  finally { state.ui.paying = false; }
};

/* ── Занятия ─────────────────────────────────────────────────────────── */
/* Календарь месяца: точка на занятие, цвет — группа или индивидуальное. Тап ведёт к дню в журнале. */
const WD_SHORT = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс'];
function calendar(period, byDay, picked = '') {
  const [y, m] = period.split('-').map(Number);
  const days = new Date(y, m, 0).getDate();
  const lead = (new Date(y, m - 1, 1).getDay() + 6) % 7;      // неделя с понедельника
  const today = new Date().toISOString().slice(0, 10);
  const cells = WD_SHORT.map(w => `<div class="wd">${w}</div>`);
  for (let i = 0; i < lead; i++) cells.push('<div class="d empty"></div>');
  for (let day = 1; day <= days; day++) {
    const date = `${period}-${String(day).padStart(2, '0')}`;
    const items = byDay[date] || [];
    const dots = items.slice(0, 4).map(l => `<i class="${l.type === 'group' ? '' : 'solo'}"></i>`).join('');
    const cls = `d${items.length ? '' : ' empty'}${date === today ? ' today' : ''}${date === picked ? ' on' : ''}`;
    cells.push(items.length
      ? `<button class="${cls}" data-act="pDayPick" data-p='${esc(JSON.stringify({ d: date }))}'>${day}<span class="dots">${dots}</span></button>`
      : `<div class="${cls}">${day}</div>`);
  }
  return `<div class="cal">${cells.join('')}</div>`;
}
ACT.pDayPick = ({ d }) => { state.ui.pDay = state.ui.pDay === d ? '' : d; render(); };
ACT.pDayReset = () => { state.ui.pDay = ''; render(); };

/* Месяцы родителя: кабинет работает с сентября 2026 — раньше historySince чипов нет. */
const pMonthChips = (go, cur, p) => {
  const since = (state.me && state.me.historySince) || '';
  const months = lastPeriods(3).filter(m => !since || m >= since);
  return months.length > 1 ? `<div class="chips">${months.map(m => `<button class="chip" aria-pressed="${m === cur}" data-go="${go}" data-p='${esc(JSON.stringify({ ...p, ym: m }))}' data-replace="1">${MON_NOM[+m.slice(5) - 1]}</button>`).join('')}</div>` : '';
};
SCREENS['p.lessons'] = async ({ ym }) => {
  const period = ym || lastPeriods(1)[0];
  const d = await api(`/lessons/${kid()}?ym=${period}`);
  // здесь только расписание: ни сумм, ни статусов оплаты — деньги живут в «Счетах»
  const teachers = [];
  d.lessons.forEach(l => { if (!teachers.some(t => t[0] === l.teacherId)) teachers.push([l.teacherId, l.teacher]); });
  const cur = teachers.some(t => t[0] === state.ui.pTeacher) ? state.ui.pTeacher : '';
  const shown = cur ? d.lessons.filter(l => l.teacherId === cur) : d.lessons;
  const chips = teachers.length > 1
    ? chipsAct('pTeacher', cur, [['', `Все · ${d.lessons.length}`],
        ...teachers.map(([id, name]) => [id, `${esc(plainName(name))} · ${d.lessons.filter(l => l.teacherId === id).length}`])])
    : '';
  const byDay = {};
  shown.forEach(l => (byDay[l.date] = byDay[l.date] || []).push(l));
  const day = byDay[state.ui.pDay] ? state.ui.pDay : '';
  const inView = day ? byDay[day] : shown;
  const days = Object.keys(byDay).sort((a, b) => (a < b ? 1 : -1));
  const minutes = inView.reduce((a, l) => a + l.durationMin, 0);
  const hours = `${Math.floor(minutes / 60)} ч${minutes % 60 ? ` ${minutes % 60} мин` : ''}`;
  const dayBlock = dd => `<div class="eyebrow" id="d-${dd}">${fdate(dd)}</div>${list(byDay[dd].map(l => cell({
    lead: l.type === 'group' ? '👥' : '👤', plain: true,
    t: esc(l.group || l.teacher),
    s: `${l.durationMin} мин${l.group ? ` · ${esc(l.teacher)}` : ''}`,
  })))}`;
  return { title: 'Занятия', html: `
    ${kidChips('p.lessons', { ym: period })}
    ${pMonthChips('p.lessons', period, {})}
    ${chips}
    ${shown.length ? `<div class="card pad" style="margin-bottom:10px">
        <div style="font-weight:700">${day ? `${fdate(day)} · ` : ''}${plural(inView.length, ['занятие', 'занятия', 'занятий'])} · ${hours}</div>
        ${day ? '<div class="hint">показан один день — нажмите ещё раз, чтобы вернуть месяц</div>' : ''}
        <div style="margin-top:10px">${calendar(period, byDay, day)}</div>
        <div class="hint" style="margin-top:6px"><i style="display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--accent);vertical-align:middle"></i> группа · <i style="display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--ok);vertical-align:middle"></i> индивидуальное</div>
        ${day ? `<div style="margin-top:10px">${btn('✕ Весь месяц', 'pDayReset', {}, 'ghost')}</div>` : ''}
      </div>${(day ? [day] : days).map(dayBlock).join('')}`
      : empty(cur ? 'У этого педагога занятий в месяце нет' : 'В этом месяце занятий не было')}
    <p class="hint" style="margin-top:8px">Это расписание занятий. Суммы и оплата — во вкладке «Счета».</p>` };
};
ACT.pTeacher = ({ v }) => { state.ui.pTeacher = v; state.ui.pDay = ''; render(); };

/* ── Дневник ─────────────────────────────────────────────────────────── */
SCREENS['p.diary'] = async ({ ym }) => {
  const period = ym || lastPeriods(1)[0];
  let d;
  try { d = await api(`/diary/${kid()}?ym=${period}`); }
  catch (e) { return { title: 'Дневник', html: empty('Дневник недоступен', `<p class="hint" style="margin:0">${esc(errText(e))}</p>`) }; }
  // задания педагогов (домашние группе и спортсмену) с оценкой за выполнение — у всех детей (15.10.2026)
  const hw = d.homework || [];
  // класс и разряд бальника — цель ребёнка-спортсмена (решение владельца 08.11.2026), присваивает педагог
  const danceBlock = danceLine(d.dance) || birthLine(d.birth) ? `<div class="card pad" style="margin-bottom:10px"><div class="hint">${[birthLine(d.birth), danceLine(d.dance)].filter(Boolean).join('<br>')}</div></div>` : '';
  const hwBlock = hw.length ? `<div class="eyebrow">Задания педагога</div>${list(hw.map(t => cell({
    lead: t.grade ? '⭐' : t.status === 'open' ? '📋' : '✔️', plain: true, cls: 'wrap', t: `${t.number ? `<b>Задание №${t.number}</b> · ` : ''}${esc(t.exercise)}`,
    s: [fdate(t.createdAt.slice(0, 10)), t.teacher ? esc(t.teacher) : '', t.minutes ? `${t.minutes} мин` : '', t.comment ? esc(t.comment) : '', t.videos ? `📹 видео: ${t.videos}` : ''].filter(Boolean).join(' · ')
      + (t.gradeComment ? `<br>📝 ${esc(t.gradeComment)}` : ''),
    r: t.grade ? `<b>${t.grade}/${t.scale || 5}</b>` : t.status === 'open' ? pill('задано', 'acc') : pill('закрыто', 'mute'),
  })))}` : '';
  if (!d.athlete && !d.entries.length) {
    return { title: 'Дневник', html: `${kidChips('p.diary', { ym: period })}${danceBlock}${compBlock(d.competitions)}
      ${hwBlock || empty('Заданий пока нет', '<p class="hint" style="margin:0">Здесь появятся домашние задания педагога и оценки за их выполнение. Дневник тренировок ведут ученики спортивных групп в кабинете спортсмена.</p>')}` };
  }
  const st = d.stats;
  const topics = Object.entries(st.byTopic || {}).sort((a, b) => b[1] - a[1]);
  return { title: 'Дневник', html: `
    ${kidChips('p.diary', { ym: period })}${danceBlock}${compBlock(d.competitions)}
    ${pMonthChips('p.diary', period, {})}
    <div class="kpis">${kpi(st.sessions, 'тренировок')}${kpi(st.minutes + ' мин', 'всего')}</div>
    <div class="kpis" style="margin-top:10px">${kpi(st.avgGrade ? st.avgGrade.toFixed(1) : '—', 'средняя оценка', 'ok')}${kpi(st.points, `очки${d.place ? ` · ${d.place <= 3 ? `${d.placeIcon} ` : ''}${d.place} место` : ''}`)}</div>
    ${topics.length ? `<div class="eyebrow">По танцам</div>${list(topics.map(([t, m]) => cell({ t: esc(t), r: `${Math.round(m)} мин` })))}` : ''}
    <div class="eyebrow">Тренировки</div>
    ${d.entries.length ? list(d.entries.map(e => cell({
      lead: e.grade ? '⭐' : '📝', plain: true, cls: 'wrap',
      t: `${fdate(e.date)} · ${e.minutes} мин`,
      s: `${esc(e.topics.join(', ') || 'без темы')}${e.comment ? ` · ${esc(e.comment)}` : ''}${e.gradeComment ? `<br>📝 ${esc(e.gradeComment)}${e.gradedBy ? ` — ${esc(e.gradedBy)}` : ''}` : ''}`,
      r: e.grade ? `<b>${e.grade}/5</b>` : pill('без оценки', 'mute'),
    }))) : empty('Записей за месяц нет', '<p class="hint" style="margin:0">Ребёнок записывает тренировки сам в боте</p>')}
    ${hwBlock}` };
};
