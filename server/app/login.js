'use strict';
/* Admin sign-in: POST /api/login, then back to the page that asked. */
const f = document.getElementById('f'), err = document.getElementById('err'), go = document.getElementById('go');
const u = document.getElementById('u'), p = document.getElementById('p'), show = document.getElementById('show');

function next() {
  const n = new URLSearchParams(location.search).get('next') || '/';
  try {
    if (!n.startsWith('/') || n.startsWith('//') || /[\\\s\x00-\x1f]/.test(n)) return '/';
    const u = new URL(n, location.origin);
    return u.origin === location.origin && !u.pathname.startsWith('/login') ? u.pathname + u.search + u.hash : '/';
  } catch (e) { return '/'; }
}
try { u.value = localStorage.getItem('cum.user') || ''; } catch (e) {}
(u.value ? p : u).focus();

show.addEventListener('click', () => {
  const on = p.type === 'password';
  p.type = on ? 'text' : 'password';
  show.textContent = on ? 'Hide' : 'Show';
  show.setAttribute('aria-pressed', String(on));
  p.focus();
});

f.addEventListener('submit', async e => {
  e.preventDefault();
  err.textContent = '';
  if (!u.value.trim() || !p.value) { err.textContent = 'Type your user name and password.'; return; }
  go.disabled = true; go.textContent = 'Signing in…';
  try {
    const res = await fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin',
      body: JSON.stringify({ username: u.value.trim(), password: p.value, remember: document.getElementById('r').checked }) });
    const out = await res.json().catch(() => ({}));
    if (res.ok) {
      try { localStorage.setItem('cum.user', u.value.trim()); } catch (e2) {}
      location.replace(next());
      return;
    }
    err.textContent = out.error || ('Sign-in failed (' + res.status + ').');
    p.value = ''; p.focus();
  } catch (ex) {
    err.textContent = "Couldn't reach the server. Check your connection and try again.";
  }
  go.disabled = false; go.textContent = 'Sign in';
});
