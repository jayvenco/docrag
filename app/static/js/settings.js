(function () {
  'use strict';
  const { api, esc, toast, $, $$ } = window.DocRag;
  const form = $('#settings-form');
  let current = {};

  function showTab(name) {
    $$('.tab').forEach((t) => t.setAttribute('aria-selected', String(t.dataset.tab === name)));
    $$('[role="tabpanel"]').forEach((p) => p.classList.toggle('hidden', p.id !== 's-' + name));
    $('#save-bar').classList.toggle('hidden', name === 'appearance');
    history.replaceState(null, '', '#' + name);
  }
  $$('.tab').forEach((t) => t.addEventListener('click', () => showTab(t.dataset.tab)));

  function fill(s) {
    current = s;
    Object.entries(s).forEach(([k, v]) => {
      const el = form.elements[k];
      if (!el) return;
      if (el.type === 'checkbox') el.checked = !!v; else el.value = v ?? '';
    });
  }
  async function loadIndex() {
    const i = await api('/index');
    $('#idx-model').textContent = i.indexed_model || 'not indexed yet';
    $('#idx-size').textContent = i.vector_size || '–';
    const banner = $('#reindex-banner');
    banner.classList.toggle('hidden', !i.needs_reindex);
    if (i.needs_reindex) $('#reindex-text').textContent = `Index uses ${i.indexed_model}, settings say ${i.embedding_model}. Rebuild to enable semantic search again.`;
  }
  async function loadProviderModels(provider, refresh) {
    const hint = $(`[data-models-hint="${provider}"]`);
    hint.textContent = 'Loading models…';
    try {
      const r = await api(`/models/${provider}${refresh ? '?refresh=true' : ''}`);
      $(`#${provider}-models`).innerHTML = r.models.map((x) => `<option value="${esc(x)}">`).join('');
      hint.textContent = r.source === 'live' ? `${r.models.length} models available for this key.` : `Suggestions only: ${r.error || 'model list unavailable.'}`;
      hint.title = r.error || '';
    } catch (err) { hint.textContent = 'Could not load models; type a model id.'; }
  }
  async function load() {
    fill(await api('/settings'));
    loadIndex().catch(() => {});
    api('/status').then((st) => { $('#ocr-state').textContent = st.ocr_available ? 'installed in this container' : 'not installed in this container'; }).catch(() => {});
    api('/models').then((m) => { $('#ollama-models').innerHTML = m.ollama.map((x) => `<option value="${esc(x)}">`).join(''); }).catch(() => {});
    ['openai', 'anthropic'].forEach((p) => loadProviderModels(p, false));
  }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const body = {};
    Array.from(form.elements).forEach((el) => {
      if (!el.name || !(el.name in current)) return;
      const v = el.type === 'checkbox' ? el.checked : el.type === 'number' ? Number(el.value) : el.value;
      if (v !== current[el.name]) body[el.name] = v;
    });
    if (!Object.keys(body).length) { toast('Nothing changed', 'info'); return; }
    try {
      const r = await api('/settings', { method: 'PATCH', body });
      fill(r.settings);
      toast('Settings saved', 'ok');
      if ('openai_api_key' in body || 'openai_base_url' in body) loadProviderModels('openai', true);
      if ('anthropic_api_key' in body) loadProviderModels('anthropic', true);
      loadIndex().catch(() => {});
      if (r.index.needs_reindex) showTab('index');
    } catch (err) { toast(err.message, 'err', 7000); }
  });

  document.addEventListener('click', async (e) => {
    const rm = e.target.closest('[data-refresh-models]');
    if (rm) { loadProviderModels(rm.dataset.refreshModels, true); return; }
    const t = e.target.closest('[data-test]');
    if (t) {
      const target = t.dataset.test;
      const badge = $(`[data-test-result="${target}"]`);
      badge.className = 'badge info pulse'; badge.textContent = 'testing…';
      const model = { ollama_llm: form.ollama_model.value, openai: form.openai_model.value, anthropic: form.anthropic_model.value }[target];
      try {
        const r = await api('/settings/test', { method: 'POST', body: { target, model } });
        badge.className = 'badge ' + (r.ok ? 'ok' : 'err');
        badge.textContent = r.ok ? (r.vector_size ? `${r.vector_size} dims` : 'ok') : 'failed';
        if (!r.ok) toast(r.error || 'Connection failed', 'err', 8000);
        else if (target === 'qdrant') toast(`Qdrant ok · ${r.points ?? 0} vectors`, 'ok');
        else if (r.reply !== undefined) toast(`${r.model} replied: ${r.reply}`, 'ok');
      } catch (err) { badge.className = 'badge err'; badge.textContent = 'failed'; toast(err.message, 'err', 8000); }
      return;
    }
    const a = e.target.closest('[data-action]');
    if (!a) return;
    if (a.dataset.action === 'reindex') {
      if (!(await window.DocRag.confirmDialog('Rebuild the vector index? All documents are re-embedded with the current embedding model; keyword search keeps working meanwhile.', { okText: 'Rebuild' }))) return;
      try { const r = await api('/index/reindex', { method: 'POST' }); toast(`Re-embedding ${r.queued} documents`, 'ok'); loadIndex(); }
      catch (err) { toast(err.message, 'err', 8000); }
    }
    if (a.dataset.action === 'retry-embed') {
      const r = await api('/index/retry', { method: 'POST' }); toast(`${r.queued} documents queued`, 'ok');
    }
  });

  showTab((location.hash || '#models').slice(1));
  load().catch((e) => toast(e.message, 'err'));
})();
