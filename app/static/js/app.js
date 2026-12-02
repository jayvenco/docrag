/* DocRag shared client code: API helper, toasts, dialogs, theme, shortcuts, PWA. */
(function () {
  'use strict';
  const BASE = (document.querySelector('meta[name="base"]') || {}).content || '';
  const THEMES = ['light', 'dark', 'nord', 'sand', 'ocean'];
  const COLORS = ['#0f766e', '#2563eb', '#7c3aed', '#db2777', '#dc2626', '#ea580c', '#ca8a04', '#16a34a', '#0891b2', '#475569'];

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  async function api(path, opts = {}) {
    const init = { method: opts.method || 'GET', headers: { Accept: 'application/json' }, credentials: 'same-origin' };
    if (opts.body instanceof FormData) init.body = opts.body;
    else if (opts.body !== undefined) { init.body = JSON.stringify(opts.body); init.headers['Content-Type'] = 'application/json'; }
    const res = await fetch(BASE + '/api/v1' + path, init);
    if (res.status === 401) { location.href = BASE + '/login'; throw new Error('Not signed in'); }
    let data = null;
    const text = await res.text();
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = { detail: text }; }
    if (!res.ok) {
      const msg = (data && (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail))) || res.statusText;
      const err = new Error(msg); err.status = res.status; throw err;
    }
    return data;
  }

  function toast(msg, kind = 'info', ms = 4000) {
    const box = $('#toasts');
    if (!box) return;
    const el = document.createElement('div');
    el.className = 'toast ' + kind;
    const icon = kind === 'ok' ? 'check' : kind === 'err' ? 'alert' : 'info';
    el.innerHTML = `<svg class="icon"><use href="#i-${icon}"/></svg><div>${esc(msg)}</div>`;
    box.appendChild(el);
    setTimeout(() => el.remove(), ms);
  }

  function confirmDialog(message, { okText = 'Confirm', danger = false } = {}) {
    return new Promise((resolve) => {
      const d = document.createElement('dialog');
      d.innerHTML = `<div class="dialog-head"><h2>Please confirm</h2></div><div class="dialog-body"><p>${esc(message)}</p></div>
        <div class="dialog-foot"><button class="btn" data-v="0">Cancel</button><button class="btn ${danger ? 'btn-danger' : 'btn-primary'}" data-v="1">${esc(okText)}</button></div>`;
      document.body.appendChild(d);
      d.addEventListener('click', (e) => {
        const b = e.target.closest('button[data-v]');
        if (b) { d.close(b.dataset.v); }
      });
      d.addEventListener('close', () => { resolve(d.returnValue === '1'); d.remove(); });
      d.showModal();
      $('button[data-v="1"]', d).focus();
    });
  }

  function fmtBytes(n) {
    if (!n) return '0 B';
    const u = ['B', 'KB', 'MB', 'GB']; let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i ? n.toFixed(1) : n) + ' ' + u[i];
  }
  function fmtDate(iso) {
    if (!iso) return '–';
    const d = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z');
    return d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  }
  function timeAgo(iso) {
    if (!iso) return 'never';
    const d = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z');
    const s = Math.round((Date.now() - d.getTime()) / 1000);
    if (s < 60) return 'just now';
    if (s < 3600) return Math.round(s / 60) + ' min ago';
    if (s < 86400) return Math.round(s / 3600) + ' h ago';
    return Math.round(s / 86400) + ' d ago';
  }

  function colorPicker(container, value, onChange) {
    if (!container) return;
    container.innerHTML = '';
    COLORS.forEach((c) => {
      const b = document.createElement('button');
      b.type = 'button'; b.className = 'color-dot'; b.style.background = c; b.dataset.color = c;
      b.setAttribute('aria-label', 'Color ' + c); b.setAttribute('aria-pressed', String(c === value));
      b.addEventListener('click', () => {
        $$('.color-dot', container).forEach((x) => x.setAttribute('aria-pressed', 'false'));
        b.setAttribute('aria-pressed', 'true'); container.dataset.value = c; onChange && onChange(c);
      });
      container.appendChild(b);
    });
    container.dataset.value = value || COLORS[0];
  }

  // Theme & font ------------------------------------------------------------
  async function setTheme(theme) {
    document.documentElement.dataset.theme = theme;
    $$('[data-theme-choice]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.themeChoice === theme)));
    try { await api('/me/preferences', { method: 'PATCH', body: { theme } }); } catch (e) { toast(e.message, 'err'); }
  }
  async function setFont(font) {
    document.documentElement.dataset.font = font;
    $$('[data-font-choice]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.fontChoice === font)));
    try { await api('/me/preferences', { method: 'PATCH', body: { font } }); } catch (e) { toast(e.message, 'err'); }
  }
  function cycleTheme() {
    const cur = document.documentElement.dataset.theme;
    const next = THEMES[(THEMES.indexOf(cur) + 1) % THEMES.length];
    setTheme(next);
    toast('Theme: ' + next.charAt(0).toUpperCase() + next.slice(1), 'info', 1500);
  }

  // New project dialog --------------------------------------------------------
  function openNewProject() {
    const d = $('#dlg-new-project');
    if (!d) return;
    const f = $('#form-new-project');
    f.reset();
    colorPicker($('#np-colors'), COLORS[Math.floor(Math.random() * COLORS.length)]);
    d.showModal();
    $('#np-name').focus();
  }
  document.addEventListener('submit', async (e) => {
    if (e.target.id !== 'form-new-project') return;
    if (e.submitter && e.submitter.value === 'cancel') return;
    e.preventDefault();
    const f = e.target;
    try {
      const p = await api('/projects', { method: 'POST', body: {
        name: f.name.value, description: f.description.value, color: $('#np-colors').dataset.value } });
      location.href = `${BASE}/projects/${p.id}?tab=documents`;
    } catch (err) { toast(err.message, 'err'); }
  });

  // Global click actions --------------------------------------------------------
  document.addEventListener('click', (e) => {
    const closer = e.target.closest('[data-close]');
    if (closer) { closer.closest('dialog').close(); return; }
    const a = e.target.closest('[data-action]');
    if (!a) return;
    switch (a.dataset.action) {
      case 'new-project': openNewProject(); break;
      case 'cycle-theme': cycleTheme(); break;
      case 'shortcuts': $('#dlg-shortcuts').showModal(); break;
      case 'open-nav': $('#shell').classList.add('nav-open'); break;
      case 'close-nav': $('#shell').classList.remove('nav-open'); break;
      default: return;
    }
  });
  document.addEventListener('click', (e) => {
    const t = e.target.closest('[data-theme-choice]'); if (t) setTheme(t.dataset.themeChoice);
    const f = e.target.closest('[data-font-choice]'); if (f) setFont(f.dataset.fontChoice);
  });
  // Close dialog when clicking the backdrop
  document.addEventListener('click', (e) => {
    if (e.target.tagName === 'DIALOG') {
      const r = e.target.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) e.target.close();
    }
  });

  // Keyboard shortcuts ----------------------------------------------------------
  let gPending = false;
  document.addEventListener('keydown', (e) => {
    if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return;
    const tag = (e.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select' || e.target.isContentEditable) return;
    if (document.querySelector('dialog[open]')) return;
    if (gPending) {
      gPending = false;
      const dest = { d: '/', s: '/settings', b: '/backups', t: '/tokens', l: '/logs' }[e.key.toLowerCase()];
      if (dest) { location.href = BASE + dest; e.preventDefault(); }
      return;
    }
    switch (e.key) {
      case 'g': case 'G': gPending = true; setTimeout(() => (gPending = false), 1200); break;
      case 'n': case 'N': if ($('#dlg-new-project')) { e.preventDefault(); openNewProject(); } break;
      case 't': case 'T': cycleTheme(); break;
      case '?': $('#dlg-shortcuts') && $('#dlg-shortcuts').showModal(); break;
      case '/': {
        const target = $('#question:not(.hidden)') || $('#search-input') || $('#doc-filter') || $('#log-q');
        if (target && target.offsetParent !== null) { e.preventDefault(); target.focus(); }
        break;
      }
      default: return;
    }
  });

  // PWA -----------------------------------------------------------------------
  if ('serviceWorker' in navigator && (location.protocol === 'https:' || location.hostname === 'localhost')) {
    navigator.serviceWorker.register(BASE + '/sw.js', { scope: BASE + '/' }).catch(() => {});
  }

  window.DocRag = { BASE, api, toast, esc, confirmDialog, fmtBytes, fmtDate, timeAgo, colorPicker, COLORS, $, $$ };
})();
