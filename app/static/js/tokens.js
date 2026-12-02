(function () {
  'use strict';
  const { api, esc, toast, confirmDialog, fmtDate, timeAgo, BASE, $ } = window.DocRag;
  $('#api-base').textContent = location.origin + BASE + '/api/v1';

  async function load() {
    const { items } = await api('/tokens');
    $('#token-table tbody').innerHTML = items.map((t) => `
      <tr><td><strong>${esc(t.name)}</strong></td><td><span class="badge plain ${t.scope === 'write' ? 'warn' : 'info'}">${t.scope}</span></td>
        <td class="hide-mobile mono small">${esc(t.prefix)}…</td><td class="hide-mobile nowrap small">${fmtDate(t.created_at)}</td>
        <td class="nowrap small">${timeAgo(t.last_used_at)}</td>
        <td>${t.revoked_at ? '<span class="badge err">revoked</span>' : '<span class="badge ok">active</span>'}</td>
        <td class="actions">${t.revoked_at
          ? `<button class="btn btn-ghost btn-sm btn-danger" data-delete="${t.id}">Delete</button>`
          : `<button class="btn btn-sm btn-danger" data-revoke="${t.id}">Revoke</button>`}</td></tr>`).join('');
    $('#token-empty').classList.toggle('hidden', items.length > 0);
  }

  document.addEventListener('click', async (e) => {
    if (e.target.closest('[data-action="new-token"]')) { $('#token-form').reset(); $('#dlg-token').showModal(); $('#tk-name').focus(); return; }
    if (e.target.closest('[data-action="copy-token"]')) {
      try { await navigator.clipboard.writeText($('#new-token-value').textContent); toast('Copied', 'ok'); }
      catch (_) { toast('Select the token and copy it manually', 'info'); }
      return;
    }
    const rv = e.target.closest('[data-revoke]');
    if (rv && await confirmDialog('Revoke this token? Clients using it stop working immediately.', { okText: 'Revoke', danger: true })) {
      await api(`/tokens/${rv.dataset.revoke}/revoke`, { method: 'POST' }); toast('Token revoked', 'ok'); load(); return;
    }
    const del = e.target.closest('[data-delete]');
    if (del) { await api(`/tokens/${del.dataset.delete}`, { method: 'DELETE' }); load(); }
  });

  $('#token-form').addEventListener('submit', async (e) => {
    if (e.submitter && e.submitter.value === 'cancel') return;
    e.preventDefault();
    const f = e.target;
    try {
      const t = await api('/tokens', { method: 'POST', body: { name: f.name.value, scope: f.querySelector('input[name="scope"]:checked').value } });
      $('#dlg-token').close();
      $('#new-token-value').textContent = t.token;
      $('#dlg-token-created').showModal();
      load();
    } catch (err) { toast(err.message, 'err'); }
  });

  load().catch((e) => toast(e.message, 'err'));
})();
