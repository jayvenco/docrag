(function () {
  'use strict';
  const { api, esc, toast, $ } = window.DocRag;
  const LV = { DEBUG: '', INFO: 'info', WARNING: 'warn', ERROR: 'err', CRITICAL: 'err' };
  let timer;
  async function load() {
    const p = new URLSearchParams({ limit: 400 });
    if ($('#log-level').value) p.set('level', $('#log-level').value);
    if ($('#log-q').value.trim()) p.set('q', $('#log-q').value.trim());
    try {
      const { items } = await api('/logs?' + p);
      $('#log-body').innerHTML = items.map((e) => `<tr><td class="nowrap">${esc((e.ts || '').replace('T', ' ').slice(0, 19))}</td>
        <td><span class="badge plain ${LV[e.level] || ''}">${esc(e.level)}</span></td><td class="hide-mobile small faint">${esc(e.logger)}</td>
        <td class="msg-cell">${esc(e.msg)}${e.duration_ms !== undefined ? ` <span class="faint">${e.duration_ms} ms</span>` : ''}${e.exc ? `<pre>${esc(e.exc)}</pre>` : ''}</td></tr>`).join('')
        || '<tr><td colspan="4" class="muted">No entries.</td></tr>';
    } catch (err) { toast(err.message, 'err'); }
  }
  let t2;
  $('#log-q').addEventListener('input', () => { clearTimeout(t2); t2 = setTimeout(load, 300); });
  $('#log-level').addEventListener('change', load);
  $('#log-auto').addEventListener('change', (e) => { clearInterval(timer); if (e.target.checked) timer = setInterval(load, 3000); });
  document.addEventListener('click', (e) => { if (e.target.closest('[data-action="refresh-logs"]')) load(); });
  load();
})();
