// Renders every page of the app (and the private page) from a state file,
// with a minimal stand-in for the browser, and checks the HTML.
//
//   node tests/render_pages.js <state.json> [<me.json>] [--expect-stale] [--history=<history.json>]
//
// Fails (exit 1) on an exception, on "undefined"/"NaN"/"[object" in any page,
// or on a missing key message. Used by tests/qa_pages.py.
'use strict';
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const [stateFile, meFile] = process.argv.slice(2).filter(a => !a.startsWith('--'));
const expectStale = process.argv.includes('--expect-stale');
const histArg = process.argv.find(a => a.startsWith('--history='));
const hist = histArg ? JSON.parse(fs.readFileSync(histArg.slice(10), 'utf8')) : null;
const state = JSON.parse(fs.readFileSync(stateFile, 'utf8'));
let fails = 0, checks = 0;
const ok = (cond, msg) => { checks++; if (!cond) { fails++; console.log('FAIL  ' + msg); } };

function sandbox(pathname) {
  const el = () => ({ innerHTML: '', textContent: '', hidden: false, style: {}, focus() {}, setAttribute() {}, removeAttribute() {},
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, clientWidth: 900, closest: () => null,
    classList: { toggle() {}, add() {}, remove() {} } });
  const nodes = {};
  const doc = { getElementById: id => nodes[id] || (nodes[id] = el()), querySelector: () => el(), querySelectorAll: () => [],
    addEventListener() {}, documentElement: { setAttribute() {}, removeAttribute() {}, scrollWidth: 900 }, hidden: false,
    activeElement: null, title: '' };
  const ctx = { document: doc, window: {}, console, Date, Math, JSON, Intl, Number, String, Object, Array, isNaN, encodeURIComponent,
    decodeURIComponent, URLSearchParams, Promise, setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0,
    location: { pathname, origin: 'https://monitor.example.com', search: '', replace() {} }, history: { pushState() {} },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} }, navigator: { platform: 'Win32', userAgent: 'Windows', clipboard: {} },
    matchMedia: () => ({ matches: false, addEventListener() {} }), addEventListener() {}, getComputedStyle: () => ({ getPropertyValue: () => '#888' }),
    fetch: () => new Promise(() => {}), getSelection: () => ({ removeAllRanges() {}, addRange() {} }), alert() {}, confirm: () => true,
    innerWidth: 900 };
  ctx.window = ctx;
  vm.createContext(ctx);
  return ctx;
}

function bad(html) {
  const m = html.match(/undefined|NaN|\[object |>null<| null%/);
  return m ? m[0] : null;
}
// What a person reads: no tags, no attributes (hover text), no SVG tooltips.
function visible(html) {
  return html.replace(/<title>[\s\S]*?<\/title>/g, ' ').replace(/<span class="usd">[^<]*<\/span>/g, ' $API ')
    .replace(/<[^>]+>/g, ' ').replace(/&amp;/g, '&').replace(/\s+/g, ' ');
}
const MONTH = /\b(Jan(uary)?|Feb(ruary)?|Mar(ch)?|Apr(il)?|May|June?|July?|Aug(ust)?|Sept?(ember)?|Oct(ober)?|Nov(ember)?|Dec(ember)?)\.? \d{1,2}\b|\b\d{1,2} (Jan(uary)?|Feb(ruary)?|Mar(ch)?|Apr(il)?|May|June?|July?|Aug(ust)?|Sept?(ember)?|Oct(ober)?|Nov(ember)?|Dec(ember)?)\b/;
// display rules E1-E3: % not $, tokens as M/K, time left not clock times or dates
function displayRules(name, html, opts = {}) {
  // the account's Not tracked card shows when things happened: clock times are its point (2026-11-10)
  if (!opts.clockOk) html = html.replace(/<section class="card (nt|five)-sec">[\s\S]*?<\/section>/g, '');
  const v = visible(html);
  const money = v.replace(/\$API/g, '').match(/\$\s?\d/);
  ok(!money, name + ': no $ outside "API-equivalent" columns' + (money ? ' (' + money[0] + ')' : ''));
  const big = v.match(/\b\d{1,3}(,\d{3}){2,}\b|\b\d{7,}\b/);
  ok(!big, name + ': tokens and big numbers as M/K' + (big ? ' (' + big[0] + ')' : ''));
  if (!opts.clockOk) {
    const clock = v.match(/\b\d{1,2}:\d{2}\b/) || v.match(MONTH);
    ok(!clock, name + ': time left / ago, not clock times or dates' + (clock ? ' (' + clock[0] + ')' : ''));
  }
}

// ---- the admin app
const app = fs.readFileSync(path.join(__dirname, '..', 'server', 'app', 'app.js'), 'utf8');
const ctx = sandbox('/');
vm.runInContext(app, ctx);
vm.runInContext('S.data = __state; S.me = ""', Object.assign(ctx, { __state: state }));
const pages = [['Overview', 'pageOverview()'], ['My usage (default laptop)', 'pageMyUsage()'], ['Accounts', 'pageAccounts()'],
  ['Laptops', 'pageLaptops()'], ['Setup', 'pageSetup()'], ['Account (admin)', 'pageAdmin()'], ['Health', 'pageHealth()'],
  ['Not tracked', 'pageNotTracked()']];
for (const a of state.accounts) pages.push(['Account ' + a.name, `pageAccount(${JSON.stringify(encodeURIComponent(a.account_id))})`]);
for (const d of state.devices) {
  pages.push(['Laptop ' + d.label, `pageLaptop(${JSON.stringify(encodeURIComponent(d.device_id))})`]);
  pages.push(['My usage ' + d.label, `(S.me = ${JSON.stringify(d.device_id)}, pageMyUsage())`]);
}
pages.push(['Unknown account', 'pageAccount("nobody")'], ['Unknown laptop', 'pageLaptop("nobody")']);
const html = {};
for (const [name, expr] of pages) {
  try {
    const h = vm.runInContext(expr, ctx);
    html[name] = h;
    ok(typeof h === 'string' && h.length > 50, name + ': renders');
    const b = bad(h);
    ok(!b, name + ': no "' + b + '" in the page');
    // the plan limits (Setup) are the one place besides "API-equiv." columns that shows $
    displayRules(name, (name === 'Setup' ? h.replace(/<h2>Plan limits<\/h2>[\s\S]*?(<\/form>|API-equivalent usage each plan allows)/, '') : h)
, { clockOk: name === 'Account (admin)' || name === 'Not tracked' });
  } catch (e) {
    ok(false, name + ': throws ' + e.message);
  }
}
// key messages
for (const a of state.accounts) {
  const w = a.weekly, h = html['Account ' + a.name] || '';
  const stale = vm.runInContext(`stale(S.data.accounts.find(x => x.account_id === ${JSON.stringify(a.account_id)}).weekly)`, ctx);
  if (stale !== null) {
    ok(h.includes('Estimated, updated with every message.') && h.includes('old;'), a.name + ': an estimated figure says so');
    ok(!/Type the %|type today/i.test(visible(h)), a.name + ': nobody is asked to type a %');
    ok(h.includes('≈ ') || h.includes('Left'), a.name + ': "left" shown');
  }
  // the account's figure is its exact reading whenever there is one (never a prediction)
  if (w.reported !== null && w.reported !== undefined && !w.over_limit) {
    const fig = vm.runInContext(`acctFigure(S.data.accounts.find(x => x.account_id === ${JSON.stringify(a.account_id)}).weekly)`, ctx);
    // the figure is where the account is now; the exact reading is named next to it
    const behind = vm.runInContext(`grown(S.data.accounts.find(x => x.account_id === ${JSON.stringify(a.account_id)}).weekly)`, ctx) !== null || w.near_limit;
    ok(behind ? (fig.text.startsWith('≈ ') && fig.value >= w.reported && fig.note.includes('exact ' + vm.runInContext(`pct(${w.reported})`, ctx)))
              : (fig.exact && fig.value === w.reported), a.name + ': the figure is the account now, the exact reading named with it');
  }
  // a laptop is active on one account at a time: on the others it says where it is
  for (const d of (w.devices || [])) {
    const D = (state.devices || []).find(x => x.device_id === d.device_id);
    if (!D || !D.account_now || D.account_now === a.account_id) continue;
    const other = state.accounts.find(x => x.account_id === D.account_now);
    if (!other) continue;
    const name = vm.runInContext(`esc(${JSON.stringify(other.name)})`, ctx);
    ok(h.includes('On ' + name + ' now'), a.name + ': ' + (D.display_name || D.label) + ' shows it is on ' + other.name + ' now, not "Reporting" here');
  }
  const g = vm.runInContext(`grown(S.data.accounts.find(x => x.account_id === ${JSON.stringify(a.account_id)}).weekly)`, ctx);
  if (g !== null) ok(/Left<\/div><div class="v num">≈ /.test(h), a.name + ': "left" is an estimate when the reading is behind');
  if (w.reported !== null && w.account_now_at_least - w.reported >= 0.3 && !w.over_limit && w.window_known)
    ok(h.includes('stroke-dasharray="5 4"'), a.name + ': chart continues (dashed) to "at least now"');
}
// E5: a laptop never shows more than its own account (weekly and 5-hour)
for (const a of state.accounts) {
  const w = a.weekly, acc = w.account_now_at_least;
  if (acc !== null && acc !== undefined)
    for (const d of w.devices || []) if (d.percent !== null) ok(d.percent <= acc + 0.05, `${a.name}: ${d.device_id} ${d.percent.toFixed(1)}% <= account ${acc.toFixed(1)}% (weekly)`);
  const f = a.five_now;
  // 2026-10-30 (claude-lime 140%): an estimate never passes 100% without a reading at 100
  // 2026-10-30 (the admin): a limit reached is 100%, never more - weekly, 5-hour, account and laptops
  if (f && f.account_now !== null && f.account_now !== undefined)
    ok(f.account_now <= 100.05, `${a.name}: 5-hour figure ${f.account_now.toFixed(1)}% is at most 100%`);
  if (f && (f.reported || 0) >= 99.5) {
    ok(Math.abs(f.account_now - 100) < 0.05, `${a.name}: a 5-hour reading at 100% shows 100%`);
    ok(vm.runInContext(`fiveAcct(${JSON.stringify(f)})`, ctx) === '100% · limit reached', `${a.name}: ...and says the limit is reached, never 99%`);
  }
  if (w.over_limit) ok(vm.runInContext(`acctFigure(${JSON.stringify(w)}).text`, ctx) === '100%', `${a.name}: a weekly limit reached shows 100%, never 99%`);
  if (acc !== null && acc !== undefined) ok(acc <= 100.05, `${a.name}: weekly figure ${acc.toFixed(1)}% is at most 100%`);
  if (w.over_limit && acc !== null && acc !== undefined) ok(Math.abs(acc - 100) < 0.05, `${a.name}: a weekly limit reached shows 100%`);
  for (const d of w.devices || []) if (d.percent !== null) ok(d.percent <= 100.05, `${a.name}: ${d.device_id} weekly ${d.percent.toFixed(1)}% is at most 100%`);
  if (f && f.account_now !== null)
    for (const [did, p] of Object.entries(f.devices || {})) if (p !== null) ok(p <= f.account_now + 0.05, `${a.name}: ${did} ${p.toFixed(1)}% <= account ${f.account_now.toFixed(1)}% (5-hour)`);
}
ok(!(html['Overview'] || '').includes('class="card health') && (!state.health || (html['Overview'] || '').includes('data-bell')),
   'Overview: the Health notes are in the bell (2026-11-15), not a card');
// Overview (2026-10-28): one card per account in use, each with its laptops
{
  const ov = html['Overview'] || '';
  const used = vm.runInContext(`(S.data.accounts || []).filter(a => acctFigure(a.weekly).value !== null || (a.weekly.devices || []).length
    || (S.data.devices || []).some(d => d.account_now === a.account_id))`, ctx);
  ok((ov.match(/<article class="acard"/g) || []).length === used.length, `Overview: a card for each of the ${used.length} accounts in use`);
  for (const a of used) {
    const card = vm.runInContext(`acctCard(S.data.accounts.find(x => x.account_id === ${JSON.stringify(a.account_id)}), S.data.devices || [])`, ctx);
    const n = (a.weekly.devices || []).length + (state.devices || []).filter(d => d.account_now === a.account_id && !(a.weekly.devices || []).some(x => x.device_id === d.device_id)).length;
    ok((card.match(/<li>/g) || []).length === n, `${a.name}: its card lists all ${n} of its laptops`);
    if (n > 4) ok(card.includes(`+${n - 4} more laptop`), `${a.name}: the 4 biggest shown, "+${n - 4} more" opens the rest`);
  }
  const t = vm.runInContext(`(S.ovView = 'table', pageOverview())`, ctx);
  vm.runInContext(`S.ovView = 'cards'`, ctx);
  ok(t.includes('class="matrix"') && !bad(t), 'Overview: the table view still shows laptops x accounts');
  const lp = html['Laptops'] || '';
  ok(lp.includes(`data-lap-filter="all" aria-pressed="true">All <span class="n">${(state.devices || []).length}</span>`), 'Laptops: the filter counts every laptop');
  ok(lp.includes('id="lapSearch"') && (lp.match(/data-find="/g) || []).length === (state.devices || []).length, 'Laptops: every laptop can be found by the search');
}
// 2026-11-02 redesign: summary tiles, charts, pages of a list, grouped Health notes, Claude's plan names
{
  const ov = html['Overview'] || '', hp = html['Health'] || '', su = html['Setup'] || '';
  const used = vm.runInContext(`(S.data.accounts || []).filter(a => acctFigure(a.weekly).value !== null || (a.weekly.devices || []).length
    || (S.data.devices || []).some(d => d.account_now === a.account_id)).length`, ctx);
  if (used) {
    ok(ov.includes('class="tiles"') && ov.includes('Week used, by account'), 'Overview: summary tiles and the week-used chart');
    // 2026-11-05: as many cards as fill two rows of the screen, then "Show more" (no pages)
    const step = vm.runInContext('ovStep()', ctx);
    const shownCards = (ov.match(/<article class="acard"[^>]*>/g) || []).filter(t => !t.includes(' hidden')).length;
    ok(shownCards === Math.min(used, step), `Overview: ${Math.min(used, step)} account cards at first (of ${used}; two rows of this screen)`);
    ok(used > step ? ov.includes('data-ov-more') : !ov.includes('data-ov-more'), 'Overview: "Show more" only when there are more accounts than fit');
    ok(!ov.includes('data-page="ov:'), 'Overview: no pages of account cards');
    if (used > step) ok(ov.includes(`Showing <b>${step}</b> of ${used} accounts · ${used - step} remaining`) && ov.includes(`Show ${Math.min(step, used - step)} more`),
       'Overview: how many are shown and how many remain');
    for (const [width, n] of [[900, 4], [1280, 6], [1700, 8], [2600, 14]]) {
      vm.runInContext(`main.clientWidth = ${width}`, ctx);
      ok(vm.runInContext('ovStep()', ctx) === n, `Overview: ${n} cards at first on a ${width} px wide page`);
    }
    vm.runInContext('main.clientWidth = 900', ctx);
    if (used > step) {
      vm.runInContext('S.ovMore = 9', ctx);
      const all = vm.runInContext('pageOverview()', ctx);
      ok((all.match(/<article class="acard"[^>]*>/g) || []).filter(t => !t.includes(' hidden')).length === used && all.includes('data-ov-less'),
         'Overview: "Show more" up to every account, then "Show fewer"');
      vm.runInContext('S.ovMore = 0', ctx);
    }
  }
  ok(hp.includes('class="card hstatus') && hp.includes('data-health-topic="laptops"'), 'Health: status line and topic filters');
  const items = (state.health || {}).items || [];
  const groups = {};
  for (const x of items) if (x.level === 'info' && x.group) groups[x.group] = (groups[x.group] || 0) + 1;
  for (const [g, n] of Object.entries(groups)) if (n > 1)
    ok(hp.includes(`data-hg="${vm.runInContext(`esc(${JSON.stringify('hg:' + g)})`, ctx)}"`), `Health: the ${n} notes "${g}" are one row`);
  ok(su.includes('<h2>Plan limits</h2>') && su.includes('<b>Ultra</b>') && su.includes('<b>Max</b>') && su.includes('class="steps3"'), 'Setup: steps and the Pro / Max / Ultra limits');
  // (an old agent release's notes, shown on Setup, may still say "Max 20x": that is history)
  const notes = state.release && state.release.notes ? vm.runInContext(`esc(${JSON.stringify(state.release.notes)})`, ctx) : null;
  for (const [name, h] of Object.entries(html))
  { const m = /.{0,60}(Max 20x|Max 5x).{0,30}/.exec(visible(notes ? h.split(notes).join('') : h));
    ok(!m, name + ": plans use Claude's names (Pro, Max, Ultra)" + (m ? ' (' + m[0] + ')' : '')); }
}
// the public edition: one admin, no organizations; Setup shows how to install the agent package
{
  vm.runInContext('S.data = Object.assign({}, __state, { writes_enabled: true })', Object.assign(ctx, { __state: state }));
  const su = vm.runInContext('pageSetup()', ctx), ad = vm.runInContext('pageAdmin()', ctx);
  ok(su.includes('install-windows.ps1') && su.includes('install-mac-linux.sh') && su.includes('release.py --build-only')
     && !su.includes('ClaudeUsageSetup') && !su.includes('setup/download') && su.includes('data-form="budget"'),
     'Setup: how to build and install the agent package; the plan budget form');
  ok(ad.includes('Admin - sees and changes every laptop and account.') && !ad.includes('/org'), 'Account: one admin, no Organization link');
  const all = Object.values(html).join('\n') + su + ad;
  ok(!/Organization|View as|data-view-as|data-org-|data-person-|data-group-/.test(all), 'no page offers organizations, people, groups or View as');
  ok(vm.runInContext("typeof pageOrg === 'undefined' && typeof viewAs === 'undefined' && typeof setOrg === 'undefined'", ctx),
     'the Organization page, View as and the organization picker are gone from the app');
  const aid = (state.accounts[0] || {}).account_id, did = (state.devices[0] || {}).device_id;
  const lp = did ? vm.runInContext(`pageLaptop(${JSON.stringify(encodeURIComponent(did))})`, ctx) : 'Remove this laptop';
  const acc = aid ? vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(aid))})`, ctx) : 'data-rename-account';
  ok(lp.includes('Remove this laptop') && acc.includes('data-rename-account') && !acc.includes('data-move-account'), 'the admin changes laptops and accounts');
  vm.runInContext('S.data = Object.assign({}, __state, { writes_enabled: false })', Object.assign(ctx, { __state: state }));
  const ro = aid ? vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(aid))})`, ctx) : '';
  ok(!ro.includes('data-rename-account') && !ro.includes('Remove this account'), 'with edits switched off on the server, nothing can be changed');
  vm.runInContext('S.data = __state', ctx);
}
// 2026-11-20 (security review): markup in what a laptop sends is only ever text
{
  const evil = '<img src=x onerror=alert(1)>';
  if ((state.devices || []).length) {
    vm.runInContext(`S.data = JSON.parse(JSON.stringify(__state)); S.pages = {};
      (() => { const d = S.data.devices[0];
        d.label = ${JSON.stringify(evil)}; d.platform = ${JSON.stringify(evil)}; d.status = ${JSON.stringify(evil)};
        d.desktop = { app: true, file: true, changed: new Date().toISOString(), per_day: [${JSON.stringify(evil)}, 3, 'x'], code_version: ${JSON.stringify(evil)}, where: ${JSON.stringify(evil)} };
        d.agent = Object.assign({}, d.agent, { version: ${JSON.stringify(evil)}, os: ${JSON.stringify(evil)}, error: ${JSON.stringify(evil)} });
        (d.models || []).forEach(m => { m.model = '__proto__'; });
        if (S.data.health && S.data.health.items[0]) { S.data.health.items[0].href = 'javascript:alert(1)'; S.data.health.items[0].level = ${JSON.stringify(evil)}; S.data.health.items[0].text = ${JSON.stringify(evil)}; }
        if (S.data.accounts[0]) S.data.accounts[0].name = ${JSON.stringify(evil)};
      })()`, Object.assign(ctx, { __state: state }));
    const did = vm.runInContext('S.data.devices[0].device_id', ctx);
    const pagesX = [vm.runInContext(`pageLaptop(${JSON.stringify(encodeURIComponent(did))})`, ctx), vm.runInContext('pageLaptops()', ctx),
      vm.runInContext('pageOverview()', ctx), vm.runInContext('pageAccounts()', ctx), vm.runInContext('pageHealth()', ctx),
      vm.runInContext('pageMyUsage()', ctx), vm.runInContext('pageSetup()', ctx), vm.runInContext("(S.bellOpen = true, S.bellTab = 'all', head('x'))", ctx)].join('\n');
    ok(!pagesX.includes('<img src=x'), "markup in a laptop's name, platform, status, desktop record, agent info, a note or an account name shows as text");
    ok(!/href="javascript:/i.test(pagesX), 'a note never links to javascript:');
    ok(/entries per day 0 \/ 3 \/ 0/.test(pagesX), "a laptop's entries-per-day list is shown as numbers only");
    ok(vm.runInContext('({}).messages === undefined && ({}).tokens === undefined', ctx), 'a model named __proto__ leaves Object.prototype alone');
    vm.runInContext('S.data = __state; S.bellOpen = false; S.bellTab = "unread"', ctx);
  }
  ok(vm.runInContext("localHref('/laptops/a%2Fb') === '/laptops/a%2Fb' && localHref('//evil.example') === '' && localHref('/\\\\evil') === '' && localHref('javascript:x') === '' && localHref(null) === ''", ctx),
     'links in notes stay on this site');
}
// 2026-11-15: the bell (read / hide / open), the Overview without its box
{
  vm.runInContext(`S.data = JSON.parse(JSON.stringify(__state)); S.pages = {}; S.data.writes_enabled = true; S.data.notices = {};
    S.data.me = Object.assign({}, S.data.me || {}, { role: 'owner' }); S.bellOpen = false; S.bellTab = 'unread'`, Object.assign(ctx, { __state: state }));
  const items = ((state.health || {}).items || []);
  const serious = items.filter(x => x.level !== 'info');
  ok(items.every(x => x.key), 'every Health note has a key (the bell marks it)');
  const h0 = vm.runInContext("head('Overview')", ctx);
  ok(h0.includes('data-bell') && h0.includes('aria-label="Notifications'), 'the bell is in every page head');
  ok(serious.length ? h0.includes(`class="bell-n${serious.some(x => x.level === 'bad') ? ' bad' : ''}">${serious.length > 99 ? '99+' : serious.length}<`) : !h0.includes('bell-n'),
     `the bell counts the unread Problem / Check notes (${serious.length})`);
  ok(!(html['Overview'] || '').includes('Needs attention'), 'the Overview has no "Needs attention" box any more (the bell has it)');
  vm.runInContext('S.bellOpen = true', ctx);
  const p1 = vm.runInContext("head('Overview')", ctx);
  ok(p1.includes('class="bell-panel"') && p1.includes('data-bell-tab="hidden"') && p1.includes('All checks on Health'), 'the open bell: tabs and a link to Health');
  if (serious.length) {
    ok(p1.includes('Mark all read') && p1.includes(`data-bell-act="read" data-key="${serious[0].key}"`) && p1.includes(`data-bell-act="hide" data-key="${serious[0].key}"`),
       'each unread note: Mark read and Hide; Mark all read');
    if (serious[0].href) ok(p1.includes(`data-bell-open="${serious[0].key}"`), 'a note with a page has Open');
    vm.runInContext(`S.data.notices = { [${JSON.stringify(serious[0].key)}]: 'read' }`, ctx);
    const p2 = vm.runInContext("head('Overview')", ctx);
    ok(serious.length === 1 ? !p2.includes('bell-n') : p2.includes(`>${Math.min(serious.length - 1, 99) === 99 ? '99+' : serious.length - 1}<`), 'a note marked read leaves the count');
    vm.runInContext(`S.data.notices = { [${JSON.stringify(serious[0].key)}]: 'hidden' }; S.bellTab = 'hidden'`, ctx);
    const p3 = vm.runInContext("head('Overview')", ctx);
    ok(p3.includes(`data-bell-act="show" data-key="${serious[0].key}"`), 'a hidden note is under Hidden, with Show again');
    vm.runInContext("S.bellTab = 'all'", ctx);
    ok(!vm.runInContext("head('Overview')", ctx).includes(`data-bell-act="show" data-key="${serious[0].key}"`), 'a hidden note is not under All');
  }
  ok(!bad(p1), 'the open bell renders cleanly');
  vm.runInContext('S.data.health = null; S.bellOpen = false', ctx);
  ok(!vm.runInContext("head('Overview')", ctx).includes('data-bell'), 'no bell for someone who may not see Health');
  vm.runInContext('S.data = __state; S.bellOpen = false', ctx);
}
// 2026-11-03: a reset seen only loosely shows its range; Accounts search; My usage; Health checks
{
  for (const a of state.accounts) {
    if (!a.weekly.resets_range || !a.weekly.window_known) continue;
    const card = vm.runInContext(`acctCard(S.data.accounts.find(x => x.account_id === ${JSON.stringify(a.account_id)}), S.data.devices || [])`, ctx);
    ok(/Resets in <b>[^<]*–[^<]*<\/b>|Resetting <b>now/.test(card), `${a.name}: its reset, not seen to the hour, shows as a range`);
  }
  const ac = html['Accounts'] || '';
  ok(ac.includes('id="accSearch"') && ac.includes('data-acc-plan="max20"') && (ac.match(/data-find="/g) || []).length === state.accounts.length,
     'Accounts: search, plan filters, every account searchable');
  const my = html['My usage (default laptop)'] || '';
  if ((state.devices || []).length) ok(my.includes('class="mytiles"') && my.includes('Your part of the week'), 'My usage: greeting and its four figures');
  ok((html['Health'] || '').includes('class="hchecks"') && (html['Health'] || '').includes('Weekly resets'), 'Health: status line and one card per check');
}
// 2026-11-05: day-by-day bars under every week chart
{
  const dayVals = h => [...h.matchAll(/<div class="d" title="[^"]*: ([0-9.<]+)% of the week"/g)].map(m => parseFloat(m[1].replace('<', '')));
  for (const a of state.accounts) {
    const se = a.series;
    const used = se && se.t && se.t.length > 1 && Object.values(se.devices || {}).some(v => (v || []).some(x => x));
    const h = html['Account ' + a.name] || '';
    if (!used) {
      // no laptop used it this week: bars only for what Claude's own readings show ("not tracked")
      if (!(se && (se.readings || []).length)) ok(!h.includes('class="daybars"'), `${a.name}: no day bars without usage this week`);
      else if (h.includes('class="daybars"')) ok(!/title="(?!Not tracked)[^"]*: [0-9.<]+% of the week"><\/span>/.test(h.split('class="daybars"')[1].split('class="legend"')[0]),
        `${a.name}: no laptop used it this week, so its bars are only "not tracked"`);
      continue;
    }
    ok(h.includes('class="daybars"') && h.includes('Day by day'), `${a.name}: its week chart has day-by-day bars`);
    const vals = dayVals(h);
    ok(vals.length >= 1 && vals.length <= 8, `${a.name}: one bar per day of its week (${vals.length})`);
    ok(vals.every(v => v >= 0 && v <= 100.05), `${a.name}: every day's bar is between 0 and 100% of the week`);
    // the laptops' parts add up to what the laptops used this week (each bar rounded)
    const tracked = Object.values(se.devices).reduce((t, v) => t + Math.max(0, ...(v || []).filter(x => x !== null)), 0);
    const parts = [...h.split('class="daybars"')[1].split('class="legend"')[0].matchAll(/title="(?!Not tracked)[^"]*: ([0-9.<]+)% of the week"><\/span>/g)]
      .reduce((t, m) => t + parseFloat(m[1].replace('<', '')), 0);
    ok(Math.abs(parts - tracked) <= 0.6 * vals.length + 0.05 * tracked, `${a.name}: the laptops' day parts add up to their week (${parts.toFixed(1)} vs ${tracked.toFixed(1)})`);
  }
  for (const d of state.devices) {
    const my = html['My usage ' + d.label] || '', acc = state.accounts.find(x => x.account_id === d.account_now);
    if (acc && (html['Account ' + acc.name] || '').includes('class="daybars"')) ok(my.includes('class="daybars"'), `My usage ${d.label}: day bars under its account's week`);
    if ((d.hourly || []).length) ok((html['Laptop ' + d.label] || '').includes('Last 7 days'), `Laptop ${d.label}: its last 7 days by day`);
  }
  vm.runInContext('S.data = __state', ctx);
}
// 2026-11-05: the History page (this week / last 4 weeks / 30 days, by account / by person) and the loader
{
  vm.runInContext('S.data = __state; S.hist.data = null; S.hist.loading = true', Object.assign(ctx, { __state: state }));
  const ld = vm.runInContext('pageHistory()', ctx);
  ok(ld.includes('class="loader"') && ld.includes('class="lbars"') && ld.includes('role="status"'), 'History: a centered loader while it loads');
  ok(vm.runInContext('loader()', ctx).includes('Loading usage'), 'the loader says what it is loading');
  if (hist) {
    vm.runInContext('S.hist = { data: __h, key: histKey(), at: Date.now(), loading: false, error: null }; S.pages = {}; S.hAcct = ""; S.hPerson = ""; S.hq = ""',
      Object.assign(ctx, { __h: hist }));
    // the numbers themselves: no laptop above its account in any week, every week cut 7 days apart
    for (const a of hist.accounts) {
      ok(a.weeks.length === hist.weeks || a.weeks.length === 0, `${a.name}: ${hist.weeks} weeks of history`);
      ok(a.days.length === hist.days, `${a.name}: ${hist.days} days of history`);
      for (const w of a.weeks) {
        for (const d of w.devices) if (d.percent !== null && w.account !== null)
          ok(d.percent <= w.account + 0.05, `${a.name} week of ${w.start}: ${hName(d.device_id)} ${d.percent}% <= account ${w.account}%`);
        if (w.account !== null) ok(w.account <= 100.05, `${a.name} week of ${w.start}: at most 100%`);
      }
      for (let i = 1; i < a.weeks.length - 1; i++)
        ok(Math.abs(new Date(a.weeks[i].start) - new Date(a.weeks[i - 1].end)) < 1000 && new Date(a.weeks[i].end) - new Date(a.weeks[i].start) === 7 * 864e5,
           `${a.name}: past weeks are 7 days, one after the other`);
    }
    function hName(id) { return vm.runInContext(`hName(${JSON.stringify(id)})`, ctx); }
    const n = vm.runInContext('hShown(S.hist.data).length', ctx);
    for (const [p] of [['week'], ['weeks'], ['days']]) for (const v of ['account', 'person']) {
      vm.runInContext(`S.hp = '${p}'; S.hv = '${v}'; S.pages = {}`, ctx);
      const name = `History (${p}, by ${v})`;
      let h = '';
      try { h = vm.runInContext('pageHistory()', ctx); } catch (e) { ok(false, name + ': throws ' + e.message); continue; }
      ok(h.length > 200 && !bad(h), name + ': renders' + (bad(h) ? ' (' + bad(h) + ')' : ''));
      displayRules(name, h, { clockOk: true });
      ok(h.includes('id="hAcct"') && h.includes('id="hPerson"') && h.includes('id="hSearch"') && h.includes('data-hp="week"') && h.includes('data-hv="person"'),
         name + ': period, view, account and person filters, search');
      const cards = (h.match(/class="card hcard"/g) || []).length;
      ok(cards <= 6, name + ': at most 6 cards a page (' + cards + ')');
      if (v === 'account') {
        const shown = vm.runInContext('hShown(S.hist.data).length', ctx);
        ok(cards === Math.min(shown, 6), name + `: one card per account used (${cards} of ${shown})`);
        if (shown > 6) ok(h.includes('data-page="hist:1"'), name + ': pages when more than 6 accounts');
        if (p === 'weeks' && cards) ok((h.split('class="card hcard"')[1].match(/<div class="d" /g) || []).length === hist.weeks, name + ': one bar per week');
        if (p === 'days' && cards) ok((h.split('class="card hcard"')[1].match(/<div class="d" /g) || []).length === hist.days && h.includes('daybars hist-bars dense'), name + ': one bar per day, 30 days');
        if (p === 'weeks' && cards) ok(h.includes('Whole account'), name + ": the whole account's figure per week");
      }
    }
    // filters: one account; one person
    const a0 = vm.runInContext('(hShown(S.hist.data)[0] || {}).account_id || ""', ctx);
    if (a0) {
      vm.runInContext(`S.hp = 'weeks'; S.hv = 'account'; S.hAcct = ${JSON.stringify(a0)}`, ctx);
      const one = vm.runInContext('pageHistory()', ctx);
      ok((one.match(/class="card hcard"/g) || []).length === 1 && one.includes(`data-hist-account="${a0}"`), 'History: the account filter shows that account only');
      vm.runInContext('S.hAcct = ""', ctx);
      const p0 = vm.runInContext('hPeople(hShown(S.hist.data)[0])[0] || ""', ctx);
      if (p0) {
        vm.runInContext(`S.hv = 'person'; S.hPerson = ${JSON.stringify(p0)}`, ctx);
        const pp = vm.runInContext('pageHistory()', ctx);
        ok((pp.match(/class="card hcard"/g) || []).length === 1 && pp.includes(`data-hist-person="${p0}"`), 'History: the person filter shows that person only');
      }
      vm.runInContext('S.hPerson = ""; S.hq = "zzz-nobody"', ctx);
      ok(vm.runInContext('pageHistory()', ctx).includes('Try another period or clear the filters'), 'History: a search that finds nothing says so');
    }
    vm.runInContext('S.hq = ""; S.hist.data = Object.assign({}, S.hist.data, { limited: true }); S.hp = "weeks"; S.hv = "account"', ctx);
    ok(n === 0 || vm.runInContext('pageHistory()', ctx).includes('Everyone else'), 'History (a user with only its laptops): the rest is "everyone else"');
    vm.runInContext('S.hist.data = __h', ctx);
  }
  vm.runInContext('S.data = __state', ctx);
}
// 2026-11-05: class names stay one thing each (the History chart once took "hbars" and squeezed the Overview list)
{
  const css = fs.readFileSync(path.join(__dirname, '..', 'server', 'app', 'app.css'), 'utf8');
  const hb = [...css.matchAll(/(^|\n)\.hbars\s*\{([^}]*)\}/g)].map(m => m[2]);
  ok(hb.length === 1 && !/height/.test(hb[0]), 'the Overview\'s week-used list (.hbars) has one rule and no fixed height');
}
// 2026-11-13: the weekly Fable limit - shown while an account uses Fable, hidden for whoever may not see it
{
  vm.runInContext(`S.data = JSON.parse(JSON.stringify(__state)); S.pages = {}; S.data.writes_enabled = true;
    S.data.me = Object.assign({}, S.data.me || {}, { role: 'owner', fable: true })`, Object.assign(ctx, { __state: state }));
  const accts = state.accounts || [];
  if (accts.length) {
    const nothing = vm.runInContext('pageAccounts()', ctx);
    ok(!accts.some(a => a.fable) ? !nothing.includes('Fable week') : true, 'Fable: no "Fable week" column while no account uses Fable');
    vm.runInContext(`(() => {
      const a = S.data.accounts[0], d = (S.data.devices[0] || {}).device_id || 'x';
      a.fable = { start: new Date(Date.now() - 2 * 864e5).toISOString(), end: new Date(Date.now() + 5 * 864e5).toISOString(), window_known: true,
        reported: 38, reported_at: new Date(Date.now() - 2 * 3600e3).toISOString(), source: 'typed', account: 38, account_exact: true,
        limit: false, budget_known: true, messages: 187, not_tracked: 7,
        devices: [{ device_id: d, messages: 187, share: 1, percent: 31, beyond: 0 }] };
      if (S.data.accounts[1]) S.data.accounts[1].fable = { start: new Date(Date.now() - 864e5).toISOString(), end: null, window_known: false,
        reported: null, reported_at: null, source: null, account: null, account_exact: false, limit: false, budget_known: false, messages: 5,
        not_tracked: null, devices: [{ device_id: d, messages: 5, share: 1, percent: null, beyond: 0 }] };
      // 2026-11-25: about a month of Fable weeks - one earlier week reached the limit
      const W = 7 * 864e5, s0 = new Date(a.fable.start).getTime();
      const wk = (k, o) => Object.assign({ start: new Date(s0 - k * W).toISOString(), end: new Date(s0 - (k - 1) * W).toISOString(), window_known: true,
        current: false, used: false, messages: 0, devices: [], limit: false, account: null, reported: null, hit_by: [], limit_at: null }, o);
      Object.assign(a.fable, { current: true, used: true });
      a.fable_weeks = [wk(4), wk(3, { used: true, messages: 12, devices: [{ device_id: d, messages: 12, fable_messages: 12, mythos_messages: 0, share: 1, percent: null, beyond: 0 }] }),
        wk(2), wk(1, { used: true, messages: 300, limit: true, account: 100, reported: 100, limit_at: new Date(s0 - 2 * 864e5).toISOString(), hit_by: [d],
          devices: [{ device_id: d, messages: 300, fable_messages: 20, mythos_messages: 280, share: 1, percent: 100, beyond: 0 }] }), a.fable];
      if (S.data.accounts[1]) { const b = S.data.accounts[1]; Object.assign(b.fable, { current: true, used: true });
        b.fable_weeks = [wk(4), wk(3), wk(2, { used: true, messages: 9, devices: [{ device_id: d, messages: 9, fable_messages: 9, mythos_messages: 0, share: 1, percent: null, beyond: 0 }] }), wk(1), b.fable]; }
    })()`, ctx);
    const a0 = vm.runInContext('S.data.accounts[0]', ctx);
    const card = vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx);
    ok(card.includes('Weekly · Fable 38%') && card.includes('resets in'), 'Fable: the Overview card says Weekly · Fable and when it resets');
    // 2026-11-24: Overview "Fable and Mythos this week" (Mythos counts toward the Fable limit)
    vm.runInContext(`(() => { const f = S.data.accounts[0].fable; f.fable_messages = 40; f.mythos_messages = 147;
      f.devices[0].fable_messages = 40; f.devices[0].mythos_messages = 147; f.hit_by = []; })()`, ctx);
    const ov = vm.runInContext('pageOverview()', ctx);
    ok(ov.includes('class="card fm-card"') && ov.includes('Fable and Mythos this week') && ov.includes('Fable 40 · Mythos 147'),
       'Fable and Mythos: the Overview card, each laptop\'s Fable / Mythos split');
    ok(!ov.includes('Last 5 weeks') && !ov.includes('limit reached 1 of 5 weeks') && ov.includes('earlier weeks: <a href="/history"'),
       'Fable and Mythos: the Overview shows this week only (like the weekly limit), earlier weeks in History');
    ok(!bad(ov), 'Fable and Mythos card (Overview): renders cleanly');
    displayRules('Overview with the Fable and Mythos card', ov, {});
    vm.runInContext(`(() => { const f = S.data.accounts[0].fable; f.limit = true; f.account = 100; f.limit_at = new Date(Date.now() - 3600e3).toISOString();
      f.hit_by = [f.devices[0].device_id]; })()`, ctx);
    const ovHit = vm.runInContext('pageOverview()', ctx), apHit = vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(a0.account_id))})`, ctx);
    ok(ovHit.includes('Limit reached · resets in') && ovHit.includes('Claude told it') && ovHit.indexOf('fab-hit') > -1, 'Fable and Mythos: a reached limit leads the card, with the reset and the laptop Claude told');
    ok(apHit.includes('Fable and Mythos stop on this account until the reset') && apHit.includes('other models still work') && apHit.includes('Claude told it: limit reached'),
       'Fable limit reached on the account page: until the reset, other models still work, the laptop Claude told');
    vm.runInContext(`(() => { const f = S.data.accounts[0].fable; f.limit = false; f.account = 38; f.limit_at = null; f.hit_by = []; })()`, ctx);
    const ap = vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(a0.account_id))})`, ctx);
    ok(ap.includes('class="card fable-sec"') && ap.includes('Weekly · Fable') && ap.includes('data-kind="fable"'), 'Fable: the account page card, with a box for the Fable %');
    ok(!bad(ap), 'Fable card (account page): renders cleanly');
    displayRules('Fable card (account page)', ap, {});
    if (accts.length > 1) {
      const a1 = vm.runInContext('S.data.accounts[1]', ctx);
      const ap1 = vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(a1.account_id))})`, ctx);
      ok(ap1.includes('needs a reading') && ap1.includes("Claude doesn't record its %"), 'Fable without a reading: messages and share, and how the % arrives');
    }
    const al = vm.runInContext('pageAccounts()', ctx), ll = vm.runInContext('pageLaptops()', ctx);
    ok(al.includes('Fable week') && al.includes('38%'), 'Fable: Accounts has a "Fable week" column while an account uses Fable');
    ok(ll.includes('Fable week'), 'Fable: Laptops has a "Fable week" column');
    // 2026-11-25: the Fable weeks on every page
    ok(ap.includes('Last 5 weeks') && ap.includes('class="stack htable ftable"') && ap.includes('Limit reached') && ap.includes('Claude told it'),
       'Fable weeks: the account page lists its last 5 weeks, the limit reached and the laptop Claude told');
    ok(al.includes('limit reached 1 of 5 weeks'), 'Fable weeks: Accounts says how often the limit was reached');
    ok(ll.includes('in 5 weeks'), 'Fable weeks: Laptops gives each laptop\'s Fable / Mythos messages of the 5 weeks');
    const d0 = vm.runInContext('(S.data.devices[0] || {}).device_id || ""', ctx);
    if (d0) {
      const lp = vm.runInContext(`pageLaptop(${JSON.stringify(d0)})`, ctx);
      ok(lp.includes('Weekly · Fable') && lp.includes('Last week') && lp.includes('account at the limit'), 'Fable weeks: the laptop page, week by week on each account');
      ok(!bad(lp), 'Fable weeks (laptop page): renders cleanly');
      displayRules('Fable weeks (laptop page)', lp, {});
      const mu = vm.runInContext(`usageCard(S.data.accounts[0], S.data.devices[0])`, ctx);
      ok(mu.includes('Weekly · Fable') && mu.includes('Whole account') && mu.includes('Limit reached'), 'Fable weeks: My usage shows this laptop\'s Fable weeks and its account\'s');
      displayRules('Fable weeks (My usage)', mu, {});
    }
    const hf = vm.runInContext(`H_IDS = []; hFable(S.data.accounts[0], 'weeks', () => false)`, ctx);
    const hf1 = vm.runInContext(`hFable(S.data.accounts[0], 'week', () => false)`, ctx);
    ok(hf.includes('Weekly · Fable, last 5 weeks') && hf.includes('limit reached 1×') && (hf.match(/<th class="r"/g) || []).length === 5,
       'Fable weeks: History has each account\'s 5 Fable weeks');
    ok(hf1.includes('Weekly · Fable, this week') && (hf1.match(/<th class="r"/g) || []).length === 1, 'Fable weeks: History "this week" shows only this week');
    ok(!bad(hf), 'Fable weeks (History): renders cleanly');
    displayRules('Fable weeks (History)', hf, { clockOk: true });
    if (accts.length > 1) {
      vm.runInContext('S.data.accounts[1].fable = null; S.data.accounts[1].fable_weeks[4] = Object.assign({}, S.data.accounts[1].fable_weeks[3], { current: true, used: false, devices: [], messages: 0 })', ctx);
      const ovPast = vm.runInContext('pageOverview()', ctx);
      const a1n = vm.runInContext('S.data.accounts[1].name', ctx);
      ok(!vm.runInContext('fableOverview(S.data.accounts.filter(a => a.account_id === S.data.accounts[1].account_id))', ctx) && ovPast.includes('Fable and Mythos this week'),
         'Fable weeks: an account that used it only in an earlier week is not on the Overview card (this week only)' + (a1n ? '' : ''));
      vm.runInContext('S.data.accounts[1].fable_weeks[2].limit = true', ctx);
      ok(vm.runInContext('pageOverview()', ctx).includes('1 more account reached the Fable limit in an earlier week'), 'Fable weeks: the Overview points to History for an account that reached the limit in an earlier week');
    }
    const su = vm.runInContext('pageSetup()', ctx);
    ok(su.includes('Weekly Fable limit') && su.includes('data-fable-pref="hide"'), 'Fable: Setup has Show while in use / Hide');
    // hidden: nothing anywhere
    vm.runInContext('S.data.me.fable = false', ctx);
    const hidden = [vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx), vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(a0.account_id))})`, ctx),
                    vm.runInContext('pageAccounts()', ctx), vm.runInContext('pageLaptops()', ctx), vm.runInContext('pageOverview()', ctx)].join('');
    const hiddenWeeks = [vm.runInContext(`hFable(S.data.accounts[0], 'weeks', () => false)`, ctx), d0 ? vm.runInContext(`pageLaptop(${JSON.stringify(d0)})`, ctx) : '',
                         d0 ? vm.runInContext('usageCard(S.data.accounts[0], S.data.devices[0])', ctx) : ''].join('');
    ok(!hidden.includes('Weekly · Fable') && !hidden.includes('Fable week') && !hidden.includes('Fable and Mythos') && !hiddenWeeks.includes('Weekly · Fable'),
       'Fable hidden: no Fable anywhere (the Overview card, the weeks on every page, History too)');
    vm.runInContext('S.data.me.fable = true', ctx);
  }
}
// 2026-11-25: not tracked - the gaps between Claude's readings count (time not known), and a
// 5-hour window without a reading says its not-tracked part is estimated
{
  vm.runInContext('S.data = JSON.parse(JSON.stringify(__state)); S.pages = {}', Object.assign(ctx, { __state: state }));
  if (vm.runInContext('!!S.data.accounts[0]', ctx)) {
    vm.runInContext(`(() => {
      const a = S.data.accounts[0], H = 36e5, n = Date.now(), iso = t => new Date(t).toISOString();
      a.untracked = { from: iso(n - 35 * 864e5), samples: 3, periods: [], hours: [[Math.floor((n - 3 * H) / H), 2, 1]],
        gaps: [{ from: iso(n - 40 * H), to: iso(n - 20 * H), points: 50, laptops: 13.6, not_tracked: 36.4 }] };
      a.five_recent = [{ start: iso(n - 2 * H), end: iso(n + 3 * H), current: true, exact: true, estimate: false, no_limit: false,
        account: 60, reported: null, account_exact: false, limit: false, near_limit: false, devices: { x: 30 }, beyond: {},
        not_tracked: 30, not_tracked_est: true }];
      a.five_no_limit = false;              // (the first real account can be Ultra: no 5-hour windows drawn)
    })()`, ctx);
    const nd = vm.runInContext('ntDetail(S.data.accounts[0], 7)', ctx);
    ok(nd.includes('Time not known') && nd.includes("In gaps between Claude's readings") && nd.includes('rose 52%') && nd.includes('came in gaps of 12+ hours'),
       "Not tracked: the gaps between Claude's readings are counted and listed (how much, not when)");
    ok(!bad(nd), 'Not tracked with gaps: renders cleanly');
    const st = vm.runInContext('ntStrip(S.data.accounts[0], 7)', ctx);
    ok(st.includes('ntblk gap'), 'Not tracked: the timeline strip shows the gap');
    const ap = vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(state.accounts[0].account_id))})`, ctx);
    ok(ap.includes('≈ 30% not tracked') && ap.includes('(estimated)') && ap.includes('nt-est'),
       '5-hour window without a reading: its not-tracked part says it is estimated');
  }
}
// 2026-12-01: a new week with no reading from Claude says since when, and which laptop can give one
{
  vm.runInContext('S.data = JSON.parse(JSON.stringify(__state)); S.pages = {}; S.open = new Set()', Object.assign(ctx, { __state: state }));
  if (vm.runInContext('!!(S.data.accounts[0] && S.data.devices[0])', ctx)) {
    vm.runInContext(`(() => {
      const a = S.data.accounts[0], d = S.data.devices[0], H = 36e5, n = Date.now();
      Object.assign(a.weekly, { reported: null, reported_at: null, tracked_percent: 12, over_limit: false, near_limit: false,
        window_known: true, window_start: new Date(n - 26 * H).toISOString(), resets_at: new Date(n + 142 * H).toISOString(),
        last_week: { percent: 90, at: new Date(n - 27 * H).toISOString() } });
      for (const o of S.data.devices) if (o !== d) o.account_now = 'someone-else';      // (real data has others in use)
      Object.assign(d, { account_now: a.account_id, label: 'Sara Malik', last_message: new Date(n - 30 * 60e3).toISOString(),
        desktop: { app: true, file: true, latest: new Date(n - 8 * 24 * H).toISOString() } });
    })()`, ctx);
    const card = vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx);
    ok(!card.includes('new week · from every message') && /estimated · (reset .* ago, no reading since|no reading this week)/.test(card),
       'No reading this week: the card says since when (like "exact X% N ago" on the others)');
    ok(card.includes('on Sara Malik: open the Claude icon next to the clock, restart the Claude app, or wake the laptop'),
       'No reading this week: the card names the laptop in use and every way to get a reading (v4.72)');
    displayRules('No reading this week (account card)', card, {});
    // 2026-12-02: no reading from Claude this week -> a range, "9.6–12%", the bar hatched between, outside use named
    vm.runInContext(`(() => { const w = S.data.accounts[0].weekly; w.range_low = 9.6;
      w.devices = [{ device_id: S.data.devices[0].device_id, percent: 12, percent_low: 9.6, units: 50, share_of_account: 1 }]; })()`, ctx);
    const rcard = vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx);
    ok(rcard.includes('9.6–12%') && !rcard.includes('≈ 12%'), 'No reading this week: the account and its laptop show a range (9.6–12%)');
    ok(rcard.includes('use outside the monitor (chat, others) comes on top') && rcard.includes('class="rng"'),
       'No reading this week: the card says outside use comes on top and hatches the uncertain part of the bar');
    displayRules('No reading this week, range (account card)', rcard, {});
    ok(vm.runInContext('acctFigure(S.data.accounts[0].weekly).text', ctx) === '9.6–12%', 'No reading this week: every page\'s account figure is the range');
    vm.runInContext('S.data.accounts[0].weekly.reported = 40; S.data.accounts[0].weekly.reported_at = new Date().toISOString(); S.data.accounts[0].weekly.range_low = null; S.data.accounts[0].weekly.devices[0].percent_low = null', ctx);
    const ecard = vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx);
    ok(!ecard.includes('open the Claude icon'), 'With a reading from Claude: no hint');
    ok(!ecard.includes('–12%') && !ecard.includes('class="rng"'), 'With a reading from Claude: one figure again, no range')
  }
}
// 2026-12-07 (v4.70, the admin: "it should be a modern model box ... too unprofessional"): every edit uses the app's own
// dialog and toasts - never the browser's prompt / confirm / alert boxes
{
  const src = fs.readFileSync(path.join(__dirname, '..', 'server', 'app', 'app.js'), 'utf8');
  const code = src.replace(/\/\/[^\n]*/g, '');
  ok(!/\b(window\.)?(prompt|confirm|alert)\s*\(/.test(code), 'Edits: no browser prompt / confirm / alert box anywhere in the app');
  ok(/function askDialog\(/.test(src) && /function toast\(/.test(src), 'Edits: the app has its own dialog and toast');
  ok(/data-rename-account/.test(src) && /askDialog\(\{ title: 'Rename account'/.test(src), 'Edits: renaming an account opens the dialog');
  ok(/askDialog\(\{ title: 'Rename laptop'/.test(src) && /askDialog\(\{ title: 'Delete this reading\?'/.test(src), 'Edits: renaming a laptop and deleting a reading open the dialog');
}
// 2026-12-07: a weekly reset someone redeemed (Claude's reset option) shows on the card and the account page
{
  vm.runInContext('S.data = JSON.parse(JSON.stringify(__state)); S.pages = {}; S.open = new Set()', Object.assign(ctx, { __state: state }));
  if (vm.runInContext('!!S.data.accounts[0]', ctx)) {
    vm.runInContext(`(() => { const w = S.data.accounts[0].weekly, n = Date.now();
      Object.assign(w, { early_reset: true, early_from: 97, reported: 33, reported_at: new Date(n - 36e5).toISOString(), over_limit: false, near_limit: false,
        range_low: null, window_known: true, resets_at: new Date(n + 31 * 36e5).toISOString() }); })()`, ctx);
    const card = vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx);
    ok(card.includes('Reset used this week · 97% → 33%'), 'Redeemed reset: the card says a reset was used, from 97% to 33%');
    ok(!bad(card), 'Redeemed reset (account card): renders cleanly');
    vm.runInContext('S.data.accounts[0].weekly.early_reset = false', ctx);
    ok(!vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx).includes('Reset used'), 'No reset used: no such line');
  }
}
// 2026-12-03: a laptop that stopped reporting (Dawson: silent 42 h while he used an account) is named on the card
{
  vm.runInContext('S.data = JSON.parse(JSON.stringify(__state)); S.pages = {}; S.open = new Set()', Object.assign(ctx, { __state: state }));
  const has = vm.runInContext('!!(S.data.accounts[0] && S.data.devices[0])', ctx);
  if (has) {
    vm.runInContext(`(() => {
      const a = S.data.accounts[0], d = S.data.devices[0], H = 36e5, n = Date.now();
      for (const o of S.data.devices) if (o !== d) o.status = 'reporting';     // only this one is silent (real data has others)
      Object.assign(d, { label: 'Dawson Alan', name: 'Dawson Alan', twin: false, account_now: a.account_id, status: 'silent', last_seen: new Date(n - 42 * H).toISOString() });
    })()`, ctx);
    const card = vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx);
    ok(card.includes('Not reporting: Dawson Alan (') && card.includes("isn't counted yet"), 'Silent laptop: the card of the account it was signed in to names it and says its use since then is not counted');
    ok(!bad(card), 'Silent laptop (account card): renders cleanly');
    vm.runInContext("S.data.devices[0].last_seen = new Date(Date.now() - 10 * 36e5).toISOString()", ctx);
    ok(!vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx).includes('Not reporting'), 'Silent laptop: a night off (10 h) is not flagged on the card');
    // an account nobody monitored used this new week: "0%" says what it means, and which laptops aren't reporting
    vm.runInContext(`(() => {
      const a = S.data.accounts[0], d = S.data.devices[0], H = 36e5, n = Date.now();
      for (const o of S.data.devices) if (o !== d) o.status = 'reporting';     // only this one is silent (real data has others)
      d.last_seen = new Date(n - 42 * H).toISOString(); d.account_now = 'someone-else';
      Object.assign(a.weekly, { reported: null, reported_at: null, tracked_percent: 0, tracked_units: 0, range_low: null, over_limit: false, near_limit: false,
        window_known: true, window_start: new Date(n - 20 * H).toISOString(), resets_at: new Date(n + 148 * H).toISOString(), devices: [] });
    })()`, ctx);
    const zcard = vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx);
    ok(zcard.includes('no monitored use · no reading from Claude') && !zcard.includes('nobody used it'), 'No monitored use: the card says "no monitored use", never "nobody used it"');
    ok(zcard.includes('Laptops not reporting now: Dawson Alan ('), 'No monitored use: the card lists the laptops that are not reporting (one may use it)');
    ok(!bad(zcard), 'No monitored use (account card): renders cleanly');
  }
}
// 2026-12-09 (v4.72): the reading note only while the account is in use; data freshness; catching-up laptops; the
// account's open 5-hour window on the page of a laptop that hasn't used it yet
{
  vm.runInContext('S.data = JSON.parse(JSON.stringify(__state)); S.pages = {}; S.open = new Set()', Object.assign(ctx, { __state: state }));
  if (vm.runInContext('!!(S.data.accounts[0] && S.data.devices[0])', ctx)) {
    vm.runInContext(`(() => {
      const a = S.data.accounts[0], d = S.data.devices[0], n = Date.now(), H = 36e5;
      for (const o of S.data.devices) if (o !== d) o.account_now = 'someone-else';
      a.weekly.devices = [{ device_id: d.device_id, percent: 5, units: 10 }];
      Object.assign(a.weekly, { reported: 40, reported_at: new Date(n - 20 * H).toISOString(), over_limit: false, near_limit: false, range_low: null });
      Object.assign(d, { label: 'Kiran Shah', name: 'Kiran Shah', twin: false, account_now: a.account_id, status: 'reporting',
        last_seen: new Date(n - 2 * 60e3).toISOString(), last_message: new Date(n - 10 * 60e3).toISOString() });
    })()`, ctx);
    const c1 = vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx);
    ok(c1.includes('last reading is') && c1.includes('on Kiran Shah: open the Claude icon'), 'Reading note: an old reading while the account is in use names the laptop and the ways');
    ok(c1.includes('Data up to') && !c1.includes('reporting now'), 'Freshness: the card says how fresh its data is');
    vm.runInContext("S.data.devices[0].last_message = new Date(Date.now() - 5 * 36e5).toISOString()", ctx);
    ok(!vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx).includes('open the Claude icon'), 'Reading note: nobody using the account now - no note');
    vm.runInContext("S.data.accounts[0].weekly.reported_at = new Date(Date.now() - 2 * 36e5).toISOString(); S.data.devices[0].last_message = new Date().toISOString()", ctx);
    ok(!vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx).includes('open the Claude icon'), 'Reading note: a recent reading - no note');
    vm.runInContext(`(() => { const d = S.data.devices[0], n = Date.now();
      d.last_seen = new Date(n - 3 * 36e5).toISOString();
      d.catching_up = { delivered_at: new Date(n - 60e3).toISOString(), newest_message: new Date(n - 4 * 36e5).toISOString() }; })()`, ctx);
    const c2 = vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx);
    ok(c2.includes('reporting now') && c2.includes('Kiran Shah catching up - the figure may still rise'), 'Freshness: late data and a laptop catching up are named on the card');
    ok(vm.runInContext('catchChip(S.data.devices[0])', ctx).includes('catching up'), 'Catching up: a chip for the laptop lists and page');
    vm.runInContext(`(() => { const a = S.data.accounts[0], d = S.data.devices[0], n = Date.now();
      a.five_no_limit = false;
      a.five_now = { start: new Date(n - 36e5).toISOString(), end: new Date(n + 4 * 36e5).toISOString(), account_now: 30, reported: 30, account_reported: 30,
                     account_exact: true, exact: true, devices: {}, beyond: {} };
      d.five_hour = []; })()`, ctx);
    const fc = vm.runInContext('fiveCard(S.data.devices[0])', ctx);
    ok(fc.includes('started') && fc.includes('by other laptops') && fc.includes('no message in this window yet') && !fc.includes('No 5-hour window is open'),
       "5-hour: a laptop's page shows its account's open window even before the laptop uses it");
    ok(!bad(c1) && !bad(c2) && !bad(fc), 'v4.72 pieces render cleanly');
    // the margin of an estimate: 1 + 0.2 x the points estimated since Claude's reading (back-tested, 81%)
    vm.runInContext(`(() => { const w = S.data.accounts[0].weekly; Object.assign(w, { reported: 40, reported_at: new Date(Date.now() - 5 * 36e5).toISOString(),
      account_now_at_least: 55, over_limit: false, near_limit: false, range_low: null }); })()`, ctx);
    ok(vm.runInContext('marginOf(S.data.accounts[0].weekly)', ctx) === 4 && vm.runInContext('shortNote(S.data.accounts[0].weekly)', ctx).endsWith('· ±4'),
       'Margin: 15 points estimated since the reading -> ±4 on the card');
    vm.runInContext("S.data.accounts[0].weekly.account_now_at_least = 40", ctx);
    ok(vm.runInContext('marginOf(S.data.accounts[0].weekly)', ctx) === null, 'Margin: a reading that is still current is exact - no margin');
  }
}
// 2026-11-25: two laptops with the same name - told apart by the computer; the unused one says since when
{
  vm.runInContext('S.data = JSON.parse(JSON.stringify(__state)); S.pages = {}; S.open = new Set()', Object.assign(ctx, { __state: state }));
  const has = vm.runInContext('!!(S.data.accounts[0] && S.data.devices[0])', ctx);
  if (has) {
    vm.runInContext(`(() => {
      const a = S.data.accounts[0], d = S.data.devices[0];
      Object.assign(d, { name: 'Sara Malik', label: 'Sara Malik · DESKTOP-OLD', twin: true, account_now: a.account_id,
        last_message: new Date(Date.now() - 12 * 864e5).toISOString() });
      a.weekly.devices = (a.weekly.devices || []).filter(x => x.device_id !== d.device_id);
    })()`, ctx);
    const card = vm.runInContext('acctCard(S.data.accounts[0], S.data.devices)', ctx);
    ok(card.includes('Sara Malik · DESKTOP-OLD') && card.includes('last used 12 days ago'), 'Two laptops alike: the account card names the computer and says when the unused one was last used');
    ok(!bad(card), 'Two laptops alike (account card): renders cleanly');
    displayRules('Two laptops alike (account card)', card, {});
  }
}
// 2026-11-13: 5-hour windows - Overview section, each account's windows, the lists, History
{
  vm.runInContext('S.data = JSON.parse(JSON.stringify(__state)); S.pages = {}', Object.assign(ctx, { __state: state }));
  const accts = state.accounts || [];
  for (const a of accts) {
    ok(Array.isArray(a.five_recent), a.name + ': its 5-hour windows of the last 7 days are in the state');
    for (const w of a.five_recent || []) {
      const sum = Object.values(w.devices || {}).reduce((t, v) => t + v, 0);
      if (!w.no_limit && w.account !== null && w.account !== undefined)
        ok(sum <= Math.max(w.account, w.reported ?? 0) + 0.5, `${a.name} window ${w.start}: laptops ${sum.toFixed(1)}% never above the account ${w.account.toFixed(1)}%`);
      ok(new Date(w.start) < new Date(w.end) && new Date(w.end) - new Date(w.start) <= 5 * 3600e3 + 1000, `${a.name} window ${w.start}: at most 5 hours`);
    }
    const cur = (a.five_recent || []).filter(w => w.current);
    ok(cur.length <= 1, a.name + ': at most one 5-hour window open at a time');
    ok(cur.every(w => new Date(w.end) > Date.now()), a.name + ': the open window ends in the future (a reset window is never "now")');
  }
  const ov = vm.runInContext('pageOverview()', ctx);
  ok(ov.includes('5-hour windows now') && ov.includes('class="flist"'), 'Overview: the 5-hour windows section');
  ok(ov.includes('class="card five-windows"') && !/class="card five-now"/.test(ov), 'Overview: the 5-hour section has its own class (five-now is on the laptop page)');
  ok((ov.match(/class="frow"/g) || []).length === accts.length, 'Overview: one 5-hour row per account');
  const ap = accts.length ? vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(accts[0].account_id))})`, ctx) : '';
  ok(!accts.length || ap.includes('class="card five-sec"'), "Account page: its 5-hour windows");
  const al = vm.runInContext('pageAccounts()', ctx), ll = vm.runInContext('pageLaptops()', ctx);
  ok(al.includes('At the limit (7 d)') && al.includes('Busiest 5 h'), 'Accounts: 5-hour at the limit and busiest columns');
  ok(ll.includes('At the limit (7 d)') && ll.includes('Its busiest 5 h'), 'Laptops: 5-hour at the limit and busiest columns');
  // a made-up account: a window at the limit with use beyond it, an estimated one, Ultra
  vm.runInContext(`(() => {
    const a = S.data.accounts[0]; if (!a) return;
    const d = (S.data.devices[0] || {}).device_id || 'x';
    const h = 3600e3, n = Date.now();
    a.five_no_limit = false;
    a.five_recent = [
      { start: new Date(n - 1 * h).toISOString(), end: new Date(n + 4 * h).toISOString(), current: true, exact: false, estimate: false, no_limit: false,
        account: 12, reported: null, account_exact: false, limit: false, near_limit: false, devices: { [d]: 9 }, beyond: {}, not_tracked: 3 },
      { start: new Date(n - 30 * h).toISOString(), end: new Date(n - 25 * h).toISOString(), current: false, exact: true, estimate: false, no_limit: false,
        account: 100, reported: 100, account_exact: true, limit: true, near_limit: false, devices: { [d]: 86 }, beyond: { [d]: 14 }, not_tracked: 14 }];
  })()`, ctx);
  if (accts.length) {
    const a0 = vm.runInContext('S.data.accounts[0]', ctx);
    const c = vm.runInContext('fiveRecentCard(S.data.accounts[0])', ctx);
    ok(c.includes('limit reached') && c.includes('beyond') && c.includes('resets in') && c.includes('2 windows · 1 reached the limit'),
       '5-hour windows: the open one resets, the full one says limit reached and the use beyond it');
    ok(!bad(c), '5-hour windows card: renders cleanly');
    ok(vm.runInContext('fiveLimCell(S.data.accounts[0])', ctx).includes('1 of 2') && vm.runInContext('fiveBusyCell(S.data.accounts[0])', ctx) === '100%',
       'Accounts: 1 of 2 windows at the limit, busiest 100%');
    vm.runInContext('S.data.accounts[0].five_no_limit = true', ctx);
    ok(vm.runInContext('fiveRecentCard(S.data.accounts[0])', ctx).includes('No 5-hour limit'), 'Ultra: says there is no 5-hour limit');
    ok(vm.runInContext('fiveNowSection(S.data.accounts)', ctx).includes('no 5-hour limit (Ultra)'), 'Overview: Ultra has no 5-hour limit');
  }
  if (hist) {
    vm.runInContext('S.hist = { data: __h, key: histKey(), at: Date.now(), loading: false, error: null }; S.pages = {}; S.hAcct = ""; S.hPerson = ""; S.hq = ""; S.hp = "weeks"; S.hv = "account"',
      Object.assign(ctx, { __h: hist }));
    ok(hist.accounts.every(a => a.weeks.every(w => w.five && typeof w.five.windows === 'number')), 'History: every week has its 5-hour windows');
    ok(hist.accounts.every(a => a.days.every(d => d.five && typeof d.five.windows === 'number')), 'History: every day has its 5-hour windows');
    const hw = vm.runInContext('pageHistory()', ctx);
    const any5 = hist.accounts.some(a => a.weeks.some(w => w.five.windows || w.five.no_limit));
    ok(!any5 || (hw.includes('5-hour windows') && hw.includes('At the limit') && hw.includes('Busiest window')), 'History (weeks): 5-hour windows, at the limit, busiest');
    for (const p of ['week', 'days']) {
      vm.runInContext(`S.hp = '${p}'`, ctx);
      const h = vm.runInContext('pageHistory()', ctx);
      ok(!bad(h), `History (${p}) with 5-hour rows: renders cleanly`);
    }
    vm.runInContext('S.hp = "weeks"', ctx);
  }
}
// 2026-11-10: Not tracked - when and how much of each account no monitored laptop explains
{
  vm.runInContext('S.data = JSON.parse(JSON.stringify(__state)); S.pages = {}; S.ntq = ""; S.ntRange = "7"', Object.assign(ctx, { __state: state }));
  const accts = state.accounts || [];
  const withNt = accts.filter(a => a.untracked);
  // (the demo data has no desktop-app samples)
  const desk = accts.filter(a => a.weekly && a.weekly.reported_source === 'desktop' && a.tier && a.weekly.budget
    && Date.now() - new Date(a.weekly.reported_at) < 30 * 864e5 && (a.readings || []).filter(r => r.source === 'desktop').length > 0);
  ok(desk.every(a => a.untracked), `Not tracked: every account with the desktop app's readings has when-data (${desk.length})`);
  for (const a of withNt) {
    const u = a.untracked;
    ok(Array.isArray(u.hours) && Array.isArray(u.periods), a.name + ': not tracked hours and periods');
    ok(u.periods.every(p => p.not_tracked >= 1 && Math.abs(p.points - p.laptops - p.not_tracked) < 0.11 && new Date(p.from) < new Date(p.to)),
       a.name + ': each time adds up (points = laptops + not tracked) and has a start before its end');
    ok(u.periods.every((p, i) => i === 0 || new Date(u.periods[i - 1].to) >= new Date(p.to)), a.name + ': times newest first');
  }
  const pg = vm.runInContext('pageNotTracked()', ctx);
  ok(pg.includes('id="ntSearch"') && pg.includes('data-ntr="30"') && pg.includes('Every account'), 'Not tracked: search, 7 / 30 days, every account');
  const rows = (pg.match(/class="ntrow-acct( on)?" href=/g) || []).length;
  ok(rows === accts.length, `Not tracked: one row per account (${rows} of ${accts.length})`);
  ok((pg.match(/class="ntrow-acct( on)?" href="[^"]*" data-link(?! hidden)/g) || []).length === Math.min(accts.length, 8), 'Not tracked: 8 accounts a page');
  if (accts.length > 8) ok(pg.includes('data-page="nt:1"'), 'Not tracked: pages when more than 8 accounts');
  ok((pg.match(/class="ntbar"/g) || []).length === accts.length && (pg.match(/class="ntstrip"/g) || []).length === accts.length,
     "Not tracked: each account has this week's bar and its timeline");
  if (withNt.length) {
    const a = withNt[0];
    const one = vm.runInContext(`pageNotTracked(${JSON.stringify(encodeURIComponent(a.account_id))})`, ctx);
    ok(one.includes(`data-nt-account="${a.account_id}"`) && one.includes('daybars hist-bars'), 'Not tracked: the account picked shows its day bars');
    ok((one.match(/<div class="d" /g) || []).length === 7, 'Not tracked: 7 day bars');
    vm.runInContext('S.ntRange = "30"', ctx);
    const m = vm.runInContext(`pageNotTracked(${JSON.stringify(encodeURIComponent(a.account_id))})`, ctx);
    ok((m.match(/<div class="d" /g) || []).length === 30, 'Not tracked: 30 day bars for 30 days');
    vm.runInContext('S.ntRange = "7"', ctx);
    const ap = vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(a.account_id))})`, ctx);
    ok(ap.includes('<section class="card nt-sec">') && ap.includes(`href="/not-tracked/${encodeURIComponent(a.account_id)}"`),
       "Not tracked: the account's page has its card and a link to the page");
    // search narrows the list; nothing found says so
    vm.runInContext(`S.ntq = ${JSON.stringify(a.name.slice(0, 6))}`, ctx);
    const sq = vm.runInContext('pageNotTracked()', ctx);
    ok((sq.match(/class="ntrow-acct( on)?" href=/g) || []).length === accts.filter(x => x.name.toLowerCase().includes(a.name.slice(0, 6).toLowerCase())).length,
       'Not tracked: the search finds the matching accounts');
    vm.runInContext('S.ntq = "zzz-nobody"', ctx);
    ok(vm.runInContext('pageNotTracked()', ctx).includes('No account matches.'), 'Not tracked: a search with no match says so');
    vm.runInContext('S.ntq = ""', ctx);
  }
  // a made-up account: an idle and a busy time, the day bars add up
  vm.runInContext(`(() => {
    const a = S.data.accounts[0]; if (!a) return;
    const h0 = Math.floor(Date.now() / 3600e3) - 30;
    a.untracked = { from: new Date(Date.now() - 35 * 864e5).toISOString(), samples: 20,
      hours: [[h0, 6, 0.5], [h0 + 1, 4, 0], [h0 + 20, 3, 2]],
      periods: [{ from: new Date((h0 + 20) * 3600e3).toISOString(), to: new Date((h0 + 21) * 3600e3).toISOString(), points: 3, laptops: 2, not_tracked: 1, idle: false },
                { from: new Date(h0 * 3600e3).toISOString(), to: new Date((h0 + 2) * 3600e3).toISOString(), points: 10, laptops: 0.5, not_tracked: 9.5, idle: true }] };
  })()`, ctx);
  if (accts.length) {
    const a0 = vm.runInContext('S.data.accounts[0]', ctx);
    const d = vm.runInContext(`ntDays(S.data.accounts[0], 7)`, ctx);
    ok(Math.abs(d.reduce((t, x) => t + x.rise, 0) - 13) < 1e-6 && Math.abs(d.reduce((t, x) => t + x.lap + x.nt, 0) - 13) < 1e-6,
       'Not tracked: each day = laptops + not tracked = Claude\'s rise');
    const dt = vm.runInContext(`ntDetail(S.data.accounts[0], 7)`, ctx);
    ok(dt.includes('Nobody monitored was working') && dt.includes('While monitored laptops worked') && dt.includes('+9.5% not tracked'),
       'Not tracked: each time says when, how much and whether anybody monitored was working');
    ok(vm.runInContext('ntStrip(S.data.accounts[0], 7)', ctx).includes('ntblk idle'), 'Not tracked: the timeline marks the time nobody monitored worked');
    const ap0 = vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(a0.account_id))})`, ctx);
    ok(!bad(ap0), 'Not tracked card (account page): renders cleanly');
  }
  const none = vm.runInContext('ntDetail({ name: "x", account_id: "x", untracked: null, weekly: {} }, 7)', ctx);
  ok(none.includes("Claude's own % isn't recorded"), 'Not tracked: an account without Claude readings says why there is nothing to compare');
}
// 2026-11-10: a plan change only Claude's readings show (indigo Ultra -> Max): labelled, explained, the picker offered
{
  const a0 = (state.accounts || [])[0];
  if (a0) {
    vm.runInContext(`S.data = JSON.parse(JSON.stringify(__state)); S.data.writes_enabled = true; (() => {
      const a = S.data.accounts.find(x => x.account_id === ${JSON.stringify(a0.account_id)});
      Object.assign(a, { tier: 'max5', tier_source: 'changed', tier_confidence: 'low',
        plan_change: { from: 'max20', to: 'max5', ultra_now: false, at: new Date(Date.now() - 8 * 3600e3).toISOString(),
                       after: new Date(Date.now() - 20 * 3600e3).toISOString() } });
    })()`, Object.assign(ctx, { __state: state }));
    const pt = vm.runInContext(`planText(S.data.accounts.find(x => x.account_id === ${JSON.stringify(a0.account_id)}))`, ctx);
    const ap = vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(a0.account_id))})`, ctx);
    ok(pt === 'Max (plan changed - confirm it)', 'plan change: the plan reads "Max (plan changed - confirm it)"');
    ok(ap.includes('Plan changed') && ap.includes('Ultra → Max') && ap.includes('data-plan="max5"'),
       'plan change: the account page says when and from what, and offers the plan picker');
    ok(!bad(ap), 'plan change (account page): renders cleanly');
    displayRules('plan change (account page)', ap, { clockOk: false });
  }
}
// 2026-11-09: right after a weekly reset an account says "New week" and where the last week ended
{
  const d0 = (state.devices || []).find(d => Object.keys(d.accounts || {}).length);
  if (d0) {
    const aid = Object.keys(d0.accounts)[0];
    vm.runInContext(`S.data = JSON.parse(JSON.stringify(__state)); (() => {
      const a = S.data.accounts.find(x => x.account_id === ${JSON.stringify(aid)});
      const start = new Date(Date.now() - 20 * 3600e3).toISOString();
      a.weekly = Object.assign(a.weekly, { window_known: true, window_start: start, resets_at: new Date(Date.now() + 148 * 3600e3).toISOString(),
        resets_range: null, reported: null, reported_at: null, account_now_at_least: null, tracked_percent: 0, tracked_units: 0, not_tracked_percent: null,
        over_limit: false, near_limit: false, devices: [], last_week: { ended_at: start, percent: 73, read_at: start } });
      const d = S.data.devices.find(x => x.device_id === ${JSON.stringify(d0.device_id)});
      d.accounts[${JSON.stringify(aid)}] = { weekly: { percent: 0, units: 0, share_of_account: null }, '5h': null };
    })()`, Object.assign(ctx, { __state: state }));
    const card = vm.runInContext(`acctCard(S.data.accounts.find(x => x.account_id === ${JSON.stringify(aid)}), S.data.devices)`, ctx);
    const ap = vm.runInContext(`pageAccount(${JSON.stringify(encodeURIComponent(aid))})`, ctx);
    const lp = vm.runInContext(`pageLaptop(${JSON.stringify(encodeURIComponent(d0.device_id))})`, ctx);
    const fig = vm.runInContext(`acctFigure(S.data.accounts.find(x => x.account_id === ${JSON.stringify(aid)}).weekly)`, ctx);
    ok(fig.text === '0%' && fig.note.includes('new week'), 'New week: an account nobody used since its reset is at 0%, and says why');
    ok(card.includes('New week · reset') && card.includes('last week ended at 73%'), 'New week: the account card says when it reset and where last week ended');
    ok(ap.includes('<b>New week</b>') && ap.includes('last week ended at 73%') && ap.includes('href="/history"'), 'New week: the account page explains it and points to History');
    ok(lp.includes('New week · reset') && lp.includes('last week ended at 73%'), 'New week: the laptop page says it next to the account');
    for (const [nm, h] of [['card', card], ['account page', ap], ['laptop page', lp]]) {
      ok(!bad(h), 'New week (' + nm + '): renders cleanly');
      displayRules('New week (' + nm + ')', h, { clockOk: false });
    }
    // a reset only seen as a range (2026-11-09: claude-lime, claude-zinc): never a guessed hour
    vm.runInContext(`(() => { const a = S.data.accounts.find(x => x.account_id === ${JSON.stringify(aid)});
      a.weekly.resets_range = [new Date(Date.now() + 140 * 3600e3).toISOString(), new Date(Date.now() + 160 * 3600e3).toISOString()]; })()`, ctx);
    const rcard = vm.runInContext(`acctCard(S.data.accounts.find(x => x.account_id === ${JSON.stringify(aid)}), S.data.devices)`, ctx);
    ok(/New week · reset [^<]* – [^<]* ago/.test(rcard), 'New week, reset seen only as a range: says when as a range');
    vm.runInContext('S.data.writes_enabled = true', ctx);
    const rform = vm.runInContext(`readingForm(S.data.accounts.find(x => x.account_id === ${JSON.stringify(aid)}), 'weekly')`, ctx);
    ok(!rform.includes('name="resets_at"') && rform.includes('name="resets_local"'),
       "a % typed for an account whose reset is only a range doesn't carry a guessed reset time - the form asks for it");
    vm.runInContext(`(() => { const a = S.data.accounts.find(x => x.account_id === ${JSON.stringify(aid)}); a.weekly.resets_range = null; })()`, ctx);
    // three days after the reset it is an ordinary week again
    vm.runInContext(`(() => { const a = S.data.accounts.find(x => x.account_id === ${JSON.stringify(aid)}); a.weekly.window_start = new Date(Date.now() - 72 * 3600e3).toISOString(); })()`, ctx);
    ok(!vm.runInContext(`acctCard(S.data.accounts.find(x => x.account_id === ${JSON.stringify(aid)}), S.data.devices)`, ctx).includes('New week'),
       'New week: shown only in the first two days of a week');
    vm.runInContext('S.data = __state', ctx);
  }
}
if (expectStale) ok(Object.values(html).some(h => h.includes('class="note info stale"')), 'an estimated figure is explained somewhere');

// ---- the private page
if (meFile) {
  const me = JSON.parse(fs.readFileSync(meFile, 'utf8'));
  const mejs = fs.readFileSync(path.join(__dirname, '..', 'server', 'app', 'me.js'), 'utf8');
  const c2 = sandbox('/me/token');
  vm.runInContext(mejs, c2);
  try {
    vm.runInContext('D = __me; error = null; render()', Object.assign(c2, { __me: me }));
    const h = c2.document.getElementById('main').innerHTML;
    ok(h.length > 100, 'private page: renders');
    const b = bad(h);
    ok(!b, 'private page: no "' + b + '"');
    displayRules('private page', h);
    if (me.accounts.length > 1) {
      const first = me.accounts[0];
      ok(first.signed_in_now || !me.accounts.some(a => a.signed_in_now), 'private page: the account signed in now comes first');
    }
    for (const a of me.accounts) ok(h.includes(a.name.replace(/&/g, '&amp;')), 'private page: shows ' + a.name);
  } catch (e) {
    ok(false, 'private page: throws ' + e.message);
  }
}
console.log(`${checks - fails}/${checks} page checks passed`);
process.exit(fails ? 1 : 0);
