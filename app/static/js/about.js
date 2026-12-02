(function () {
  'use strict';
  const { api, toast, $ } = window.DocRag;
  const cl = $('#changelog');
  if (cl && window.DocRagMarkdown) cl.innerHTML = window.DocRagMarkdown.render(cl.textContent.replace(/^# .*\n/, ''));
  document.addEventListener('click', async (e) => {
    if (!e.target.closest('[data-action="check-updates"]')) return;
    try {
      const r = await api('/updates/check', { method: 'POST' });
      if (!r.enabled) toast('Update check is disabled in Settings', 'info');
      else if (r.available) { toast(`Version ${r.latest} is available`, 'ok'); setTimeout(() => location.reload(), 1200); }
      else if (r.error) toast('Could not reach GitHub', 'err');
      else toast(r.latest ? `You are up to date (${r.latest})` : 'No releases published yet', 'ok');
    } catch (err) { toast(err.message, 'err'); }
  });
})();
