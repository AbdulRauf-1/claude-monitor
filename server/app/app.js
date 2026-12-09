'use strict';
/* Claude usage monitor - the app (v3). Plain JavaScript, no build step.
   Data: GET /api/v3/state (engine v3 via server/store.py). Edits: POST /api/v3/*. */

const S = { data: null, error: null, busy: false, me: '', loadedAt: 0, open: new Set(), ovView: 'cards', lapFilter: 'all', lapQuery: '',
  pages: {}, healthTopic: 'all', accPlan: 'all', accQuery: '', ovMore: 0 };
try { S.me = localStorage.getItem('cum3.me') || ''; S.ovView = localStorage.getItem('cum.ovView') === 'table' ? 'table' : 'cards'; } catch (e) {}
const main = document.getElementById('main');

// ------------------------------------------------------------------ helpers
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
// defence in depth (2026-11-20): values that go into class="" or href="" are held to what they can be
const levelOf = x => (['bad', 'warn', 'info'].includes(x) ? x : 'info');
const markOfClass = m => (m === 'read' || m === 'hidden' ? m : '');
const localHref = h => (typeof h === 'string' && /^\/(?![\/\\])[^\s\\]*$/.test(h) ? h : '');
const cssv = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const r0 = n => Math.round(n);
function pct(n, signed) {
  if (n === null || n === undefined || isNaN(n)) return '—';
  const v = Math.abs(n) < 10 ? Math.round(n * 10) / 10 : Math.round(n);
  if (n > 0 && n < 0.1) return (signed ? '+' : '') + '<0.1%';
  return (signed && n > 0 ? '+' : '') + v + '%';
}
// A week without a reading from Claude (2026-12-02, indigo: 49% shown all night, Claude's first reading 41%):
// the laptops' figures are a range, "41–49%" - the low end is the same use against a limit 25% bigger.
const pctRange = (lo, hi) => lo === null || lo === undefined || hi === null || hi === undefined || hi - lo < 0.05 ? pct(hi)
  : pct(lo).replace('%', '') + '–' + pct(hi);
const lapPct = d => d && d.percent_low !== null && d.percent_low !== undefined ? pctRange(d.percent_low, d.percent) : pct(d && d.percent);
const hasRange = w => !!w && w.range_low !== null && w.range_low !== undefined;
const RANGE_LINE = 'From the monitored laptops; use outside the monitor (chat, others) comes on top';
const money = n => n === null || n === undefined ? '—' : '$' + (n >= 100 ? Math.round(n).toLocaleString() : n.toFixed(2));
// $ only where a column says "API-equivalent" (and the plan budget itself)
const usd = n => `<span class="usd">${money(n)}</span>`;
// time left / time ago, short: "2 days 3 h", "3 h 52 min", "52 min"
function spanText(ms) {
  const s = Math.max(ms, 0) / 1000;
  let d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.round(s % 3600 / 60);
  if (m === 60) { h += 1; m = 0; }
  if (h === 24) { d += 1; h = 0; }
  if (d) return d + (d === 1 ? ' day' : ' days') + (h ? ' ' + h + ' h' : '');
  if (h) return h + ' h' + (m ? ' ' + m + ' min' : '');
  return Math.max(m, 1) + ' min';
}
// the exact time, for hovering over a "resets in" / "ago"
const tip = iso => iso ? ` title="${esc(when(iso))}"` : '';
// a short span for a range: "7 h", "2 days", "40 min"
function spanShort(ms) {
  const m = Math.max(ms, 0) / 60000;
  if (m < 60) return Math.max(Math.round(m), 1) + ' min';
  if (m < 24 * 60) return Math.round(m / 60) + ' h';
  const d = Math.floor(m / 1440), h = Math.round((m - d * 1440) / 60);
  return d + (d === 1 ? ' day' : ' days') + (h ? ' ' + h + ' h' : '');
}
// When an account's week resets. Seen only to within hours (the desktop app
// read before and after it, hours apart): the range, never a made-up hour
// (2026-11-03, claude-denim: "resets in 17 h" when it was 7 to 23 h).
// -> { text, short, title, range }
function weekReset(w) {
  if (!w || !w.window_known || !w.resets_at) return null;
  const r = w.resets_range;
  if (r) {
    const lo = new Date(r[0]).getTime(), hi = new Date(r[1]).getTime(), now = Date.now();
    const title = `Not seen to the hour yet: between ${when(r[0])} and ${when(r[1])}. The next reading after it shows the exact time.`;
    if (now < lo) return { text: `${spanShort(lo - now)} – ${spanShort(hi - now)}`, title, range: true };
    if (now < hi) return { text: `now (by ${spanShort(hi - now)})`, title, range: true, now: true };
  }
  return { text: until(w.resets_at), title: when(w.resets_at), range: false };
}
const resetSpan = (w, bold, lead = 'Resets in') => {
  const x = weekReset(w);
  if (!x) return '';
  const t = bold ? `<b>${esc(x.text)}</b>` : esc(x.text);
  return `<span title="${esc(x.title)}">${x.now ? 'Resetting ' + t : `${lead} ${t}`}${x.range ? ' <span class="chip" style="font-size:11px">range</span>' : ''}</span>`;
};
const until = iso => spanText(new Date(iso) - Date.now());
function ago(iso) {
  if (!iso) return 'never';
  const s = (Date.now() - new Date(iso)) / 1000;
  if (s < 90) return 'just now';
  return spanText(s * 1000) + ' ago';
}
function when(iso) {
  if (!iso) return '—';
  const d = new Date(iso), now = new Date();
  const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  const tom = new Date(now); tom.setDate(now.getDate() + 1);
  const yest = new Date(now); yest.setDate(now.getDate() - 1);
  if (d.toDateString() === now.toDateString()) return 'today ' + time;
  if (d.toDateString() === tom.toDateString()) return 'tomorrow ' + time;
  if (d.toDateString() === yest.toDateString()) return 'yesterday ' + time;
  return d.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' }) + ' ' + time;
}
function localInput(iso) {
  if (!iso) return '';
  const d = new Date(iso), p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
const COLORS = ['--c1', '--c2', '--c3', '--c4', '--c5', '--c6', '--c7'];
const REMOVED = '_removed';
function colorOf(deviceId) {
  if (deviceId === REMOVED) return cssv('--line-strong');
  const i = (S.data.devices || []).findIndex(d => d.device_id === deviceId);
  return cssv(COLORS[(i < 0 ? 0 : i) % COLORS.length]);
}
// ------------------------------------------------------------------ pages of a list, tiles
// Lists are drawn whole and the rows off the current page are hidden, so a
// search still finds every row; the pager shows "1-10 of 19" and the pages.
const PAGE = { ov: 6, health: 12, laptops: 10, setup: 10, accounts: 10 };
function pageOf(key, total) {
  const size = PAGE[key], last = Math.max(Math.ceil(total / size) - 1, 0);
  const p = Math.min(Math.max(S.pages[key] || 0, 0), last);
  return { p, last, from: p * size, to: Math.min((p + 1) * size, total), size };
}
// is row i (of the rows shown) on the current page?
const onPage = (key, i, total) => { const g = pageOf(key, total); return i >= g.from && i < g.to; };
function pager(key, total, noun, always) {
  const g = pageOf(key, total);
  if (total <= g.size && !(always && total)) return `<nav class="pager" data-pager="${key}"${always ? ` data-always="1"` : ''} hidden></nav>`;
  const b = (n, label, aria) => `<button type="button" data-page="${key}:${n}"${n === g.p ? ' aria-current="page"' : ''}${aria ? ` aria-label="${aria}"` : ''}${n < 0 || n > g.last ? ' disabled' : ''}>${label}</button>`;
  const nums = [];
  for (let n = 0; n <= g.last; n++) nums.push(b(n, n + 1, 'Page ' + (n + 1)));
  return `<nav class="pager" data-pager="${key}"${always ? ` data-always="1"` : ''} aria-label="Pages"><span>${g.from + 1}–${g.to} of ${total} ${esc(noun)}</span>
    ${b(g.p - 1, '‹', 'Previous page')}${nums.join('')}${b(g.p + 1, '›', 'Next page')}</nav>`;
}
// summary tiles at the top of a page: [label, value, note, tone]
const tiles = list => `<div class="tiles">${list.map(([k, v, note, tone]) =>
  `<div class="tile ${tone || ''}"><span class="k">${esc(k)}</span><b class="v num">${v}</b><span class="tnote">${note}</span></div>`).join('')}</div>`;

const acct = id => (S.data.accounts || []).find(a => a.account_id === id);
const dev = id => (S.data.devices || []).find(d => d.device_id === id);
const devName = id => id === REMOVED ? 'Removed laptops' : (dev(id) || {}).label || id;
const TIER = t => (S.data.tiers || {})[t] || t;

function planText(a) {
  if (a.tier) return TIER(a.tier) + (a.tier_source === 'reported' ? ' (from Claude)' : a.tier_source === 'detected' ? ' (detected)' : a.tier_source === 'override' ? ' (set by you)'
    : a.tier_source === 'changed' ? (a.tier_confidence === 'low' ? ' (plan changed - confirm it)' : ' (plan changed)')
    : a.tier_source === 'assumed' ? ' (assumed - pick its plan)' : '');
  return a.tier_at_least ? `Plan unknown (at least ${TIER(a.tier_at_least)})` : 'Plan unknown';
}
// The account's % now, when it has provably grown since the last /usage
// reading (tracked use after it); null when the reading is still current.
function grown(w) {
  if (!w || w.over_limit || w.reported === null || w.reported === undefined) return null;
  const now = w.account_now_at_least;
  return now !== null && now !== undefined && now - w.reported >= 0.5 ? now : null;
}
// The account's weekly figure as one value + a note: the /usage reading, or
// what the monitored laptops alone prove when there is no reading.
// A week that started in the last 2 days (2026-11-09: after Saturday's reset an
// account "shifted to 0%" with nothing saying why): when it reset, and where
// the week before ended (Claude's last reading of it).
const NEW_WEEK = 48 * 3600e3;
function newWeek(w) {
  if (!w || !w.window_known || !w.window_start) return null;
  const start = new Date(w.window_start).getTime();
  if (!(Date.now() - start < NEW_WEEK && Date.now() >= start)) return null;
  const r = w.resets_range ? w.resets_range.map(x => new Date(new Date(x).getTime() - 7 * 864e5).toISOString()) : null;
  return { since: w.window_start, range: r, last: w.last_week && w.last_week.percent !== null && w.last_week.percent !== undefined ? w.last_week.percent : null };
}
// when it reset: "1 day ago", or "14 h - 35 h ago" when not seen to the hour (exact times on hover)
const resetAgo = n => n.range ? `${spanShort(Math.max(Date.now() - new Date(n.range[1]), 0))} – ${spanShort(Date.now() - new Date(n.range[0]))} ago` : ago(n.since);
const resetTip = n => n.range ? ` title="${esc(`Not seen to the hour yet: between ${when(n.range[0])} and ${when(n.range[1])}`)}"` : tip(n.since);
const lastWeekText = n => n && n.last !== null ? (n.last >= 99.5 ? 'last week reached its limit' : 'last week ended at ' + pct(n.last)) : '';
const newWeekChip = w => { const n = newWeek(w); return n ? `<span class="chip accent"${resetTip(n)}>New week · reset ${esc(resetAgo(n))}</span>` : ''; };
const newWeekLine = w => { const n = newWeek(w); return n ? ['New week · reset ' + resetAgo(n), lastWeekText(n)].filter(Boolean).join(' · ') : ''; };
// (v4.72, the admin: "we don't know even if the data shown is correct") how far an estimate may be from Claude's next
// reading: back-tested on 68 live moments where Claude gave a new weekly reading (21 days, 2026-12-09) - the miss grew
// with the points estimated since the last reading; 1 + 0.2 x those points held for 55 of 68 (81%)
const MARGIN_K = 0.2;
function marginOf(w) {
  const g = grown(w);
  if (g === null || w.reported === null || w.reported === undefined) return null;
  return Math.max(1, Math.round(1 + MARGIN_K * Math.max(g - w.reported, 0)));
}
const MARGIN_TIP = m => `usually within ${m} point${m === 1 ? '' : 's'} of Claude's next reading (back-tested: 4 of 5 readings fell within)`;
function acctFigure(w) {
  if (!w) return { text: '—', note: '', value: null };
  if (w.over_limit) return { text: '100%', note: 'limit reached', value: Math.max(w.account_now_at_least || 100, 100) };
  // the figure is where the account is NOW: the last exact reading plus
  // everything used since (counted message by message); the exact reading
  // and its age are in the note. An exact reading that is still current is
  // shown as it is.
  const g = grown(w);
  const src = 'exact ' + pct(w.reported) + ' ' + ago(w.reported_at) + (w.reported_source === 'desktop' ? ' (desktop app)' : '');
  if (w.near_limit) return { text: '≈ 99%', note: 'near the limit, estimated from every message · ' + src, value: 99 };
  if (g !== null) return { text: '≈ ' + pct(g), note: 'estimated from every message · ' + src + ' · ' + MARGIN_TIP(marginOf(w)), value: g, margin: marginOf(w) };
  if (w.reported !== null && w.reported !== undefined) return { text: pct(w.reported), exact: true,
    note: (w.reported_source === 'desktop' ? 'exact, desktop app ' : 'exact, Claude\'s reading ') + ago(w.reported_at), value: w.reported };
  if (hasRange(w) && w.tracked_percent > 0)
    return { text: pctRange(w.range_low, w.tracked_percent), range: true, note: 'estimated from the monitored laptops: Claude hasn\'t read this account since its week reset, and its limit can be up to 25% bigger than its plan\'s average; use outside the monitor (Claude chat, laptops without it) comes on top', value: w.tracked_percent };
  if (w.tracked_percent !== null && w.tracked_percent !== undefined && w.tracked_percent > 0)
    return { text: '≈ ' + pct(w.tracked_percent), note: 'estimated from every message (no exact reading this week yet)', value: w.tracked_percent };
  // just reset and nobody has used it since: the new week is at 0%
  if (newWeek(w) && !(w.tracked_units > 0))
    return { text: '0%', note: 'no laptop with the monitor has used it since the week reset, and Claude hasn\'t sent a reading of the new week yet: use elsewhere (Claude chat, laptops without the monitor or whose monitor isn\'t reporting) isn\'t seen', value: 0 };
  return { text: '—', note: 'no reading yet', value: null };
}
function shortNote(w) {
  if (!w) return '';
  if (w.over_limit) return 'limit reached';
  if (w.near_limit) return 'near the limit · exact ' + pct(w.reported) + ' ' + ago(w.reported_at);
  if (grown(w) !== null) return 'exact ' + pct(w.reported) + ' ' + ago(w.reported_at) + ' · ±' + marginOf(w);
  if (w.reported !== null && w.reported !== undefined) return 'exact · ' + ago(w.reported_at);
  // (2026-12-01) say since when there is no reading from Claude, like the others say when theirs was
  if (w.tracked_percent > 0) return newWeek(w) ? 'estimated · reset ' + resetAgo(newWeek(w)) + ', no reading since' : 'estimated · no reading this week';
  if (newWeek(w) && !(w.tracked_units > 0)) return 'no monitored use · no reading from Claude';
  return 'no reading yet';
}
function readingSource(a) {
  const r = (a.readings || []).find(x => x.kind === 'weekly');
  if (!r) return { cls: '', text: 'no reading this week' };
  const fresh = Date.now() - new Date(r.at) < 3 * 3600e3;
  if (r.source === 'terminal') return { cls: fresh ? 'good' : '', text: (fresh ? 'automatic' : 'automatic, ' + ago(r.at)) };
  if (r.source === 'desktop') return { cls: fresh ? 'good' : '', text: 'automatic (desktop app), ' + ago(r.at) };
  return { cls: '', text: 'typed ' + ago(r.at) };
}
// a share of the whole as a whole %, but never "0%" for something used
const share = f => f > 0 && f < 0.005 ? '<1%' : r0(f * 100) + '%';
const MODEL_COLORS = ['--m1', '--m2', '--m3', '--m4', '--m5', '--m6'];
function modelColor(name) {
  const all = [];
  for (const a of S.data.accounts || []) for (const m of a.models || []) if (!all.includes(m.model)) all.push(m.model);
  all.sort();
  const i = all.indexOf(name);
  return cssv(MODEL_COLORS[(i < 0 ? 0 : i) % MODEL_COLORS.length]);
}
// tokens: 1.2B / 12.4M / 845K
const num = n => n === null || n === undefined ? '—' : n >= 1e9 ? (n / 1e9).toFixed(1) + 'B' : n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? r0(n / 1e3) + 'K' : String(r0(n));
function modelBar(models) {
  if (!models || !models.length) return '<span class="muted">—</span>';
  return `<div class="bar thin">${models.filter(m => m.share > 0.004).map(m => `<span title="${esc(m.model)} ${r0(m.share * 100)}%" style="width:${m.share * 100}%;background:${modelColor(m.model)}"></span>`).join('')}</div>`;
}
function modelTable(models, opts = {}) {
  if (!models || !models.length) return '<p class="small">No usage this week.</p>';
  return `<div class="tablewrap"><table><thead><tr>${opts.account ? '<th>Account</th>' : ''}<th>Model</th><th class="r">Messages</th><th class="r">Tokens</th><th class="r">Cache read</th><th class="r">API-equiv. ($)</th>${opts.noPercent ? '' : '<th class="r">% of weekly limit</th>'}<th class="r">Share</th></tr></thead><tbody>${models.map(m => `<tr>
    ${opts.account ? `<td>${esc((acct(m.account_id) || {}).name || m.account_id)}</td>` : ''}
    <td><i class="sw" style="background:${modelColor(m.model)}"></i> ${esc(m.model)}</td>
    <td class="r">${m.messages.toLocaleString()}</td><td class="r" title="input ${num(m.input)} · output ${num(m.output)} · cache write ${num(m.cache_write)}">${num(m.tokens)}</td>
    <td class="r">${num(m.cache_read)}</td><td class="r">${usd(m.usd)}</td>${opts.noPercent ? '' : `<td class="r"><b>${pct(m.percent)}</b></td>`}<td class="r">${share(m.share)}</td></tr>`).join('')}</tbody></table></div>
    <p class="small">Tokens = input + output + cache writes (cache reads, usually most of the raw count, are shown apart and cost about a tenth).${opts.noPercent ? ' Each account has its own limit, so the % of a limit is on the page of each account.' : ' % of weekly limit = the API-equivalent cost of the model / the weekly budget of the plan.'}</p>`;
}
function modelChart(a) {
  const ms = a.model_series, w = a.weekly;
  if (!ms || !ms.t || ms.t.length < 2) return '';
  const names = Object.keys(ms.models || {}).filter(k => ms.models[k].some(v => v));
  if (!names.length || ms.unit !== 'percent') return '';         // % only (no plan known: the table has tokens)
  const W = Math.max(main.clientWidth - 90, 280), H = 200, P = { l: 46, r: 12, t: 12, b: 26 };
  const pw = W - P.l - P.r, ph = H - P.t - P.b;
  const t0 = new Date(w.window_start).getTime(), t1 = w.resets_at ? new Date(w.resets_at).getTime() : Date.now();
  let ymax = 0;
  for (const k of names) for (const v of ms.models[k]) ymax = Math.max(ymax, v || 0);
  const isPct = ms.unit === 'percent';
  ymax = isPct ? Math.min(100, Math.max(5, Math.ceil(ymax * 1.25 / 5) * 5)) : Math.max(1, ymax * 1.2);
  const x = t => P.l + (t - t0) / (t1 - t0) * pw, y = v => P.t + ph - Math.min(v, ymax) / ymax * ph;
  let g = '';
  for (let i = 0; i <= 2; i++) {
    const v = ymax * i / 2;
    g += `<line x1="${P.l}" y1="${y(v)}" x2="${W - P.r}" y2="${y(v)}" stroke="${cssv('--line')}" ${i ? 'stroke-dasharray="2 5"' : ''}/>`;
    g += `<text x="${P.l - 7}" y="${y(v) + 4}" text-anchor="end">${r0(v)}%</text>`;
  }
  const d = new Date(t0); d.setHours(24, 0, 0, 0);
  for (; d.getTime() < t1; d.setDate(d.getDate() + 1)) {
    const today = d.toDateString() === new Date().toDateString(), xm = x(d.getTime() + 43200000);
    if (xm < W - P.r) g += `<text x="${xm}" y="${H - 7}" text-anchor="middle" style="${today ? 'fill:var(--text);font-weight:600' : ''}">${today ? 'Today' : d.toLocaleDateString([], { weekday: 'short' })}</text>`;
  }
  for (const k of names) {
    const pts = ms.t.map((t, i) => [new Date(t).getTime(), ms.models[k][i]]);
    g += `<polyline points="${pts.map(p => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(' ')}" fill="none" stroke="${modelColor(k)}" stroke-width="2.6" stroke-linejoin="round"><title>${esc(k)}</title></polyline>`;
  }
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" role="img" aria-label="Use of the weekly limit by model this week">${g}</svg>
    <div class="legend">${names.map(k => `<span><i class="sw" style="background:${modelColor(k)}"></i>${esc(k)}</span>`).join('')}</div>`;
}

function confidence(w) {
  if (!w || w.status === 'not_measured') return { cls: '', text: 'Not measured yet' };
  if (w.confidence === 'high') return { cls: 'good', text: w.status === 'calculated_plan_detected' ? 'Calculated · plan detected' : 'Calculated' };
  if (w.confidence === 'medium') return { cls: 'accent', text: 'Calculated · fair' };
  return { cls: 'warn', text: 'Upper estimate' };
}
function confidenceWhy(w, a) {
  if (!w || w.status === 'not_measured') {
    if (!a.tier) return 'This account\'s plan isn\'t known yet, so its budget can\'t be worked out. Set the plan below (once), or use Claude Code in a terminal on it.';
    return 'There isn\'t a usable measurement of the plan budget yet: it comes from Claude\'s own readings as they arrive.';
  }
  if (w.confidence === 'low') return 'Measured only from typed readings on shared accounts, so this laptop\'s figure is an upper limit - it may be lower, never higher. Terminal Claude Code anywhere, or the monitor on every laptop using this account, makes it exact.';
  return '';
}
function status(s) {
  return { reporting: ['good', 'Reporting'], late: ['warn', 'Late'], silent: ['bad', 'Silent'], never: ['idle', 'Never reported'] }[s] || ['idle', s];
}
function paceOf(w) {
  if (!w || !w.window_known || w.reported === null || !w.reported_at) return null;
  // from where the account is now (the reading plus everything used since)
  const now_ = Math.max(w.account_now_at_least ?? w.reported, w.reported);
  const t0 = new Date(w.window_start).getTime(), t1 = new Date(w.resets_at).getTime(), tr = Date.now();
  const el = (tr - t0) / (t1 - t0);
  if (el < 0.05) return null;
  const proj = now_ / el;
  if (proj > 100 && now_ < 100) {
    const out = new Date(t0 + (t1 - t0) * (100 / proj));
    return { cls: 'bad', text: `At this pace the account runs out in ${spanText(out - Date.now())}, ${spanText(t1 - out)} before the reset.` };
  }
  if (now_ >= 99.5) return null;
  return { cls: proj > 85 ? 'warn' : 'good', text: `At this pace the account ends the week ${stale(w) ? 'at least ' : ''}around ${r0(proj)}%.` };
}
// The last % from /usage is old while the account kept being used: others
// (without the monitor) may have used more since. -> hours old, or null.
function stale(w) {
  if (!w || !w.window_known || w.over_limit || w.reported === null || w.reported === undefined || !w.reported_at) return null;
  const h = (Date.now() - new Date(w.reported_at)) / 3600e3;
  const grew = (w.account_now_at_least ?? w.reported) - w.reported;
  return (h > 3 && grew >= 0.5) || h > 12 ? h : null;
}
function staleNote(a, w) {
  const h = stale(w);
  if (h === null) return '';
  const age = h < 48 ? r0(h) + ' hours' : r0(h / 24) + ' days';
  return `<div class="note info stale"><b>Estimated, updated with every message.</b> The last exact reading (${pct(w.reported)}) is ${age} old; since then this account's monitored laptops used ${pct((w.account_now_at_least ?? w.reported) - w.reported)} more, counted message by message${w.not_tracked_percent >= 0.5 ? ' (Claude chat and laptops without the monitor come on top)' : ''}. The next exact reading arrives by itself when the Claude desktop app on one of its laptops runs its own check (it pauses that check when its tray icon wasn't opened for a day).
    ${writes() ? `<details class="small"><summary>Enter an exact % yourself (optional)</summary>${readingForm(a, 'weekly', true)}</details>` : ''}</div>`;
}
// the account's current 5-hour window end, from the laptops' windows
function fiveEndFor(aid) {
  let end = null;
  for (const d of S.data.devices || []) for (const w of d.five_hour || [])
    if (w.current && w.account_id === aid && (!end || w.end < end)) end = w.end;
  return end;
}
// one admin: sees every page and changes everything the server allows (CUM_DASHBOARD_WRITES=1)
const writes = () => !!(S.data && S.data.writes_enabled);

// ------------------------------------------------------------------ ring
function ring(parts, total, center, sub, size = 190) {
  const R = size * 0.4, C = 2 * Math.PI * R, cx = size / 2, sw = size * 0.1;
  let off = 0, segs = '';
  for (const p of parts) {
    const len = Math.max(Math.min(p.value, 100 - off), 0);
    if (len <= 0) continue;
    segs += `<circle cx="${cx}" cy="${cx}" r="${R}" fill="none" stroke="${p.color}" stroke-width="${sw}"
      stroke-dasharray="${(C * len / 100).toFixed(1)} ${C.toFixed(1)}" stroke-dashoffset="${(-C * off / 100).toFixed(1)}"
      transform="rotate(-90 ${cx} ${cx})"><title>${esc(p.label)}: ${pct(p.value)}</title></circle>`;
    off += len;
  }
  return `<svg viewBox="0 0 ${size} ${size}" width="${size}" height="${size}" role="img" aria-label="${esc(sub)} ${esc(center)}">
    <circle cx="${cx}" cy="${cx}" r="${R}" fill="none" stroke="${cssv('--track')}" stroke-width="${sw}"/>${segs}
    <text x="${cx}" y="${cx + 2}" text-anchor="middle" style="font-size:${size * 0.19}px;font-weight:700;fill:var(--text)">${esc(center)}</text>
    <text x="${cx}" y="${cx + size * 0.13}" text-anchor="middle" style="font-size:12.5px;fill:var(--text-2)">${esc(sub)}</text></svg>`;
}

// ------------------------------------------------------------------ chart
function weekChart(a, opts = {}) {
  const w = a.weekly, se = a.series;
  if (!se || !se.t || se.t.length < 2) return '';
  const ids = Object.keys(se.devices || {}).filter(id => (se.devices[id] || []).some(v => v !== null));
  const reads = (se.readings || []).filter(r => r.percent !== null);
  if (!ids.length && !reads.length) return `<p class="small">No usage on this account in the current week yet.</p>`;
  const W = Math.max((opts.width || main.clientWidth - 90), 280), H = opts.height || 210;
  const P = { l: 40, r: 12, t: 12, b: 26 };
  const pw = W - P.l - P.r, ph = H - P.t - P.b;
  const t0 = new Date(w.window_start).getTime();
  const t1 = w.resets_at ? new Date(w.resets_at).getTime() : Date.now();
  let ymax = 0;
  for (const id of ids) for (const v of se.devices[id]) if (v !== null) ymax = Math.max(ymax, v);
  for (const r of reads) ymax = Math.max(ymax, r.percent);
  if (w.account_now_at_least) ymax = Math.max(ymax, w.account_now_at_least);
  ymax = Math.min(100, Math.max(10, Math.ceil(ymax * 1.25 / 10) * 10));
  const x = t => P.l + (t - t0) / (t1 - t0) * pw;
  const y = v => P.t + ph - Math.min(v, ymax) / ymax * ph;
  let g = '';
  for (let i = 0; i <= 2; i++) {
    const v = ymax * i / 2;
    g += `<line x1="${P.l}" y1="${y(v)}" x2="${W - P.r}" y2="${y(v)}" stroke="${cssv('--line')}" ${i ? 'stroke-dasharray="2 5"' : ''}/>`;
    g += `<text x="${P.l - 7}" y="${y(v) + 4}" text-anchor="end">${r0(v)}%</text>`;
  }
  const d = new Date(t0); d.setHours(24, 0, 0, 0);
  for (; d.getTime() < t1; d.setDate(d.getDate() + 1)) {
    const today = d.toDateString() === new Date().toDateString();
    if (x(d.getTime() + 43200000) < W - P.r)
      g += `<text x="${x(d.getTime() + 43200000)}" y="${H - 7}" text-anchor="middle" style="${today ? 'fill:var(--text);font-weight:600' : ''}">${today ? 'Today' : d.toLocaleDateString([], { weekday: 'short' })}</text>`;
  }
  const nowX = x(Date.now());
  if (nowX < W - P.r) g += `<line x1="${nowX}" y1="${P.t}" x2="${nowX}" y2="${P.t + ph}" stroke="${cssv('--line-strong')}" stroke-dasharray="3 3"/>`;
  if (reads.length) {
    const pts = [[t0, 0], ...reads.map(r => [new Date(r.at).getTime(), r.percent])].sort((p, q) => p[0] - q[0]);
    g += `<polyline points="${pts.map(p => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(' ')}" fill="none" stroke="${cssv('--other')}" stroke-width="2.5" stroke-linejoin="round"/>`;
    for (const r of reads) g += `<circle cx="${x(new Date(r.at).getTime())}" cy="${y(r.percent)}" r="3.5" fill="var(--surface)" stroke="${cssv('--other')}" stroke-width="2"><title>Account ${pct(r.percent)} on ${when(r.at)}</title></circle>`;
    const last = pts[pts.length - 1], nowV = w.account_now_at_least;
    if (nowV !== null && nowV !== undefined && nowV - last[1] >= 0.3 && !w.over_limit) {
      g += `<line x1="${x(last[0]).toFixed(1)}" y1="${y(last[1]).toFixed(1)}" x2="${x(Date.now()).toFixed(1)}" y2="${y(nowV).toFixed(1)}" stroke="${cssv('--other')}" stroke-width="2.5" stroke-dasharray="5 4"><title>At least ${pct(nowV)} now (last reading + monitored use since)</title></line>`;
      g += `<circle cx="${x(Date.now()).toFixed(1)}" cy="${y(nowV).toFixed(1)}" r="3.5" fill="${cssv('--other')}"><title>At least ${pct(nowV)} now</title></circle>`;
    }
  }
  for (const id of ids) {
    const hi = !opts.highlight || opts.highlight === id;
    const pts = se.t.map((t, i) => [new Date(t).getTime(), se.devices[id][i]]).filter(p => p[1] !== null);
    g += `<polyline points="${pts.map(p => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(' ')}" fill="none"
      stroke="${colorOf(id)}" stroke-width="${hi ? 3 : 1.8}" stroke-opacity="${hi ? 1 : .55}" stroke-linejoin="round"><title>${esc(devName(id))}</title></polyline>`;
  }
  const legend = [...ids.map(id => `<span><i class="sw" style="background:${colorOf(id)}"></i>${esc(devName(id))}</span>`),
    reads.length ? `<span><i class="sw" style="background:${cssv('--other')}"></i>Whole account (Claude\'s readings; dashed = at least, since the last reading)</span>` : ''].join('');
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" role="img" aria-label="This week's use of the weekly limit, by laptop">${g}</svg>
    <div class="legend">${legend}</div>`;
}

// The account's week, one bar per day: what each laptop used that day (% of
// the week's limit), and on top what Claude's own readings show beyond the
// laptops ("not tracked"). 2026-11-05: under every week chart.
function dayBars(a, opts = {}) {
  const w = a.weekly, se = a.series;
  if (!se || !se.t || se.t.length < 2 || !w.window_start) return '';
  const ts = se.t.map(t => new Date(t).getTime());
  const ids = Object.keys(se.devices || {}).filter(id => (se.devices[id] || []).some(v => v));
  // a laptop's cumulative % at time t (the series is cumulative, every 3 hours)
  const at = (id, t) => { let v = 0; ts.forEach((x, i) => { if (x <= t && se.devices[id][i] !== null) v = se.devices[id][i]; }); return v; };
  // the whole account's % at time t: from the week's start through Claude's readings to now
  const pts = [[new Date(w.window_start).getTime(), 0], ...(se.readings || []).filter(r => r.percent !== null)
    .map(r => [new Date(r.at).getTime(), r.percent])];
  if (w.account_now_at_least !== null && w.account_now_at_least !== undefined) pts.push([Date.now(), w.account_now_at_least]);
  pts.sort((p, q) => p[0] - q[0]);
  const acctAt = t => {
    if (pts.length < 2) return null;
    if (t >= pts[pts.length - 1][0]) return pts[pts.length - 1][1];
    for (let i = 1; i < pts.length; i++) if (t <= pts[i][0]) {
      const [t0, v0] = pts[i - 1], [t1, v1] = pts[i];
      return v0 + (v1 - v0) * (t1 > t0 ? (t - t0) / (t1 - t0) : 1);
    }
    return null;
  };
  const start = new Date(w.window_start).getTime(), now = Date.now();
  const days = [];
  const d0 = new Date(start); d0.setHours(0, 0, 0, 0);
  for (let d = new Date(d0); d.getTime() < now && days.length < 8; d.setDate(d.getDate() + 1)) {
    const a0 = Math.max(d.getTime(), start), a1 = Math.min(d.getTime() + 864e5, now);
    if (a1 <= a0) continue;
    const parts = ids.map(id => [id, Math.max(at(id, a1) - at(id, a0), 0)]).filter(p => p[1] > 0.005);
    const tracked = parts.reduce((t, p) => t + p[1], 0);
    const acct = acctAt(a1) !== null && acctAt(a0) !== null ? Math.max(acctAt(a1) - acctAt(a0), 0) : null;
    const other = acct !== null && pts.length > 2 ? Math.max(acct - tracked, 0) : 0;
    days.push({ d: new Date(d), parts, other, total: tracked + other });
  }
  if (!days.length || !days.some(x => x.total > 0.005)) return '';
  const max = Math.max(...days.map(x => x.total), 1);
  const bars = days.map(x => {
    const segs = x.parts.map(([id, v]) => `<span style="height:${(v / x.total * 100).toFixed(1)}%;background:${colorOf(id)};${opts.highlight && opts.highlight !== id ? 'opacity:.55' : ''}"
        title="${esc(devName(id))}: ${pct(v)} of the week"></span>`).join('') +
      (x.other > 0.005 ? `<span style="height:${(x.other / x.total * 100).toFixed(1)}%;background:${cssv('--other')}" title="Not tracked: ${pct(x.other)} (Claude chat, laptops without the monitor)"></span>` : '');
    const today = x.d.toDateString() === new Date().toDateString();
    return `<div class="d" title="${esc(x.d.toLocaleDateString([], { weekday: 'long' }))}: ${pct(x.total)} of the week"><span class="val">${x.total >= 0.05 ? pct(x.total) : ''}</span>
      <div class="stack" style="height:${Math.max(x.total / max * 100, 1.5).toFixed(1)}%">${segs}</div>
      <span class="lbl"${today ? ' style="color:var(--text);font-weight:600"' : ''}>${today ? 'Today' : esc(x.d.toLocaleDateString([], { weekday: 'short' }))}</span></div>`;
  }).join('');
  const any = days.some(x => x.other > 0.005);
  return `<p class="small" style="margin:12px 0 0">Day by day - % of the week used each day${ids.length > 1 ? ', by laptop' : ''}</p>
    <div class="daybars">${bars}</div>
    <div class="legend">${ids.map(id => `<span><i class="sw" style="background:${colorOf(id)}"></i>${esc(devName(id))}</span>`).join('')}${any ? `<span><i class="sw" style="background:${cssv('--other')}"></i>Not tracked (from Claude's readings)</span>` : ''}</div>`;
}

// ------------------------------------------------------------------ forms
function readingForm(a, kind = 'weekly', compact = false) {
  if (!writes()) return '';
  const w = kind === 'weekly' ? a.weekly : kind === 'fable' ? a.fable : a.five_hour;
  // a reset only seen as a range is not sent with the % (2026-11-09: it would turn
  // the guessed hour into a "known" one) - the form asks for the time /usage shows
  const known = kind === 'fable' ? (w && w.window_known ? w.end : null)
    : w && w.window_known && !(kind === 'weekly' && w.resets_range) ? w.resets_at : null;
  const guess = kind === '5h' && !known ? fiveEndFor(a.account_id) : null;
  return `<form class="inline${compact ? ' compact' : ''}" data-form="reading" data-account="${esc(a.account_id)}" data-kind="${kind}">
    <label>${kind === 'weekly' ? 'Weekly' : kind === 'fable' ? 'Weekly · Fable' : '5-hour'} % in <code>${kind === 'fable' ? 'Settings → Usage' : '/usage'}</code>
      <input name="percent" type="number" min="0" max="100" step="1" required placeholder="${w && w.reported !== null && w.reported !== undefined ? r0(w.reported) : '0'}"></label>
    ${known ? `<input type="hidden" name="resets_at" value="${esc(known)}">`
            : `<label>Resets at <input name="resets_local" type="datetime-local" required min="${localInput(new Date())}" max="${localInput(new Date(Date.now() + (kind === '5h' ? 5 * 36e5 : 7 * 864e5)))}"${guess ? ` value="${localInput(guess)}" title="Estimated from the first message of this 5-hour window - correct it if Claude\'s Settings, Usage shows another time"` : ''}></label>`}
    <button class="btn primary" type="submit">Update</button>
    <span class="err" data-err></span>
  </form>`;
}
function planPicker(a) {
  if (!writes()) return '';
  // Claude reports the plan: it is the account's real one, nothing to choose
  if (a.tier_source === 'reported') return `<p class="small" style="margin-top:10px">Plan: <b>${esc(TIER(a.tier))}</b> - reported by Claude, set automatically.</p>${planChangeNote(a)}`;
  const cur = a.tier_override || '';
  const opt = (v, l) => `<button type="button" data-plan="${v}" data-account="${esc(a.account_id)}" aria-pressed="${cur === v}">${l}</button>`;
  return `<div class="row" style="margin-top:10px"><span class="small" style="margin:0">Plan:</span>
    <span class="seg">${opt('', 'Detect')}${opt('pro', 'Pro')}${opt('max5', 'Max')}${opt('max20', 'Ultra')}</span></div>${planChangeNote(a)}`;
}
// a plan change Claude's own readings show (2026-11-10): when, from what, and how it was seen
function planChangeNote(a) {
  const c = a.plan_change;
  if (!c) return '';
  const how = c.ultra_now ? 'Claude stopped reporting a 5-hour limit (only Ultra has none)' : 'Claude reports a 5-hour limit again (Ultra has none)';
  return `<p class="small" style="margin-top:6px">Plan changed <span title="${esc(when(c.at))}">${esc(ago(c.at))}</span>: ${esc(TIER(c.from))} → ${esc(TIER(a.tier))} - ${esc(how)}${a.tier_source === 'changed' && a.tier_confidence === 'low' ? '. Pick the new plan above if it isn\'t ' + esc(TIER(a.tier)) + '.' : '.'}</p>`;
}

// ------------------------------------------------------------------ 5-hour windows
function hm(iso) { return new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }); }
function fiveNow(d) {
  return (d.five_hour || []).filter(w => w.current).sort((p, q) => (q.account_id === d.account_now) - (p.account_id === d.account_now));
}
// a laptop's % of a 5-hour window ("~" = estimated budget)
function fivePct(w) {
  if (w && w.no_limit) return '<span class="muted" title="Ultra: Claude reports no 5-hour limit for this account">no 5-hour limit</span>';
  if (!w || w.percent === null || w.percent === undefined) return '<span class="muted" title="The account\'s plan isn\'t known, so no %">plan unknown</span>';
  return (w.estimate ? '~' : '') + pct(w.percent);
}
// the whole account's % of a 5-hour window: the /usage reading plus the
// monitored use since ("≥"), or the monitored laptops alone
function fiveAcct(w) {
  if (w && w.no_limit) return 'no 5-hour limit';
  if (!w || w.account_now === null || w.account_now === undefined) return '—';
  const rep100 = w.account_reported !== undefined ? w.account_reported : w.reported;
  if (rep100 !== null && rep100 !== undefined && rep100 >= 99.5) return '100% · limit reached';   // Claude says so
  if (w.near_limit) return '≈ 99%';                 // estimated past 100% with no reading at 100
  const rep = w.account_reported !== undefined ? w.account_reported : w.reported;
  return (w.account_exact ? '' : '≥ ') + (w.estimate && (rep === null || rep === undefined) ? '~' : '') + pct(w.account_now);
}
function fiveSrc(w) {
  const rep = w.account_reported !== undefined ? w.account_reported : w.reported;
  if (rep === null || rep === undefined) return 'monitored laptops only';
  return w.account_exact ? 'Claude\'s reading' : 'Claude\'s reading + use since';
}
const fiveSpan = w => ` title="${esc(when(w.start))} – ${esc(hm(w.end))}${w.exact ? '' : ' (about)'}"`;
function fiveCell(d) {
  const w = fiveNow(d)[0];
  if (!w) return '<span class="muted">no window open</span>';
  return `<b>${fivePct(w)}</b><span class="sub"${fiveSpan(w)}>resets in ${esc(until(w.end))}</span>`;
}
function fiveCard(d, opts = {}) {
  const ws = d.five_hour || [];
  const name = aid => opts.names ? (opts.names[aid] || aid) : ((acct(aid) || {}).name || aid);
  const now = ws.filter(w => w.current), past = ws.filter(w => !w.current).slice(0, 12);
  const nowHtml = now.length ? now.map(w => `<div class="five-now">
      <div><span class="k">This laptop</span><span class="v">${fivePct(w)}</span><span class="sub">of the 5-hour limit${w.estimate ? ' (estimate)' : ''}</span></div>
      <div><span class="k">Whole account</span><span class="v">${fiveAcct(w)}</span><span class="sub">${fiveSrc(w)}</span></div>
      <div><span class="k">Resets in</span><span class="v"${fiveSpan(w)}>${esc(until(w.end))}</span><span class="sub">started ${esc(ago(w.start))}${w.exact ? '' : ' (about)'}</span></div>
      <div><span class="k">Account</span><span class="v" style="font-size:15px;overflow-wrap:anywhere">${esc(name(w.account_id))}</span></div></div>`).join('')
    : openElsewhere(d, opts) || '<p class="small">No 5-hour window is open right now: the next message starts a new one.</p>';
  const rows = past.map(w => `<tr><td${fiveSpan(w)}>${esc(ago(w.end))}</td><td>${esc(name(w.account_id))}</td>
      <td class="r"><b>${fivePct(w)}</b></td><td class="r">${fiveAcct(w)}</td></tr>`).join('');
  const est = ws.some(w => w.estimate);
  return `<div class="card"><h2>5-hour limit</h2>${nowHtml}
    ${rows ? `<h3>Earlier windows (last 7 days)</h3><div class="tablewrap"><table><thead><tr><th>Ended</th><th>Account</th><th class="r">This laptop</th><th class="r">Whole account</th></tr></thead><tbody>${rows}</tbody></table></div>` : ''}
    ${est ? '<p class="small"><b>~ = estimate:</b> no 5-hour % from Claude yet, so the 5-hour limit is estimated from the weekly one. Type a 5-hour % once on the account page to make it exact.</p>' : ''}
    <p class="small">A 5-hour window opens with the first message on the account (from anyone) and resets 5 hours later. When Claude gives the reset time, that one is used; otherwise it starts at the first message the monitor saw (about).</p></div>`;
}
// (v4.72) the account this laptop is signed in to has a 5-hour window open that other laptops started: shown here too
// (it showed only "no window open" and the previous window, while the account's own figure showed the open one)
function openElsewhere(d, opts) {
  if (!d || !d.account_now || (opts && opts.names)) return '';
  const a = acct(d.account_now);
  const f = a && !a.five_no_limit ? a.five_now : null;
  if (!f) return '';
  return `<div class="five-now">
      <div><span class="k">This laptop</span><span class="v">0%</span><span class="sub">no message in this window yet</span></div>
      <div><span class="k">Whole account</span><span class="v">${fiveAcct(f)}</span><span class="sub">${fiveSrc(f)}</span></div>
      <div><span class="k">Resets in</span><span class="v"${fiveSpan(f)}>${esc(until(f.end))}</span><span class="sub">started ${esc(ago(f.start))} by other laptops${f.exact ? '' : ' (about)'}</span></div>
      <div><span class="k">Account</span><span class="v" style="font-size:15px;overflow-wrap:anywhere">${esc(a.name)}</span></div></div>`;
}
// the account's own 5-hour window now (Overview, account page)
function fiveAcctCell(a) {
  if (a.five_no_limit) return '<span class="muted" title="Ultra: Claude reports no 5-hour limit for this account">no 5-hour limit</span>';
  const f = a.five_now;
  if (!f) return '<span class="muted">none open</span>';
  return `<b>${fiveAcct(f)}</b><span class="sub"${fiveSpan(f)}>resets in ${esc(until(f.end))}</span>`;
}

// ------------------------------------------------------------------ pages
function pageOverview() {
  const accs = S.data.accounts || [], devs = S.data.devices || [];
  if (!accs.length && !devs.length) return head('Overview') + `<div class="card empty"><b>Nothing reported yet</b>Install the monitor on a laptop (see <a href="/setup" data-link>Setup</a>). It appears here within 15 minutes.</div>`;
  const accRows = accs.map(a => {
    const w = a.weekly, f = acctFigure(w), src = readingSource(a);
    const left = f.value === null ? '—' : (grown(w) !== null || stale(w) !== null ? '≈ ' : '') + pct(Math.max(100 - f.value, 0));
    const st = stale(w);
    return `<tr class="click" data-href="/accounts/${encodeURIComponent(a.account_id)}">
      <td style="white-space:normal;min-width:150px"><a href="/accounts/${encodeURIComponent(a.account_id)}" data-link>${esc(a.name)}</a><span class="sub">${esc(planText(a))}</span></td>
      <td class="r"><b>${f.text}</b><span class="sub" ${w.over_limit ? 'style="color:var(--bad)"' : ''}>${esc(f.note)}</span></td>
      <td class="r">${left}</td>
      <td>${w.window_known ? resetSpan(w, false, '') : '—'}</td>
      <td class="r">${fiveAcctCell(a)}</td>
      <td><span class="chip ${st !== null ? '' : src.cls}" ${st !== null ? 'title="The figure since this exact reading is estimated from every message"' : ''}>${esc(src.text)}</span></td>
      <td style="min-width:120px">${modelBar(a.models)}<span class="sub">${(a.models || []).slice(0, 2).map(m => esc(m.model) + ' ' + share(m.share)).join(' · ')}</span></td></tr>`;
  }).join('');
  // who uses which account: laptops x accounts
  const cols = accs.filter(a => (a.weekly.devices || []).length || devs.some(d => d.account_now === a.account_id));
  const cell = (d, a) => {
    const x = d.accounts[a.account_id], now = d.account_now === a.account_id;
    const v = x && x.weekly ? x.weekly.percent : null;
    if (v === null || v === undefined) {
      const tok = (d.models || []).filter(m => m.account_id === a.account_id).reduce((t, m) => t + m.tokens, 0);
      const used = x && x.weekly && x.weekly.units ? `<span class="muted" title="Used, but the account's plan isn't known yet, so no %">${num(tok)} tokens</span>` : '';
      return `<td class="r">${used || (now ? '' : '<span class="muted">·</span>')}${now ? ' <span class="chip accent">now</span>' : ''}</td>`;
    }
    return `<td class="r"><b>${x.weekly.percent_low !== null && x.weekly.percent_low !== undefined ? lapPct(x.weekly) : (a.weekly.confidence === 'low' ? '≤' : '') + pct(v)}</b>${now ? ' <span class="chip accent">now</span>' : ''}</td>`;
  };
  const lapRows = devs.map(d => { const st = status(d.status); return `<tr class="click" data-href="/laptops/${encodeURIComponent(d.device_id)}">
      <td><i class="sw" style="background:${colorOf(d.device_id)}"></i> <a href="/laptops/${encodeURIComponent(d.device_id)}" data-link>${esc(d.label)}</a><span class="sub"><span class="dot ${st[0]}"></span> ${esc(st[1])} · ${esc(ago(d.last_seen))}</span></td>
      ${cols.map(a => cell(d, a)).join('')}</tr>`; }).join('');
  const extra = (label, fn) => `<tr><td class="muted">${label}</td>${cols.map(a => `<td class="r muted">${fn(a)}</td>`).join('')}</tr>`;
  const removed = cols.some(a => (a.weekly.devices || []).some(x => x.device_id === REMOVED));
  const matrix = cols.length ? `<div class="tablewrap"><table class="matrix"><thead><tr><th>Laptop</th>${cols.map(a => `<th class="r" style="white-space:normal;min-width:72px" title="${esc(a.name)}"><a href="/accounts/${encodeURIComponent(a.account_id)}" data-link>${esc(a.name.split('@')[0])}</a></th>`).join('')}</tr></thead>
      <tbody>${lapRows}
      ${removed ? extra('Removed laptops', a => { const x = (a.weekly.devices || []).find(z => z.device_id === REMOVED); return x ? lapPct(x) : '·'; }) : ''}
      ${extra('Not tracked (Claude chat, claude.ai, phones, laptops without the monitor)', a => a.weekly.not_tracked_percent >= 0.05 ? '≥ ' + pct(a.weekly.not_tracked_percent) : '·')}
      <tr class="total"><td><b>Whole account</b></td>${cols.map(a => `<td class="r"><b>${acctFigure(a.weekly).text}</b></td>`).join('')}</tr></tbody></table></div>
      <p class="small">Each cell: that laptop's share of that account's weekly limit this week ("≤" = upper estimate; "tokens" = used, but the account's plan isn't known yet, so no %). "now" marks the account a laptop is signed in to.</p>` : '<p class="small">No usage this week yet.</p>';
  // models across all accounts
  const tot = Object.create(null);
  for (const a of accs) for (const m of a.models || []) {
    const t = tot[m.model] || (tot[m.model] = { model: m.model, messages: 0, input: 0, output: 0, cache_write: 0, cache_read: 0, tokens: 0, usd: 0, percent: null, share: 0 });
    for (const k of ['messages', 'input', 'output', 'cache_write', 'cache_read', 'tokens', 'usd']) t[k] += m[k];
  }
  const all = Object.values(tot).sort((p, q) => q.usd - p.usd), sum = all.reduce((x, m) => x + m.usd, 0);
  for (const m of all) m.share = sum ? m.usd / sum : 0;
  // accounts in use this week (a figure, a laptop, or someone signed in), fullest first
  const inUse = a => acctFigure(a.weekly).value !== null || (a.weekly.devices || []).length || devs.some(d => d.account_now === a.account_id);
  const used = accs.filter(inUse).sort((p, q) => (acctFigure(q.weekly).value ?? -1) - (acctFigure(p.weekly).value ?? -1));
  const quiet = accs.filter(a => !inUse(a));
  const toggle = `<span class="seg" role="group" aria-label="Show accounts as">${[['cards', 'Cards'], ['table', 'Table']].map(([v, t]) =>
    `<button type="button" data-ov-view="${v}" aria-pressed="${S.ovView === v}">${t}</button>`).join('')}</span>`;
  const quietLine = quiet.length ? `<p class="small">Not used this week: ${quiet.map(a => `<a href="/accounts/${encodeURIComponent(a.account_id)}" data-link>${esc(a.name)}</a>`).join(', ')}.</p>` : '';
  const step = ovStep(), shown = Math.min(used.length, step * (1 + S.ovMore));
  const cards = used.map((a, i) => acctCard(a, devs, i >= shown));
  // under the cards: how many are shown, how many remain, and one button (2026-11-05)
  const rest = used.length - shown, next = Math.min(step, rest);
  const more = used.length > step ? `<div class="more-row" role="group" aria-label="More accounts">${rest > 0
    ? `<span class="sub">Showing <b>${shown}</b> of ${used.length} accounts · ${rest} remaining</span>
       <button class="btn" type="button" data-ov-more>Show ${next} more</button>`
    : `<span class="sub">Showing all ${used.length} accounts</span><button class="btn link" type="button" data-ov-less>Show fewer</button>`}</div>` : '';
  const body = S.ovView === 'table'
    ? `<div class="card"><div class="title-row"><h2>Accounts</h2><span class="spacer"></span>${toggle}</div><div class="tablewrap"><table><thead><tr><th>Account</th><th class="r">Week used</th><th class="r">Left</th><th>Week resets in</th><th class="r">5-hour now</th><th>Last exact %</th><th>Models</th></tr></thead><tbody>${accRows}</tbody></table></div></div>
    <div class="card"><h2>Laptops × accounts</h2>${matrix}</div>`
    : `<div class="section-head"><h2>Accounts</h2><span class="sub">${used.length} in use this week · each with its laptops</span><span class="spacer"></span>${toggle}</div>
    ${used.length ? `<div class="acards">${cards.join('')}</div>${more}` : '<div class="card empty"><b>No account used this week yet</b>Usage appears here as soon as a laptop with the monitor uses Claude Code.</div>'}${quietLine}`;
  return head('Overview', '<span class="sub">who uses which account, how much, and with which models - this week</span>') +
    overviewTiles(used, devs) + (used.length ? `<div class="chart-row">${weekBars(used)}${weekLines(used)}</div>` : '') + body +
    fableOverview(accs) + fiveNowSection(accs) +
    `<div class="card"><div class="title-row"><h2>Models, all accounts</h2>${modelBar(all)}</div>${modelTable(all, { noPercent: true })}</div>`;
}

// How many account cards fill two rows of this screen (2026-11-05: "on a big
// screen it can show up to 8 cards or more"): the cards are at least 340 px wide
function ovStep() {
  const w = (main.clientWidth || 900) - 56;              // main's side padding
  const perRow = Math.max(1, Math.floor((w + 14) / (340 + 14)));
  return Math.max(perRow * 2, 4);
}
// The Overview's summary: accounts in use (by plan), near the limit, laptops
// reporting, the next weekly reset.
function overviewTiles(used, devs) {
  const plans = {};
  for (const a of used) if (a.tier) plans[TIER(a.tier)] = (plans[TIER(a.tier)] || 0) + 1;
  const mix = Object.entries(plans).map(([k, n]) => `${n} ${k}`).join(' · ') || 'plans not known yet';
  const near = used.filter(a => a.weekly.over_limit || (acctFigure(a.weekly).value || 0) >= 90);
  const rep = devs.filter(d => d.status === 'reporting').length, late = devs.filter(d => d.status === 'late').length,
    silent = devs.filter(d => d.status === 'silent').length;
  const next = used.filter(a => a.weekly.window_known && a.weekly.resets_at).sort((p, q) => new Date(p.weekly.resets_at) - new Date(q.weekly.resets_at))[0];
  return tiles([
    ['Accounts in use', used.length, esc(mix)],
    ['Near the limit', near.length, near.length ? near.map(a => esc(a.name.split('@')[0])).join(', ') : 'none at 90% or more', near.length ? 'warn' : ''],
    ['Laptops reporting', `${rep}<small> / ${devs.length}</small>`, [late && `${late} late`, silent && `${silent} silent`].filter(Boolean).join(' · ') || 'all of them', silent ? 'warn' : ''],
    ['Next weekly reset', next ? `<span title="${esc(weekReset(next.weekly).title)}">${esc(weekReset(next.weekly).text)}</span>` : '—',
      next ? esc(next.name.split('@')[0]) + (weekReset(next.weekly).range ? ' · not seen to the hour yet' : '') : 'not known yet'],
  ]);
}
// chart: each account's week used now (and its 5-hour figure), fullest first
function weekBars(used) {
  const rows = used.map(a => {
    const f = acctFigure(a.weekly), v = f.value;
    const five = a.five_now ? fiveAcct(a.five_now) : '';
    return `<li><a href="/accounts/${encodeURIComponent(a.account_id)}" data-link title="${esc(a.name)}">${esc(a.name.split('@')[0])}</a>
      <span class="hbar" title="${esc(f.note)}"><span style="width:${v === null ? 0 : Math.min(v, 100)}%;background:${a.weekly.over_limit ? 'var(--bad)' : acctColor(a.account_id)}"></span></span>
      <b class="num">${v === null ? '—' : f.text}</b><span class="sub">${five ? '5-hour ' + esc(five) : ''}</span></li>`;
  }).join('');
  return `<div class="card chart"><div class="title-row"><h2>Week used, by account</h2><span class="spacer"></span><span class="sub">whole account · 5-hour now</span></div>
    <ul class="hbars">${rows}</ul></div>`;
}
// chart: how each account's week filled up over the last 7 days - from the
// week's start through Claude's own exact readings to where it is now (only
// an account with no reading yet is drawn from its monitored laptops)
function weekLines(used) {
  const now = Date.now(), t0 = now - 7 * 864e5, W = 640, H = 200, L = 34, B = 22, T = 8;
  const x = t => L + (Math.max(t, t0) - t0) / (now - t0) * (W - L - 8), y = v => T + (H - T - B) * (1 - Math.min(Math.max(v, 0), 100) / 100);
  const lines = [], ends = [];
  for (const a of used) {
    const se = a.series || {}, ids = Object.keys(se.devices || {}), w = a.weekly;
    const pts = [];
    const reads = (se.readings || []).map(r => [new Date(r.at).getTime(), r.percent]).sort((p, q) => p[0] - q[0]);
    if (reads.length) {
      if (w.window_known && w.window_start) pts.push([x(new Date(w.window_start).getTime()), y(0)]);
      for (const [ms, v] of reads) if (ms >= t0) pts.push([x(ms), y(v)]);
    } else if (ids.length) {
      se.t.forEach((t, i) => {
        const ms = new Date(t).getTime();
        let v = 0, any = false;
        for (const id of ids) { const z = se.devices[id][i]; if (z !== null && z !== undefined) { v += z; any = true; } }
        if (any && ms >= t0) pts.push([x(ms), y(v)]);
      });
    }
    const f = acctFigure(w).value;
    if (f !== null) pts.push([x(now), y(f)]);
    if (pts.length < 2) continue;
    const c = acctColor(a.account_id);
    lines.push(`<polyline fill="none" stroke="${c}" stroke-width="2" stroke-linejoin="round" points="${pts.map(p => p.map(n => n.toFixed(1)).join(',')).join(' ')}"><title>${esc(a.name)}</title></polyline>`);
    ends.push(`<circle cx="${pts[pts.length - 1][0].toFixed(1)}" cy="${pts[pts.length - 1][1].toFixed(1)}" r="3.5" fill="${c}"><title>${esc(a.name)} ${f === null ? '' : pct(f)}</title></circle>`);
  }
  if (!lines.length) return '';
  const grid = [0, 50, 100].map(v => `<line x1="${L}" x2="${W - 8}" y1="${y(v)}" y2="${y(v)}" class="grid"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end" class="ax">${v}%</text>`).join('');
  const days = [];
  for (let i = 6; i >= 0; i--) {
    const d = new Date(now - i * 864e5);
    days.push(`<text x="${x(d.getTime()).toFixed(1)}" y="${H - 5}" text-anchor="middle" class="ax">${i === 0 ? 'today' : esc(d.toLocaleDateString([], { weekday: 'short' }))}</text>`);
  }
  const legend = used.filter(a => (a.series || {}).t).map(a => `<span><i class="sw" style="background:${acctColor(a.account_id)}"></i>${esc(a.name.split('@')[0])}</span>`).join('');
  return `<div class="card chart"><div class="title-row"><h2>This week, day by day</h2><span class="spacer"></span><span class="sub">% of each account's week</span></div>
    <svg class="lines" viewBox="0 0 ${W} ${H}" role="img" aria-label="Each account's weekly % over the last 7 days">${grid}${days.join('')}${lines.join('')}${ends.join('')}</svg>
    <div class="legend">${legend}</div></div>`;
}

// One account on the Overview: where it is this week, then its laptops by share
// (the 4 biggest; the rest open in place). Never a laptop above its account.
const CARD_LAPTOPS = 4;
function acctCard(a, devs, off) {
  const w = a.weekly, f = acctFigure(w), id = a.account_id;
  const rows = (w.devices || []).map(d => ({ id: d.device_id, pct: d.percent, lo: d.percent_low, now: (dev(d.device_id) || {}).account_now === id }));
  for (const d of devs) if (d.account_now === id && !rows.some(r => r.id === d.device_id)) rows.push({ id: d.device_id, pct: null, now: true });
  rows.sort((p, q) => (q.pct ?? -1) - (p.pct ?? -1) || q.now - p.now);
  const low = w.confidence === 'low';
  const li = r => {
    const D = dev(r.id), st = D ? status(D.status) : ['idle', 'Removed'];
    const name = r.id === REMOVED ? '<span class="muted">Removed laptops</span>'
      : `<a href="/laptops/${encodeURIComponent(r.id)}" data-link title="${esc(devName(r.id))}">${esc(devName(r.id))}</a>`;
    // two laptops with the same name, this one unused this week: say since when (2026-11-25)
    const idle = D && D.twin && (r.pct === null || r.pct === undefined) && D.last_message ? `<span class="muted small" title="${esc(when(D.last_message))}"> · last used ${esc(ago(D.last_message))}</span>` : '';
    return `<li><i class="sw" style="background:${colorOf(r.id)}"></i>${name}${idle}${r.now ? `<span class="dot ${st[0]}" title="${esc(st[1])}"></span><span class="chip accent" title="signed in to this account now">now</span>` : ''}
      <span class="v">${r.pct === null || r.pct === undefined ? '<span class="muted" title="Signed in, no use this week">—</span>' : r.lo !== null && r.lo !== undefined ? pctRange(r.lo, r.pct) : (low && !pct(r.pct).startsWith('<') ? '≤' : '') + pct(r.pct)}</span></li>`;
  };
  const first = rows.slice(0, CARD_LAPTOPS), rest = rows.slice(CARD_LAPTOPS);
  const more = rest.length ? `<details data-acct="${esc(id)}"${S.open.has(id) ? ' open' : ''}><summary><span class="more">+${rest.length} more laptop${rest.length === 1 ? '' : 's'}</span><span class="less">Show fewer</span></summary>
      <ul class="lap-list">${rest.map(li).join('')}</ul></details>` : '';
  const resets = w.window_known ? resetSpan(w, true) : '<span>Reset not known yet</span>';
  const five = a.five_no_limit ? '<span>no 5-hour limit</span>'
    : a.five_now ? `<span${fiveSpan(a.five_now)}>5-hour <b>${fiveAcct(a.five_now)}</b> · resets in ${esc(until(a.five_now.end))}</span>` : '<span>5-hour: none open</span>';
  const nt = w.not_tracked_percent >= 0.1 ? `<span title="${esc(`Claude chat, claude.ai, phones, laptops without the monitor - at Claude's reading ${ago(w.reported_at)}`)}">≥ ${pct(w.not_tracked_percent)} not tracked</span>` : '';
  return `<article class="acard" style="--ac:${acctColor(id)}"${off ? ' hidden' : ''}>
    <div class="ahead"><div class="aname"><a href="/accounts/${encodeURIComponent(id)}" data-link>${esc(a.name)}</a><small>${esc(planText(a))}</small></div>
      <div class="afig"><b class="num"${w.over_limit ? ' style="color:var(--bad)"' : ''}>${f.text}</b><small title="${esc(f.note)}">${esc(shortNote(w))}</small></div></div>
    <div class="ameta">${resets}${five}</div>
    ${newWeek(w) ? `<div class="ameta">${newWeekChip(w)}${lastWeekText(newWeek(w)) ? `<span>${esc(lastWeekText(newWeek(w)))}</span>` : ''}</div>` : ''}
    ${resetUsedLine(w)}
    ${f.range ? `<div class="ameta range-line"><span class="muted" title="${esc(f.note)}">${esc(RANGE_LINE)}</span></div>` : ''}
    ${noReadingHint(a, devs)}
    ${freshLine(a, devs)}
    ${silentHint(a, devs, rows.some(r => r.pct !== null && r.pct !== undefined))}
    ${fableChip(a)}
    ${accBar(a)}
    ${rows.length ? `<ul class="lap-list">${first.map(li).join('')}</ul>${more}` : '<p class="small">No laptop with the monitor used it this week.</p>'}
    <div class="afoot">${nt}<span class="spacer"></span>${(a.models || []).length ? `<span class="mbar" title="${esc((a.models || []).map(m => m.model + ' ' + share(m.share)).join(' · '))}">${modelBar(a.models)}</span>` : ''}</div>
  </article>`;
}

// (2026-12-01) no reading from Claude this week: which laptop can give one. The desktop app checks the
// account's % by itself only for a day after its icon next to the clock was opened (Anthropic's setting);
// opening it on a laptop signed in to the account brings a reading within minutes.
// (v4.68, 2026-12-07) Claude lets a person redeem a weekly reset (a full one, or a Fable one that gives back the
// week's Fable use); the week keeps its usual reset day. Seen from Claude's own reading coming down within the week.
const RESET_TIP = "Claude's own reading came down within the week: a weekly reset was redeemed (it puts the week back to 0%), or Claude reset the limit. The week still ends at its usual time; laptops count from the reset";
function resetUsedLine(w) {
  if (!w || !w.early_reset) return '';
  const from = w.early_from !== null && w.early_from !== undefined ? pct(w.early_from) + ' → ' : '';
  return `<div class="ameta"><span class="chip accent" title="${esc(RESET_TIP)}">Reset used this week · ${esc(from + pct(w.reported))}</span></div>`;
}
// (2026-12-03) a laptop that stopped reporting: its use since then reaches no account until it reports
// again (it then sends everything). Longer than a night off, so a morning doesn't flag every laptop.
const SILENT_CARD_H = 16;
const silentLong = devs => devs.filter(d => d.status === 'silent' && d.last_seen && Date.now() - Date.parse(d.last_seen) > SILENT_CARD_H * 3600e3)
  .sort((p, q) => Date.parse(q.last_seen) - Date.parse(p.last_seen));
const silentName = d => devName(d.device_id) + ' (' + spanText(Date.now() - Date.parse(d.last_seen)) + ')';
function silentHint(a, devs, used) {
  const here = silentLong(devs).filter(d => d.account_now === a.account_id);
  const tip = 'A laptop checks in every 5 minutes while it is on. When it reports again it sends everything it used meanwhile, on every account';
  if (here.length)
    return `<div class="ameta"><span class="stale-line" title="${esc(tip)}">Not reporting: ${esc(here.map(silentName).join(', '))} - signed in to it when last seen; use on ${here.length === 1 ? 'it' : 'them'} since then isn't counted yet</span></div>`;
  // nothing seen this week: the use may be on a laptop that isn't reporting (it may have switched to this account)
  const all = silentLong(devs);
  if (used || !all.length) return '';
  return `<div class="ameta"><span class="muted" title="${esc(tip)}">Laptops not reporting now: ${esc(all.slice(0, 3).map(silentName).join(', '))}${all.length > 3 ? ' +' + (all.length - 3) : ''} - if one of them uses this account, it shows once it reports</span></div>`;
}
// (v4.72, the admin: "many laptops will not open this ... there should be multiple ways") Claude's exact % reaches a
// laptop only through the Claude desktop app's own check: every 15 min for a day after its icon next to the clock was
// opened, otherwise only when the app starts, wakes or switches account (live: 0-5 readings a laptop a day). So the
// note shows only while someone is using the account (a message in the last NOTE_ACTIVE_H) and Claude's reading is
// missing this week or older than NOTE_OLD_H, names the laptops in use and every way that makes the app read it.
const NOTE_OLD_H = 12, NOTE_ACTIVE_H = 2;
const READING_WAYS_TIP = "The Claude desktop app reads the account's % by itself every 15 minutes for a day after its icon next to the clock was opened, and also whenever it starts, wakes or switches account. The monitor never reads Claude's sign-in data, so these are the ways to get Claude's own %. Between readings the figure is estimated from every message";
function noReadingHint(a, devs) {
  const w = a.weekly || {};
  if (w.over_limit) return '';
  const none = w.reported === null || w.reported === undefined;
  const age = none || !w.reported_at ? null : Date.now() - Date.parse(w.reported_at);
  if (!none && age < NOTE_OLD_H * 3600e3) return '';
  if (none && !(w.tracked_percent > 0)) return '';
  const active = devs.filter(d => d.account_now === a.account_id && d.last_message && Date.now() - Date.parse(d.last_message) < NOTE_ACTIVE_H * 3600e3);
  if (!active.length) return '';
  const names = active.map(d => devName(d.device_id)).slice(0, 2).join(' or ');
  const why = none ? 'No reading from Claude this week' : `Claude's last reading is ${spanText(age)} old`;
  return `<div class="ameta reading-note"><span class="muted" title="${esc(READING_WAYS_TIP)}">${esc(`${why}. For its exact %, on ${names}: open the Claude icon next to the clock, restart the Claude app, or wake the laptop`)}</span></div>`;
}
// (v4.72) how fresh an account's data is: the newest report of the laptops on it (signed in now or used it this week),
// and laptops catching up (sending use from earlier) - so a late laptop is visible instead of silently lowering a figure
function freshLine(a, devs) {
  const ids = new Set(((a.weekly || {}).devices || []).map(x => x.device_id));
  const mine = devs.filter(d => d.account_now === a.account_id || ids.has(d.device_id));
  if (!mine.length) return '';
  const newest = Math.max(...mine.map(d => d.last_seen ? Date.parse(d.last_seen) : 0));
  const catching = mine.filter(d => d.catching_up);
  const parts = [];
  if (newest) {
    const late = Date.now() - newest > 3600e3;
    parts.push(`<span${late ? ' class="stale-line"' : ''} title="${esc('The newest report of the laptops on this account: ' + when(new Date(newest).toISOString()))}">Data up to ${esc(ago(new Date(newest).toISOString()))}${late ? ' - its laptops aren\'t reporting now' : ''}</span>`);
  }
  if (catching.length)
    parts.push(`<span class="stale-line" title="It was off or offline and is sending the use it had meanwhile">${esc(catching.map(d => devName(d.device_id)).slice(0, 2).join(', '))} catching up - the figure may still rise</span>`);
  return parts.length ? `<div class="ameta fresh-line">${parts.join('')}</div>` : '';
}
const catchChip = d => d && d.catching_up ? ` <span class="chip warn" title="${esc('Sending use from earlier (it was off or offline) - newest message ' + when(d.catching_up.newest_message))}">catching up</span>` : '';

function pageMyUsage() {
  const devs = S.data.devices || [];
  if (!devs.length) return head('My usage') + `<div class="card empty"><b>No laptops are reporting yet</b>Install the monitor on a computer that uses Claude Code (see <a href="/setup" data-link>Setup</a>). It appears here within 15 minutes.</div>`;
  // the busiest laptop first; the picker shows the others
  const choices = devs;
  if (!choices.some(d => d.device_id === S.me)) {
    const score = d => Object.values(d.accounts).reduce((s, x) => s + ((x.weekly || {}).units || 0), 0);
    S.me = [...choices].sort((p, q) => score(q) - score(p))[0].device_id;
  }
  const lap = dev(S.me);
  const ids = Object.keys(lap.accounts);
  if (lap.account_now && !ids.includes(lap.account_now)) ids.unshift(lap.account_now);
  ids.sort((p, q) => (q === lap.account_now) - (p === lap.account_now));
  const picker = choices.length > 1 ? `<label class="row" style="gap:8px"><span class="sec" style="font-size:13px">Laptop</span>
    <select id="mePick">${choices.map(d => `<option value="${esc(d.device_id)}" ${d.device_id === S.me ? 'selected' : ''}>${esc(d.label)}</option>`).join('')}</select></label>` : '';
  const cards = ids.map(id => acct(id) ? usageCard(acct(id), lap) : '').join('');
  return head('My usage', picker) + myHero(lap, ids) +
    (ids.length ? `<div class="chart-row">${myDays(lap)}${myModels(lap)}</div>` + cards
      : `<div class="card empty"><b>${esc(lap.label)} hasn't used Claude this week</b>Its usage appears here as soon as it does.</div>`) +
    timelineCard(lap);
}

// My usage, the top: who, where they are signed in, and four figures
function myHero(lap, ids) {
  const person = lap.name || lap.label;
  const hr = new Date().getHours();
  const hello = hr < 12 ? 'Good morning' : hr < 17 ? 'Good afternoon' : 'Good evening';
  const now = lap.account_now ? acct(lap.account_now) : null;
  const main = now || (ids[0] ? acct(ids[0]) : null);
  const st = status(lap.status);
  const partD = main ? ((main.weekly.devices || []).find(x => x.device_id === lap.device_id) || {}) : {};
  const part = partD.percent;
  const fig = main ? acctFigure(main.weekly) : null;
  const f5 = fiveNow(lap)[0];
  const week = (lap.hourly || []).filter(h => Date.now() - new Date(h[0]) < 7 * 864e5);
  const msgs = week.reduce((n, h) => n + h[3], 0);
  const days = new Set(week.map(h => new Date(h[0]).toDateString())).size;
  const r = main ? weekReset(main.weekly) : null;
  const tile = (k, v, n) => `<div class="mytile"><span class="k">${k}</span><b class="v num">${v}</b><span class="n2">${n}</span></div>`;
  return `<div class="card"><div class="myhead"><span class="avatar">${esc(initials(person))}</span>
      <div><h2>${hello}, ${esc(person.split(/\s+/)[0])}</h2>
      <span class="small" style="margin:0">${esc(lap.label)} · ${now ? `signed in to <b>${esc(now.name)}</b> now` : 'not signed in to Claude now'} · <span class="dot ${st[0]}"></span> ${esc(st[1].toLowerCase())}, ${esc(ago(lap.last_seen))}</span></div></div>
    <div class="mytiles">
      ${tile('Your part of the week', part === null || part === undefined ? '—' : lapPct(partD), main ? 'of ' + esc(main.name.split('@')[0]) + "'s weekly limit" : '')}
      ${tile('Whole account', fig ? fig.text : '—', r ? (r.now ? 'resetting now' : 'resets in ' + esc(r.text)) : 'reset not known yet')}
      ${tile('5-hour now', f5 ? fivePct(f5) : '—', f5 ? (f5.no_limit ? 'Ultra' : 'resets in ' + esc(until(f5.end))) : 'no window open')}
      ${tile('This week', msgs.toLocaleString(), `messages · ${days} active day${days === 1 ? '' : 's'}`)}
    </div></div>`;
}
// My usage: the last 7 days, one bar per day, a part per account (% of that account's week)
function myDays(lap) {
  const day0 = new Date(); day0.setHours(0, 0, 0, 0);
  const days = [];
  for (let i = 6; i >= 0; i--) { const d = new Date(day0); d.setDate(d.getDate() - i); days.push({ d, parts: {}, msgs: 0 }); }
  for (const [t, aid, usd, n] of lap.hourly || []) {
    const ts = new Date(t), x = days.find((z, i) => ts >= z.d && (i === 6 || ts < days[i + 1].d));
    if (!x) continue;
    const b = (acct(aid) || {}).weekly ? acct(aid).weekly.budget : null;
    x.parts[aid] = (x.parts[aid] || 0) + (b ? 100 * usd / b : 0);
    x.msgs += n;
  }
  const max = Math.max(1, ...days.map(x => Object.values(x.parts).reduce((a, b) => a + b, 0)));
  const bars = days.map((x, i) => {
    const tot = Object.values(x.parts).reduce((a, b) => a + b, 0);
    const segs = Object.entries(x.parts).map(([aid, v]) => `<span style="height:${(tot ? v / tot * 100 : 0).toFixed(1)}%;background:${acctColor(aid)}" title="${esc((acct(aid) || {}).name || aid)}: ${pct(v)} of its week"></span>`).join('');
    return `<div class="d" title="${esc(x.d.toLocaleDateString([], { weekday: 'long' }))}: ${+x.msgs || 0} messages"><span class="val">${tot >= 0.05 ? pct(tot) : ''}</span>
      <div class="stack" style="height:${Math.max(tot / max * 100, 1.5).toFixed(1)}%">${segs}</div><span class="lbl">${i === 6 ? 'today' : esc(x.d.toLocaleDateString([], { weekday: 'short' }))}</span></div>`;
  }).join('');
  const used = [...new Set((lap.hourly || []).map(h => h[1]))];
  return `<div class="card chart"><div class="title-row"><h2>Last 7 days</h2><span class="spacer"></span><span class="sub">% of the account's week, per day</span></div>
    <div class="daybars">${bars}</div>
    ${used.length > 1 ? `<div class="legend">${used.map(id => `<span><i class="sw" style="background:${acctColor(id)}"></i>${esc(((acct(id) || {}).name || id).split('@')[0])}</span>`).join('')}</div>` : ''}</div>`;
}
// My usage: which models this laptop used this week (share of its use)
function myModels(lap) {
  const by = Object.create(null);
  for (const m of lap.models || []) by[m.model] = (by[m.model] || 0) + m.usd;
  const tot = Object.values(by).reduce((a, b) => a + b, 0);
  const rows = Object.entries(by).sort((p, q) => q[1] - p[1]).slice(0, 6);
  if (!rows.length) return '';
  return `<div class="card chart"><div class="title-row"><h2>Models used</h2><span class="spacer"></span><span class="sub">share of this week's use</span></div>
    <ul class="mymodels">${rows.map(([m, v]) => `<li><span>${esc(m)}</span><span class="hbar"><span style="width:${(tot ? v / tot * 100 : 0).toFixed(1)}%;background:${modelColor(m)}"></span></span><span class="sub">${share(tot ? v / tot : 0)}</span></li>`).join('')}</ul></div>`;
}

function usageCard(a, me) {
  const w = a.weekly, h5 = a.five_hour;
  const mine = (w.devices || []).find(d => d.device_id === me.device_id);
  const lap = mine ? mine.percent : (w.status === 'not_measured' ? null : 0);
  const acctNow = w.account_now_at_least !== null && w.account_now_at_least !== undefined ? w.account_now_at_least : w.reported;
  const others = acctNow !== null && acctNow !== undefined && lap !== null ? Math.max(acctNow - lap, 0) : null;
  const c = confidence(w), why = confidenceWhy(w, a), pace = paceOf(w);
  const center = lap === null ? '?' : (w.confidence === 'low' ? '≤' : '') + pct(lap);
  const parts = lap === null ? [] : [{ value: lap, color: colorOf(me.device_id), label: me.label }, { value: others || 0, color: cssv('--other'), label: 'Everyone else' }];
  let lead;
  if (lap === null) lead = `This laptop's share can't be calculated yet.`;
  else lead = `This laptop used ${w.confidence === 'low' ? 'at most ' : ''}<b>${pct(lap)}</b> of this week's limit.`;
  const lines = [];
  if (w.reported !== null && w.reported !== undefined) {
    lines.push((w.over_limit
      ? `The whole account is at <b>100%</b>: the weekly limit is reached (everyone)`
      : grown(w) !== null
        ? `The whole account was at <b>${pct(w.reported)}</b> when Claude read it ${ago(w.reported_at)} and is at least <b>${pct(grown(w))}</b> now (everyone)`
        : `The whole account is at <b>${pct(w.reported)}</b> (everyone, Claude's reading ${ago(w.reported_at)})`) +
      (mine && mine.share_of_account !== null && mine.share_of_account !== undefined ? ` - this laptop is <b>${r0(mine.share_of_account * 100)}%</b> of what it used.` : '.'));
  } else lines.push(`No reading from Claude for this account this week yet.` +
      (w.tracked_percent > 0 ? (hasRange(w) ? ` From the monitored laptops alone it is <b>${pctRange(w.range_low, w.tracked_percent)}</b>: its limit can be up to 25% bigger than its plan's average until Claude reads it, and use outside the monitor comes on top.`
        : ` From the monitored laptops alone it is at least <b>${pct(w.tracked_percent)}</b>.`) : ''));
  if (w.not_tracked_percent >= 0.5) lines.push(`${pct(w.not_tracked_percent)} wasn't Claude Code on a monitored laptop: Claude chat (in the desktop app, claude.ai or a phone) or laptops without the monitor. Chat isn't logged on any laptop, so it can't be split per person.`);
  if (w.window_known) lines.push(`${resetSpan(w, false)}.` +
      (acctNow !== null && acctNow !== undefined && !w.over_limit ? ` Left: ${grown(w) !== null || stale(w) !== null ? 'about ' : ''}<b>${pct(Math.max(100 - acctNow, 0))}</b>.` : ''));
  let over = '';
  if (w.over_limit) {
    const b = mine ? mine.beyond_percent : 0;
    over = `<div class="note bad"><b>Weekly limit reached</b> <span${tip(w.limit_hit_at)}>${ago(w.limit_hit_at)}</span>. ` +
      (b > 0.05 ? `This laptop used about <b>${pct(b)}</b> beyond the limit since then (extra usage).` : `No usage from this laptop since then.`) + `</div>`;
  }
  const five = fiveLine(a.account_id, me);
  return `<div class="card">
    <div class="title-row"><h2><a href="/accounts/${encodeURIComponent(a.account_id)}" data-link style="color:inherit">${esc(a.name)}</a></h2>
      <span class="chip">${esc(planText(a))}</span>${me.account_now === a.account_id ? '<span class="chip accent">signed in now</span>' : ''}
      <span class="chip ${c.cls}">${esc(c.text)}</span></div>
    <div class="split">
      <div>${ring(parts, 100, center, 'this laptop')}</div>
      <div>
        <p class="lead">${lead}</p>
        ${lines.map(l => `<p class="small">${l}</p>`).join('')}
        ${pace ? `<p class="small" style="color:var(--${pace.cls})">${esc(pace.text)}</p>` : ''}
        ${over}${staleNote(a, w)}
        ${why ? `<div class="note ${w.status === 'not_measured' ? 'info' : 'warn'}">${esc(why)}</div>` : ''}
        ${!a.tier || a.tier_source === 'assumed' ? planPicker(a) : ''}
        ${five}
        ${stale(w) === null ? readingForm(a) : ''}
      </div>
    </div>
    <h3>This week</h3>${weekChart(a, { highlight: me.device_id, height: 170 })}${dayBars(a, { highlight: me.device_id })}
    ${(fWeeks(a) || []).some(w => (w.devices || []).some(d => d.device_id === me.device_id))
      ? `<h3>Weekly · Fable</h3><p class="small muted" style="margin:0 0 6px">${esc(FABLE_TIP)}. ${esc(FWEEKS_NOTE)}</p>${fableWeeksTable(a, { only: me.device_id })}` : ''}
  </div>`;
}

function fiveLine(aid, me) {
  // the same current window as the Laptops page and the 5-hour card
  const w = (me.five_hour || []).find(x => x.current && x.account_id === aid);
  if (!w) return '<p class="small" style="margin-top:10px">5-hour limit: no window open for this laptop right now.</p>';
  const bits = [`this laptop <b>${fivePct(w)}</b>`, `account ${fiveAcct(w)}`, `<span${fiveSpan(w)}>resets in ${esc(until(w.end))}</span>`];
  return `<p class="small" style="margin-top:10px">5-hour limit: ${bits.join(' · ')}</p>`;
}

function timelineCard(d) {
  const sw = d.switches || [];
  if (sw.length < 2) return '';
  const t0 = Date.now() - 7 * 86400000, t1 = Date.now();
  const segs = sw.map(s => {
    const a = Math.max(new Date(s.from).getTime(), t0), b = Math.max(new Date(s.to).getTime(), a + 600000);
    return `<span title="${esc((acct(s.account_id) || {}).name || s.account_id)}: ${esc(when(s.from))} - ${esc(when(s.to))}"
      style="position:absolute;left:${((a - t0) / (t1 - t0) * 100).toFixed(2)}%;width:${Math.max((b - a) / (t1 - t0) * 100, 0.4).toFixed(2)}%;background:${acctColor(s.account_id)}"></span>`;
  }).join('');
  const names = [...new Set(sw.map(s => s.account_id))];
  return `<div class="card"><h2>Account switches on ${esc(d.label)} (last 7 days)</h2>
    <div class="timeline" style="position:relative">${segs}</div>
    <div class="legend">${names.map(id => `<span><i class="sw" style="background:${acctColor(id)}"></i>${esc((acct(id) || {}).name || id)}</span>`).join('')}</div>
    <div class="tablewrap" style="margin-top:10px"><table><thead><tr><th>Account</th><th>From</th><th>To</th></tr></thead><tbody>
    ${sw.slice().reverse().map(s => `<tr><td>${esc((acct(s.account_id) || {}).name || s.account_id)}</td><td${tip(s.from)}>${esc(ago(s.from))}</td><td${tip(s.to)}>${esc(ago(s.to))}</td></tr>`).join('')}
    </tbody></table></div></div>`;
}
const ACOLORS = ['--a1', '--a2', '--a3', '--a4', '--a5', '--a6'];
function acctColor(id) {
  const i = (S.data.accounts || []).findIndex(a => a.account_id === id);
  return cssv(ACOLORS[(i < 0 ? 0 : i) % ACOLORS.length]);
}

function pageAccounts() {
  const accs = S.data.accounts || [];
  if (!accs.length) return head('Accounts') + `<div class="card empty"><b>No accounts yet</b>Accounts appear when a laptop with the monitor uses Claude Code.</div>` +
    removedCard('Removed accounts', 'Hidden from every page; their history still counts toward the plan budget.',
      S.data.removed_accounts || [], x => x.account_id, x => `${esc(x.name)}<span class="sub">removed ${esc(ago(x.removed_at))}</span>`, 'restore-account');
  const shown = accs.filter(a => accShown(a));
  const rows = accs.map(a => {
    const w = a.weekly, c = confidence(w);
    const n = (w.devices || []).length;
    const i = shown.indexOf(a);
    return `<tr class="click" data-href="/accounts/${encodeURIComponent(a.account_id)}" data-find="${esc(accFind(a))}"${i >= 0 && onPage('accounts', i, shown.length) ? '' : ' hidden'}>
      <td style="white-space:normal;min-width:150px"><i class="sw" style="background:${acctColor(a.account_id)}"></i> <a href="/accounts/${encodeURIComponent(a.account_id)}" data-link>${esc(a.name)}</a><span class="sub">${esc(planText(a))}</span></td>
      <td class="r" data-label="Week used"><b>${acctFigure(w).text}</b><span class="sub" title="${esc(acctFigure(w).note)}" ${w.over_limit ? 'style="color:var(--bad)"' : ''}>${esc(shortNote(w))}</span>${newWeek(w) && lastWeekText(newWeek(w)) ? `<span class="sub">${esc(lastWeekText(newWeek(w)))}</span>` : ''}</td>
      <td style="min-width:120px;white-space:normal" data-label="By laptop">${accBar(a)}<span class="sub">${n} laptop${n === 1 ? '' : 's'}${w.not_tracked_percent >= 0.5 ? ' · ' + pct(w.not_tracked_percent) + ' not tracked' : ''}</span></td>
      <td data-label="Week resets in">${w.window_known ? resetSpan(w, false, '') : '<span class="muted">no reading</span>'}</td>
      <td class="r" data-label="5-hour now">${fiveAcctCell(a)}</td>
      <td class="r" data-label="5-hour at the limit (7 days)">${fiveLimCell(a)}</td>
      <td class="r" data-label="Busiest 5 hours">${fiveBusyCell(a)}</td>
      ${fableAny() ? `<td class="r" data-label="Fable week">${a.fable ? esc(fableText(a.fable)) : '<span class="muted">—</span>'}${fLimitWeeks(a) ? `<span class="sub fab-txt">limit reached ${fLimitWeeks(a)} of ${fWeeks(a).length} weeks</span>` : ''}</td>` : ''}
      <td data-label="Numbers"><span class="chip ${c.cls}">${esc(c.text)}</span></td></tr>`;
  }).join('');
  const removedAccts = removedCard('Removed accounts', 'Hidden from every page; their history still counts toward the plan budget.',
    S.data.removed_accounts || [], x => x.account_id, x => `${esc(x.name)}<span class="sub">removed ${esc(ago(x.removed_at))}</span>`, 'restore-account');
  const count = k => k === 'all' ? accs.length : accs.filter(a => a.tier === k).length;
  const filters = `<form class="filters" data-form="search" role="search">
    <span class="seg" role="group" aria-label="Show accounts on">${[['all', 'All'], ['pro', 'Pro'], ['max5', 'Max'], ['max20', 'Ultra']].map(([k, t]) =>
      `<button type="button" data-acc-plan="${k}" aria-pressed="${S.accPlan === k}">${t} <span class="n">${count(k)}</span></button>`).join('')}</span>
    <input type="search" id="accSearch" placeholder="Search an account or a laptop" aria-label="Search accounts" value="${esc(S.accQuery)}" autocomplete="off"></form>`;
  return head('Accounts', `<span class="sub">${accs.length} Claude account${accs.length === 1 ? '' : 's'}</span>`) +
    `<div class="card">${filters}<div class="tablewrap"><table class="stack" id="accTable"><thead><tr><th>Account</th><th class="r">Week used</th><th>By laptop</th><th>Week resets in</th><th class="r">5-hour now</th><th class="r" title="5-hour windows that reached the limit, last 7 days">At the limit (7 d)</th><th class="r" title="the account's fullest 5-hour window, last 7 days">Busiest 5 h</th>${fableAny() ? '<th class="r" title="the weekly Fable limit, separate from the weekly all-models one">Fable week</th>' : ''}<th>Numbers</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p class="small" id="accNone"${shown.length ? ' hidden' : ''}>No account matches. <button class="btn link" type="button" data-acc-plan="all" data-clear>Show all accounts</button></p>
    ${pager('accounts', shown.length, 'accounts', true)}</div>` +
    removedAccts;
}
// the Accounts search (an account's name or a laptop that used it) and plan filter
function accFind(a) {
  return [a.name, ...((a.weekly || {}).devices || []).map(d => devName(d.device_id))].join(' ').toLowerCase();
}
function accShown(a, find) {
  return (S.accPlan === 'all' || a.tier === S.accPlan) && (!S.accQuery || (find || accFind(a)).includes(S.accQuery.toLowerCase()));
}
function accBar(a) {
  const w = a.weekly;
  const rg = hasRange(w);
  const segs = (w.devices || []).filter(d => d.percent).map(d => `<span title="${esc(devName(d.device_id))} ${lapPct(d)}" style="width:${Math.min(rg && d.percent_low !== null && d.percent_low !== undefined ? d.percent_low : d.percent, 100)}%;background:${colorOf(d.device_id)}"></span>`);
  if (rg && w.tracked_percent > w.range_low) segs.push(`<span class="rng" title="${esc(`${pctRange(w.range_low, w.tracked_percent)}: how big its limit really is isn't known until Claude reads it`)}" style="width:${Math.max(Math.min(w.tracked_percent, 100) - w.range_low, 0)}%"></span>`);
  if (w.not_tracked_percent >= 0.5) segs.push(`<span title="Not tracked ${pct(w.not_tracked_percent)}" style="width:${Math.min(w.not_tracked_percent, 100)}%;background:${cssv('--other')}"></span>`);
  // no per-laptop split yet: show the account's own total in grey
  if (!segs.length && w.reported) segs.push(`<span title="Whole account ${pct(w.reported)} (not split by laptop yet)" style="width:${Math.min(w.reported, 100)}%;background:${cssv('--other')}"></span>`);
  return `<div class="bar thin">${segs.join('')}</div>`;
}

// "I know when this account's week resets": for an account whose reset Claude
// wasn't read close to (2026-11-04, claude-denim: Wednesday 8 am PKT). The
// server takes it only if it fits the range Claude's readings allow.
function resetForm(a) {
  const w = a.weekly, set = a.weekly_reset_set;
  if (!writes()) return set ? `<p class="small">Weekly reset set by ${esc(set.by || 'an admin')}.</p>` : '';
  if (set) return `<p class="small">Weekly reset set by ${esc(set.by || 'an admin')} (it repeats every week).
    <button class="btn link" type="button" data-reset-clear="${esc(a.account_id)}">Clear it</button></p>`;
  if (!w.resets_range) return '';
  return `<form class="form-grid" data-form="reset-set" data-account="${esc(a.account_id)}" style="margin:6px 0 10px">
    <label>Know when its week resets? One reset (date and time)<input type="datetime-local" name="at" required></label>
    <button class="btn" type="submit">Set reset</button><span class="err" data-err></span></form>`;
}
function pageAccount(id) {
  const a = acct(decodeURIComponent(id));
  if (!a) return head('Account not found') + `<div class="card empty"><b>This account isn't in the monitor</b><a href="/accounts" data-link>Back to accounts</a></div>`;
  const w = a.weekly, c = confidence(w), why = confidenceWhy(w, a);
  const devs = w.devices || [];
  const acctNow = w.account_now_at_least ?? w.reported;
  const parts = devs.filter(d => d.percent).map(d => ({ value: d.percent, color: colorOf(d.device_id), label: devName(d.device_id) }));
  if (w.not_tracked_percent >= 0.5) parts.push({ value: w.not_tracked_percent, color: cssv('--other'), label: 'Not tracked' });
  const g = grown(w), fig = acctFigure(w);
  const center = fig.value === null ? '?' : fig.text.replace('≥ ', '≥');
  const pace = paceOf(w);
  const rename = writes() ? `<button class="btn link" data-rename-account="${esc(a.account_id)}">Rename</button>` : '';
  const removeAcct = writes() ? `<div class="card danger-zone"><h2>Remove this account</h2>
      <p class="small">It disappears from every page. Its history stays and still counts toward the plan budget; you can restore it from Accounts.</p>
      ${confirmButton('remove-account', a.account_id, 'Remove account')}</div>` : '';
  const beyond = devs.reduce((sum, d) => sum + (d.beyond_percent || 0), 0);
  const stats = w.over_limit ? [
    ['Whole account', '100% · limit reached'],
    ['Beyond the limit', pct(beyond, true)],
    ['Not tracked', pct(w.not_tracked_percent)],
    ['Left', '0%'],
  ] : [
    ['Whole account', fig.text + (fig.margin ? `<small class="muted" title="${esc(MARGIN_TIP(fig.margin))}"> ±${fig.margin}</small>` : '')],
    ['Laptops with the monitor', hasRange(w) ? pctRange(w.range_low, w.tracked_percent) : pct(w.tracked_percent)],
    ['Not tracked', pct(w.not_tracked_percent)],
    ['Left', w.reported !== null && w.reported !== undefined ? (g !== null || w.near_limit ? '≈ ' : '') + pct(Math.max(100 - (acctNow || 0), 0)) : '—'],
  ];
  // past the limit the parts add up to more than 100%: show each one's share
  // of everything used instead of cutting the ring off at 100
  const sumParts = parts.reduce((s2, p) => s2 + p.value, 0);
  const ringParts = sumParts > 100 ? parts.map(p => ({ ...p, value: p.value / sumParts * 100 })) : parts;
  const lapRows = devs.map(d => {
    const h5 = a.five_now && a.five_now.devices[d.device_id] !== undefined ? { percent: a.five_now.devices[d.device_id], estimate: a.five_now.estimate, no_limit: a.five_now.no_limit } : null;
    // a laptop is active on ONE account at a time: its live status shows only
    // on the account it is signed in to now; elsewhere, where it is and when it
    // last used this one
    const D = dev(d.device_id) || {}, here = D.account_now === a.account_id;
    const other = !here && D.account_now ? acct(D.account_now) : null;
    const st = d.device_id === REMOVED ? ['idle', 'Removed']
      : here ? status(D.status) : ['idle', other ? 'On ' + other.name + ' now' : 'Not on this account now'];
    const when = d.device_id === REMOVED ? '' : here ? (D.last_seen ? ago(D.last_seen) : '')
      : (d.last_at ? 'last used here ' + ago(d.last_at) : '');
    const nameCell = d.device_id === REMOVED ? `<span class="muted">Removed laptops</span><span class="sub">still counted in this account</span>`
      : `<a href="/laptops/${encodeURIComponent(d.device_id)}" data-link>${esc(devName(d.device_id))}</a>`;
    return `<tr ${d.device_id === REMOVED ? '' : `class="click" data-href="/laptops/${encodeURIComponent(d.device_id)}"`}>
      <td><i class="sw" style="background:${colorOf(d.device_id)}"></i> ${nameCell}</td>
      <td class="r" data-label="Week"><b>${lapPct(d)}</b></td><td class="r" data-label="5-hour">${h5 ? fivePct(h5) : '—'}</td>
      <td class="r" data-label="Share">${d.share_of_account !== null && d.share_of_account !== undefined ? (g !== null || stale(w) !== null ? '≤' : '') + r0(d.share_of_account * 100) + '%' : '—'}</td>
      <td class="r" data-label="Beyond limit">${d.beyond_percent ? pct(d.beyond_percent, true) : '—'}</td>
      <td class="r" data-label="API-equiv. ($)">${usd(d.units)}</td>
      <td data-label="Status"><span class="dot ${st[0]}"></span> ${esc(st[1])}<span class="sub">${esc(when)}</span></td></tr>`;
  }).join('');
  const reads = (a.readings || []).map(r => `<tr${r.doubtful ? ' class="doubt"' : ''}><td${tip(r.at)}>${esc(ago(r.at))}</td><td>${r.kind === 'weekly' ? 'Weekly' : '5-hour'}</td>
    <td class="r">${pct(r.percent)}${r.doubtful ? `<span class="sub"><span class="chip warn" title="${esc(r.doubtful)}">doesn't fit · left out</span></span>` : ''}</td><td>${{ typed: 'typed here', desktop: 'desktop app (automatic, latest)' }[r.source] || 'Claude Code (terminal)'}</td>
    <td class="r">${writes() && r.id ? `<button class="btn link danger" data-delete-reading="${esc(r.id)}" style="color:var(--bad)">Delete</button>` : ''}</td></tr>`).join('');
  return `<div class="crumb"><a href="/accounts" data-link>Accounts</a> ›</div>` +
    head(a.name, `<span class="chip">${esc(planText(a))}</span><span class="chip ${c.cls}">${esc(c.text)}</span>${newWeekChip(w)}${rename}`) +
    `<div class="card"><div class="split"><div>${ring(ringParts, 100, center, w.over_limit ? 'limit reached' : 'whole account')}</div><div>
      <div class="legend" style="margin-top:0">${parts.map(p => `<span><i class="sw" style="background:${p.color}"></i>${esc(p.label)} <b>${pct(p.value)}</b></span>`).join('')}</div>
      <div class="stats">${stats.map(s => `<div class="stat"><div class="k">${s[0]}</div><div class="v num">${s[1]}</div></div>`).join('')}</div>
      ${w.window_known ? `<p class="small">${resetSpan(w, false, 'Week resets in')}.${w.resets_range ? ` <span class="muted" title="${esc(weekReset(w).title)}">Claude hasn't been seen resetting this account's week to the hour yet, so it is a range (exact times on hover); the next reading after the reset shows it.</span>` : ''} ${w.reported !== null && w.reported !== undefined ? `Last exact reading: ${pct(w.reported)}, ${ago(w.reported_at)}${grown(w) !== null ? ' (since then estimated from every message)' : ''}.` : 'No exact reading since the week reset yet: until one comes, it is estimated from every message.'}${w.early_reset ? ' ' + esc(`This week's limit was reset early${w.early_from !== null && w.early_from !== undefined ? ` (Claude's reading came down from ${pct(w.early_from)} to ${pct(w.reported)})` : ''}: a weekly reset was redeemed (it puts the week back to 0%), or Claude reset it. The week still ends at its usual time, and its laptops count from the reset.`) : ''}</p>` : `<p class="small">${esc(hasRange(w)
        ? "No reading from Claude yet, so the week's figure is a range: the monitored laptops' use against this plan's limit, which can be up to 25% bigger than its average. It becomes one exact figure as soon as Claude reads this account - the Claude desktop app on a laptop signed in to it does that by itself (open the Claude icon next to the clock to have it check now)."
        : "No reading from Claude yet: its % comes from the Claude desktop app on a laptop signed in to it (open the Claude icon next to the clock to have it check now).")}</p>`}
      ${newWeek(w) ? `<div class="note info"><b>New week</b>: it reset <span${resetTip(newWeek(w))}>${esc(resetAgo(newWeek(w)))}</span>${lastWeekText(newWeek(w)) ? ' - ' + esc(lastWeekText(newWeek(w))) : ''}. ${w.tracked_units > 0 ? 'Since then it is counted from every message.' : 'No laptop with the monitor has used it since.'}${w.reported === null || w.reported === undefined ? " Claude hasn't sent a reading of the new week yet." : ''} Earlier weeks are on <a href="/history" data-link>History</a>.</div>` : ''}
      ${silentHint(a, S.data.devices || [], devs.some(d => d.percent > 0))}
      ${resetForm(a)}
      <p class="small">5-hour limit now: ${a.five_now ? `whole account <b>${fiveAcct(a.five_now)}</b> (${fiveSrc(a.five_now)}) · <span${fiveSpan(a.five_now)}>resets in ${esc(until(a.five_now.end))}</span>` : 'no window open.'}</p>
      ${pace ? `<p class="small" style="color:var(--${pace.cls})">${esc(pace.text)}</p>` : ''}
      ${w.over_limit ? `<div class="note bad"><b>Weekly limit reached</b> <span${tip(w.limit_hit_at)}>${ago(w.limit_hit_at)}</span>. ${beyond > 0.05 ? `Since then the laptops used about ${pct(beyond)} more (extra usage, billed separately).` : 'No laptop has used it since (Claude blocks the account until the reset unless extra usage is on).'}</div>` : ''}
      ${staleNote(a, w)}
      ${why ? `<div class="note ${w.status === 'not_measured' ? 'info' : 'warn'}">${esc(why)}</div>` : ''}
      ${planPicker(a)}
    </div></div></div>
    <div class="card"><h2>This week, by laptop</h2>${weekChart(a)}${dayBars(a)}</div>
    ${fiveRecentCard(a)}
    ${fableCard(a)}
    ${ntAccountCard(a)}
    <div class="card"><div class="title-row"><h2>By model</h2>${modelBar(a.models)}</div>
      ${modelChart(a)}${modelTable(a.models)}</div>
    <div class="card"><h2>Laptops on this account</h2>${devs.length ? `<div class="tablewrap"><table class="stack"><thead><tr><th>Laptop</th><th class="r">Week</th><th class="r">5-hour</th><th class="r">Share</th><th class="r">Beyond limit</th><th class="r">API-equiv. ($)</th><th>Status</th></tr></thead><tbody>${lapRows}</tbody></table></div>` : '<p class="small">No laptop with the monitor used this account this week.</p>'}</div>
    <div class="card"><h2>Add a reading from Claude (optional)</h2>
      <p class="small" style="margin:0 0 4px">Readings this week. Delete one that was typed wrong.</p>
      ${readingForm(a, 'weekly')}${readingForm(a, '5h')}
      ${reads ? `<div class="tablewrap" style="margin-top:12px"><table><thead><tr><th>When</th><th>Limit</th><th class="r">%</th><th>Source</th><th></th></tr></thead><tbody>${reads}</tbody></table></div>` : '<p class="small">None yet.</p>'}
    </div>` + removeAcct;
}

function pageLaptops() {
  const devs = S.data.devices || [];
  if (!devs.length) return head('Laptops') + `<div class="card empty"><b>No laptops yet</b>See <a href="/setup" data-link>Setup</a> to install the monitor.</div>` +
    removedCard('Removed laptops', 'Their agents are refused until restored here, or until the setup is run on them again (then they come back by themselves); their past usage still counts toward each account.',
      S.data.removed_devices || [], x => x.device_id, x => `${esc(x.label)}<span class="sub">removed ${esc(ago(x.removed_at))}</span>`, 'restore-laptop');
  const rows = devs.map(d => {
    const st = status(d.status);
    const ids = Object.keys(d.accounts);
    if (d.account_now && !ids.includes(d.account_now)) ids.unshift(d.account_now);
    const used = ids.map(aid => {
      const x = d.accounts[aid], now = aid === d.account_now;
      const v = x && x.weekly && x.weekly.percent !== null && x.weekly.percent !== undefined ? ' ' + lapPct(x.weekly) : '';
      return `<span class="chip ${now ? 'accent' : ''}" style="margin:1px 4px 1px 0" title="${now ? 'signed in now' : 'used earlier this week'}">${esc((acct(aid) || {}).name || aid)}${v}${now ? ' · now' : ''}</span>`;
    }).join('');
    const ag = d.agent.needs_reinstall ? '<span class="chip warn">reinstall</span>'
      : d.agent.update_available ? `<span class="chip accent" title="${esc(S.data.release.version)} available">${esc(d.agent.version)} → ${esc(S.data.release.version)}</span>` : `<span class="chip">${esc(d.agent.version)}</span>`;
    const find = [d.label, ...ids.map(aid => (acct(aid) || {}).name || aid)].join(' ').toLowerCase();
    return `<tr class="click" data-href="/laptops/${encodeURIComponent(d.device_id)}" data-find="${esc(find)}"${lapShown(d, find) && lapOnPage(d) ? '' : ' hidden'}>
      <td><i class="sw" style="background:${colorOf(d.device_id)}"></i> <a href="/laptops/${encodeURIComponent(d.device_id)}" data-link>${esc(d.label)}</a><span class="sub">${esc(d.platform || '')}</span></td>
      <td data-label="Status"><span class="dot ${st[0]}"></span> ${esc(st[1])}${catchChip(d)}<span class="sub">${esc(ago(d.last_seen))}</span></td>
      <td class="wide" style="white-space:normal;min-width:180px" data-label="Accounts this week">${used || '<span class="muted">no usage this week</span>'}</td>
      <td style="white-space:normal" data-label="Claude in">${appsText(d)}</td>
      <td data-label="5-hour now">${fiveCell(d)}</td>
      <td class="r" data-label="5-hour at the limit (7 days)">${fiveLapLimCell(d)}</td>
      <td class="r" data-label="Its busiest 5 hours">${fiveLapBusyCell(d)}</td>
      ${fableAny() ? `<td class="r" data-label="Fable week">${fableLapCell(d)}</td>` : ''}
      <td data-label="Agent">${ag}</td></tr>`;
  }).join('');
  const silent = devs.filter(d => d.status === 'silent').length;
  const count = k => k === 'all' ? devs.length : devs.filter(d => d.status === k).length;
  const filters = `<form class="filters" data-form="search" role="search">
    <span class="seg" role="group" aria-label="Show laptops">${[['all', 'All'], ['reporting', 'Reporting'], ['late', 'Late'], ['silent', 'Silent']].map(([k, t]) =>
      `<button type="button" data-lap-filter="${k}" aria-pressed="${S.lapFilter === k}">${t} <span class="n">${count(k)}</span></button>`).join('')}</span>
    <input type="search" id="lapSearch" placeholder="Search a laptop or account" aria-label="Search laptops" value="${esc(S.lapQuery)}" autocomplete="off"></form>`;
  const none = !devs.some(d => lapShown(d, [d.label, ...Object.keys(d.accounts).map(aid => (acct(aid) || {}).name || aid)].join(' ').toLowerCase()));
  return head('Laptops', `<span class="sub">${devs.length} laptop${devs.length === 1 ? '' : 's'}${silent ? ` · ${silent} silent` : ''}</span>`) +
    `<div class="card">${filters}<div class="tablewrap"><table class="stack" id="lapTable"><thead><tr><th>Laptop</th><th>Status</th><th>Accounts this week (% of each account's limit)</th><th>Claude in</th><th>5-hour now</th><th class="r" title="windows this laptop used that reached the account's limit, last 7 days">At the limit (7 d)</th><th class="r" title="this laptop's biggest share of a 5-hour window, last 7 days">Its busiest 5 h</th>${fableAny() ? '<th class="r" title="its use of the weekly Fable limit (messages until a reading gives the %)">Fable week</th>' : ''}<th>Agent</th></tr></thead><tbody>${rows}</tbody></table></div>${pager('laptops', lapMatches().length, 'laptops')}
    <p class="small" id="lapNone"${none ? '' : ' hidden'}>No laptop matches. <button class="btn link" type="button" data-lap-filter="all" data-clear>Show all laptops</button></p></div>` +
    (S.data.unlinked.length ? `<p class="small">${S.data.unlinked.map(id => esc(devName(id))).join(', ')} not linked to an account yet (old agent).</p>` : '') +
    removedCard('Removed laptops', 'Their agents are refused until restored here, or until the setup is run on them again (then they come back by themselves); their past usage still counts toward each account.',
      S.data.removed_devices || [], x => x.device_id, x => `${esc(x.label)}<span class="sub">removed ${esc(ago(x.removed_at))} · last report ${esc(ago(x.last_seen))}</span>`, 'restore-laptop');
}

// the laptops the filter and search show, and whether one is on the current page
function lapFind(d) {
  const ids = Object.keys(d.accounts);
  if (d.account_now && !ids.includes(d.account_now)) ids.unshift(d.account_now);
  return [d.label, ...ids.map(aid => (acct(aid) || {}).name || aid)].join(' ').toLowerCase();
}
const lapMatches = () => (S.data.devices || []).filter(d => lapShown(d, lapFind(d)));
function lapOnPage(d) { const m = lapMatches(); return onPage('laptops', m.indexOf(d), m.length); }
// the Laptops filter (status) and search (name or account)
function lapShown(d, find) {
  return (S.lapFilter === 'all' || d.status === S.lapFilter) && (!S.lapQuery || find.includes(S.lapQuery.toLowerCase()));
}

// what the agent sees of the desktop app's usage record (agent 3.3.2+)
function desktopText(d) {
  const g = d.desktop;
  if (!g) return '';
  if (g.error) return `<p class="small">Desktop app usage record: couldn't be read (${esc(g.error)}).</p>`;
  if (!g.app) return '<p class="small">Claude desktop app: not installed for this user.</p>';
  if (!g.file) return '<p class="small">Claude desktop app: installed, but it keeps no usage record (the account\'s % can\'t be read from it).</p>';
  const bits = [`updated <span${tip(g.changed)}>${esc(ago(g.changed))}</span>`];
  if (g.latest) bits.push(`latest entry <span${tip(g.latest)}>${esc(ago(g.latest))}</span>${g.latest_org_known === false ? ' (account not recognised)' : ''}`);
  if (g.sent_upto) bits.push(`sent up to <span${tip(g.sent_upto)}>${esc(ago(g.sent_upto))}</span>`);
  // the app records the % only for a day after its tray icon was opened
  if (g.tray_open) {
    const paused = Date.now() - Date.parse(g.tray_open) > 24 * 3600e3;
    bits.push(`tray icon opened <span${tip(g.tray_open)}>${esc(ago(g.tray_open))}</span>` +
      (paused ? " (the app's own exact check is paused until the Claude icon next to the clock is clicked; the % keeps updating from every message)" : ''));
  }
  if (Array.isArray(g.per_day)) bits.push(`entries per day ${g.per_day.slice(0, 7).map(n => Math.round(+n) || 0).join(' / ')} (today first)`);
  if (g.code_version) bits.push(`app's Claude Code ${esc(g.code_version)}`);
  return `<p class="small">Desktop app usage record (the account's %): ${bits.join(' · ')}.</p>`;
}

// which Claude program a laptop's messages come from (last 7 days)
function appsText(d) {
  const apps = d.apps || [];
  if (!apps.length) return '<span class="muted" title="Shown from agent 3.3.1 on">—</span>';
  return apps.map(x => `<span class="chip" title="${+x.messages || 0} messages, last ${esc(ago(x.last))}">${esc(x.app)}</span>`).join(' ');
}

function removedCard(title, note, items, idOf, label, action) {
  if (!items.length || !writes()) return '';
  const purge = action.replace('restore', 'purge');
  return `<div class="card"><h2>${title}</h2><p class="small">${note}</p>
    <p class="small"><b>Delete permanently</b> erases ${action.includes('laptop') ? 'all its messages, readings and its private link' : 'all its messages (on every laptop) and readings'} from the server for good. ${action.includes('laptop') ? 'It disappears from the app and its agent is refused from then on - until someone runs the setup on it again: then it comes back by itself and sends its history again' : 'It disappears from the app, and old history that still arrives for it is thrown away. If a laptop is signed in to it again, it comes back by itself, and laptops that still have its messages send them again'}. What no laptop sends again stays erased.</p>
    <div class="tablewrap"><table><tbody>${items.map(x =>
    `<tr><td>${label(x)}</td><td class="r"><span class="row" style="justify-content:flex-end">
      <button class="btn" data-act="${action}" data-id="${esc(idOf(x))}">Restore</button>
      ${confirmButton(purge, idOf(x), 'Delete permanently')}</span></td></tr>`).join('')}</tbody></table></div></div>`;
}

// Two-step button for anything hard to undo: first click asks, second does it.
function confirmButton(action, id, label) {
  return `<span class="row confirm" data-confirm>
    <button class="btn danger" type="button" data-ask>${esc(label)}</button>
    <span class="row" data-sure hidden><span class="small" style="margin:0">Are you sure?</span>
      <button class="btn danger" type="button" data-act="${action}" data-id="${esc(id)}">Yes, ${esc(label.toLowerCase())}</button>
      <button class="btn" type="button" data-cancel>Cancel</button></span></span>`;
}

function pageLaptop(id) {
  const d = dev(decodeURIComponent(id));
  if (!d) return head('Laptop not found') + `<div class="card empty"><b>This laptop isn't in the monitor</b><a href="/laptops" data-link>Back to laptops</a></div>`;
  const st = status(d.status);
  const rename = writes() ? `<button class="btn link" data-rename-laptop="${esc(d.device_id)}">Rename</button>` : '';
  const rows = Object.entries(d.accounts).map(([aid, x]) => {
    const a = acct(aid) || { name: aid }, w = x.weekly || {};
    const h = (d.five_hour || []).find(v => v.current && v.account_id === aid);   // same window as the 5-hour card
    const nw = newWeekLine((a || {}).weekly);
    return `<tr class="click" data-href="/accounts/${encodeURIComponent(aid)}"><td><a href="/accounts/${encodeURIComponent(aid)}" data-link>${esc(a.name)}</a><span class="sub">${esc(a.tier ? planText(a) : 'plan unknown')}</span>${nw ? `<span class="sub"${resetTip(newWeek(a.weekly))}>${esc(nw)}</span>` : ''}</td>
      <td class="r"><b>${lapPct(w)}</b></td><td class="r">${h ? fivePct(h) : '<span class="muted">—</span>'}</td>
      <td class="r">${w.share_of_account !== null && w.share_of_account !== undefined ? r0(w.share_of_account * 100) + '%' : '—'}</td>
      <td class="r">${w.beyond_percent ? pct(w.beyond_percent, true) : '—'}</td><td class="r">${usd(w.units)}</td></tr>`;
  }).join('');
  const capture = { captured: 'Limits are read automatically (terminal Claude Code).', no_limits: 'Claude Code runs here but sends no plan limits (not Pro/Max?).',
                    not_captured: 'Claude\'s % isn\'t read here: it comes from the Claude desktop app on a laptop signed in to the account.' }[d.limit_capture];
  return `<div class="crumb"><a href="/laptops" data-link>Laptops</a> ›</div>` +
    head(d.label, `<span class="row" style="gap:6px"><span class="dot ${st[0]}"></span>${esc(st[1])} · ${esc(ago(d.last_seen))}${catchChip(d)}</span>${rename}`) +
    `<div class="card"><h2>This week</h2>${rows ? `<div class="tablewrap"><table><thead><tr><th>Account</th><th class="r">Week</th><th class="r">5-hour</th><th class="r">Share of account</th><th class="r">Beyond limit</th><th class="r">API-equiv. ($)</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="small">No usage this week.</p>'}</div>` +
    myDays(d) +
    timelineCard(d) +
    fiveCard(d) +
    (fableLapWeeks(id, S.data.accounts || []) ? `<div class="card fable-sec"><h2>Weekly · Fable</h2><p class="small muted" style="margin:0 0 6px">${esc(FABLE_TIP)}. ${esc(FWEEKS_NOTE)}</p>${fableLapWeeks(id, S.data.accounts || [])}</div>` : '') +
    `<div class="card"><h2>By model</h2>${modelTable(d.models, { account: true })}</div>` +
    `<div class="card"><h2>Agent</h2>
      <p class="small">Version <b>${esc(d.agent.version || 'older than 3.0')}</b>${d.agent.os ? ' · ' + esc(d.agent.os) : ''}${d.agent.python ? ' · Python ' + esc(d.agent.python) : ''}</p>
      ${d.agent.needs_reinstall ? '<div class="note warn">This laptop runs an agent older than 3.0, which can\'t be notified of updates. Reinstall it once from <a href="/setup" data-link>Setup</a>.</div>' : ''}
      ${d.agent.update_available ? `<div class="note info">Version ${esc(S.data.release.version)} is available. On this laptop: double-click <code>Update.cmd</code> (Windows) or run <code>sh update.sh</code> in the agent folder.</div>` : ''}
      ${d.agent.error ? `<div class="note bad">Last update failed: ${esc(d.agent.error)}</div>` : ''}
      <p class="small">${esc(capture || '')}</p>
      <p class="small">Claude in: ${appsText(d)}</p>
      ${desktopText(d)}
      ${d.status !== 'reporting' ? '<div class="note warn">This laptop hasn\'t checked in recently. It may be off or asleep, or its scheduled task stopped.</div>' : ''}
      ${writes() ? `<label class="switch" style="margin-top:8px"><input type="checkbox" data-notes-hidden="${esc(d.device_id)}"${d.notes_hidden ? ' checked' : ''}>
        Keep this laptop's agent notes off Health (for your own PC; its usage still counts everywhere)</label>` : ''}
    </div>` + (writes() ? (S.data.user_pages ? linkCard(d) : '') + `<div class="card danger-zone"><h2>Remove this laptop</h2>
      <p class="small">It disappears from every page, its agent's reports are refused from now on, and its private link stops working. Its past usage still counts toward each account, as "Removed laptops". You can restore it from Laptops.</p>
      ${confirmButton('remove-laptop', d.device_id, 'Remove laptop')}</div>` : '');
}

function linkCard(d) {
  const url = d.link ? location.origin + '/me/' + d.link.token : '';
  return `<div class="card"><h2>Private link</h2>
    <p class="small">For the person who uses this laptop. The link shows only this laptop's numbers - no other laptop or person - and lets them add Claude\'s % for the accounts this laptop uses. No password is needed. With agent 3.1 or newer the laptop gets it by itself, as a <b>My Claude usage</b> shortcut; otherwise send it to them.</p>
    ${d.link_off ? '<div class="note warn">Turned off: this laptop gets no link (and its shortcut is removed) until you create one.</div>' : ''}
    ${d.link ? `<div class="linkbox"><code id="linkText">${esc(url)}</code><button class="btn" type="button" data-act="copy-link">Copy</button></div>
      <p class="small">Created ${esc(ago(d.link.created_at))} · ${d.link.last_used ? 'last opened ' + esc(ago(d.link.last_used)) : 'not opened yet'}</p>
      <div class="row" style="margin-top:10px">
        <button class="btn" type="button" data-act="link-create" data-id="${esc(d.device_id)}">New link</button>
        ${confirmButton('link-revoke', d.device_id, 'Turn off link')}</div>
      <p class="small">A new link replaces this one; the old one stops working at once (the laptop's shortcut picks up the new one within 5 minutes).</p>`
    : `<button class="btn primary" type="button" data-act="link-create" data-id="${esc(d.device_id)}" style="margin-top:8px">Create private link</button>`}</div>`;
}

const OS_CMDS = {
  win: ['Expand-Archive .\\claude-usage-agent.zip -DestinationPath $HOME -Force', 'cd $HOME\\claude-usage-agent',
        'powershell -ExecutionPolicy Bypass -File .\\install-windows.ps1 -Label "their-name"'],
  mac: ['unzip -o claude-usage-agent.zip -d ~', 'cd ~/claude-usage-agent', 'sh install-mac-linux.sh their-name'],
};
const cmdBox = c => `<div class="cmd"><code>${esc(c)}</code><button class="btn" type="button" data-copy>Copy</button></div>`;

function pageSetup() {
  const rel = S.data.release, devs = S.data.devices || [];
  const upd = devs.filter(d => d.agent.update_available), old = devs.filter(d => d.agent.needs_reinstall), silent = devs.filter(d => d.status === 'silent');
  const lapRows = devs.map((d, i) => {
    const st = status(d.status);
    const ag = d.agent.needs_reinstall ? '<span class="chip warn">reinstall once</span>'
      : d.agent.update_available ? `<span class="chip accent">${esc(d.agent.version)} → ${esc(rel.version)}</span>` : `<span class="chip good">${esc(d.agent.version)} · up to date</span>`;
    return `<tr class="click" data-href="/laptops/${encodeURIComponent(d.device_id)}"${onPage('setup', i, devs.length) ? '' : ' hidden'}><td><a href="/laptops/${encodeURIComponent(d.device_id)}" data-link>${esc(d.label)}</a><span class="sub">${esc(d.platform || '')}</span></td>
      <td data-label="Status"><span class="dot ${st[0]}"></span> ${esc(st[1])}${catchChip(d)}<span class="sub">${esc(ago(d.last_seen))}</span></td><td data-label="Agent">${ag}</td></tr>`;
  }).join('');
  const list = (title, arr, extra) => arr.length ? `<h3>${title}</h3><ul class="small" style="padding-left:18px">${arr.map(d => `<li><a href="/laptops/${encodeURIComponent(d.device_id)}" data-link>${esc(d.label)}</a>${extra(d)}</li>`).join('')}</ul>` : '';
  const step = (n, title, note) => `<li><span class="n">${n}</span><div><b>${title}</b><span>${note}</span></div></li>`;
  const add = `<div class="card"><h2>Add a laptop</h2>
      <ol class="steps3">
        ${step(1, 'Build the agent package', "<code>python release.py --build-only</code> in the project folder makes <code>dist/claude-usage-agent.zip</code>, with this server's address and token in its <code>config.json</code>")}
        ${step(2, 'Install it on the laptop', "Unzip it on the computer that uses Claude Code and run its installer (Python 3.8+) with the person's name")}
        ${step(3, 'It appears here within a minute', 'It reports every minute and updates itself. Nothing shows on their laptop.')}
      </ol>
      <details class="small more-info"><summary>Details: the commands, what the person sees</summary>
        <p class="small">Send the zip to the person (it holds the ingest token: only to your own people). In a terminal, in the folder with the zip, one line at a time (replace <code>their-name</code>):</p>
        <p class="small"><b>Windows</b> (PowerShell):</p>${OS_CMDS.win.map(cmdBox).join('')}
        <p class="small"><b>Mac / Linux</b>:</p>${OS_CMDS.mac.map(cmdBox).join('')}
        <p class="small">The installer uploads the laptop's Claude Code history once (in the background), then reports every minute from a scheduled task (Windows) or a cron line (Mac / Linux). No admin rights needed. Nothing shows on the laptop; the person's prompts, replies and code never leave it - only token counts, models and times. To remove it, see <code>README.txt</code> in the agent folder.</p></details></div>`;
  // agents: up to date / updating / reinstall, as a ring
  const parts = [[devs.length - upd.length - old.length, 'up to date', '--good'], [upd.length, 'updating', '--accent'], [old.length, 'reinstall once', '--warn']].filter(p => p[0] > 0);
  const agents = `<div class="card"><h2>Agents</h2>
      <div class="split-ring">${ring(parts.map(([n, label, c]) => ({ value: devs.length ? n / devs.length * 100 : 0, color: cssv(c), label })), 100,
        `${devs.length - upd.length - old.length}/${devs.length}`, 'up to date', 130)}
      <div class="small" style="margin:0">${parts.map(([n, label, c]) => `<div><i class="sw" style="background:var(${c})"></i> ${n} ${label}</div>`).join('')}
        ${silent.length ? `<div><span class="dot bad"></span> ${silent.length} not reporting</div>` : ''}
        ${rel ? `<div class="sub" style="margin-top:6px">Latest ${esc(rel.version)}, released <span${tip(rel.released_at)}>${esc(ago(rel.released_at))}</span></div>` : '<div class="sub">No agent release published on this server yet.</div>'}</div></div>
      ${rel && rel.notes ? `<p class="small">${esc(rel.notes)}</p>` : ''}
      ${list('Waiting for an update', upd, d => ` - has ${esc(d.agent.version)}`)}
      ${list('Need one reinstall (agent older than 3.0)', old, () => '')}
      ${list('Not reporting', silent, d => ` - last seen ${esc(ago(d.last_seen))}`)}
      <details class="small more-info"><summary>How updates work</summary><p class="small">When a version is published (<code>python release.py --bump patch</code>), laptops on agent 3.2+ install it by themselves within 5 minutes (signed, checked, rolled back if it won't start). Laptops on 3.0 / 3.1: double-click <code>Update.cmd</code> (Windows) or run <code>sh update.sh</code> (Mac/Linux) once. Settings and history are kept.</p></details></div>`;
  return head('Setup', '<span class="sub">add laptops, keep their agents current, plan limits</span>') + add +
    `<div class="setup-row">${agents}${budgetCard()}</div>${fableSetupCard()}
    <div class="card"><h2>Laptops</h2>${devs.length ? `<div class="tablewrap"><table class="stack"><thead><tr><th>Laptop</th><th>Status</th><th>Agent</th></tr></thead><tbody>${lapRows}</tbody></table></div>${pager('setup', devs.length, 'laptops')}` : '<p class="small">None yet.</p>'}</div>`;
}

// Plan limits: what each plan allows (API-equivalent $), learned from Claude's
// own readings, and the admin's own Pro number if set
function budgetCard() {
  const f = S.data.fits || {};
  const accs = S.data.accounts || [];
  const w = f.weekly || {}, h = f['5h'] || {};
  const mult = (x, t) => ((x.mult || {})[t]) || ({ pro: 1, max5: 5, max20: 20 })[t];
  const plan = (t, name, times) => {
    const n = accs.filter(a => a.tier === t).length;
    const noFive = t === 'max20' && accs.some(a => a.tier === t && a.five_no_limit);
    return `<div class="plan"><div><b>${name}</b> <span class="sub">${times}</span></div>
      <span class="num big">${w.budget ? money(w.budget * mult(w, t)) : '—'}</span><span class="sub">a week</span>
      <span class="sub">${noFive ? 'no 5-hour limit' : '5-hour ' + (h.budget ? money(h.budget * mult(h, t)) : '—')} · ${n} account${n === 1 ? '' : 's'}</span></div>`;
  };
  const row = (k, label, per) => {
    const x = f[k] || {}, set = x.source === 'set', est = x.source === 'estimate', learned = est ? null : x.learned;
    const c = { high: ['good', 'sure'], medium: ['accent', 'fair'], low: ['warn', 'rough'], none: ['', 'not measured yet'], estimate: ['', 'not measured yet'] }[set ? 'high' : (x.confidence || 'none')];
    return `<tr><td><b>${label}</b><span class="sub">per ${per}</span></td>
      <td class="r">${learned ? usd(learned) : '—'}<span class="sub">${set ? 'learned' : 'learned · ' + c[1]}</span></td>
      <td class="r">${x.budget ? `<b>${usd(x.budget)}</b><span class="sub">${set ? 'your number' : est ? 'estimate from the weekly' : 'learned'}</span>` : '—'}</td>
      <td><input id="bud-${k}" name="${k === 'weekly' ? 'weekly' : 'five_hour'}" type="number" min="0" step="0.01" placeholder="${learned ? learned.toFixed(2) : 'e.g. 80'}" value="${set ? esc(x.budget) : ''}" style="width:110px" aria-label="Your Pro budget ${label}"></td></tr>`;
  };
  const own = w.source === 'set' || h.source === 'set';
  return `<div class="card"><h2>Plan limits</h2>
    <div class="plans">${plan('pro', 'Pro', '')}${plan('max5', 'Max', `(about ${esc(String(((S.data.fits || {}).weekly || {}).mult ? S.data.fits.weekly.mult.max5 : 5))}x Pro a week)`)}${plan('max20', 'Ultra', `(about ${esc(String(((S.data.fits || {}).weekly || {}).mult ? S.data.fits.weekly.mult.max20 : 6.5))}x Pro a week)`)}</div>
    <p class="small">API-equivalent usage each plan allows, learned from Claude's own % readings${own ? ' - <b>your own Pro number is in use</b>' : ''}. It turns a laptop's usage into "% of the limit".</p>
    ${writes() ? `<details class="small more-info"${own ? ' open' : ''}><summary>Set your own Pro number</summary>
    <p class="small">Measured from your readings: a Max week is about 5 times Pro's (as Claude says) and an Ultra week about 6.5 times (Claude says 10x; the readings don't show that much). Ultra has no 5-hour limit for verified accounts; one is shown only while Claude reports it. Leave a box empty to use the learned number.</p>
    <form data-form="budget"><div class="tablewrap"><table><thead><tr><th>Limit</th><th class="r">Learned (Pro)</th><th class="r">In use (Pro)</th><th>Your Pro number ($)</th></tr></thead>
      <tbody>${row('weekly', 'Weekly', 'week')}${row('5h', '5-hour', '5 hours')}</tbody></table></div>
      <div class="row" style="margin-top:10px"><button class="btn primary" type="submit">Save</button><button class="btn" type="button" data-budget-clear>Use the learned numbers</button><span class="err" data-err></span></div></form></details>` : ''}</div>`;
}

// ------------------------------------------------------------------ health (the doctor)
const LEVEL = { bad: ['bad', 'Problem'], warn: ['warn', 'Check'], info: ['', 'Tip'] };
function healthItems() { return ((S.data.health || {}).items) || []; }
// Health topics and the rows of one kind shown together ("7 laptops ...")
const TOPICS = [['all', 'All'], ['laptops', 'Laptops'], ['accounts', 'Accounts'], ['desktop', 'Desktop app'], ['server', 'Server']];
function topicOf(x) {
  if ((x.group || '').startsWith('desktop')) return 'desktop';
  if (x.area === 'server') return 'server';
  if (x.area === 'laptops') return 'laptops';
  return 'accounts';
}
const TOPIC_LABEL = { laptops: 'Laptops', accounts: 'Accounts', desktop: 'Desktop app', server: 'Server' };
function groupText(key, n) {
  const g = key.split(':')[0], name = key.slice(g.length + 1);
  return ({
    'estimated': [`${n} accounts estimated since their last exact %`, "Normal between the desktop app's own checks: the % keeps updating from every message."],
    'deleted-use': [`${n} laptops used ${name}, which was deleted permanently`, 'Their old history for it is left out. If anyone works on it again, it comes back by itself.'],
    'desktop-paused': [`${n} laptops: the desktop app's own % check is paused`, 'Nothing is lost: the % keeps updating from every message. Opening the Claude icon next to the clock resumes it.'],
    'chat-only': [`${n} laptops use only Claude chat right now`, 'Chat isn\'t logged on the laptop, so it shows as "not tracked" on the account.'],
    'laptop-back': [`${n} laptops came back by themselves`, 'The setup was run on them again after they were removed or deleted.'],
    'account-back': [`${n} accounts came back by themselves`, 'Someone used them again after they were deleted.'],
    'desktop-unmatched': [`${n} laptops have desktop % entries that can't be matched to an account`, 'New entries are counted while the agent runs.'],
  })[g] || [`${n} similar notes`, ''];
}
// a note's first sentence is its headline, the rest the detail
function splitNote(t) {
  const m = /^(.{12,}?[.:])\s+(.*)$/s.exec(t || '');
  return m ? [m[1].replace(/:$/, ''), m[2].charAt(0).toUpperCase() + m[2].slice(1)] : [t, ''];
}
function healthAct(x) {
  let act = x.action && x.action.act === 'delete-reading' && writes()
    ? ` <button class="btn link danger" type="button" data-delete-reading="${esc(x.action.id)}" style="color:var(--bad)">Delete reading</button>` : '';
  // "which plan is this account?" - one click sets it (and the question goes away)
  if (x.action && x.action.act === 'ask-plan' && writes()) {
    const b = (v, l) => `<button type="button" data-plan="${v}" data-account="${esc(x.action.account_id)}" aria-pressed="${x.action.detected === v}">${l}</button>`;
    act = ` <span class="seg ask-plan">${b('pro', 'Pro')}${b('max5', 'Max')}${b('max20', 'Ultra')}</span>`;
  }
  return act;
}
function healthRow(x, off) {
  const lv = x.level === 'info' ? ['', TOPIC_LABEL[topicOf(x)]] : (LEVEL[x.level] || ['', x.level]);
  const [title, detail] = splitNote(x.text);
  return `<li class="hrow ${levelOf(x.level)}"${off ? ' hidden' : ''}><span class="chip ${lv[0]}">${esc(lv[1])}</span>
    <div class="htext"><b>${esc(title)}</b>${detail ? `<span>${esc(detail)}</span>` : ''}${healthAct(x)}</div>
    ${localHref(x.href) ? `<a href="${esc(localHref(x.href))}" data-link class="hopen">Open</a>` : ''}</li>`;
}
function healthGroup(key, xs, off) {
  const [title, detail] = groupText(key, xs.length), id = 'hg:' + key;
  return `<li class="hrow group"${off ? ' hidden' : ''}><details data-hg="${esc(id)}"${S.open.has(id) ? ' open' : ''}><summary>
    <span class="chip">${esc(TOPIC_LABEL[topicOf(xs[0])])}</span><div class="htext"><b>${esc(title)}</b>${detail ? `<span>${esc(detail)}</span>` : ''}</div>
    <span class="hopen"><span class="more">Show ${xs.length}</span><span class="less">Hide</span></span></summary>
    <ul class="hsub">${xs.map(x => `<li><span>${esc(x.text)}</span>${localHref(x.href) ? ` <a href="${esc(localHref(x.href))}" data-link>Open</a>` : ''}</li>`).join('')}</ul></details></li>`;
}
// the rows: problems and checks one by one, then the notes - those of one kind as one row
function healthRows(items) {
  const rows = items.filter(x => x.level !== 'info').map(x => ['one', x]);
  const seen = new Map();
  for (const x of items.filter(x => x.level === 'info')) {
    const k = x.group || '';
    if (k && seen.has(k)) { seen.get(k)[1].push(x); continue; }
    const r = k ? ['group', [x], k] : ['one', x];
    if (k) seen.set(k, r);
    rows.push(r);
  }
  return rows.map(r => r[0] === 'group' && r[1].length === 1 ? ['one', r[1][0]] : r);
}
// The Health page's top: one line saying how things stand, then one card per
// check with its key figure (2026-11-03: "more professional and clean").
function healthStatus(items, sys) {
  const bad = items.filter(x => x.level === 'bad'), warn = items.filter(x => x.level === 'warn');
  const [cls, label, text] = bad.length ? ['bad', `${bad.length} problem${bad.length === 1 ? '' : 's'}`, splitNote(bad[0].text)[0]]
    : warn.length ? ['warn', `${warn.length} to check`, splitNote(warn[0].text)[0] + (warn.length > 1 ? ` (and ${warn.length - 1} more)` : '')]
      : ['good', 'All good', 'Every check passes'];
  return `<div class="card hstatus ${cls}"><span class="chip ${cls}">${esc(label)}</span><b>${esc(text.replace(/[.:]$/, ''))}</b>
    <span class="spacer"></span><span class="sub">checked ${esc(ago((S.data.health || {}).checked_at))}</span></div>`;
}
function healthChecks(items, sys) {
  const accs = S.data.accounts || [], devs = S.data.devices || [], rel = S.data.release;
  const by = (f) => items.filter(f);
  const state = xs => xs.some(x => x.level === 'bad') ? 'bad' : xs.some(x => x.level === 'warn') ? 'warn' : 'good';
  const newest = accs.map(a => a.weekly.reported_at).filter(Boolean).sort().pop();
  const rep = devs.filter(d => d.status === 'reporting').length;
  const quiet = devs.filter(d => d.status !== 'reporting');
  const upToDate = devs.filter(d => !d.agent.update_available && !d.agent.needs_reinstall).length;
  const paused = by(x => (x.group || '').startsWith('desktop'));
  const ranges = accs.filter(a => a.weekly.resets_range);
  const cards = [
    ['Numbers', state(by(x => x.area === 'numbers' || x.area === 'budget')), by(x => x.area === 'numbers').length ? 'not consistent' : 'consistent',
      'no laptop above its account; plans from Claude'],
    ['Exact readings', state(by(x => x.area === 'readings')), newest ? ago(newest) : 'none yet', 'the newest, from the desktop app or a terminal'],
    ['Weekly resets', ranges.length ? 'warn' : 'good', `${accs.length - ranges.length} / ${accs.length} to the hour`,
      ranges.length ? 'not seen exactly yet: ' + ranges.map(a => a.name.split('@')[0]).join(', ') : 'every account\'s reset seen'],
    ['Laptops', state(by(x => x.area === 'laptops' && !(x.group || '').startsWith('desktop'))), `${rep} / ${devs.length} reporting`,
      quiet.length ? 'quiet: ' + quiet.map(d => d.label).join(', ') : 'all of them, every 5 minutes'],
    ['Agents', upToDate === devs.length ? 'good' : 'warn', `${upToDate} / ${devs.length} up to date`, rel ? `latest ${rel.version}, signed` : 'no release on this server'],
    ['Desktop app', state(paused), paused.length ? `${paused.length} note${paused.length === 1 ? '' : 's'}` : 'all reading', paused.length ? 'nothing lost: the % updates from every message' : 'every laptop\'s app record found'],
  ];
  if (sys) {
    const srv = by(x => x.area === 'server' && x.level !== 'info');
    cards.push(['Server', state(srv), `${sys.ok.length} / ${sys.ok.length + srv.length} OK`, (sys.ok.find(t => /backup/i.test(t)) || '') .replace(/\.$/, '') || 'checked every 10 minutes']);
  }
  const word = { good: 'OK', warn: 'Check', bad: 'Problem' };
  return `<div class="hchecks">${cards.map(([k, st, v, note]) => `<div class="hcheck ${st}"><div class="row" style="justify-content:space-between;gap:8px">
      <span class="k">${esc(k)}</span><span class="chip ${st}">${word[st]}</span></div><b class="v">${esc(v)}</b><span class="note2">${esc(note)}</span></div>`).join('')}</div>`;
}
function healthCard(compact) {
  const h = S.data.health;
  if (!h) return '';
  const items = healthItems(), sys = h.system;
  const serious = items.filter(x => x.level !== 'info');
  const checked = sys ? `server checked ${esc(ago(sys.at))}` : 'server checks not set up';
  if (compact) {
    if (!serious.length) return `<div class="card health ok"><span class="chip good">All good</span> <span class="small" style="margin:0">Numbers consistent, no reading out of place, every laptop reporting · ${checked}${items.length ? ` · <a href="/health" data-link>${items.length} note${items.length === 1 ? '' : 's'}</a>` : ''}</span></div>`;
    const top = serious.slice(0, 4);
    return `<div class="card health"><div class="title-row"><h2>Needs attention</h2><span class="chip ${serious.some(x => x.level === 'bad') ? 'bad' : 'warn'}">${serious.length}</span><span class="spacer"></span><a href="/health" data-link class="small" style="margin:0">All checks</a></div>
      <ul class="health-list">${top.map(x => healthRow(x)).join('')}</ul>${serious.length > top.length ? `<p class="small"><a href="/health" data-link>${serious.length - top.length} more</a></p>` : ''}</div>`;
  }
  const bad = items.filter(x => x.level === 'bad'), warn = items.filter(x => x.level === 'warn');
  const summary = healthStatus(items, sys) + healthChecks(items, sys);
  const shown = S.healthTopic === 'all' ? items : items.filter(x => topicOf(x) === S.healthTopic);
  const count = k => k === 'all' ? items.length : items.filter(x => topicOf(x) === k).length;
  const topics = `<span class="seg" role="group" aria-label="Show notes about">${TOPICS.map(([k, t]) =>
    `<button type="button" data-health-topic="${k}" aria-pressed="${S.healthTopic === k}">${t} <span class="n">${count(k)}</span></button>`).join('')}</span>`;
  const rows = healthRows(shown);
  const list = rows.map((r, i) => {
    const off = !onPage('health', i, rows.length);
    return r[0] === 'group' ? healthGroup(r[2], r[1], off) : healthRow(r[1], off);
  }).join('');
  const what = `<details class="small more-info"><summary>What is checked</summary><p class="small">On every refresh: no laptop above its account; readings that don't fit (listed, left out of the numbers, one click to delete); old readings on accounts in use; accounts with no plan or no name; laptops silent for a day, on an old agent, or with a failed update. Every 10 minutes on the server: database intact, disk space, a tested nightly backup (30 kept), expired sign-ins removed, HTTPS certificate, unexpected restarts, the agent release's fingerprint.</p></details>`;
  return summary +
    `<div class="card health"><div class="title-row"><h2>${serious.length ? 'Needs attention first' : 'All good'}</h2><span class="spacer"></span>${topics}</div>
      ${rows.length ? `<ul class="health-list hlist">${list}</ul>${pager('health', rows.length, 'rows')}` : '<p class="small">Nothing here: every check passes.</p>'}</div>
    <div class="card"><h2>Server</h2>
      ${sys ? `<p class="small">Last checked ${esc(ago(sys.at))} (every 10 minutes).</p>
        <ul class="health-list">${sys.ok.map(t => `<li><span class="chip good">OK</span> ${esc(t)}</li>`).join('')}${(sys.fixed || []).map(t => `<li><span class="chip accent">Fixed</span> ${esc(t)}</li>`).join('')}</ul>`
        : '<p class="small">The server checks (database, backups, disk, certificate, agent release) aren\'t running on this server yet.</p>'}
      ${what}</div>`;
}
function pageHealth() {
  return head('Health', `<span class="sub">checked ${esc(ago((S.data.health || {}).checked_at))}</span>`) + healthCard(false);
}
function uaText(ua) {
  ua = ua || '';
  const b = /Edg\//.test(ua) ? 'Edge' : /OPR\//.test(ua) ? 'Opera' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome'
    : /Safari\//.test(ua) ? 'Safari' : /curl/i.test(ua) ? 'curl' : /python/i.test(ua) ? 'Script' : 'Browser';
  const o = /Windows/.test(ua) ? 'Windows' : /iPhone|iPad/.test(ua) ? 'iPhone / iPad' : /Android/.test(ua) ? 'Android'
    : /Mac OS X|Macintosh/.test(ua) ? 'Mac' : /Linux/.test(ua) ? 'Linux' : '';
  return b + (o ? ' on ' + o : '');
}

function pageAdmin() {
  const name = S.data.admin || 'admin';
  const seg = t => `<button type="button" data-theme-set="${t[0]}" aria-pressed="${themeNow() === t[0]}">${t[1]}</button>`;
  return head('Account') +
    `<div class="card"><div class="row"><span class="avatar big">${esc(name.slice(0, 1))}</span><div><b style="font-size:16px">${esc(name)}</b>
        <span class="small" style="display:block;margin:0">Admin - sees and changes every laptop and account.</span></div>
        <span class="spacer"></span><button class="btn danger" type="button" data-signout>Sign out</button></div></div>
    <div class="card"><h2>Change password</h2>
      <p class="small" style="margin:0 0 4px">At least 12 characters. Changing it signs you out on every other device.</p>
      <form class="inline" data-form="password" autocomplete="on" style="border-top:0;margin-top:4px;padding-top:4px">
        <input type="text" name="username" autocomplete="username" value="${esc(name)}" hidden>
        <label>Current password <input id="pwCur" name="current" type="password" autocomplete="current-password" required style="width:190px"></label>
        <label>New password <input id="pwNew" name="new" type="password" autocomplete="new-password" minlength="12" required style="width:190px"></label>
        <label>Repeat it <input id="pwAgain" name="again" type="password" autocomplete="new-password" required style="width:190px"></label>
        <button class="btn primary" type="submit">Change password</button>
        <span class="err" data-err></span>
      </form></div>
    <div class="card"><h2>Signed-in devices</h2><div id="sessions"><p class="small">Loading…</p></div></div>
    <div class="card"><h2>Appearance</h2><p class="small" style="margin:0 0 8px">Light, dark, or the same as this device. Saved in this browser.</p>
      <span class="seg">${[['light', 'Light'], ['system', 'Same as this device'], ['dark', 'Dark']].map(seg).join('')}</span></div>`;
}

const initials = n => (n || '?').split(/[\s@._-]+/).filter(Boolean).slice(0, 2).map(x => x[0].toUpperCase()).join('') || '?';

async function loadSessions() {
  const box = document.getElementById('sessions');
  if (!box) return;
  try {
    const res = await fetch('/api/v3/admin/sessions', { cache: 'no-store', credentials: 'same-origin' });
    if (res.status === 401) { location.replace('/login?next=/account'); return; }
    const out = await res.json();
    const ss = out.sessions || [];
    if (!ss.length) { box.innerHTML = '<p class="small">No sign-ins (sign-in is switched off on this server).</p>'; return; }
    box.innerHTML = `<div class="tablewrap"><table><thead><tr><th>Device</th><th>Address</th><th>Signed in</th><th>Last active</th><th></th></tr></thead><tbody>${ss.map(x =>
      `<tr><td>${esc(uaText(x.user_agent))}${x.remember ? '<span class="sub">kept signed in</span>' : ''}</td><td>${esc(x.ip || '—')}</td>
        <td>${esc(when(x.created_at))}</td><td>${esc(ago(x.last_seen))}</td><td>${x.current ? '<span class="chip accent">this device</span>' : ''}</td></tr>`).join('')}</tbody></table></div>
      ${ss.length > 1 ? '<div class="row" style="margin-top:10px"><button class="btn danger" type="button" data-end-others>Sign out all other devices</button></div>' : '<p class="small">Only this device is signed in.</p>'}`;
  } catch (e) { box.innerHTML = `<p class="small">Couldn't load the list (${esc(e.message)}).</p>`; }
}

// ------------------------------------------------------------------ dialogs and toasts (v4.70)
// The admin's pick (design A, 2026-12-07): a centered dialog for every edit - the browser's own prompt / confirm /
// alert boxes looked unprofessional. askDialog resolves with the text typed (input) or true (a yes / no), or null when
// cancelled (Cancel, Esc, a click outside). Keyboard: Enter saves, Esc cancels, Tab stays inside.
function askDialog(o) {
  const opt = Object.assign({ title: '', sub: '', label: '', value: '', hint: '', ok: 'Save', danger: false, input: true, max: 120,
    empty: 'Type a name first.' }, o || {});
  return new Promise(resolve => {
    const before = document.activeElement;
    const back = document.createElement('div');
    back.className = 'dlg-back';
    back.innerHTML = `<div class="dlg" role="dialog" aria-modal="true" aria-labelledby="dlg-title"${opt.sub ? ' aria-describedby="dlg-sub"' : ''}>
      <h2 id="dlg-title">${esc(opt.title)}</h2>${opt.sub ? `<p class="dlg-sub" id="dlg-sub">${esc(opt.sub)}</p>` : ''}
      ${opt.input ? `<label class="dlg-field"><span>${esc(opt.label)}</span><input type="text" maxlength="${+opt.max || 120}" autocomplete="off" spellcheck="false"></label>` : ''}
      ${opt.hint ? `<p class="dlg-hint">${esc(opt.hint)}</p>` : ''}<p class="dlg-err" role="alert"></p>
      <div class="dlg-row"><button type="button" class="btn" data-dlg="cancel">Cancel</button>
        <button type="button" class="btn ${opt.danger ? 'danger-fill' : 'primary'}" data-dlg="ok">${esc(opt.ok)}</button></div></div>`;
    document.body.appendChild(back);
    const box = back.querySelector('.dlg'), inp = back.querySelector('input'), err = back.querySelector('.dlg-err');
    if (inp) inp.value = opt.value || '';
    const close = v => {
      document.removeEventListener('keydown', onKey, true);
      back.remove();
      if (before && before.focus && document.contains(before)) before.focus();
      resolve(v);
    };
    const submit = () => {
      if (!inp) return close(true);
      const v = inp.value.trim();
      if (!v) { err.textContent = opt.empty; inp.focus(); return; }
      close(v);
    };
    const onKey = e => {
      if (e.key === 'Escape') { e.preventDefault(); close(null); }
      else if (e.key === 'Enter' && !(e.target && e.target.dataset && e.target.dataset.dlg === 'cancel')) { e.preventDefault(); submit(); }
      else if (e.key === 'Tab') {
        const f = [...box.querySelectorAll('input, button')];
        const i = f.indexOf(document.activeElement);
        if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
      }
    };
    document.addEventListener('keydown', onKey, true);
    back.addEventListener('click', e => {
      e.stopPropagation();
      if (e.target === back) return close(null);
      const b = e.target.closest('[data-dlg]');
      if (b) b.dataset.dlg === 'ok' ? submit() : close(null);
    });
    if (inp) inp.addEventListener('input', () => { err.textContent = ''; });
    (inp || box.querySelector('[data-dlg="ok"]')).focus();
    if (inp) inp.select();
  });
}
// A short note at the bottom of the screen (saved, recalculating, couldn't ...) - instead of toast()
function toast(msg, kind) {
  let t = document.getElementById('toast', 'bad');
  if (!t) {
    t = document.createElement('div');
    t.id = 'toast';
    t.setAttribute('role', 'status');
    t.setAttribute('aria-live', 'polite');
    document.body.appendChild(t);
  }
  t.className = 'toast' + (kind ? ' ' + kind : '');
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(S.toastTimer);
  if (kind !== 'busy') S.toastTimer = setTimeout(() => { t.hidden = true; }, kind === 'bad' ? 7000 : 3500);
}

// ------------------------------------------------------------------ the bell (2026-11-15)
// Health's notes as notifications, on every page: each can be opened, marked
// read or hidden - your own marks, kept on the server. A hidden note shows
// again when its problem went away and came back. The badge counts unread
// Problem / Check notes; tips are listed under All.
const markOf = x => (S.data.notices || {})[x.key] || '';
function bellLists() {
  const items = healthItems().filter(x => x.key);
  const unread = items.filter(x => x.level !== 'info' && !markOf(x));
  const all = items.filter(x => markOf(x) !== 'hidden');
  const hidden = items.filter(x => markOf(x) === 'hidden');
  return { items, unread, all, hidden };
}
function bellButton() {
  if (!S.data || !S.data.health) return '';
  const L = bellLists(), n = L.unread.length;
  const bad = L.unread.some(x => x.level === 'bad');
  return `<span class="bell-wrap"><button type="button" class="bell${S.bellOpen ? ' open' : ''}" data-bell aria-haspopup="true" aria-expanded="${!!S.bellOpen}"
      aria-label="Notifications${n ? ', ' + n + ' unread' : ''}"><svg viewBox="0 0 24 24" width="19" height="19" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 8a6 6 0 1 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>${n ? `<span class="bell-n${bad ? ' bad' : ''}">${n > 99 ? '99+' : n}</span>` : ''}</button>
    ${S.bellOpen ? bellPanel(L) : ''}</span>`;
}
function bellPanel(L) {
  const tab = S.bellTab || 'unread';
  const list = tab === 'hidden' ? L.hidden : tab === 'all' ? L.all : L.unread;
  const tabs = [['unread', 'Unread', L.unread.length], ['all', 'All', L.all.length], ['hidden', 'Hidden', L.hidden.length]];
  const row = x => {
    const m = markOf(x), lv = x.level === 'info' ? ['', TOPIC_LABEL[topicOf(x)]] : (LEVEL[x.level] || ['', x.level]);
    const [title, detail] = splitNote(x.text);
    const k = esc(x.key);
    return `<li class="bn ${levelOf(x.level)}${markOfClass(m) ? ' ' + markOfClass(m) : ''}"><span class="chip ${lv[0]}">${esc(lv[1])}</span><div class="bn-text">
        <b>${!m && x.level !== 'info' ? '<i class="bn-dot" aria-hidden="true"></i>' : ''}${esc(title)}</b>${detail ? `<span>${esc(detail)}</span>` : ''}
        <span class="bn-acts">${localHref(x.href) ? `<a href="${esc(localHref(x.href))}" data-link data-bell-open="${k}">Open</a>` : ''}
        ${m === 'hidden' ? `<button type="button" data-bell-act="show" data-key="${k}">Show again</button>`
          : `${x.level === 'info' ? '' : m === 'read' ? `<button type="button" data-bell-act="unread" data-key="${k}">Mark unread</button>` : `<button type="button" data-bell-act="read" data-key="${k}">Mark read</button>`}
             <button type="button" class="quiet" data-bell-act="hide" data-key="${k}">Hide</button>`}</span></div></li>`;
  };
  const empty = { unread: 'Nothing unread. Everything is read, hidden or fine.', all: 'No notes right now.', hidden: 'Nothing hidden.' }[tab];
  return `<div class="bell-panel" role="dialog" aria-label="Notifications">
      <div class="bp-head"><b>Notifications</b><span class="spacer"></span><span class="seg" role="group" aria-label="Show">${tabs.map(([k, t, n]) =>
        `<button type="button" data-bell-tab="${k}" aria-pressed="${tab === k}">${t} <span class="n">${n}</span></button>`).join('')}</span></div>
      ${list.length ? `<ul class="bp-list">${list.map(row).join('')}</ul>` : `<p class="bp-empty">${empty}</p>`}
      <div class="bp-foot">${tab === 'unread' && L.unread.length ? `<button type="button" data-bell-act="read" data-key="${esc(L.unread.map(x => x.key).join(','))}">Mark all read</button>` : '<span></span>'}
        <span class="spacer"></span><a href="/health" data-link data-bell-close>All checks on Health</a></div></div>`;
}
async function bellMark(action, keys) {
  if (!keys.length || (S.data && S.data.viewing_as)) return;
  const marks = Object.assign({}, S.data.notices || {});
  for (const k of keys) {
    if (action === 'read') marks[k] = 'read';
    else if (action === 'hide') marks[k] = 'hidden';
    else delete marks[k];
  }
  S.data.notices = marks;                // shown at once; saved on the server for next time
  render();
  try { await post('/api/v3/notices', { action, keys }); }
  catch (ex) { toast("Couldn't save: " + ex.message, 'bad'); load(true); }
}
document.addEventListener('click', e => {
  const t = e.target;
  if (t.closest('[data-bell]')) { S.bellOpen = !S.bellOpen; render(); return; }
  const tab = t.closest('[data-bell-tab]');
  if (tab) { S.bellTab = tab.dataset.bellTab; render(); return; }
  const act = t.closest('[data-bell-act]');
  if (act) { bellMark(act.dataset.bellAct, act.dataset.key.split(',').filter(Boolean)); return; }
  const open = t.closest('[data-bell-open]');
  if (open) {
    S.bellOpen = false;
    if (!markOf({ key: open.dataset.bellOpen })) bellMark('read', [open.dataset.bellOpen]);
    return;                                // the link itself navigates
  }
  if (t.closest('[data-bell-close]')) { S.bellOpen = false; return; }
  if (S.bellOpen && !t.closest('.bell-panel')) { S.bellOpen = false; render(); }
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && S.bellOpen) { S.bellOpen = false; render(); const b = document.querySelector('[data-bell]'); if (b) b.focus(); }
});

function head(title, extra = '') {
  return `<div class="page-head"><h1>${esc(title)}</h1>${extra ? `<span class="row">${extra}</span>` : ''}<span class="spacer"></span>
    <span class="sub" id="updated">${S.data ? 'Updated ' + esc(ago(S.data.generated_at)) : ''}</span>${bellButton()}</div>` +
    (S.error ? `<div class="banner"><span>Couldn't refresh (${esc(S.error)}). Showing what was loaded ${esc(ago(S.data && S.data.generated_at))}.</span><span class="spacer"></span><button class="btn" data-retry>Try again</button></div>` : '');
}

// ------------------------------------------------------------------ loader (2026-11-05)
// Centered, in the theme's accent: five bars rising in turn, like the usage bars.
const loader = (text = 'Loading usage') => `<div class="loader" role="status" aria-live="polite">
  <div class="lbars" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></div><span>${esc(text)}<span class="ldots" aria-hidden="true"></span></span></div>`;

// ------------------------------------------------------------------ History (2026-11-05)
// Every account's last 4 weeks (cut at its own reset), this week, and the last
// 30 days, by account or by person, with filters and pages. Past weeks come
// from /api/v3/history; this week is the same as on the other pages.
const HIST_PERIODS = [['week', 'This week'], ['weeks', 'Last 4 weeks'], ['days', '30 days']];
const HIST_VIEWS = [['account', 'By account'], ['person', 'By person']];
PAGE.hist = 6;
Object.assign(S, { hist: { data: null, key: '', at: 0, loading: false, error: null }, hp: 'weeks', hv: 'account', hAcct: '', hPerson: '', hq: '' });
try {
  const v = JSON.parse(localStorage.getItem('cum.hist') || '{}');
  if (HIST_PERIODS.some(p => p[0] === v.p)) S.hp = v.p;
  if (HIST_VIEWS.some(p => p[0] === v.v)) S.hv = v.v;
} catch (e) {}
const histSave = () => { try { localStorage.setItem('cum.hist', JSON.stringify({ p: S.hp, v: S.hv })); } catch (e) {} };
const histKey = () => String(-new Date().getTimezoneOffset());
async function loadHistory(force) {
  const H = S.hist, key = histKey();
  if (H.loading || (!force && H.data && H.key === key && Date.now() - H.at < 60000)) return;
  H.loading = true;
  try {
    const res = await fetch(`/api/v3/history?tz=${-new Date().getTimezoneOffset()}`,
      { cache: 'no-store', credentials: 'same-origin' });
    if (res.status === 401) { location.replace('/login?next=/history'); return; }
    const out = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(out.error || 'server returned ' + res.status);
    Object.assign(H, { data: out, key, at: Date.now(), error: null });
  } catch (e) { H.error = e.message; }
  H.loading = false;
  if (location.pathname.replace(/\/+$/, '') === '/history') {
    const f = document.activeElement, id = f && f.id, pos = f && f.selectionStart;
    render();
    const el = id && document.getElementById(id);
    if (el) { el.focus(); try { if (pos !== null && pos !== undefined) el.setSelectionRange(pos, pos); } catch (e) {} }
  }
}
const hName = id => id === REMOVED ? 'Removed laptops' : ((S.hist.data || {}).devices || {})[id] || devName(id);
// colours: distinct within one card (the 7 theme colours, then more hues), so 10 people on one account never share one
const hPalette = i => i < COLORS.length ? cssv(COLORS[i]) : `hsl(${(i * 47 + 20) % 360} 62% 56%)`;
let H_IDS = [];                       // the people of the card being drawn
function hColor(id) {
  if (id === REMOVED) return cssv('--line-strong');
  const i = H_IDS.indexOf(id);
  return hPalette(i >= 0 ? i : 0);
}
const aColor = (h, aid) => hPalette(Math.max(h.accounts.findIndex(a => a.account_id === aid), 0));
const hDay = s => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); };
const hWeekLabel = w => w.current ? 'This week' : new Date(w.start).toLocaleDateString([], { day: 'numeric', month: 'short' });
const hWeekTitle = w => `${new Date(w.start).toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })} – ${
  w.current ? 'now' : new Date(w.end).toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })}${w.approx ? ' (start not seen to the hour)' : ''}`;
const EST = '<span class="est" title="Before this laptop had the monitor: filed under the account it was signed in to when the monitor was installed - an estimate">est.</span>';
// the account's figure of a week: Claude's own reading, an estimate (this week), or the laptops only
function hAcctText(w) {
  if (!w || w.account === null || w.account === undefined) return w && w.messages ? '—' : 'no use';
  if (w.limit_reached || w.account >= 99.95) return '100% · limit';
  if (w.current && hasRange(w)) return pctRange(w.range_low, w.account);
  return (w.current || w.source === 'laptops' ? '≈ ' : '') + pct(w.account);
}
const hAcctTitle = w => w.current ? 'Estimated now, from every message' + (w.reading !== null && w.reading !== undefined ? ` (Claude's last reading ${pct(w.reading)})` : '')
  : w.source === 'claude' ? `Claude's own reading of that week: ${pct(w.reading)}` : w.source === 'laptops' ? 'From the monitored laptops only (no reading from Claude that week): at least this' : 'No use';
// columns of stacked bars: [{label, title, top, parts: [[color, value, title, dim]], other, current}]
function hBars(cols, dense) {
  const max = Math.max(1, ...cols.map(c => c.parts.reduce((t, p) => t + p[1], 0) + (c.other || 0)));
  return `<div class="daybars hist-bars${dense ? ' dense' : ''}">${cols.map((c, i) => {
    const total = c.parts.reduce((t, p) => t + p[1], 0) + (c.other || 0);
    const segs = c.parts.filter(p => p[1] > 0.004).map(([color, v, title, dim]) =>
      `<span style="height:${(v / (total || 1) * 100).toFixed(1)}%;background:${color};${dim ? 'opacity:.3' : ''}" title="${esc(title)}"></span>`).join('') +
      (c.other > 0.004 ? `<span style="height:${(c.other / total * 100).toFixed(1)}%;background:${cssv('--other')}" title="Not tracked: ${pct(c.other)} (Claude chat, laptops without the monitor)"></span>` : '');
    const showLbl = true;
    return `<div class="d" title="${esc(c.title)}"><span class="val">${dense ? '' : c.top}</span>
      <div class="stack" style="height:${Math.max(total / max * 100, total > 0 ? 1.5 : 0.8).toFixed(1)}%">${segs}</div>
      <span class="lbl"${c.current ? ' style="color:var(--text);font-weight:600"' : ''}>${showLbl ? esc(c.label) : ''}</span></div>`;
  }).join('')}</div>`;
}
// the days of the period: this week's (from its start, in local days) or all 30
function hDays(a, period) {
  const w = a.weeks[a.weeks.length - 1];
  if (period !== 'week' || !w) return a.days;
  const s = new Date(w.start); s.setHours(0, 0, 0, 0);
  return a.days.filter(d => hDay(d.day) >= s);
}
const dayLabel = d => { const x = hDay(d.day); return x.toDateString() === new Date().toDateString() ? 'Today' : x.toLocaleDateString([], { weekday: 'short' }); };
// 30 days: a label every 5th day, the month only where it changes ("Oct 7, 12, 17, 22, 27, Nov 1")
function dayLabels30(days) {
  let lastM = -1;
  return days.map((d, i) => {
    if (i % 5) return '';
    const x = hDay(d.day), m = x.getMonth(), t = m !== lastM ? x.toLocaleDateString([], { day: 'numeric', month: 'short' }) : String(x.getDate());
    lastM = m;
    return t;
  });
}
function hShown(h) {
  const q = S.hq.toLowerCase();
  const nameHit = a => !q || (a.name || '').toLowerCase().includes(q) || hPeople(a).some(id => hName(id).toLowerCase().includes(q));
  return h.accounts.filter(a => (!S.hAcct || a.account_id === S.hAcct) && (!S.hPerson || hPeople(a).includes(S.hPerson)) && nameHit(a)
    && (hPeriodUse(a) || (S.hp === 'weeks' ? a.weeks.some(w => w.reading !== null && w.reading !== undefined)
      : S.hp === 'week' ? ((a.weeks[a.weeks.length - 1] || {}).reading ?? null) !== null : false)));
}
// the laptops that used an account in the period
function hPeople(a, period = S.hp) {
  const ids = new Set();
  if (period === 'weeks') a.weeks.forEach(w => w.devices.forEach(d => ids.add(d.device_id)));
  else if (period === 'week') (a.weeks[a.weeks.length - 1] || { devices: [] }).devices.forEach(d => ids.add(d.device_id));
  else Object.keys(a.month).forEach(id => ids.add(id));
  return [...ids];
}
const hPeriodUse = a => S.hp === 'days' ? a.month_messages : S.hp === 'week' ? (a.weeks[a.weeks.length - 1] || {}).messages : a.weeks.reduce((t, w) => t + w.messages, 0);

function pageHistory() {
  const H = S.hist, h = H.data;
  const seg = (list, cur, attr) => `<span class="seg">${list.map(([k, t]) => `<button type="button" ${attr}="${k}" aria-pressed="${cur === k}">${t}</button>`).join('')}</span>`;
  const top = head('History', seg(HIST_PERIODS, S.hp, 'data-hp'));
  if (!h || H.key !== histKey()) {
    loadHistory();
    return top + (H.error ? `<div class="banner"><span>Couldn't load the history (${esc(H.error)}).</span><span class="spacer"></span><button class="btn" data-hist-retry>Try again</button></div>` : loader('Loading the history'));
  }
  if (Date.now() - H.at > 60000) loadHistory();
  const people = [...new Set(h.accounts.flatMap(a => hPeople(a)))].sort((x, y) => hName(x).localeCompare(hName(y)));
  const filters = `<form class="filters hist-filters" data-form="search">
    ${seg(HIST_VIEWS, S.hv, 'data-hv')}
    <select id="hAcct" aria-label="Account"><option value="">All accounts</option>${h.accounts.map(a => `<option value="${esc(a.account_id)}"${a.account_id === S.hAcct ? ' selected' : ''}>${esc(a.name)}</option>`).join('')}</select>
    <select id="hPerson" aria-label="Person"><option value="">All people</option>${people.map(id => `<option value="${esc(id)}"${id === S.hPerson ? ' selected' : ''}>${esc(hName(id))}</option>`).join('')}</select>
    <input type="search" id="hSearch" placeholder="Search an account or a person" aria-label="Search the history" value="${esc(S.hq)}" autocomplete="off">
  </form>`;
  const shown = hShown(h);
  const msgs = shown.reduce((t, a) => t + (hPeriodUse(a) || 0), 0);
  const ppl = new Set(shown.flatMap(a => hPeople(a)));
  const limits = S.hp === 'weeks' ? shown.reduce((t, a) => t + a.weeks.filter(w => w.limit_reached).length, 0) : null;
  const what = { week: 'this week', weeks: 'in the last 4 weeks', days: 'in the last 30 days' }[S.hp];
  const tl = tiles([['Accounts used', shown.length, what], ['People', ppl.size, 'laptops with the monitor'], ['Messages', num(msgs), what],
    limits !== null ? ['Weeks at the limit', limits, 'an account reached 100%', limits ? 'warn' : ''] : ['Plan limit', S.hp === 'days' ? "weeks' worth" : '% of the week', S.hp === 'days' ? '100% = one week of the account\'s limit' : 'of each account\'s limit']]);
  let body;
  if (S.hv === 'person') {
    const list = (S.hPerson ? [S.hPerson] : people).filter(id => shown.some(a => hPeople(a).includes(id))
      && (!S.hq || hName(id).toLowerCase().includes(S.hq.toLowerCase()) || shown.some(a => hPeople(a).includes(id) && (a.name || '').toLowerCase().includes(S.hq.toLowerCase()))));
    const g = pageOf('hist', list.length);
    body = list.length ? list.slice(g.from, g.to).map(id => hPersonCard(h, id, shown)).join('') + pager('hist', list.length, 'people')
      : `<div class="card empty"><b>Nobody used Claude Code ${what}</b><span>Try another period or clear the filters.</span></div>`;
  } else {
    const g = pageOf('hist', shown.length);
    body = shown.length ? shown.slice(g.from, g.to).map(a => hAcctCard(h, a)).join('') + pager('hist', shown.length, 'accounts')
      : `<div class="card empty"><b>No usage ${what}</b><span>Try another period or clear the filters.</span></div>`;
  }
  const note = h.limited ? '<p class="small">Only your own laptops are shown by name; the rest of each account is "everyone else".</p>' : '';
  return top + filters + tl + note + `<div class="hist-list">${body}</div>`;
}

// not tracked per local day (Claude's rise its laptops don't explain), from the
// account's readings on the live state (2026-11-10)
// History, weeks: the account's 5-hour windows each week, and each person's (2026-11-13)
function hFiveRows(a, ids, dim) {
  if (!a.weeks.some(w => w.five && (w.five.windows || w.five.no_limit))) return '';
  const cell = (w, fn) => `<td class="r num" data-label="${esc(hWeekLabel(w))}">${w.five && w.five.no_limit ? '<span class="muted">no limit</span>' : fn(w.five || {})}</td>`;
  const row = (label, fn, cls) => `<tr class="${cls || 'muted-row'}"><td data-label="">${label}</td>${a.weeks.map(w => cell(w, fn)).join('')}</tr>`;
  return row('<b>5-hour windows</b>', f => f.windows ? String(f.windows) : '—', 'five-head') +
    row('At the limit', f => f.windows ? (f.limit ? `<span class="chip warn">${f.limit}</span>` : '0') : '—') +
    row('Busiest window', f => f.windows ? pct(f.busiest) : '—') +
    ids.filter(id => a.weeks.some(w => w.five && (w.five.devices || {})[id])).map(id =>
      `<tr class="muted-row${dim(id) ? ' dimrow' : ''}"><td data-label=""><i class="sw" style="background:${hColor(id)}"></i>${esc(hName(id))} · busiest / windows</td>${a.weeks.map(w => cell(w, f => {
        const x = (f.devices || {})[id];
        return x ? `${pct(x[1])}<span class="sub">${x[0]} window${x[0] === 1 ? '' : 's'}</span>` : '—';
      })).join('')}</tr>`).join('');
}
function hNtByDay(id) {
  const sa = acct(id), out = {};
  for (const [hr, r, l] of ((sa && sa.untracked) || {}).hours || []) {
    const k = new Date(hr * 3600e3).toDateString();
    out[k] = out[k] || [0, 0];
    out[k][0] += r; out[k][1] += l;
  }
  for (const k in out) out[k] = Math.max(out[k][0] - out[k][1], 0);
  return out;
}
function hIdleTimes(id, from, to) {
  const sa = acct(id), f = new Date(from).getTime(), t = to ? new Date(to).getTime() : Date.now();
  return (((sa && sa.untracked) || {}).periods || []).filter(p => p.idle && new Date(p.to).getTime() > f && new Date(p.from).getTime() < t).length;
}
function hAcctCard(h, a) {
  const P = S.hp, mark = S.hPerson;
  const dim = id => mark && id !== mark;
  const ids = hPeople(a);
  H_IDS = ids;
  const plan = a.tier ? TIER(a.tier) : 'Plan unknown';
  let chart, table;
  if (P === 'weeks') {
    chart = hBars(a.weeks.map(w => ({
      label: hWeekLabel(w) + (w.approx ? ' ~' : ''), current: w.current, top: esc(hAcctText(w)),
      title: hWeekTitle(w) + ' · ' + hAcctTitle(w),
      parts: w.devices.filter(d => d.percent !== null).map(d => [hColor(d.device_id), d.percent, `${hName(d.device_id)}: ${pct(d.percent)}${d.estimated ? ' (estimated)' : ''}`, dim(d.device_id)]),
      other: h.limited ? Math.max((w.account || 0) - w.devices.reduce((t, d) => t + (d.percent || 0), 0), 0) : (w.not_tracked || 0),
    })));
    const rows = ids.map(id => `<tr${dim(id) ? ' class="dimrow"' : ''}><td data-label="Person"><i class="sw" style="background:${hColor(id)}"></i>${esc(hName(id))}</td>${a.weeks.map(w => {
      const d = w.devices.find(x => x.device_id === id);
      return `<td class="r num" data-label="${esc(hWeekLabel(w))}">${d ? (d.percent !== null ? lapPct(d) : '—') + (d.estimated ? ' ' + EST : '') + `<span class="sub">${num(d.messages)} msg</span>` : '<span class="sub">—</span>'}</td>`;
    }).join('')}</tr>`).join('');
    const other = a.weeks.some(w => (h.limited ? (w.account || 0) - w.devices.reduce((t, d) => t + (d.percent || 0), 0) : (w.not_tracked || 0)) > 0.05)
      ? `<tr class="muted-row"><td data-label="">${h.limited ? 'Everyone else' : 'Not tracked'}</td>${a.weeks.map(w => {
        const v = h.limited ? Math.max((w.account || 0) - w.devices.reduce((t, d) => t + (d.percent || 0), 0), 0) : w.not_tracked;
        const n = h.limited ? 0 : hIdleTimes(a.account_id, w.start, w.end);
        return `<td class="r num" data-label="${esc(hWeekLabel(w))}">${v !== null && v !== undefined && w.account !== null ? pct(v) : '—'}${n ? `<span class="sub" title="Times Claude's % rose while no monitored laptop was working">${n}× nobody monitored</span>` : ''}</td>`;
      }).join('')}</tr>` : '';
    const total = `<tr class="total-row"><td data-label="">Whole account</td>${a.weeks.map(w => `<td class="r num" data-label="${esc(hWeekLabel(w))}" title="${esc(hAcctTitle(w))}">${esc(hAcctText(w))}</td>`).join('')}</tr>` + hFiveRows(a, ids, dim);
    table = `<table class="stack htable"><thead><tr><th>Person</th>${a.weeks.map(w => `<th class="r" title="${esc(hWeekTitle(w))}">${esc(hWeekLabel(w))}${w.approx ? ' ~' : ''}</th>`).join('')}</tr></thead>
      <tbody>${rows}${other}${total}</tbody></table>`;
  } else {
    const days = hDays(a, P), l30 = dayLabels30(days), ntd = h.limited ? {} : hNtByDay(a.account_id);
    chart = hBars(days.map((d, i) => ({
      label: P === 'days' ? l30[i] : dayLabel(d), current: hDay(d.day).toDateString() === new Date().toDateString(),
      title: hDay(d.day).toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'short' }) + ': ' +
        (Object.values(d.devices).reduce((t, v) => t + (v[0] || 0), 0) ? pct(Object.values(d.devices).reduce((t, v) => t + (v[0] || 0), 0)) + ' of the week' : 'no use'),
      top: Object.values(d.devices).reduce((t, v) => t + (v[0] || 0), 0) >= 0.05 ? pct(Object.values(d.devices).reduce((t, v) => t + (v[0] || 0), 0)) : '',
      parts: Object.entries(d.devices).filter(([, v]) => v[0] !== null).map(([id, v]) => [hColor(id), v[0], `${hName(id)}: ${pct(v[0])}, ${v[1]} messages`, dim(id)]),
      other: ntd[hDay(d.day).toDateString()] || 0,
      title5: d.five,
    })).map(c => c.title5 && c.title5.windows ? Object.assign(c, { title: c.title + ` · 5-hour windows: ${c.title5.windows}${c.title5.limit ? ` (${c.title5.limit} at the limit)` : ''}` }) : c), P === 'days');
    var ntSum = days.reduce((t, d) => t + (ntd[hDay(d.day).toDateString()] || 0), 0);
    if (P === 'week') {
      const w = a.weeks[a.weeks.length - 1];
      const rows = (w ? w.devices : []).map(d => `<tr${dim(d.device_id) ? ' class="dimrow"' : ''}><td data-label="Person"><i class="sw" style="background:${hColor(d.device_id)}"></i>${esc(hName(d.device_id))}</td>
        <td class="r num" data-label="This week">${d.percent !== null ? lapPct(d) : '—'}</td><td class="r num" data-label="Messages">${num(d.messages)}</td></tr>`).join('');
      const ntRow = !h.limited && w && w.not_tracked !== null && w.not_tracked !== undefined && w.account !== null
        ? `<tr class="muted-row"><td data-label="">Not tracked</td><td class="r num" data-label="This week">${pct(w.not_tracked)}${hIdleTimes(a.account_id, w.start) ? `<span class="sub">${hIdleTimes(a.account_id, w.start)}× nobody monitored</span>` : ''}</td><td class="r num" data-label="Messages"><a href="/not-tracked/${encodeURIComponent(a.account_id)}" data-link>When</a></td></tr>` : '';
      const f5 = (w && w.five) || {};
      const fiveRow = f5.no_limit ? `<tr class="muted-row"><td data-label="">5-hour</td><td class="r" data-label="This week">no limit (Ultra)</td><td></td></tr>`
        : f5.windows ? `<tr class="muted-row"><td data-label="">5-hour windows</td><td class="r num" data-label="This week">${f5.windows}<span class="sub">${f5.limit ? `<span class="chip warn">${f5.limit} at the limit</span>` : 'none at the limit'} · busiest ${pct(f5.busiest)}</span></td><td></td></tr>` : '';
      table = `<table class="stack htable"><thead><tr><th>Person</th><th class="r">This week</th><th class="r">Messages</th></tr></thead><tbody>${rows}${ntRow}${fiveRow}
        <tr class="total-row"><td data-label="">Whole account</td><td class="r num" data-label="This week" title="${esc(hAcctTitle(w || {}))}">${esc(hAcctText(w))}</td><td class="r num" data-label="Messages">${num(w ? w.messages : 0)}</td></tr></tbody></table>`;
    } else {
      const rows = Object.entries(a.month).sort((x, y) => (y[1].percent || 0) - (x[1].percent || 0)).map(([id, m]) => `<tr${dim(id) ? ' class="dimrow"' : ''}>
        <td data-label="Person"><i class="sw" style="background:${hColor(id)}"></i>${esc(hName(id))}</td>
        <td class="r num" data-label="30 days" title="${m.percent !== null ? esc(`${(m.percent / 100).toFixed(2)} weeks of this account's limit`) : ''}">${m.percent !== null ? pct(m.percent) : '—'}${m.estimated ? ' ' + EST : ''}</td>
        <td class="r num" data-label="Messages">${num(m.messages)}</td><td class="r num" data-label="Tokens" title="Without cache reads">${num(m.tokens)}</td></tr>`).join('');
      const ntRow = !h.limited && acct(a.account_id) && acct(a.account_id).untracked
        ? `<tr class="muted-row"><td data-label="">Not tracked</td><td class="r num" data-label="30 days" title="From Claude's own readings: its rise that no monitored laptop explains">${pct(ntSum)}${hIdleTimes(a.account_id, Date.now() - 30 * 864e5) ? `<span class="sub">${hIdleTimes(a.account_id, Date.now() - 30 * 864e5)}× nobody monitored</span>` : ''}</td>
          <td class="r num" data-label="Messages"><a href="/not-tracked/${encodeURIComponent(a.account_id)}" data-link>When</a></td><td></td></tr>` : '';
      const m5 = a.five_month || {};
      const fiveRow = m5.no_limit ? `<tr class="muted-row"><td data-label="">5-hour</td><td class="r" data-label="30 days">no limit (Ultra)</td><td></td><td></td></tr>`
        : m5.windows ? `<tr class="muted-row"><td data-label="">5-hour windows</td><td class="r num" data-label="30 days">${m5.windows}<span class="sub">${m5.limit ? `<span class="chip warn">${m5.limit} at the limit</span>` : 'none at the limit'} · busiest ${pct(m5.busiest)}</span></td><td></td><td></td></tr>` : '';
      table = `<table class="stack htable"><thead><tr><th>Person</th><th class="r" title="100% = one week of this account's limit">30 days (weeks' worth)</th><th class="r">Messages</th><th class="r">Tokens</th></tr></thead><tbody>${rows}${ntRow}${fiveRow}</tbody></table>`;
    }
  }
  const legend = `<div class="legend">${ids.map(id => `<span${dim(id) ? ' style="opacity:.5"' : ''}><i class="sw" style="background:${hColor(id)}"></i>${esc(hName(id))}</span>`).join('')}${
    P === 'weeks' || !h.limited ? `<span><i class="sw" style="background:${cssv('--other')}"></i>${h.limited ? 'Everyone else' : 'Not tracked'}</span>` : ''}</div>`;
  const sub = P === 'days' ? "Each day's use, as % of one week of this account's limit" : P === 'week' ? 'This week, day by day' : 'Each week, cut at the account\'s own reset; the bar\'s top is the whole account';
  return `<div class="card hcard" data-hist-account="${esc(a.account_id)}">
    <div class="title-row"><h2><a href="/accounts/${encodeURIComponent(a.account_id)}" data-link>${esc(a.name)}</a></h2>
      <span class="chip">${esc(plan)}</span><span class="spacer"></span><span class="sub">${ids.length} ${ids.length === 1 ? 'person' : 'people'}${a.budget_known ? '' : ' · plan unknown: messages only'}${h.limited ? '' : ` · <a href="/not-tracked/${encodeURIComponent(a.account_id)}" data-link>When was it not tracked?</a>`}</span></div>
    <p class="small" style="margin:4px 0 0">${sub}</p>${chart}${legend}<div class="tablewrap">${table}</div>${hFable(a, P, dim)}</div>`;
}
// History: the account's weekly Fable limit, week by week (2026-11-25)
function hFable(a, P, dim) {
  const ws = fWeeks(a);
  if (!ws || (P === 'week' && !ws[ws.length - 1].used)) return '';
  return `<div class="hfable"><h3>Weekly · Fable${P === 'week' ? ', this week' : `, last ${ws.length} weeks`}${fLimitWeeks(a) ? ` <span class="chip fab fab-hit">limit reached ${fLimitWeeks(a)}×</span>` : ''}</h3>
    <p class="small muted" style="margin:0 0 6px">${esc(FABLE_TIP)}. ${esc(FWEEKS_NOTE)}</p>${fableWeeksTable(a, { current: P === 'week', name: hName, color: hColor, dim, first: 'Person', dates: true })}</div>`;
}

function hPersonCard(h, id, shown) {
  const P = S.hp;
  const accts = shown.filter(a => hPeople(a).includes(id));
  let chart, table;
  if (P === 'weeks') {
    const n = Math.max(...accts.map(a => a.weeks.length), 0);
    const cols = [];
    for (let k = 0; k < n; k++) {
      const ws = accts.map(a => [a, a.weeks[a.weeks.length - n + k]]).filter(x => x[1]);
      const w0 = ws[0] ? ws[0][1] : null;
      cols.push({ label: w0 ? hWeekLabel(w0) : '', current: k === n - 1, top: '', title: 'Messages that week',
        parts: ws.map(([a, w]) => { const d = w.devices.find(x => x.device_id === id); return [aColor(h, a.account_id), d ? d.messages : 0, `${a.name}: ${d ? d.messages : 0} messages`]; }) });
    }
    cols.forEach(c => { const t = c.parts.reduce((s, p) => s + p[1], 0); c.top = t ? num(t) : ''; });
    chart = hBars(cols);
    table = `<table class="stack htable"><thead><tr><th>Account</th>${(accts[0] ? accts[0].weeks : []).map(w => `<th class="r">${esc(hWeekLabel(w))}</th>`).join('')}</tr></thead><tbody>${accts.map(a =>
      `<tr><td data-label="Account"><i class="sw" style="background:${aColor(h, a.account_id)}"></i>${esc(a.name)}</td>${a.weeks.map(w => {
        const d = w.devices.find(x => x.device_id === id);
        return `<td class="r num" data-label="${esc(hWeekLabel(w))}" title="${esc(hWeekTitle(w))}">${d ? (d.percent !== null ? lapPct(d) : '—') + (d.estimated ? ' ' + EST : '') + `<span class="sub">${num(d.messages)} msg</span>` : '<span class="sub">—</span>'}</td>`;
      }).join('')}</tr>`).join('')}</tbody></table>`;
  } else {
    const days = accts.length ? hDays(accts[0], P) : [], l30 = dayLabels30(days);
    chart = hBars(days.map((d, i) => ({
      label: P === 'days' ? l30[i] : dayLabel(d), current: hDay(d.day).toDateString() === new Date().toDateString(), top: '',
      title: hDay(d.day).toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'short' }) + ': messages',
      parts: accts.map(a => { const x = (a.days.find(z => z.day === d.day) || { devices: {} }).devices[id]; return [aColor(h, a.account_id), x ? x[1] : 0, `${a.name}: ${x ? x[1] : 0} messages`]; }),
    })), P === 'days');
    table = `<table class="stack htable"><thead><tr><th>Account</th><th class="r">${P === 'week' ? 'This week' : "30 days (weeks' worth)"}</th><th class="r">Messages</th>${P === 'days' ? '<th class="r">Tokens</th>' : ''}</tr></thead><tbody>${accts.map(a => {
      if (P === 'week') {
        const w = a.weeks[a.weeks.length - 1], d = w.devices.find(x => x.device_id === id) || {};
        return `<tr><td data-label="Account"><i class="sw" style="background:${aColor(h, a.account_id)}"></i>${esc(a.name)}</td><td class="r num" data-label="This week">${d.percent !== null && d.percent !== undefined ? lapPct(d) : '—'}</td><td class="r num" data-label="Messages">${num(d.messages || 0)}</td></tr>`;
      }
      const m = a.month[id] || {};
      return `<tr><td data-label="Account"><i class="sw" style="background:${aColor(h, a.account_id)}"></i>${esc(a.name)}</td><td class="r num" data-label="30 days">${m.percent !== null && m.percent !== undefined ? pct(m.percent) : '—'}${m.estimated ? ' ' + EST : ''}</td>
        <td class="r num" data-label="Messages">${num(m.messages || 0)}</td><td class="r num" data-label="Tokens" title="Without cache reads">${num(m.tokens || 0)}</td></tr>`;
    }).join('')}</tbody></table>`;
  }
  const legend = `<div class="legend">${accts.map(a => `<span><i class="sw" style="background:${aColor(h, a.account_id)}"></i>${esc(a.name)}</span>`).join('')}</div>`;
  return `<div class="card hcard" data-hist-person="${esc(id)}">
    <div class="title-row"><h2>${id === REMOVED ? esc(hName(id)) : `<a href="/laptops/${encodeURIComponent(id)}" data-link>${esc(hName(id))}</a>`}</h2><span class="spacer"></span>
      <span class="sub">${accts.length} account${accts.length === 1 ? '' : 's'}</span></div>
    <p class="small" style="margin:4px 0 0">Messages ${P === 'weeks' ? 'each week' : 'each day'}, by account; the table shows each account's % of its limit</p>${chart}${legend}<div class="tablewrap">${table}</div>${
      fableLapWeeks(id, accts, { color: a => aColor(h, a.account_id) }) ? `<div class="hfable"><h3>Weekly · Fable</h3><p class="small muted" style="margin:0 0 6px">${esc(FWEEKS_NOTE)}</p>${fableLapWeeks(id, accts, { color: a => aColor(h, a.account_id) })}</div>` : ''}</div>`;
}

// History: period, view, filters, search, retry
document.addEventListener('click', e => {
  const hp = e.target.closest('[data-hp]'), hv = e.target.closest('[data-hv]');
  if (hp) { S.hp = hp.dataset.hp; S.pages.hist = 0; histSave(); return render(); }
  if (hv) { S.hv = hv.dataset.hv; S.pages.hist = 0; histSave(); return render(); }
  if (e.target.closest('[data-hist-retry]')) { S.hist.error = null; S.hist.data = null; loadHistory(true); render(); }
});
document.addEventListener('change', e => {
  if (e.target.id === 'hAcct') { S.hAcct = e.target.value; S.pages.hist = 0; render(); }
  if (e.target.id === 'hPerson') { S.hPerson = e.target.value; S.pages.hist = 0; render(); }
});
document.addEventListener('input', e => {
  if (e.target.id !== 'hSearch') return;
  S.hq = e.target.value; S.pages.hist = 0;
  const pos = e.target.selectionStart;
  render();
  const el = document.getElementById('hSearch');
  if (el) { el.focus(); try { el.setSelectionRange(pos, pos); } catch (ex) {} }
});

// ------------------------------------------------------------------ Not tracked (2026-11-10)
// What Claude counted that no monitored laptop explains, and WHEN: every
// account on one timeline, a bar per account for this week, and for the
// account picked its day bars and the periods (server/untracked.py). Bright =
// Claude rose while no monitored laptop was working (someone else used it);
// muted = it rose more than the working laptops explain.
const NT_RANGES = [['7', 'Last 7 days'], ['30', '30 days']];
PAGE.nt = 8; PAGE.ntp = 8;
Object.assign(S, { ntRange: '7', ntq: '' });
try { const v = localStorage.getItem('cum.ntRange'); if (NT_RANGES.some(r => r[0] === v)) S.ntRange = v; } catch (e) {}
const ntDaysN = () => +S.ntRange;
const ntStart = days => { const s = new Date(); s.setHours(0, 0, 0, 0); s.setDate(s.getDate() - days + 1); return s; };
const ntWeekNt = a => Math.max(a.weekly && a.weekly.not_tracked_percent || 0, 0);
function ntPeriods(a, days) {
  const s = ntStart(days).getTime();
  return ((a.untracked || {}).periods || []).filter(p => new Date(p.to).getTime() > s);
}
// (2026-11-25) long gaps: the desktop app recorded nothing for 12+ hours - how much rose and
// how much the laptops explain is known, when inside the gap is not
function ntGaps(a, days) {
  const s = ntStart(days).getTime();
  return ((a.untracked || {}).gaps || []).filter(g => new Date(g.to).getTime() > s);
}
// local days: Claude's rise, the part the monitored laptops explain, the rest
function ntDays(a, days) {
  const s = ntStart(days), out = [];
  for (let i = 0; i < days; i++) { const d = new Date(s); d.setDate(s.getDate() + i); out.push({ day: d, rise: 0, laptops: 0 }); }
  for (const [h, r, l] of ((a.untracked || {}).hours || [])) {
    const t = new Date(h * 3600e3);
    const i = Math.floor((new Date(t.getFullYear(), t.getMonth(), t.getDate()) - s) / 864e5 + 0.5);
    if (i >= 0 && i < days) { out[i].rise += r; out[i].laptops += l; }
  }
  for (const d of out) { d.nt = Math.max(d.rise - d.laptops, 0); d.lap = Math.min(d.laptops, d.rise); }
  return out;
}
const ntDayLabels = (days, n) => n === 7 ? days.map(d => d.day.toDateString() === new Date().toDateString() ? 'Today' : d.day.toLocaleDateString([], { weekday: 'short' }))
  : days.map((d, i) => i % 5 ? '' : d.day.toLocaleDateString([], { day: 'numeric', month: 'short' }));
function ntTime(p) {
  const f = new Date(p.from), t = new Date(p.to);
  const day = d => d.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' });
  const tm = d => d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  return f.toDateString() === t.toDateString() ? `${day(f)} ${tm(f)} – ${tm(t)}` : `${day(f)} ${tm(f)} – ${day(t)} ${tm(t)}`;
}
const ntKind = p => p.idle ? 'Nobody monitored was working' : 'While monitored laptops worked';
const ntWhy = p => p.idle ? `Its monitored laptops explain ${pct(p.laptops)} of it: someone used the account without the monitor (Claude chat, Cowork, or a computer without the agent).`
  : `Its monitored laptops explain ${pct(p.laptops)}: chat or Cowork at the same time, someone else, or Claude counting this account's work heavier.`;
// the timeline: one strip, each period a block where it happened
function ntStrip(a, days, small) {
  // the strip ends at the end of today, so its days line up with the day labels above it
  const s = ntStart(days).getTime(), e = s + days * 864e5, span = e - s;
  const blocks = ntPeriods(a, days).map(p => {
    const f = Math.max(new Date(p.from).getTime(), s), t = Math.min(new Date(p.to).getTime(), e);
    const left = (f - s) / span * 100, w = Math.max((t - f) / span * 100, 0.6);
    return `<i class="ntblk${p.idle ? ' idle' : ''}" style="left:${left.toFixed(2)}%;width:${w.toFixed(2)}%;opacity:${p.idle ? Math.min(1, 0.5 + p.not_tracked / 30).toFixed(2) : 1}" title="${esc(ntTime(p) + ': +' + pct(p.not_tracked) + ' not tracked · ' + ntKind(p))}"></i>`;
  }).join('');
  const gaps = ntGaps(a, days).filter(g => g.not_tracked >= 0.5).map(g => {
    const f = Math.max(new Date(g.from).getTime(), s), t = Math.min(new Date(g.to).getTime(), e);
    return `<i class="ntblk gap" style="left:${((f - s) / span * 100).toFixed(2)}%;width:${Math.max((t - f) / span * 100, 0.6).toFixed(2)}%" title="${esc(ntTime(g) + ': +' + pct(g.not_tracked).replace(/<[^>]+>/g, '') + ' not tracked, sometime in this time (Claude recorded nothing in between)')}"></i>`;
  }).join('');
  return `<div class="ntstrip${small ? ' small' : ''}" role="img" aria-label="${esc(`When ${a.name}'s use wasn't tracked, last ${days} days`)}">${gaps}${blocks}</div>`;
}
// this week: the laptops' part and the rest, as one bar
function ntWeekBar(a) {
  const w = a.weekly || {}, lap = Math.min(w.tracked_percent || 0, 100), nt = Math.min(ntWeekNt(a), 100 - lap);
  return `<div class="ntbar" title="${esc(`This week: monitored laptops ${pct(lap)}, not tracked ${pct(nt)}`)}"><span style="width:${lap.toFixed(1)}%;background:var(--accent)"></span><span style="width:${nt.toFixed(1)}%;background:var(--warn-line)"></span></div>`;
}
const ntLegend = (when = true) => `<div class="legend"><span><i class="sw" style="background:var(--accent)"></i>monitored laptops</span><span><i class="sw" style="background:var(--warn-line)"></i>not tracked</span>
  ${when ? `<span><i class="sw" style="background:var(--warn-line)"></i>when nobody monitored was working</span><span><i class="sw" style="background:var(--other)"></i>when laptops were working too</span><span><i class="sw nt-gap-sw"></i>sometime in a gap between Claude's readings</span>` : ''}</div>`;
// one account: day bars and the periods
function ntDetail(a, days, opts = {}) {
  const u = a.untracked;
  if (!u) return `<p class="small">Claude's own % isn't recorded for this account (no laptop has it open in the Claude desktop app), so there is nothing to compare its laptops with.</p>`;
  const ds = ntDays(a, days), labels = ntDayLabels(ds, days);
  const rise = ds.reduce((t, d) => t + d.rise, 0), lap = ds.reduce((t, d) => t + d.lap, 0);
  const gs = ntGaps(a, days), gRise = gs.reduce((t, g) => t + g.points, 0), gLap = gs.reduce((t, g) => t + Math.min(g.laptops, g.points), 0);
  const chart = hBars(ds.map((d, i) => ({ label: labels[i], current: d.day.toDateString() === new Date().toDateString(),
    top: days === 7 && d.rise >= 0.5 ? pct(d.rise) : '',
    title: d.day.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'short' }) + `: Claude +${pct(d.rise)}, monitored laptops ${pct(d.lap)}, not tracked ${pct(d.nt)}`,
    parts: [[cssv('--accent'), d.lap, `Monitored laptops: ${pct(d.lap)}`], [cssv('--warn-line'), d.nt, `Not tracked: ${pct(d.nt)}`]], other: 0 })), days === 30);
  const ps = ntPeriods(a, days);
  const g = opts.compact ? { from: 0, to: Math.min(ps.length, 5) } : pageOf('ntp', ps.length);
  const rows = ps.slice(g.from, g.to).map(p => `<div class="ntrow${p.idle ? ' idle' : ''}">
      <div><b>${esc(ntTime(p))}</b> <span class="sub" style="display:inline">· ${esc(ago(p.to))}</span><span class="chip">${esc(ntKind(p))}</span>
        <span class="sub why">${esc(ntWhy(p))}</span></div>
      <span class="pill">+${pct(p.not_tracked)} not tracked</span></div>`).join('');
  const more = opts.compact && ps.length > 5 ? `<p class="small"><a href="/not-tracked/${encodeURIComponent(a.account_id)}" data-link>All ${ps.length} times on Not tracked</a></p>` : '';
  const gapRows = gs.filter(g => g.not_tracked >= 0.5).map(g => `<div class="ntrow gap">
      <div><b>${esc(ntTime(g))}</b> <span class="sub" style="display:inline">· ${esc(ago(g.to))}</span><span class="chip">Time not known</span>
        <span class="sub why">${esc(`Claude's desktop app recorded nothing in between: its % rose ${pct(g.points).replace(/<[^>]+>/g, '')}, its monitored laptops explain ${pct(Math.min(g.laptops, g.points)).replace(/<[^>]+>/g, '')}. When inside this time can't be told.`)}</span></div>
      <span class="pill">+${pct(g.not_tracked)} not tracked</span></div>`).join('');
  return `<p class="small" style="margin:2px 0 0">Claude's % rose ${pct(rise + gRise)} in the ${days === 7 ? 'last 7 days' : 'last 30 days'} (resets taken out); its monitored laptops explain ${pct(lap + gLap)}, ${pct(Math.max(rise + gRise - lap - gLap, 0))} is not tracked.${gRise >= 0.5 ? ` Of the rise, ${pct(gRise)} came in gaps of 12+ hours with no reading from Claude (${pct(Math.max(gRise - gLap, 0))} not tracked): how much is known, not when, so it isn't in the day bars.` : ''} Each bar is one day of Claude's own readings.</p>
    ${chart}${ntLegend(false)}
    <h3 style="margin:14px 0 4px">When ${ps.length ? `<span class="sub" style="display:inline">· ${ps.length} time${ps.length === 1 ? '' : 's'}, ${ps.filter(p => p.idle).length} with nobody monitored working</span>` : ''}</h3>
    ${ps.length ? `<div class="ntrows">${rows}</div>${opts.compact ? more : pager('ntp', ps.length, 'times')}` : gapRows ? '' : `<p class="small">Nothing left over in this time: its monitored laptops explain every rise of Claude's %.</p>`}
    ${gapRows ? `<h3 style="margin:14px 0 4px">In gaps between Claude's readings <span class="sub" style="display:inline">· when isn't known</span></h3><div class="ntrows">${gapRows}</div>` : ''}`;
}
function pageNotTracked(id) {
  const days = ntDaysN();
  const seg = `<span class="seg">${NT_RANGES.map(([k, t]) => `<button type="button" data-ntr="${k}" aria-pressed="${S.ntRange === k}">${t}</button>`).join('')}</span>`;
  const all = (S.data.accounts || []).slice().sort((x, y) => ntWeekNt(y) - ntWeekNt(x) || x.name.localeCompare(y.name));
  const q = S.ntq.toLowerCase();
  const shown = all.filter(a => !q || a.name.toLowerCase().includes(q));
  const sel = (id && acct(decodeURIComponent(id))) || shown[0] || all[0];
  const top = all[0];
  const idle = all.reduce((t, a) => t + ntPeriods(a, days).filter(p => p.idle).length, 0);
  const tl = tiles([['Largest this week', top ? pct(ntWeekNt(top)) : '—', top ? esc(top.name) : 'no accounts', top && ntWeekNt(top) >= 20 ? 'warn' : ''],
    ['Accounts with 5%+', `${all.filter(a => ntWeekNt(a) >= 5).length} of ${all.length}`, 'not tracked this week'],
    ['Nobody monitored working', idle, `times Claude rose with no monitored laptop working, ${days === 7 ? 'last 7 days' : 'last 30 days'}`, idle ? 'warn' : '']]);
  const ds = ntDays({ untracked: { hours: [] } }, days), labels = ntDayLabels(ds, days);
  const axis = `<div class="ntrow-acct ntaxis"><span>Account</span><span>This week</span><div class="ntdays" style="grid-template-columns:repeat(${days},1fr)">${labels.map(l => `<span>${esc(l)}</span>`).join('')}</div><span class="r">Not tracked</span></div>`;
  const rows = shown.map((a, i) => `<a class="ntrow-acct${sel && a.account_id === sel.account_id ? ' on' : ''}" href="/not-tracked/${encodeURIComponent(a.account_id)}" data-link${onPage('nt', i, shown.length) ? '' : ' hidden'}${sel && a.account_id === sel.account_id ? ' aria-current="true"' : ''}>
      <span class="nm">${esc(a.name)}<span class="sub">${esc(a.tier ? TIER(a.tier) : 'Plan unknown')}${a.untracked ? '' : ' · no readings from Claude'}</span></span>
      ${ntWeekBar(a)}${ntStrip(a, days)}<b class="r num">${pct(ntWeekNt(a))}</b></a>`).join('');
  const list = `<div class="card"><div class="title-row"><h2>Every account</h2><span class="spacer"></span><span class="sub">this week's bar · when, ${days === 7 ? 'last 7 days' : 'last 30 days'}</span></div>
    <div class="ntlist">${axis}${rows || '<p class="small">No account matches.</p>'}</div>${pager('nt', shown.length, 'accounts')}${ntLegend()}</div>`;
  const detail = sel ? `<div class="card" data-nt-account="${esc(sel.account_id)}"><div class="title-row"><h2><a href="/accounts/${encodeURIComponent(sel.account_id)}" data-link>${esc(sel.name)}</a></h2>
      <span class="chip">${esc(sel.tier ? TIER(sel.tier) : 'Plan unknown')}</span><span class="spacer"></span><span class="sub">not tracked this week <b>${pct(ntWeekNt(sel))}</b></span></div>
      ${ntDetail(sel, days)}</div>` : '';
  return head('Not tracked', seg) + `<p class="small" style="margin:-4px 0 12px">Use Claude counted that no monitored laptop explains: Claude chat, Cowork, a computer without the monitor, or Claude counting an account's work heavier than its plan's average.</p>` +
    tl + `<form class="filters" data-form="search"><input type="search" id="ntSearch" placeholder="Search an account" aria-label="Search the accounts" value="${esc(S.ntq)}" autocomplete="off"></form>` + list + detail;
}
// on an account's page: the same, for the last 7 days, the 5 latest times
function ntAccountCard(a) {
  return `<section class="card nt-sec"><div class="title-row"><h2>Not tracked</h2><span class="spacer"></span>
      <span class="sub">this week <b>${pct(ntWeekNt(a))}</b> · <a href="/not-tracked/${encodeURIComponent(a.account_id)}" data-link>Open Not tracked</a></span></div>
    ${a.untracked ? ntStrip(a, 7, true) : ''}${ntDetail(a, 7, { compact: true })}</section>`;
}
document.addEventListener('input', e => {
  if (e.target.id !== 'ntSearch') return;
  S.ntq = e.target.value; S.pages.nt = 0;
  const pos = e.target.selectionStart;
  render();
  const el = document.getElementById('ntSearch');
  if (el) { el.focus(); try { el.setSelectionRange(pos, pos); } catch (ex) {} }
});
document.addEventListener('click', e => {
  const b = e.target.closest('[data-ntr]');
  if (!b) return;
  S.ntRange = b.dataset.ntr; S.pages.ntp = 0;
  try { localStorage.setItem('cum.ntRange', S.ntRange); } catch (ex) {}
  render();
});

// ------------------------------------------------------------------ 5-hour windows (2026-11-13)
// Every account's current 5-hour window and its laptops (Overview), each
// account's windows of the last 7 days (its page), windows at the limit and the
// busiest (Accounts, Laptops), and the same in History. A laptop's % is its use
// up to the limit (never above the account: Claude's reading in a window sets
// the floor of its limit); what it used after the limit was reached is
// "beyond". A new window starts with the first message after one resets.
function fiveTime(w) {
  const f = new Date(w.start), t = new Date(w.end);
  const day = d => d.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' });
  const tm = d => d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  return f.toDateString() === t.toDateString() ? `${day(f)} ${tm(f)} – ${tm(t)}` : `${day(f)} ${tm(f)} – ${tm(t)}`;
}
// the laptops' parts of a window, then what isn't tracked, as one bar
// est (2026-11-25): no Claude reading in the window - the account's % and so the grey part are
// estimated from its pace in another window, not measured: drawn hatched, said with "≈"
function fiveBar(devs, acct, est) {
  const parts = Object.entries(devs || {}).filter(([, v]) => v > 0.01).sort((p, q) => q[1] - p[1]);
  const sum = parts.reduce((t, [, v]) => t + v, 0);
  const nt = Math.max((acct || 0) - sum, 0);
  return `<div class="fbar" role="img" aria-label="${esc(parts.map(([id, v]) => devName(id) + ' ' + pct(v)).join(', ') || 'no monitored use')}">${parts.map(([id, v]) =>
    `<span style="width:${Math.min(v, 100).toFixed(2)}%;background:${colorOf(id)}" title="${esc(devName(id) + ': ' + pct(v))}"></span>`).join('')}${nt > 0.05
    ? `<span class="${est ? 'nt-est' : ''}" style="width:${Math.min(nt, 100 - Math.min(sum, 100)).toFixed(2)}%;background:var(--other)" title="${esc(est ? 'Not tracked, estimated (no reading from Claude in this window): ≈ ' + pct(nt).replace(/<[^>]+>/g, '') : 'Not tracked: ' + pct(nt).replace(/<[^>]+>/g, ''))}"></span>` : ''}</div>`;
}
const fiveWho = (devs, beyond) => Object.entries(devs || {}).filter(([id, v]) => v > 0.01 || (beyond || {})[id])
  .sort((p, q) => q[1] - p[1]).map(([id, v]) => `${esc(devName(id))} ${pct(v)}${(beyond || {})[id] > 0.05 ? ` <span class="muted" title="used after the limit was reached">+${pct(beyond[id])} beyond</span>` : ''}`).join(' · ');
// Overview: every account's window now
function fiveNowSection(accs) {
  const rows = accs.map(a => {
    const f = a.five_now, open = f && !a.five_no_limit;
    const v = open ? (f.account_now ?? f.reported) : null;
    return { a, f, open, v };
  }).sort((p, q) => (q.open - p.open) || ((q.v ?? -1) - (p.v ?? -1)) || p.a.name.localeCompare(q.a.name));
  if (!rows.length) return '';
  const li = ({ a, f, open, v }) => {
    const name = `<a href="/accounts/${encodeURIComponent(a.account_id)}" data-link>${esc(a.name)}</a><span class="sub">${esc(a.tier ? TIER(a.tier) : 'Plan unknown')}${open ? ` · <span${fiveSpan(f)}>resets in ${esc(until(f.end))}</span>` : ''}</span>`;
    if (a.five_no_limit) return `<div class="frow"><div class="fname">${name}</div><span class="muted fnone">no 5-hour limit (Ultra)</span></div>`;
    if (!open) return `<div class="frow"><div class="fname">${name}</div><span class="muted fnone">no window open · the next message starts one</span></div>`;
    const src = f.account_exact ? 'Claude\'s reading' : f.reported !== null && f.reported !== undefined ? `exact ${pct(f.reported)} earlier · estimated since` : 'estimated from every message';
    return `<div class="frow"><div class="fname">${name}</div><b class="num fval"${f.near_limit || v >= 99.95 ? ' style="color:var(--bad)"' : ''}>${fiveAcct(f)}</b>
      <div class="fmid">${fiveBar(f.devices, v, !f.account_exact)}<span class="sub">${esc(src)}</span></div><div class="sub fwho">${fiveWho(f.devices, f.beyond) || 'no monitored laptop yet'}</div></div>`;
  };
  return `<div class="card five-windows"><div class="title-row"><h2>5-hour windows now</h2><span class="spacer"></span><span class="sub">each account's current window and its laptops · a new window starts with the first message after one resets</span></div>
    <div class="flist">${rows.map(li).join('')}</div>
    <div class="legend"><span><i class="sw" style="background:var(--other)"></i>not tracked</span><span class="muted">each laptop in its own colour, as on the cards above</span></div></div>`;
}
// an account's windows of the last 7 days (its page)
function fiveRecentCard(a) {
  if (a.five_no_limit) return `<section class="card five-sec"><h2>5-hour windows</h2><p class="small">No 5-hour limit: Claude reports none for this account (Ultra).</p></section>`;
  const ws = (a.five_recent || []).filter(w => !w.no_limit);
  if (!ws.length) return `<section class="card five-sec"><h2>5-hour windows · last 7 days</h2><p class="small">No 5-hour window in the last 7 days.</p></section>`;
  const lim = ws.filter(w => w.limit).length, busy = Math.max(...ws.map(w => w.account || 0));
  PAGE.five = 10;
  const g = pageOf('five', ws.length);
  const rows = ws.slice(g.from, g.to).map(w => `<tr${w.current ? ' class="cur"' : ''}>
      <td data-label="Window"><b>${esc(fiveTime(w))}</b><span class="sub">${w.current ? `open · <span title="${esc(when(w.end))}">resets in ${esc(until(w.end))}</span>` : esc(ago(w.end))}${w.exact ? '' : ' · times from the first message'}</span></td>
      <td class="r" data-label="Account"><b>${w.account === null || w.account === undefined ? '—' : (w.account_exact ? '' : '≈ ') + pct(w.account)}</b>${w.limit ? '<span class="sub"><span class="chip bad">limit reached</span></span>' : w.reported !== null && w.reported !== undefined ? `<span class="sub">Claude ${pct(w.reported)}</span>` : '<span class="sub">estimated</span>'}</td>
      <td data-label="By laptop" style="min-width:180px;white-space:normal">${fiveBar(w.devices, w.account, w.not_tracked_est)}<span class="sub">${fiveWho(w.devices, w.beyond) || 'no monitored laptop'}${w.not_tracked >= 0.5 ? ` · ${w.not_tracked_est ? '≈ ' : ''}${pct(w.not_tracked)} not tracked${w.not_tracked_est ? ' <span class="muted" title="No reading from Claude in this window: worked out from the account\'s pace in another window">(estimated)</span>' : ''}` : ''}</span></td></tr>`).join('');
  return `<section class="card five-sec"><div class="title-row"><h2>5-hour windows · last 7 days</h2><span class="spacer"></span>
      <span class="sub">${ws.length} window${ws.length === 1 ? '' : 's'} · ${lim} reached the limit · busiest ${pct(busy)}</span></div>
    <div class="tablewrap"><table class="stack"><thead><tr><th>Window</th><th class="r">Account</th><th>By laptop</th></tr></thead><tbody>${rows}</tbody></table></div>${pager('five', ws.length, 'windows')}
    <p class="small">Each laptop's share of the window up to the limit; what it used after the limit was reached is "beyond". Grey = not tracked; hatched grey = estimated, where Claude gave no reading in the window.</p></section>`;
}
// Accounts list: windows at the limit and the busiest, last 7 days
function fiveStats(a) {
  if (a.five_no_limit) return null;
  const ws = (a.five_recent || []).filter(w => !w.no_limit);
  return ws.length ? { n: ws.length, lim: ws.filter(w => w.limit).length, busy: Math.max(...ws.map(w => w.account || 0)) } : null;
}
const fiveLimCell = a => { const s = fiveStats(a); return s ? `<span class="${s.lim ? 'chip warn' : ''}">${s.lim} of ${s.n}</span>` : `<span class="muted">${a.five_no_limit ? 'no limit' : '—'}</span>`; };
const fiveBusyCell = a => { const s = fiveStats(a); return s ? pct(s.busy) : '<span class="muted">—</span>'; };
// Laptops list: its busiest window and how many it was in when the limit was reached
function fiveLapStats(d) {
  const ws = (d.five_hour || []).filter(w => !w.no_limit && w.percent !== null && w.percent !== undefined && Date.now() - new Date(w.end) < 7 * 864e5);
  return ws.length ? { n: ws.length, lim: ws.filter(w => w.limit).length, busy: Math.max(...ws.map(w => w.percent || 0)) } : null;
}
const fiveLapLimCell = d => { const s = fiveLapStats(d); return s ? `<span class="${s.lim ? 'chip warn' : ''}">${s.lim} of ${s.n}</span>` : '<span class="muted">—</span>'; };
const fiveLapBusyCell = d => { const s = fiveLapStats(d); return s ? pct(s.busy) : '<span class="muted">—</span>'; };

// ------------------------------------------------------------------ weekly Fable limit (2026-11-13)
// A weekly limit for Fable only, separate from the weekly all-models one, shown
// while an account uses Fable this week (server/fable.py). Its % comes from a
// reading (typed from claude.ai Settings -> Usage, or a Fable "limit reached"
// notice); each laptop's Fable messages are exact. The owner and admins can hide
// it (Setup); a user sees it only when its admin ticked "Weekly Fable limit".
const fableOn = () => !S.data || !S.data.me || S.data.me.fable !== false;
const fableAny = () => fableOn() && (S.data.accounts || []).some(a => a.fable || a.fable_weeks);
// exact message counts in the Fable section (1,315 - not 1K)
const cnt = n => (n || 0).toLocaleString();
function fableText(f) {
  if (!f) return '—';
  if (f.account === null || f.account === undefined) return `${cnt(f.messages)} msg${f.messages === 1 ? '' : 's'} · no reading`;
  return f.limit ? '100% · limit reached' : (f.account_exact ? '' : '≈ ') + pct(f.account);
}
const fableWhen = f => f.reported_at ? `${f.source === 'notice' ? 'Claude\'s limit notice' : 'typed'} ${ago(f.reported_at)}` : 'no reading yet';
// Fable and Mythos messages, as "Fable 304 · Mythos 1,315" (2026-11-24: Mythos counts toward the Fable limit)
const fableSplit = x => [['Fable', x.fable_messages], ['Mythos', x.mythos_messages]].filter(p => p[1]).map(([k, n]) => `${k} ${cnt(n)}`).join(' · ');
const FABLE_TIP = 'A weekly limit for Fable and Mythos (Claude counts Mythos toward it), separate from the weekly all-models one';
function fableChip(a) {
  const f = a.fable;
  if (!f || !fableOn()) return '';
  const live = f.limit && f.end && new Date(f.end) > new Date();
  return `<div class="ameta"><span class="chip fab${live ? ' fab-hit' : ''}" title="${esc(FABLE_TIP)}">Weekly · Fable ${f.account === null || f.account === undefined ? `· ${cnt(f.messages)} msg${f.messages === 1 ? '' : 's'}` : esc(fableText(f))}</span>
    <span>${esc(fableWhen(f))}${f.end ? ` · <span title="${esc(when(f.end))}">resets in ${esc(until(f.end))}</span>` : ''}</span>${f.reset_at ? `<span class="chip accent" title="${esc(`A Fable reset was redeemed ${when(f.reset_at)}: the Fable week counts again from there`)}">Fable reset used${f.reset_from !== null && f.reset_from !== undefined ? ' · from ' + esc(pct(f.reset_from)) : ''}</span>` : ''}</div>`;
}
function fableCard(a) {
  const f = a.fable;
  if (!fableOn() || (!f && !fWeeks(a))) return '';
  const weeksPart = fWeeks(a) ? `<h3>Last ${fWeeks(a).length} weeks</h3><p class="small muted" style="margin:0 0 6px">${esc(FWEEKS_NOTE)}</p>${fableWeeksTable(a)}` : '';
  if (!f) return `<section class="card fable-sec"><div class="title-row"><h2>Weekly · Fable</h2><span class="spacer"></span><span class="chip">Not used this week</span></div>
    <p class="small" style="margin:2px 0 6px">A weekly limit for Fable and Mythos, separate from the weekly all-models one. Nobody used them on this account this week${fLimitWeeks(a) ? `; it reached the limit in ${fLimitWeeks(a)} of the last ${fWeeks(a).length} weeks` : ''}.</p>${weeksPart}</section>`;
  const known = f.account !== null && f.account !== undefined;
  const live = f.limit && f.end && new Date(f.end) > new Date();
  const hit = new Set(f.hit_by || []);
  const parts = Object.fromEntries((f.devices || []).filter(d => d.percent).map(d => [d.device_id, d.percent]));
  const rows = (f.devices || []).map(d => `<tr><td data-label="Laptop"><i class="sw" style="background:${colorOf(d.device_id)}"></i>${esc(devName(d.device_id))}${hit.has(d.device_id) ? '<span class="sub">Claude told it: limit reached</span>' : ''}</td>
      <td class="r num" data-label="Messages">${cnt(d.messages)}${fableSplit(d) && f.mythos_messages ? `<span class="sub">${esc(fableSplit(d))}</span>` : ''}</td><td class="r num" data-label="Share of use">${share(d.share)}</td>
      <td class="r num" data-label="Of the Fable limit">${d.percent === null || d.percent === undefined ? '<span class="muted">needs a reading</span>' : pct(d.percent) + (d.beyond > 0.05 ? ` <span class="muted">+${pct(d.beyond)} beyond</span>` : '')}</td></tr>`).join('');
  const hitBy = (f.hit_by || []).map(devName);
  return `<section class="card fable-sec"><div class="title-row"><h2>Weekly · Fable</h2><span class="spacer"></span>
      ${known ? `<b class="num fable-fig">${esc(fableText(f))}</b>` : ''}</div>
    <p class="small" style="margin:2px 0 6px">${known ? `${esc(fableWhen(f))}${f.end ? ` · <span title="${esc(when(f.end))}">resets in ${esc(until(f.end))}</span>` : ''}`
      : 'A weekly limit for Fable and Mythos, separate from the weekly all-models one. Claude doesn\'t record its % on the laptops, so its % comes from a reading: it arrives by itself when the account hits the Fable limit, or the % from Settings → Usage can be entered below (optional).'}</p>
    ${live ? `<p class="fable-hit">Limit reached ${esc(ago(f.limit_at || f.reported_at))}${hitBy.length ? ` (Claude told ${esc(hitBy.join(' and '))})` : ''}. Fable and Mythos stop on this account until the reset in <span title="${esc(when(f.end))}">${esc(until(f.end))}</span>; other models still work.</p>` : ''}
    ${f.mythos_messages ? `<p class="small muted">Claude counts Mythos toward this limit: ${esc(fableSplit(f))} messages this week.</p>` : ''}
    ${known ? fiveBar(parts, f.account) + `<p class="small">${fiveWho(parts, {}) || 'no monitored laptop'}${f.not_tracked >= 0.5 ? ' · ' + pct(f.not_tracked) + ' not tracked' : ''}</p>` : ''}
    <div class="tablewrap"><table class="stack"><thead><tr><th>Laptop</th><th class="r">Fable / Mythos messages</th><th class="r">Share of use</th><th class="r">Of the Fable limit</th></tr></thead><tbody>${rows}</tbody></table></div>
    ${readingForm(a, 'fable')}${weeksPart}</section>`;
}
// ---- Fable weeks (2026-11-25): about a month - this week and the four before it - for
// every account that used Fable or Mythos, each week cut at the account's own Fable reset
// (server/fable.weeks). A week's % only from that week's readings; without one each laptop's
// share of the use. Hidden with the rest of the Fable data for whoever doesn't see it.
const fWeeks = a => fableOn() && a && a.fable_weeks && a.fable_weeks.length ? a.fable_weeks : null;
const fWeekLabel = w => hWeekLabel(w);
const fWeekTitle = w => hWeekTitle(Object.assign({}, w, { approx: !w.window_known }));
const fLimitWeeks = a => (fWeeks(a) || []).filter(w => w.limit).length;
const fName = id => id === REMOVED ? 'Removed laptops' : devName(id);
const fMsgs = n => `${cnt(n)} msg${n === 1 ? '' : 's'}`;
const AGO_W = ['This week', 'Last week', '2 weeks before', '3 weeks before', '4 weeks before'];
// a week's name: History names it by its date, the other pages count back from this week (dates on hover)
const fAgo = (ws, w) => AGO_W[ws.length - 1 - ws.indexOf(w)] || '';
function fAcctCell(w) {
  if (!w || !w.used) return '<span class="muted">—</span>';
  if (w.limit) return `<span class="chip fab fab-hit">Limit reached</span><span class="sub"><span title="${esc(when(w.limit_at))}">${esc(ago(w.limit_at))}</span> · ${esc(fMsgs(w.messages))}</span>`;
  return w.account !== null && w.account !== undefined ? `${pct(w.account)}<span class="sub">${esc(fMsgs(w.messages))}</span>`
    : `${esc(fMsgs(w.messages))}<span class="sub">no reading</span>`;
}
function fLapCell(w, id) {
  const d = w && (w.devices || []).find(x => x.device_id === id);
  if (!d) return '<span class="muted">—</span>';
  const v = d.percent !== null && d.percent !== undefined ? pct(d.percent) + (d.beyond > 0.05 ? ` <span class="muted">+${pct(d.beyond)}</span>` : '')
    : `${esc(share(d.share))} <span class="muted">of use</span>`;
  return `${v}<span class="sub">${esc(fableSplit(d) || fMsgs(d.messages))}${(w.hit_by || []).includes(id) ? ' · Claude told it' : ''}</span>`;
}
// one account's Fable weeks: a row per laptop, the whole account last
function fableWeeksTable(a, o = {}) {
  const ws = fWeeks(a);
  if (!ws) return '';
  const cols = o.current ? ws.slice(-1) : ws;
  let ids = [...new Set(cols.flatMap(w => (w.devices || []).map(d => d.device_id)))];
  if (o.only) ids = ids.filter(id => id === o.only);
  const name = o.name || fName, color = o.color || colorOf, dim = o.dim || (() => false);
  const lab = w => o.dates ? fWeekLabel(w) : fAgo(ws, w);
  const rows = ids.map(id => `<tr${dim(id) ? ' class="dimrow"' : ''}><td data-label="${esc(o.first || 'Laptop')}"><i class="sw" style="background:${color(id)}"></i>${esc(name(id))}</td>${cols.map(w =>
    `<td class="r num" data-label="${esc(lab(w))}" title="${esc(fWeekTitle(w))}">${fLapCell(w, id)}</td>`).join('')}</tr>`).join('');
  return `<div class="tablewrap"><table class="stack htable ftable"><thead><tr><th>${esc(o.first || 'Laptop')}</th>${cols.map(w =>
    `<th class="r" title="${esc(fWeekTitle(w))}">${esc(lab(w))}${o.dates && !w.window_known ? ' ~' : ''}</th>`).join('')}</tr></thead><tbody>${rows}
    <tr class="total-row"><td data-label="">Whole account</td>${cols.map(w => `<td class="r num" data-label="${esc(lab(w))}" title="${esc(fWeekTitle(w))}">${fAcctCell(w)}</td>`).join('')}</tr></tbody></table></div>`;
}
// one laptop's (or person's) Fable weeks: a row per account, weeks counted back from this one
function fableLapWeeks(id, accs, o = {}) {
  const got = accs.filter(a => (fWeeks(a) || []).some(w => (w.devices || []).some(d => d.device_id === id)));
  if (!got.length) return '';
  const n = Math.max(...got.map(a => fWeeks(a).length));
  const color = o.color || (a => acctColor(a.account_id));
  const rows = got.map(a => {
    const ws = fWeeks(a);
    return `<tr><td data-label="Account"><i class="sw" style="background:${color(a)}"></i><a href="/accounts/${encodeURIComponent(a.account_id)}" data-link>${esc(a.name)}</a></td>${
      Array.from({ length: n }, (_, k) => ws[ws.length - n + k]).map((w, k) => `<td class="r num" data-label="${esc(AGO_W[n - 1 - k] || '')}"${w ? ` title="${esc(fWeekTitle(w))}"` : ''}>${w ? fLapCell(w, id) + (w.limit ? '<span class="sub fab-txt">account at the limit</span>' : '') : '<span class="muted">—</span>'}</td>`).join('')}</tr>`;
  }).join('');
  return `<div class="tablewrap"><table class="stack htable ftable"><thead><tr><th>Account</th>${Array.from({ length: n }, (_, k) => `<th class="r">${esc(AGO_W[n - 1 - k] || '')}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>`;
}
const FWEEKS_NOTE = 'Each week is cut at the account\'s own Fable reset. A % only where Claude gave a reading that week (its limit notice, or a typed %); otherwise each laptop\'s share of that week\'s Fable and Mythos use.';
// Overview: Fable and Mythos this week (2026-11-24, the admin's pick "A"; 2026-11-25: this week
// only, like the weekly limit - the earlier weeks are in History and on the account, laptop and
// My usage pages): one row per account using them - its state (limit reached / % / messages
// without a reading), a bar of its laptops' shares, and each laptop's Fable / Mythos messages.
function fableOverview(accs) {
  if (!fableOn()) return '';
  const live = f => f.limit && f.end && new Date(f.end) > new Date();
  const fa = accs.filter(a => a.fable).sort((p, q) => live(q.fable) - live(p.fable) || (q.fable.messages || 0) - (p.fable.messages || 0));
  if (!fa.length) return '';
  const rows = fa.map(a => {
    const f = a.fable, known = f.account !== null && f.account !== undefined, hit = new Set(f.hit_by || []);
    const state = live(f) ? `<span class="chip fab fab-hit">Limit reached · resets in <span title="${esc(when(f.end))}">${esc(until(f.end))}</span></span>`
      : `<span class="chip fab">${esc(known ? fableText(f) : `${fMsgs(f.messages)} · no reading`)}</span>`;
    const devs = f.devices || [];
    const bar = `<div class="fm-bar" role="img" aria-label="${esc(devs.map(d => `${fName(d.device_id)} ${r0(100 * d.share)}%`).join(', '))}">${devs.map(d =>
      `<i style="width:${(100 * d.share).toFixed(2)}%;background:${colorOf(d.device_id)}"></i>`).join('')}</div>`;
    const who = devs.map(d => `<span><i class="sw" style="background:${colorOf(d.device_id)}"></i>${esc(fName(d.device_id))} <b>${known && d.percent !== null && d.percent !== undefined ? pct(d.percent) : esc(share(d.share))}</b>${fableSplit(d) ? ` <span class="muted">(${esc(fableSplit(d))})</span>` : ''}${hit.has(d.device_id) ? ' <span class="muted">· Claude told it</span>' : ''}</span>`).join('');
    return `<div class="fm-row"><div class="fm-acct"><a href="/accounts/${encodeURIComponent(a.account_id)}" data-link>${esc(a.name)}</a><small>${esc(planText(a))}</small></div>
      <div class="fm-state">${state}</div><div class="fm-who">${bar}<div class="fm-laps">${who}</div></div></div>`;
  }).join('');
  const earlier = accs.filter(a => !a.fable && fLimitWeeks(a)).length;
  return `<div class="card fm-card"><div class="title-row"><h2>Fable and Mythos this week</h2><span class="spacer"></span>
      <span class="sub">Claude counts Mythos toward the weekly Fable limit · a laptop's % is its part of that limit once Claude has given a reading, else its share of the use · earlier weeks: <a href="/history" data-link>History</a></span></div>${rows}${
      earlier ? `<p class="small muted fm-earlier">${earlier} more account${earlier === 1 ? '' : 's'} reached the Fable limit in an earlier week - see <a href="/history" data-link>History</a>.</p>` : ''}</div>`;
}
// Laptops list: a laptop's Fable use this week (each account it used Fable on)
function fableLapCell(d) {
  const got = (S.data.accounts || []).filter(a => a.fable).map(a => [a, (a.fable.devices || []).find(x => x.device_id === d.device_id)]).filter(x => x[1]);
  const month = (S.data.accounts || []).reduce((t, a) => t + (fWeeks(a) || []).reduce((u, w) => u + (((w.devices || []).find(x => x.device_id === d.device_id) || {}).messages || 0), 0), 0);
  if (!got.length && !month) return '<span class="muted">—</span>';
  return (got.length ? got.map(([a, x]) => `<span title="${esc(a.name)}">${x.percent !== null && x.percent !== undefined ? pct(x.percent) : esc(fMsgs(x.messages))}</span>`).join('<br>') : '<span class="muted">—</span>') +
    `<span class="sub">${esc(fMsgs(month))} in 5 weeks</span>`;
}
async function setFablePref(hide) {
  try { await post('/api/v3/admin/prefs', { hide_fable: hide }); await load(true); } catch (e) { toast(e.message, 'bad'); }
}
document.addEventListener('click', e => {
  const b = e.target.closest('[data-fable-pref]');
  if (!b) return;
  setFablePref(b.dataset.fablePref === 'hide');
});
const fableSetupCard = () => S.data.me ? `<div class="card"><h2>Weekly Fable limit</h2>
    <p class="small" style="margin:0 0 8px">Shown on every page only while an account uses Fable this week, and gone again when nobody does. Hide removes it everywhere.</p>
    <span class="seg">${[['show', 'Show while in use'], ['hide', 'Hide']].map(([k, t]) => `<button type="button" data-fable-pref="${k}" aria-pressed="${(k === 'hide') === !fableOn()}">${t}</button>`).join('')}</span></div>` : '';

// ------------------------------------------------------------------ router
const ROUTES = [[/^\/$/, pageOverview], [/^\/my$/, pageMyUsage], [/^\/accounts$/, pageAccounts], [/^\/accounts\/(.+)$/, pageAccount],
  [/^\/laptops$/, pageLaptops], [/^\/laptops\/(.+)$/, pageLaptop], [/^\/accuracy$/, pageSetup], [/^\/setup$/, pageSetup],
  [/^\/account$/, pageAdmin], [/^\/health$/, pageHealth], [/^\/history$/, pageHistory],
  [/^\/not-tracked$/, pageNotTracked], [/^\/not-tracked\/(.+)$/, pageNotTracked]];
function render() {
  if (!S.data) return;
  const path = location.pathname.replace(/\/+$/, '') || '/';
  let html = null;
  for (const [re, fn] of ROUTES) {
    const m = path.match(re);
    if (m) { html = fn(m[1]); break; }
  }
  main.innerHTML = html || head('Page not found') + `<div class="card empty"><b>Nothing here</b><a href="/" data-link>Go to the overview</a></div>`;
  main.classList.toggle('narrow', /^\/(setup|accuracy|account)$/.test(path));
  for (const a of document.querySelectorAll('nav a.item')) {
    const href = a.getAttribute('href');
    const on = href === '/' ? path === '/' : path.startsWith(href);
    if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  }
  document.title = (main.querySelector('h1') || {}).textContent + ' · Claude Usage';
  document.getElementById('navUpdated').textContent = 'Updated ' + ago(S.data.generated_at);
  if (path === '/account') loadSessions();
  const who = document.querySelector('nav .who');
  if (path === '/account') who.setAttribute('aria-current', 'page'); else who.removeAttribute('aria-current');
  document.getElementById('navUser').textContent = S.data.admin || 'admin';
  document.getElementById('navAvatar').textContent = (S.data.admin || 'a').slice(0, 1);
  markTheme();
  const nb = document.getElementById('navLaptopBadge');
  const attention = (S.data.devices || []).filter(d => d.status === 'silent' || d.agent.needs_reinstall || d.agent.update_available).length;
  nb.hidden = !attention; nb.textContent = attention;
  const hb = document.getElementById('navHealthBadge');
  if (hb) { const n = healthItems().filter(x => x.level !== 'info').length; hb.hidden = !n; hb.textContent = n; }
}

function go(href) {
  if (href === location.pathname) return;
  history.pushState({}, '', href);
  render();
  window.scrollTo(0, 0);
  main.focus({ preventScroll: true });
}

async function load(force) {
  // (v4.70) a reload asked for after a save while another one is still on its way runs right after it - it used to be
  // dropped, so a renamed account or a picked plan showed only after a page refresh (or 3-5 more clicks)
  if (S.busy) {
    if (!force) return;
    S.again = true;
    return new Promise(res => (S.waiters = S.waiters || []).push(res));
  }
  const typing = document.activeElement && document.activeElement.closest && document.activeElement.closest('form');
  if (typing && S.data && !force) return;             // never wipe what someone is typing
  S.busy = true;
  try {
    const res = await fetch('/api/v3/state', { cache: 'no-store', credentials: 'same-origin' });
    if (res.status === 401) { location.replace('/login?next=' + encodeURIComponent(location.pathname)); return; }
    if (!res.ok) throw new Error('server returned ' + res.status);
    const fresh = await res.json();
    // the site was updated since this tab loaded it: reload to get the new code
    // (not while someone is typing - the next refresh does it)
    if (S.build && fresh.app_build && fresh.app_build !== S.build && !typing) { location.reload(); return; }
    S.build = S.build || fresh.app_build;
    S.data = fresh;
    S.error = null;
  } catch (e) {
    S.error = e.message;
    if (!S.data) {
      main.innerHTML = `<div class="banner"><span>Couldn't load the monitor (${esc(e.message)}).</span><span class="spacer"></span><button class="btn" data-retry>Try again</button></div>`;
      S.busy = false;
      return;
    }
  }
  S.busy = false;
  render();
  if (location.search === '?qa=fit' && !S.qaFit) { S.qaFit = true; qaFit(); }
  if (S.again) {
    S.again = false;
    const waiting = S.waiters || [];
    S.waiters = [];
    load(true).then(() => waiting.forEach(f => f()));
  }
}

// QA (tests/qa_live.py, on a copy of the data): /?qa=fit draws every page at
// this window's width and lists any that is wider than the window
async function qaFit() {
  const routes = ['/', '/my', '/accounts', '/laptops', '/history', '/not-tracked', '/setup', '/health', '/account']
    .concat((S.data.accounts || []).map(a => '/accounts/' + encodeURIComponent(a.account_id)))
    .concat((S.data.devices || []).map(d => '/laptops/' + encodeURIComponent(d.device_id)));
  const wide = [];
  for (const r of routes) {
    history.replaceState({}, '', r);
    render();
    await new Promise(res => setTimeout(res, 20));
    if (document.documentElement.scrollWidth > innerWidth + 1) wide.push(r + ' (' + document.documentElement.scrollWidth + ' px)');
  }
  const pre = document.createElement('pre');
  pre.id = 'qa-fit';
  pre.textContent = JSON.stringify({ width: innerWidth, pages: routes.length, wide });
  document.body.appendChild(pre);
}

async function post(url, body) {
  const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin', body: JSON.stringify(body) });
  if (res.status === 401) { location.replace('/login?next=' + encodeURIComponent(location.pathname)); throw new Error('signed out'); }
  const out = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(out.error || 'server returned ' + res.status);
  return out;
}

// ------------------------------------------------------------------ events
document.addEventListener('click', async e => {
  const link = e.target.closest('a[data-link]');
  if (link && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.button === 0) { e.preventDefault(); return go(link.getAttribute('href')); }
  const row = e.target.closest('tr[data-href]');
  if (row && !e.target.closest('a,button,input,select')) return go(row.dataset.href);
  if (e.target.closest('[data-retry]')) return load(true);
  const ask = e.target.closest('[data-ask]'), cancel = e.target.closest('[data-cancel]');
  if (ask || cancel) {
    const box = (ask || cancel).closest('[data-confirm]');
    box.querySelector('[data-ask]').hidden = !!ask;
    box.querySelector('[data-sure]').hidden = !ask;
    return;
  }
  const act = e.target.closest('[data-act]');
  if (act) return doAction(act);
  const pg = e.target.closest('[data-page]');
  if (pg && !pg.disabled) {
    const [key, n] = pg.dataset.page.split(':');
    S.pages[key] = +n;
    render();
    const box = document.querySelector(`[data-pager="${key}"]`);
    // back to the top of that list: its card, or the cards just above the pager
    const top = box && (box.closest('.card') || box.previousElementSibling);
    if (top) top.scrollIntoView({ block: 'start' });
    return;
  }
  const ht = e.target.closest('[data-health-topic]');
  if (ht) { S.healthTopic = ht.dataset.healthTopic; S.pages.health = 0; return render(); }
  if (e.target.closest('[data-ov-more]')) { S.ovMore++; return render(); }
  if (e.target.closest('[data-ov-less]')) {
    S.ovMore = 0; render();
    const top = document.querySelector('.acards');
    if (top) top.scrollIntoView({ block: 'start' });
    return;
  }
  const ov = e.target.closest('[data-ov-view]');
  if (ov) {
    S.ovView = ov.dataset.ovView;
    try { localStorage.setItem('cum.ovView', S.ovView); } catch (ex) {}
    return render();
  }
  const af = e.target.closest('[data-acc-plan]');
  if (af) {
    S.accPlan = af.dataset.accPlan;
    S.pages.accounts = 0;
    if (af.hasAttribute('data-clear')) S.accQuery = '';
    return render();
  }
  const lf = e.target.closest('[data-lap-filter]');
  if (lf) {
    S.lapFilter = lf.dataset.lapFilter;
    S.pages.laptops = 0;
    if (lf.hasAttribute('data-clear')) S.lapQuery = '';
    return render();
  }
  const plan = e.target.closest('[data-plan]');
  if (plan) {
    // (v4.70) the button is lit at once; the numbers follow when the server has recalculated them (about 20 s on
    // the live data) - it took 3-5 clicks before because the reload after a save could be dropped
    if (S.planSaving) return;
    const a = acct(plan.dataset.account), v = plan.dataset.plan || null;
    if (a && a.tier_override === v) return;
    if (a) { a.tier_override = v; if (v && a.tier_source !== 'reported') { a.tier = v; a.tier_source = 'override'; } render(); }
    S.planSaving = true;
    toast('Plan saved - recalculating the numbers (about 20 seconds)…', 'busy');
    try {
      await post('/api/v3/accounts/update', { account_id: plan.dataset.account, tier_override: v });
      await load(true);
      toast('Numbers updated for the new plan', 'good');
    } catch (ex) { toast("Couldn't set the plan: " + ex.message, 'bad'); load(true); }
    finally { S.planSaving = false; }
    return;
  }
  const del = e.target.closest('[data-delete-reading]');
  if (del) {
    if (!(await askDialog({ title: 'Delete this reading?', sub: 'The numbers are recalculated without it.', input: false, ok: 'Delete', danger: true }))) return;
    try { await post('/api/v3/readings/delete', { id: +del.dataset.deleteReading }); await load(true); }
    catch (ex) { toast("Couldn't delete: " + ex.message, 'bad'); }
    return;
  }
  const rc = e.target.closest('[data-reset-clear]');
  if (rc) {
    try { await post('/api/v3/accounts/update', { account_id: rc.dataset.resetClear, weekly_reset: null }); await load(true); }
    catch (ex) { toast("Couldn't clear it: " + ex.message, 'bad'); }
    return;
  }
  const ra = e.target.closest('[data-rename-account]');
  if (ra) {
    const a = acct(ra.dataset.renameAccount);
    const name = await askDialog({ title: 'Rename account', sub: 'Shown on every page instead of its id', label: 'Name or email',
      value: a.named ? a.name : '', hint: "Tip: use the account's email so people recognise it" });
    if (!name) return;
    const old = [a.name, a.named];
    a.name = name; a.named = true; render();
    try { await post('/api/v3/accounts/update', { account_id: a.account_id, name }); toast('Renamed', 'good'); load(true); }
    catch (ex) { a.name = old[0]; a.named = old[1]; render(); toast("Couldn't rename: " + ex.message, 'bad'); }
    return;
  }
  const rl = e.target.closest('[data-rename-laptop]');
  if (rl) {
    const d = dev(rl.dataset.renameLaptop);
    const name = await askDialog({ title: 'Rename laptop', sub: 'Shown on every page; the name typed in its setup is replaced', label: 'Name',
      value: d.name || d.label, hint: "Tip: use its owner's full name - it links the laptop to their sign-in" });   // the name itself, not "· COMPUTER"
    if (!name) return;
    const old = [d.name, d.label];
    d.name = name; d.label = name; render();
    try { await post('/api/v3/laptops/update', { device_id: d.device_id, label: name }); toast('Renamed', 'good'); load(true); }
    catch (ex) { d.name = old[0]; d.label = old[1]; render(); toast("Couldn't rename: " + ex.message, 'bad'); }
  }
});
const ACTIONS = {
  'remove-laptop': id => post('/api/v3/laptops/remove', { device_id: id, removed: true }).then(() => go('/laptops')),
  'restore-laptop': id => post('/api/v3/laptops/remove', { device_id: id, removed: false }),
  'remove-account': id => post('/api/v3/accounts/remove', { account_id: id, removed: true }).then(() => go('/accounts')),
  'restore-account': id => post('/api/v3/accounts/remove', { account_id: id, removed: false }),
  'link-create': id => post('/api/v3/laptops/link', { device_id: id, action: 'create' }),
  'link-revoke': id => post('/api/v3/laptops/link', { device_id: id, action: 'revoke' }),
  'purge-laptop': id => post('/api/v3/laptops/purge', { device_id: id }),
  'purge-account': id => post('/api/v3/accounts/purge', { account_id: id }),
};
async function doAction(btn) {
  if (btn.dataset.act === 'copy-link') {
    const text = document.getElementById('linkText');
    try { await navigator.clipboard.writeText(text.textContent); btn.textContent = 'Copied'; }
    catch (err) { const r = document.createRange(); r.selectNodeContents(text); getSelection().removeAllRanges(); getSelection().addRange(r); btn.textContent = 'Selected'; }
    setTimeout(() => { btn.textContent = 'Copy'; }, 1600);
    return;
  }
  btn.disabled = true;
  try { await ACTIONS[btn.dataset.act](btn.dataset.id); await load(true); }
  catch (ex) { btn.disabled = false; toast("Couldn't do that: " + ex.message, 'bad'); }
}
// ------------------------------------------------------------------ theme
function themeNow() { try { return localStorage.getItem('cum.theme') || 'system'; } catch (e) { return 'system'; } }
function setTheme(t) {
  try { if (t === 'system') localStorage.removeItem('cum.theme'); else localStorage.setItem('cum.theme', t); } catch (e) {}
  if (t === 'system') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.setAttribute('data-theme', t);
  render();                                         // charts read colours from the theme
}
function markTheme() {
  const t = themeNow();
  for (const b of document.querySelectorAll('[data-theme-set]')) b.setAttribute('aria-pressed', String(b.dataset.themeSet === t));
}
document.addEventListener('click', e => { const b = e.target.closest('[data-theme-set]'); if (b) setTheme(b.dataset.themeSet); });
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => { if (themeNow() === 'system') render(); });
async function signOut() {
  try { await fetch('/api/logout', { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin', body: '{}' }); } catch (e) {}
  location.replace('/login');
}
document.getElementById('signOut').addEventListener('click', signOut);
document.addEventListener('click', async e => {
  if (e.target.closest('[data-signout]')) return signOut();
  const os = e.target.closest('[data-os]');
  if (os) { S.osTab = os.dataset.os; return render(); }
  const cp = e.target.closest('[data-copy]');
  if (cp) {
    const code = cp.parentElement.querySelector('code');
    try { await navigator.clipboard.writeText(code.textContent); cp.textContent = 'Copied'; }
    catch (err) { const r = document.createRange(); r.selectNodeContents(code); getSelection().removeAllRanges(); getSelection().addRange(r); cp.textContent = 'Selected'; }
    setTimeout(() => { cp.textContent = 'Copy'; }, 1500);
    return;
  }
  if (e.target.closest('[data-budget-clear]')) {
    try { await post('/api/v3/settings/budget', { weekly: null, five_hour: null }); await load(true); }
    catch (ex) { toast("Couldn't do that: " + ex.message, 'bad'); }
    return;
  }
  const eo = e.target.closest('[data-end-others]');
  if (eo) {
    eo.disabled = true;
    try { const out = await post('/api/v3/admin/sessions/end-others', {}); eo.textContent = 'Signed out ' + out.ended + ' other device' + (out.ended === 1 ? '' : 's'); loadSessions(); }
    catch (ex) { eo.disabled = false; toast("Couldn't do that: " + ex.message, 'bad'); }
  }
});
document.addEventListener('change', e => {
  if (e.target.id === 'mePick') {
    S.me = e.target.value;
    try { localStorage.setItem('cum3.me', S.me); } catch (err) {}
    render();
  }
});
// "+N more laptops" stays open across the 30-second refresh
document.addEventListener('toggle', e => {
  const d = e.target;
  const k = d.dataset && (d.dataset.acct || d.dataset.hg);
  if (k) { if (d.open) S.open.add(k); else S.open.delete(k); }
}, true);
// Laptops search: filter the rows as you type (no re-render, so typing isn't interrupted)
document.addEventListener('input', e => {
  if (e.target.id === 'accSearch') {
    S.accQuery = e.target.value.trim();
    S.pages.accounts = 0;
    const shown = (S.data.accounts || []).filter(a => accShown(a));
    for (const tr of document.querySelectorAll('#accTable tbody tr')) {
      const a = acct(decodeURIComponent(tr.dataset.href.split('/').pop()));
      const i = shown.indexOf(a);
      tr.hidden = !(i >= 0 && onPage('accounts', i, shown.length));
    }
    const none = document.getElementById('accNone');
    if (none) none.hidden = shown.length > 0;
    const pg = document.querySelector('[data-pager="accounts"]');
    if (pg) pg.outerHTML = pager('accounts', shown.length, 'accounts', true);
    return;
  }
  if (e.target.id !== 'lapSearch') return;
  S.lapQuery = e.target.value.trim();
  S.pages.laptops = 0;
  let any = false;
  for (const tr of document.querySelectorAll('#lapTable tbody tr')) {
    const d = dev(decodeURIComponent(tr.dataset.href.split('/').pop()));
    const show = d && lapShown(d, tr.dataset.find || '');
    tr.hidden = !(show && lapOnPage(d)); any = any || show;
  }
  const none = document.getElementById('lapNone');
  if (none) none.hidden = any;
  const pg = document.querySelector('[data-pager="laptops"]');
  if (pg) pg.outerHTML = pager('laptops', lapMatches().length, 'laptops');
});
document.addEventListener('change', async e => {
  const t = e.target;
  if (t.dataset.notesHidden) {
    try { await post('/api/v3/laptops/update', { device_id: t.dataset.notesHidden, notes_hidden: t.checked }); await load(true); }
    catch (ex) { toast("Couldn't save: " + ex.message, 'bad'); load(true); }
    return;
  }
});
document.addEventListener('submit', async e => {
  if (e.target.closest('form[data-form="search"]')) { e.preventDefault(); return; }
  const rf = e.target.closest('form[data-form="reset-set"]');
  if (rf) {
    e.preventDefault();
    const err = rf.querySelector('[data-err]');
    try {
      await post('/api/v3/accounts/update', { account_id: rf.dataset.account, weekly_reset: new Date(rf.elements.at.value).toISOString() });
      err.textContent = ''; await load(true);
    } catch (ex) { err.textContent = ex.message; }
    return;
  }
  const bf = e.target.closest('form[data-form="budget"]');
  if (bf) {
    e.preventDefault();
    const err = bf.querySelector('[data-err]');
    try { await post('/api/v3/settings/budget', { weekly: bf.elements.weekly.value || null, five_hour: bf.elements.five_hour.value || null }); err.textContent = ''; await load(true); }
    catch (ex) { err.textContent = "Couldn't save: " + ex.message; }
    return;
  }
  const pf = e.target.closest('form[data-form="password"]');
  if (pf) {
    e.preventDefault();
    const err = pf.querySelector('[data-err]'), btn = pf.querySelector('button');
    const cur = pf.elements.current.value, nw = pf.elements.new.value;
    if (nw.length < 12) { err.textContent = 'Use at least 12 characters.'; return; }
    if (nw !== pf.elements.again.value) { err.textContent = 'The two new passwords differ.'; return; }
    btn.disabled = true; err.textContent = '';
    try {
      await post('/api/v3/admin/password', { current: cur, new: nw });
      pf.reset(); err.style.color = 'var(--good)'; err.textContent = 'Password changed. Other devices were signed out.'; loadSessions();
    } catch (ex) { err.style.color = ''; err.textContent = "Couldn't change it: " + ex.message; }
    btn.disabled = false;
    return;
  }
  const f = e.target.closest('form[data-form="reading"]');
  if (!f) return;
  e.preventDefault();
  const err = f.querySelector('[data-err]'), btn = f.querySelector('button');
  const v = f.elements.percent.value;
  if (v === '' || isNaN(+v) || +v < 0 || +v > 100) { err.textContent = 'Type the % Claude shows in Settings, Usage (0 to 100).'; return; }
  let resets = f.elements.resets_at ? f.elements.resets_at.value : '';
  if (f.elements.resets_local) {
    if (!f.elements.resets_local.value) { err.textContent = 'Add when it resets (shown next to the % in Claude\'s Settings, Usage).'; return; }
    resets = new Date(f.elements.resets_local.value).toISOString();
  }
  btn.disabled = true; err.textContent = '';
  try {
    await post('/api/v3/readings', { account_id: f.dataset.account, kind: f.dataset.kind, percent: +v, resets_at: resets });
    document.activeElement.blur();
    await load(true);
  } catch (ex) { err.textContent = "Couldn't save: " + ex.message; btn.disabled = false; }
});
addEventListener('popstate', render);
let resizeT;
addEventListener('resize', () => { clearTimeout(resizeT); resizeT = setTimeout(() => { if (!document.activeElement.closest('form')) render(); }, 150); });
load(true);
// live: every 30 seconds while the page is open, and at once when you come back to it
setInterval(() => { if (!document.hidden) load(false); }, 30000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) load(false); });
