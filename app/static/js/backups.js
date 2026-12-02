(function () {
  'use strict';
  const { api, esc, toast, confirmDialog, fmtBytes, fmtDate, BASE, $ } = window.DocRag;
  const form = $('#backup-settings');
  const KIND = { backup: 'Backup', prerestore: 'Safety copy', import: 'Imported' };

  async function load() {
    const r = await api('/backups');
    form.backup_enabled.checked = r.settings.backup_enabled;
    form.backup_interval_days.value = r.settings.backup_interval_days;
    form.backup_keep.value = r.settings.backup_keep;
    form.backup_include_uploads.checked = r.settings.backup_include_uploads;
    $('#last-auto').textContent = r.last_auto ? fmtDate(r.last_auto) : 'never';
    $('#backup-table tbody').innerHTML = r.items.map((b) => `
      <tr><td class="mono small">${esc(b.name)}</td><td><span class="badge plain ${b.kind === 'backup' ? 'accent' : ''}">${KIND[b.kind] || b.kind}</span></td>
        <td class="hide-mobile nowrap">${fmtDate(b.created)}</td><td class="nowrap">${fmtBytes(b.size)}</td>
        <td class="hide-mobile small muted">database${b.has_vectors ? ' · vectors' : ''}${b.has_uploads ? ' · uploads' : ''}</td>
        <td class="actions">
          <a class="btn btn-ghost btn-sm" href="${BASE}/api/v1/backups/${encodeURIComponent(b.name)}"><svg class="icon icon-sm"><use href="#i-download"/></svg><span class="hide-mobile">Download</span></a>
          <button class="btn btn-sm" data-restore="${esc(b.name)}">Restore</button>
          <button class="btn btn-ghost btn-icon btn-sm btn-danger" data-del="${esc(b.name)}" aria-label="Delete backup"><svg class="icon icon-sm"><use href="#i-trash"/></svg></button></td></tr>`).join('');
    $('#backup-empty').classList.toggle('hidden', r.items.length > 0);
  }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    try {
      await api('/settings', { method: 'PATCH', body: { backup_enabled: form.backup_enabled.checked,
        backup_interval_days: Number(form.backup_interval_days.value), backup_keep: Number(form.backup_keep.value),
        backup_include_uploads: form.backup_include_uploads.checked } });
      toast('Backup settings saved', 'ok');
    } catch (err) { toast(err.message, 'err'); }
  });

  document.addEventListener('click', async (e) => {
    if (e.target.closest('[data-action="create-backup"]')) {
      const btn = e.target.closest('button'); btn.disabled = true;
      toast('Creating backup…', 'info', 2000);
      try { const r = await api('/backups', { method: 'POST' }); toast(`Backup ${r.name} created`, 'ok'); load(); }
      catch (err) { toast(err.message, 'err', 8000); }
      btn.disabled = false; return;
    }
    const r = e.target.closest('[data-restore]');
    if (r) {
      if (!(await confirmDialog(`Restore ${r.dataset.restore}? The current state is saved as a safety copy first. You may need to sign in again.`, { okText: 'Restore', danger: true }))) return;
      toast('Restoring… this can take a moment', 'info');
      try { const res = await api(`/backups/${encodeURIComponent(r.dataset.restore)}/restore`, { method: 'POST' });
        toast(`Restored. Safety copy: ${res.safety_copy}. Vectors: ${res.vectors}`, 'ok', 8000); setTimeout(() => location.reload(), 2500); }
      catch (err) { toast(err.message, 'err', 8000); }
      return;
    }
    const d = e.target.closest('[data-del]');
    if (d && await confirmDialog(`Delete ${d.dataset.del}? This cannot be undone.`, { okText: 'Delete', danger: true })) {
      await api(`/backups/${encodeURIComponent(d.dataset.del)}`, { method: 'DELETE' }); toast('Backup deleted', 'ok'); load();
    }
  });

  $('#import-input').addEventListener('change', async (e) => {
    const file = e.target.files[0]; if (!file) return;
    const fd = new FormData(); fd.append('file', file);
    toast('Uploading backup…', 'info', 2000);
    try { const r = await api('/backups/import', { method: 'POST', body: fd }); toast(`Imported as ${r.name}. Use Restore to apply it.`, 'ok', 7000); load(); }
    catch (err) { toast(err.message, 'err', 8000); }
    e.target.value = '';
  });

  load().catch((e) => toast(e.message, 'err'));
})();
