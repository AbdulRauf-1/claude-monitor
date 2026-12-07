'use strict';
/* A person's private page (/me/<token>): only their own laptop's numbers.
   Data: GET /api/me/<token>. Readings: POST /api/me/<token>/readings. */

const token = location.pathname.split('/')[2] || '';
const main = document.getElementById('main');
let D = null, error = null, busy = false;

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const cssv = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const r0 = n => Math.round(n);
function pct(n) {
  if (n === null || n === undefined || isNaN(n)) return '—';
  if (n > 0 && n < 0.1) return '<0.1%';
  return (Math.abs(n) < 10 ? Math.round(n * 10) / 10 : Math.round(n)) + '%';
}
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
const until = iso => spanText(new Date(iso) - Date.now());
function ago(iso) {
  if (!iso) return 'never';
  const s = (Date.now() - new Date(iso)) / 1000;
  if (s < 90) return 'just now';
  return spanText(s * 1000) + ' ago';
}
// tokens: 1.2B / 12.4M / 845K
const num = n => n === null || n === undefined ? '—' : n >= 1e9 ? (n / 1e9).toFixed(1) + 'B' : n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? r0(n / 1e3) + 'K' : String(r0(n));
function when(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' }) + ' ' + d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}
function localInput(v) {
  const d = new Date(v), p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
const TIER = t => (D.tiers || {})[t] || t;
const tip = iso => iso ? ` title="${esc(when(iso))}"` : '';

function confidence(w) {
  if (!w || w.status === 'not_measured') return { cls: '', text: 'Not measured yet' };
  if (w.confidence === 'high') return { cls: 'good', text: 'Calculated' };
  if (w.confidence === 'medium') return { cls: 'accent', text: 'Calculated · fair' };
  return { cls: 'warn', text: 'Upper estimate' };
}
function planText(a) {
  if (a.tier) return TIER(a.tier);
  return a.tier_at_least ? `Plan unknown (at least ${TIER(a.tier_at_least)})` : 'Plan unknown';
}

function ring(parts, center, sub, size = 180) {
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

function chart(a) {
  const w = a.weekly, se = a.series || {};
  const mine = se.mine || [], reads = (se.readings || []).filter(r => r.percent !== null);
  if (!se.t || se.t.length < 2 || !w.window_start || (!mine.some(v => v) && !reads.length)) return '';
  const W = Math.max(main.clientWidth - 70, 260), H = 180, P = { l: 40, r: 12, t: 12, b: 26 };
  const pw = W - P.l - P.r, ph = H - P.t - P.b;
  const t0 = new Date(w.window_start).getTime(), t1 = w.resets_at ? new Date(w.resets_at).getTime() : Date.now();
  let ymax = 0;
  for (const v of mine) if (v !== null) ymax = Math.max(ymax, v);
  for (const r of reads) ymax = Math.max(ymax, r.percent);
  if (w.account_now_at_least) ymax = Math.max(ymax, w.account_now_at_least);
  ymax = Math.min(100, Math.max(10, Math.ceil(ymax * 1.25 / 10) * 10));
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
  if (reads.length) {
    const pts = [[t0, 0], ...reads.map(r => [new Date(r.at).getTime(), r.percent])].sort((p, q) => p[0] - q[0]);
    g += `<polyline points="${pts.map(p => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(' ')}" fill="none" stroke="${cssv('--other')}" stroke-width="2.5" stroke-linejoin="round"/>`;
    const last = pts[pts.length - 1], nowV = w.account_now_at_least;
    if (nowV !== null && nowV !== undefined && nowV - last[1] >= 0.3 && !w.over_limit)
      g += `<line x1="${x(last[0]).toFixed(1)}" y1="${y(last[1]).toFixed(1)}" x2="${x(Date.now()).toFixed(1)}" y2="${y(nowV).toFixed(1)}" stroke="${cssv('--other')}" stroke-width="2.5" stroke-dasharray="5 4"/>`;
  }
  const pts = se.t.map((t, i) => [new Date(t).getTime(), mine[i]]).filter(p => p[1] !== null && p[1] !== undefined);
  if (pts.length) g += `<polyline points="${pts.map(p => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(' ')}" fill="none" stroke="${cssv('--accent')}" stroke-width="3" stroke-linejoin="round"/>`;
  return `<h3>This week</h3><svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" role="img" aria-label="This laptop's use of the weekly limit this week">${g}</svg>
    <div class="legend"><span><i class="sw" style="background:${cssv('--accent')}"></i>This laptop</span>${reads.length ? `<span><i class="sw" style="background:${cssv('--other')}"></i>Whole account (from /usage; dashed = at least, since the last reading)</span>` : ''}</div>`;
}

function form(a, kind = 'weekly') {
  if (!D.writes_enabled) return '';
  const w = kind === 'weekly' ? a.weekly : (a.five_hour || {});
  const cur = kind === '5h' ? (D.five_hour || []).find(x => x.current && x.account_id === a.account_id) : null;
  const known = kind === 'weekly' ? (w.window_known ? w.resets_at : null) : (cur && cur.exact ? cur.end : null);
  const guess = kind === '5h' && !known && cur ? cur.end : null;
  return `<form class="inline" data-account="${esc(a.account_id)}" data-kind="${kind}">
    <label>${kind === 'weekly' ? 'Weekly' : '5-hour'} % in <code>/usage</code>
      <input name="percent" type="number" min="0" max="100" step="1" required placeholder="${w.reported !== null && w.reported !== undefined ? r0(w.reported) : '0'}"></label>
    ${known ? `<input type="hidden" name="resets_at" value="${esc(known)}">`
      : `<label>Resets at <input name="resets_local" type="datetime-local" required min="${localInput(Date.now())}" max="${localInput(Date.now() + (kind === 'weekly' ? 7 * 864e5 : 5 * 36e5))}"${guess ? ` value="${localInput(guess)}"` : ''}></label>`}
    <button class="btn primary" type="submit">Update</button>
    <span class="err" data-err></span></form>`;
}

function models(ms) {
  if (!ms || !ms.length) return '';
  const tot = ms.reduce((s, m) => s + m.usd, 0);
  return `<h3>By model (this laptop)</h3><div class="tablewrap"><table><thead><tr><th>Model</th><th class="r">Messages</th><th class="r">Tokens</th><th class="r">% of weekly limit</th><th class="r">Share</th></tr></thead><tbody>${ms.map(m =>
    `<tr><td>${esc(m.model)}</td><td class="r">${m.messages.toLocaleString()}</td><td class="r">${num(m.tokens)}</td><td class="r"><b>${pct(m.percent)}</b></td><td class="r">${tot && m.usd / tot > 0 && m.usd / tot < 0.005 ? '<1' : (tot ? r0(m.usd / tot * 100) : 0)}%</td></tr>`).join('')}</tbody></table></div>`;
}

function hm(iso) { return new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }); }
function fivePct(w) {
  if (!w || w.percent === null || w.percent === undefined) return '<span class="muted">plan unknown</span>';
  return (w.estimate ? '~' : '') + pct(w.percent);
}
function fiveAcct(w) {
  if (!w || w.account_now === null || w.account_now === undefined) return '—';
  return (w.account_exact ? '' : '≥ ') + (w.estimate && w.account_reported === null ? '~' : '') + pct(w.account_now);
}
const fiveSpan = w => ` title="${esc(when(w.start))} – ${esc(hm(w.end))}"`;
function fiveCard() {
  const ws = D.five_hour || [];
  const now = ws.filter(w => w.current), past = ws.filter(w => !w.current).slice(0, 8);
  return `<div class="card"><h2>5-hour limit</h2>
    ${now.length ? now.map(w => `<div class="five-now">
      <div><span class="k">This laptop</span><span class="v">${fivePct(w)}</span><span class="sub">of the 5-hour limit${w.estimate ? ' (estimate)' : ''}</span></div>
      <div><span class="k">Whole account</span><span class="v">${fiveAcct(w)}</span><span class="sub">${esc(w.account)}</span></div>
      <div><span class="k">Resets in</span><span class="v"${fiveSpan(w)}>${esc(until(w.end))}</span><span class="sub">started ${esc(ago(w.start))}</span></div></div>`).join('')
      : '<p class="small">No 5-hour window is open right now: your next message starts one.</p>'}
    ${past.length ? `<h3>Earlier windows</h3><div class="tablewrap"><table><thead><tr><th>Ended</th><th>Account</th><th class="r">This laptop</th><th class="r">Whole account</th></tr></thead><tbody>${past.map(w =>
      `<tr><td${fiveSpan(w)}>${esc(ago(w.end))}</td><td>${esc(w.account)}</td><td class="r"><b>${fivePct(w)}</b></td><td class="r">${fiveAcct(w)}</td></tr>`).join('')}</tbody></table></div>` : ''}
    ${ws.some(w => w.estimate) ? '<p class="small"><b>~ = estimate</b> until a 5-hour % from /usage is typed once (box under each account).</p>' : ''}
    <p class="small">A 5-hour window opens with the first message on the account and resets 5 hours later.</p></div>`;
}

function card(a) {
  const w = a.weekly, h = a.five_hour, c = confidence(w);
  const mine = w.percent, low = w.confidence === 'low';
  const acctNow = w.account_now_at_least ?? w.reported;
  const others = acctNow !== null && acctNow !== undefined && mine !== null ? Math.max(acctNow - mine, 0) : 0;
  const center = mine === null ? '?' : (low ? '≤' : '') + pct(mine);
  let parts = mine === null ? [] : [{ value: mine, color: cssv('--accent'), label: 'This laptop' }, { value: others, color: cssv('--other'), label: 'Others on this account' }];
  const sum = (mine || 0) + others;
  if (sum > 100) parts = parts.map(p => ({ ...p, value: p.value / sum * 100 }));   // past the limit: shares of everything used
  const lines = [];
  if (w.reported !== null && w.reported !== undefined) {
    if (w.over_limit) lines.push(`The account reached its weekly limit${w.limit_hit_at ? ` <span${tip(w.limit_hit_at)}>${esc(ago(w.limit_hit_at))}</span>` : ''}. /usage shows 100%.`);
    else if (acctNow - w.reported >= 0.5) lines.push(`The whole account was at <b>${pct(w.reported)}</b> ${w.reported_source === 'desktop' ? 'in the desktop app' : 'when Claude read it'} ${esc(ago(w.reported_at))} and is at least <b>${pct(acctNow)}</b> now. Left: at most <b>${pct(Math.max(100 - acctNow, 0))}</b>.`);
    else lines.push(`The whole account is at <b>${pct(w.reported)}</b> (${w.reported_source === 'desktop' ? 'read automatically from the desktop app' : "Claude's reading"} ${esc(ago(w.reported_at))}). Left: <b>${pct(Math.max(100 - w.reported, 0))}</b>.`);
    const h = (Date.now() - new Date(w.reported_at)) / 3600e3;
    if (!w.over_limit && ((h > 3 && acctNow - w.reported >= 0.5) || h > 12))
      lines.push(`<span class="stale-line">Claude's reading is ${h < 48 ? r0(h) + ' hours' : r0(h / 24) + ' days'} old - others on this account may have used more since; the figure above counts their monitored use on top.</span>`);
  } else lines.push('No reading from Claude for this account this week yet: the Claude desktop app on a laptop signed in to it reads it by itself.');
  if (w.window_known) lines.push(`<span${tip(w.resets_at)}>Week resets in ${esc(until(w.resets_at))}.</span>`);
  const lead = mine === null ? `This laptop's share can't be worked out yet: the account's plan isn't known.`
    : `This laptop used ${low ? 'at most ' : ''}<b>${pct(mine)}</b> of this week's limit.`;
  return `<div class="card">
    <div class="title-row"><h2>${esc(a.name)}</h2><span class="chip">${esc(planText(a))}</span>${a.signed_in_now ? '<span class="chip accent">signed in now</span>' : ''}<span class="chip ${c.cls}">${esc(c.text)}</span></div>
    <div class="split"><div>${ring(parts, center, 'this laptop')}</div><div>
      <p class="lead">${lead}</p>${lines.map(l => `<p class="small">${l}</p>`).join('')}
      ${w.over_limit && w.beyond_percent > 0.05 ? `<div class="note bad">This laptop used about <b>${pct(w.beyond_percent)}</b> beyond the limit (extra usage).</div>` : ''}
      ${low ? '<div class="note warn">An upper estimate: the real figure may be lower, never higher. It gets exact as more readings come in.</div>' : ''}
      ${(() => { const f = (D.five_hour || []).find(x => x.current && x.account_id === a.account_id);
        return f ? `<p class="small">5-hour limit: this laptop <b>${fivePct(f)}</b> · account ${fiveAcct(f)} · <span${fiveSpan(f)}>resets in ${esc(until(f.end))}</span></p>`
                 : '<p class="small">5-hour limit: no window open right now.</p>'; })()}
    </div></div>
    ${form(a)}${form(a, '5h')}
    ${chart(a)}
    ${models(a.models)}
  </div>`;
}

function render() {
  if (error && !D) {
    main.innerHTML = `<div class="page-head"><h1>Your Claude usage</h1></div><div class="card empty"><b>${esc(error)}</b>${/admin only/.test(error) ? '' : 'Ask the person who sent you this link for a new one.'}</div>`;
    return;
  }
  const st = { reporting: ['good', 'Reporting'], late: ['warn', 'Late'], silent: ['bad', 'Silent'] }[D.status] || ['idle', D.status];
  const upd = D.agent && D.agent.update_available ? `<div class="note info">Agent ${esc(D.release)} is available. In the claude-usage-agent folder: double-click <code>Update.cmd</code> (Windows) or run <code>sh update.sh</code> (Mac/Linux).</div>` : '';
  const old = D.agent && D.agent.needs_reinstall ? '<div class="note warn">This laptop runs an old agent. Reinstall it once (ask for the setup guide).</div>' : '';
  main.innerHTML = `<div class="page-head"><h1>Your Claude usage</h1><span class="row"><span class="chip">${esc(D.label)}</span>
      <span class="sub"><span class="dot ${st[0]}"></span> ${esc(st[1])} · last report ${esc(ago(D.last_seen))}</span></span></div>
    ${error ? `<div class="banner"><span>Couldn't refresh (${esc(error)}).</span><span class="spacer"></span><button class="btn" data-retry>Try again</button></div>` : ''}
    ${upd}${old}
    ${D.accounts.length ? D.accounts.map(card).join('') : '<div class="card empty"><b>No usage this week yet</b>It appears here within 15 minutes of using Claude Code on this laptop.</div>'}
    ${(D.five_hour || []).length ? fiveCard() : ''}
    <p class="small">"This laptop" counts Claude Code on this laptop (desktop app Code tab, terminal, editors). Claude chat - in the desktop app, on claude.ai or a phone - isn't logged on the laptop, so it shows only in the account's total.</p>
    <footer>This is your private link: it shows only this laptop. Don't share it. Updated ${esc(ago(D.generated_at))}.</footer>`;
  document.title = 'Your Claude usage · ' + D.label;
}

async function load(force) {
  if (busy) return;
  const typing = document.activeElement && document.activeElement.closest && document.activeElement.closest('form');
  if (typing && D && !force) return;
  busy = true;
  try {
    const res = await fetch('/api/me/' + encodeURIComponent(token), { cache: 'no-store' });
    if (res.status === 404) {
      const out = await res.json().catch(() => ({}));
      D = null; busy = false;
      error = /admin only/.test(out.error || '') ? 'Usage is visible to your admin only.' : "This link doesn't work any more.";
      return render();
    }
    if (!res.ok) throw new Error('server returned ' + res.status);
    D = await res.json(); error = null;
  } catch (e) { error = e.message; if (!D) { busy = false; return render(); } }
  busy = false;
  render();
}

document.addEventListener('click', e => { if (e.target.closest('[data-retry]')) load(true); });
document.addEventListener('submit', async e => {
  const f = e.target.closest('form');
  if (!f) return;
  e.preventDefault();
  const err = f.querySelector('[data-err]'), btn = f.querySelector('button');
  const v = f.elements.percent.value;
  if (v === '' || isNaN(+v) || +v < 0 || +v > 100) { err.textContent = 'Type the % shown in /usage (0 to 100).'; return; }
  let resets = f.elements.resets_at ? f.elements.resets_at.value : '';
  if (f.elements.resets_local) {
    if (!f.elements.resets_local.value) { err.textContent = 'Add when it resets (shown next to the % in /usage).'; return; }
    resets = new Date(f.elements.resets_local.value).toISOString();
  }
  btn.disabled = true; err.textContent = '';
  try {
    const res = await fetch('/api/me/' + encodeURIComponent(token) + '/readings', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ account_id: f.dataset.account, kind: f.dataset.kind || 'weekly', percent: +v, resets_at: resets }) });
    const out = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(out.error || 'server returned ' + res.status);
    document.activeElement.blur();
    await load(true);
  } catch (ex) { err.textContent = "Couldn't save: " + ex.message; btn.disabled = false; }
});
load(true);
setInterval(() => { if (!document.hidden) load(false); }, 30000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) load(false); });
