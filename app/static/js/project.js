(function () {
  'use strict';
  const { api, esc, BASE, toast, confirmDialog, fmtBytes, fmtDate, timeAgo, colorPicker, $, $$ } = window.DocRag;
  const md = window.DocRagMarkdown;
  const root = $('#project-root');
  const PID = Number(root.dataset.projectId);
  const PROVIDER_NAMES = { ollama: 'Ollama', openai: 'OpenAI', anthropic: 'Claude' };
  let project = null;
  let convId = null;
  let busy = false;
  let docTimer = null;

  // Tabs ----------------------------------------------------------------------
  function showTab(name) {
    $$('.tab', root).forEach((t) => t.setAttribute('aria-selected', String(t.dataset.tab === name)));
    $$('[role="tabpanel"]', root).forEach((p) => p.classList.toggle('hidden', p.id !== 'panel-' + name));
    const url = new URL(location.href); url.searchParams.set('tab', name); history.replaceState(null, '', url);
    if (name === 'documents') loadDocs();
    if (name === 'sources') loadSources();
    if (name === 'chat') setTimeout(() => $('#question').focus(), 30);
    if (name === 'search') setTimeout(() => $('#search-input').focus(), 30);
  }
  $$('.tab', root).forEach((t) => t.addEventListener('click', () => showTab(t.dataset.tab)));

  // Project -------------------------------------------------------------------
  async function loadProject() {
    project = await api(`/projects/${PID}`);
    const s = await api('/settings');
    const provider = project.llm_provider || s.llm_provider;
    const model = project.llm_model || s[`${provider}_model`];
    $('#model-badge').className = 'badge accent';
    $('#model-badge').textContent = `${PROVIDER_NAMES[provider]} · ${model}`;
    $('#doc-count').textContent = project.stats.documents;
    $('#src-count').textContent = project.stats.sources;
    const f = $('#project-form');
    f.name.value = project.name; f.description.value = project.description;
    f.llm_provider.value = project.llm_provider || ''; f.llm_model.value = project.llm_model || '';
    f.top_k.value = project.top_k || ''; f.system_prompt.value = project.system_prompt;
    colorPicker($('#pf-colors'), project.color);
    return project;
  }

  $('#project-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = e.target;
    try {
      await api(`/projects/${PID}`, { method: 'PATCH', body: {
        name: f.name.value, description: f.description.value, color: $('#pf-colors').dataset.value,
        llm_provider: f.llm_provider.value || null, llm_model: f.llm_model.value || null,
        top_k: f.top_k.value ? Number(f.top_k.value) : null, system_prompt: f.system_prompt.value } });
      toast('Project saved', 'ok');
      setTimeout(() => location.reload(), 500);
    } catch (err) { toast(err.message, 'err'); }
  });
  $('#pf-provider').addEventListener('change', async (e) => {
    const dl = $('#model-suggestions'); dl.innerHTML = '';
    const opts = { anthropic: ['claude-sonnet-5-5', 'claude-opus-5-5', 'claude-haiku-5-5'], openai: ['gpt-5-mini', 'gpt-5'] }[e.target.value];
    if (opts) dl.innerHTML = opts.map((o) => `<option value="${o}">`).join('');
    else if (e.target.value === 'ollama') {
      try { const m = await api('/models'); dl.innerHTML = m.ollama.map((o) => `<option value="${esc(o)}">`).join(''); } catch (_) { /* offline */ }
    }
  });

  // Chat ----------------------------------------------------------------------
  const messagesEl = $('#messages');
  const SUGGEST = ['Summarise the key points of these documents', 'What are the most important dates and deadlines?', 'List open questions or risks mentioned'];

  function emptyChat() {
    messagesEl.innerHTML = `<div class="empty"><svg class="icon"><use href="#i-sparkles"/></svg><h3>Ask your documents</h3>
      <p>Answers are grounded in this project's files and cite their sources.</p>
      <div class="suggestions">${SUGGEST.map((s) => `<button type="button" class="suggestion">${esc(s)}</button>`).join('')}</div></div>`;
  }
  messagesEl.addEventListener('click', (e) => {
    const s = e.target.closest('.suggestion');
    if (s) { $('#question').value = s.textContent; ask(); return; }
    const c = e.target.closest('[data-cite]');
    if (c) {
      const msg = c.closest('.msg');
      const src = (msg._sources || []).find((x) => x.n === Number(c.dataset.cite));
      if (src) openChunk(src);
      return;
    }
    const sc = e.target.closest('.source');
    if (sc) { const msg = sc.closest('.msg'); openChunk(msg._sources[Number(sc.dataset.idx)]); }
  });

  function sourcesHtml(sources) {
    if (!sources || !sources.length) return '';
    return `<div class="sources">${sources.map((s, i) => `
      <button type="button" class="source" data-idx="${i}">
        <span class="t"><span class="cite n">${s.n}</span><span class="name">${esc(s.filename)}</span></span>
        <span class="loc">${esc(s.location || 'chunk ' + (s.chunk_index + 1 || ''))}${s.keyword_rank && s.vector_rank ? ' · keyword + semantic' : s.vector_rank ? ' · semantic' : ' · keyword'}</span>
        <span class="snip">${esc(s.snippet || '')}</span></button>`).join('')}</div>`;
  }

  function addMessage(role, content, extra = {}) {
    if (messagesEl.querySelector('.empty')) messagesEl.innerHTML = '';
    const el = document.createElement('div');
    el.className = 'msg ' + role;
    if (role === 'user') el.innerHTML = `<div class="bubble">${esc(content)}</div>`;
    else el.innerHTML = `<div class="avatar" aria-hidden="true">DR</div><div style="flex:1;min-width:0"><div class="bubble"></div><div class="src-wrap"></div><div class="msg-meta"></div></div>`;
    messagesEl.appendChild(el);
    if (role === 'assistant') updateAssistant(el, content, extra);
    messagesEl.scrollTop = messagesEl.scrollHeight;
    return el;
  }

  function updateAssistant(el, content, { sources, error, provider, model, streaming, warning } = {}) {
    if (sources) el._sources = sources;
    const cites = new Set((el._sources || []).map((s) => s.n));
    const bubble = $('.bubble', el);
    bubble.innerHTML = content ? md.render(content, { cites }) : (streaming ? '<span class="muted">Searching documents…</span>' : '');
    if (streaming && content) bubble.lastElementChild && bubble.lastElementChild.classList.add('typing');
    if (error) bubble.insertAdjacentHTML('beforeend', `<div class="alert err" style="margin-top:8px"><svg class="icon"><use href="#i-alert"/></svg><div class="body">${esc(error)}</div></div>`);
    if (sources !== undefined) $('.src-wrap', el).innerHTML = sourcesHtml(el._sources);
    const meta = [];
    if (provider) meta.push(`<span class="badge plain">${esc(PROVIDER_NAMES[provider] || provider)} · ${esc(model)}</span>`);
    if (warning) meta.push(`<span class="badge warn" title="${esc(warning)}">keyword search only</span>`);
    if (meta.length) $('.msg-meta', el).innerHTML = meta.join('');
  }

  async function loadConversations() {
    const { items } = await api(`/projects/${PID}/conversations`);
    $('#conv-list').innerHTML = items.length ? items.map((c) => `
      <div class="conv-item" role="button" tabindex="0" data-conv="${c.id}" aria-current="${c.id === convId}">
        <svg class="icon icon-sm"><use href="#i-chat"/></svg><span class="label" title="${esc(c.title)}">${esc(c.title)}</span>
        <button class="btn btn-ghost btn-icon btn-sm del" data-del-conv="${c.id}" aria-label="Delete conversation"><svg class="icon icon-sm"><use href="#i-trash"/></svg></button>
      </div>`).join('') : '<p class="small faint" style="padding:8px">No conversations yet.</p>';
  }
  $('#conv-list').addEventListener('click', async (e) => {
    const del = e.target.closest('[data-del-conv]');
    if (del) {
      e.stopPropagation();
      if (!(await confirmDialog('Delete this conversation?', { okText: 'Delete', danger: true }))) return;
      await api(`/conversations/${del.dataset.delConv}`, { method: 'DELETE' });
      if (Number(del.dataset.delConv) === convId) newChat();
      loadConversations(); return;
    }
    const item = e.target.closest('[data-conv]');
    if (item) openConversation(Number(item.dataset.conv));
  });
  $('#conv-list').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && e.target.dataset.conv) openConversation(Number(e.target.dataset.conv));
  });

  async function openConversation(id) {
    convId = id;
    const c = await api(`/conversations/${id}`);
    messagesEl.innerHTML = '';
    c.messages.forEach((m) => {
      if (m.role === 'user') addMessage('user', m.content);
      else addMessage('assistant', m.content, { sources: m.sources, error: m.error, provider: m.provider, model: m.model });
    });
    if (!c.messages.length) emptyChat();
    $$('.conv-item').forEach((x) => x.setAttribute('aria-current', String(Number(x.dataset.conv) === id)));
    const url = new URL(location.href); url.searchParams.set('c', id); history.replaceState(null, '', url);
  }
  function newChat() {
    convId = null; emptyChat();
    $$('.conv-item').forEach((x) => x.setAttribute('aria-current', 'false'));
    const url = new URL(location.href); url.searchParams.delete('c'); history.replaceState(null, '', url);
    $('#question').focus();
  }
  root.addEventListener('click', (e) => { if (e.target.closest('[data-action="new-chat"]')) newChat(); });

  async function ask() {
    const q = $('#question').value.trim();
    if (!q || busy) return;
    busy = true; $('#send-btn').disabled = true;
    $('#question').value = ''; autosize();
    addMessage('user', q);
    const el = addMessage('assistant', '', { streaming: true });
    let text = '', meta = {}, error = '';
    try {
      const res = await fetch(`${BASE}/api/v1/projects/${PID}/chat`, {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: q, conversation_id: convId, stream: true }) });
      if (!res.ok) { const d = await res.json().catch(() => ({})); throw new Error(d.detail || res.statusText); }
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf('\n\n')) >= 0) {
          const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
          if (!chunk.startsWith('data:')) continue;
          const ev = JSON.parse(chunk.slice(5));
          if (ev.type === 'meta') {
            meta = ev; convId = ev.conversation_id;
            updateAssistant(el, text, { sources: ev.sources, provider: ev.provider, model: ev.model, streaming: true, warning: ev.warning });
            $('#chat-mode').textContent = ev.mode === 'hybrid' ? 'Hybrid search' : ev.mode === 'vector' ? 'Semantic search' : 'Keyword search';
          } else if (ev.type === 'token') {
            text += ev.text; updateAssistant(el, text, { streaming: true });
            messagesEl.scrollTop = messagesEl.scrollHeight;
          } else if (ev.type === 'error') { error = ev.message; }
        }
      }
    } catch (err) { error = err.message; }
    updateAssistant(el, text, { sources: meta.sources || [], error, provider: meta.provider, model: meta.model, warning: meta.warning });
    messagesEl.scrollTop = messagesEl.scrollHeight;
    busy = false; $('#send-btn').disabled = false; $('#question').focus();
    loadConversations();
  }
  function autosize() { const t = $('#question'); t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight, 200) + 'px'; }
  $('#question').addEventListener('input', autosize);
  $('#question').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); ask(); } });
  $('#composer').addEventListener('submit', (e) => { e.preventDefault(); ask(); });

  // Chunk viewer --------------------------------------------------------------
  async function openChunk(src) {
    const d = $('#dlg-chunk');
    $('#dlg-chunk-title').textContent = `[${src.n ?? ''}] ${src.filename}${src.location ? ' · ' + src.location : ''}`;
    $('#chunk-body').innerHTML = '<span class="spinner"></span>';
    const open = $('#chunk-open');
    if (src.kind === 'web' && src.url) { open.href = src.url; open.classList.remove('hidden'); open.lastChild.textContent = 'Open page'; }
    else { open.href = `${BASE}/api/v1/documents/${src.document_id}/download`; open.classList.remove('hidden'); open.lastChild.textContent = 'Open file'; }
    d.showModal();
    try {
      const r = await api(`/documents/${src.document_id}/chunks?around=${src.chunk_id}`);
      $('#chunk-body').innerHTML = r.items.map((c) => `
        <div class="small faint" style="margin:10px 0 4px">Chunk ${c.index + 1}${c.location ? ' · ' + esc(c.location) : ''}${c.id === src.chunk_id ? ' · <strong>cited passage</strong>' : ''}</div>
        <div class="chunk-view ${c.id === src.chunk_id ? 'focus' : ''}">${esc(c.text)}</div>`).join('');
    } catch (e) { $('#chunk-body').innerHTML = `<div class="alert err"><div class="body">${esc(e.message)}</div></div>`; }
  }

  // Documents -----------------------------------------------------------------
  const STATUS = {
    indexed: (d) => d.embedded ? '<span class="badge ok">indexed</span>' : `<span class="badge warn" title="${esc(d.error)}">keyword only</span>`,
    pending: () => '<span class="badge info pulse">queued</span>',
    processing: () => '<span class="badge info pulse">processing</span>',
    error: (d) => `<span class="badge err" title="${esc(d.error)}">error</span>`,
  };
  async function loadDocs() {
    const params = new URLSearchParams();
    const q = $('#doc-filter').value.trim(); if (q) params.set('q', q);
    const st = $('#doc-status').value; if (st) params.set('status', st);
    try {
      const r = await api(`/projects/${PID}/documents?${params}`);
      const tbody = $('#doc-table tbody');
      tbody.innerHTML = r.items.map((d) => `
        <tr>
          <td><div class="file-cell"><span class="file-icon ${esc(d.kind)}">${esc(d.kind === 'image' ? 'img' : d.kind)}</span>
            <div style="min-width:0"><div class="truncate" style="max-width:420px;font-weight:550" title="${esc(d.filename)}">${esc(d.filename)}</div>
            ${d.error ? `<div class="small ${d.status === 'error' ? '' : 'faint'} truncate" style="max-width:420px;color:${d.status === 'error' ? 'var(--err)' : ''}" title="${esc(d.error)}">${esc(d.error)}</div>` : ''}</div></div></td>
          <td class="hide-mobile"><span class="badge plain">${esc(d.origin)}</span></td>
          <td>${STATUS[d.status](d)}</td>
          <td class="hide-mobile">${d.chunk_count}${d.page_count ? ` <span class="faint small">/ ${d.page_count} p.</span>` : ''}</td>
          <td class="hide-mobile nowrap">${d.size ? fmtBytes(d.size) : '–'}</td>
          <td class="hide-mobile nowrap small muted">${timeAgo(d.created_at)}</td>
          <td class="actions">
            <button class="btn btn-ghost btn-icon btn-sm" data-doc-view="${d.id}" title="View chunks" aria-label="View chunks of ${esc(d.filename)}"><svg class="icon icon-sm"><use href="#i-eye"/></svg></button>
            ${d.kind === 'web' ? `<a class="btn btn-ghost btn-icon btn-sm" href="${esc(d.url)}" target="_blank" rel="noopener" title="Open page"><svg class="icon icon-sm"><use href="#i-link"/></svg></a>`
              : `<a class="btn btn-ghost btn-icon btn-sm" href="${BASE}/api/v1/documents/${d.id}/download" title="Download" aria-label="Download ${esc(d.filename)}"><svg class="icon icon-sm"><use href="#i-download"/></svg></a>`}
            <button class="btn btn-ghost btn-icon btn-sm" data-doc-reindex="${d.id}" title="Re-index" aria-label="Re-index ${esc(d.filename)}"><svg class="icon icon-sm"><use href="#i-refresh"/></svg></button>
            ${d.origin === 'upload' && writableSources().length ? `<button class="btn btn-ghost btn-icon btn-sm" data-doc-move="${d.id}" data-name="${esc(d.filename)}" title="Move to folder" aria-label="Move ${esc(d.filename)} to a folder"><svg class="icon icon-sm"><use href="#i-folder"/></svg></button>` : ''}
            ${d.origin !== 'archive' ? `<button class="btn btn-ghost btn-icon btn-sm btn-danger" data-doc-del="${d.id}" title="Delete" aria-label="Delete ${esc(d.filename)}"><svg class="icon icon-sm"><use href="#i-trash"/></svg></button>` : ''}
          </td>
        </tr>`).join('');
      $('#doc-empty').classList.toggle('hidden', r.items.length > 0 || q || st);
      $('#doc-table').classList.toggle('hidden', r.items.length === 0 && !q && !st);
      if (!q && !st) $('#doc-count').textContent = r.total;
      const busyDocs = r.items.some((d) => d.status === 'pending' || d.status === 'processing');
      clearTimeout(docTimer);
      if (busyDocs) docTimer = setTimeout(loadDocs, 2500);
    } catch (e) { toast(e.message, 'err'); }
  }
  let filterTimer;
  $('#doc-filter').addEventListener('input', () => { clearTimeout(filterTimer); filterTimer = setTimeout(loadDocs, 250); });
  $('#doc-status').addEventListener('change', loadDocs);
  $('#doc-table').addEventListener('click', async (e) => {
    const v = e.target.closest('[data-doc-view]');
    if (v) {
      const id = Number(v.dataset.docView);
      const d = $('#dlg-chunk');
      $('#chunk-body').innerHTML = '<span class="spinner"></span>'; d.showModal();
      const r = await api(`/documents/${id}/chunks`);
      $('#dlg-chunk-title').textContent = `${r.document.filename} · ${r.items.length} chunks`;
      $('#chunk-open').href = r.document.kind === 'web' ? r.document.url : `${BASE}/api/v1/documents/${id}/download`;
      $('#chunk-body').innerHTML = r.items.length ? r.items.map((c) => `<div class="small faint" style="margin:10px 0 4px">Chunk ${c.index + 1}${c.location ? ' · ' + esc(c.location) : ''} · ~${c.tokens} tokens</div><div class="chunk-view">${esc(c.text)}</div>`).join('')
        : `<p class="muted">${esc(r.document.error || 'No chunks yet.')}</p>`;
      return;
    }
    const mv = e.target.closest('[data-doc-move]');
    if (mv) {
      const f = $('#move-form'); f.reset(); f.doc.value = mv.dataset.docMove;
      $('#move-file').textContent = mv.dataset.name;
      $('#mv-target').innerHTML = writableSources().map((s) => `<option value="${s.id}">${esc(s.name)} · ${esc(s.path)}</option>`).join('');
      $('#dlg-move').showModal(); return;
    }
    const re = e.target.closest('[data-doc-reindex]');
    if (re) { await api(`/documents/${re.dataset.docReindex}/reindex`, { method: 'POST' }); toast('Queued for re-indexing', 'ok'); loadDocs(); return; }
    const del = e.target.closest('[data-doc-del]');
    if (del && await confirmDialog('Delete this document and its index entries?', { okText: 'Delete', danger: true })) {
      await api(`/documents/${del.dataset.docDel}`, { method: 'DELETE' }); toast('Document deleted', 'ok'); loadDocs();
    }
  });
  root.addEventListener('click', (e) => { if (e.target.closest('[data-action="refresh-docs"]')) loadDocs(); });

  $('#move-form').addEventListener('submit', async (e) => {
    if (e.submitter && e.submitter.value === 'cancel') return;
    e.preventDefault();
    const f = e.target;
    try {
      const d = await api(`/documents/${f.doc.value}/move`, { method: 'POST', body: { source_id: Number(f.dest.value), subfolder: f.subfolder.value } });
      $('#dlg-move').close(); toast(`Moved to ${d.filename}`, 'ok'); loadDocs();
    } catch (err) { toast(err.message, 'err', 8000); }
  });

  // Upload target: DocRag storage or a writable folder archive of this project
  let sourceItems = [];
  function writableSources() { return sourceItems.filter((s) => s.kind === 'folder' && s.writable); }
  function renderUploadTargets() {
    const sel = $('#upload-target'); const cur = sel.value;
    const opts = writableSources();
    sel.innerHTML = '<option value="">DocRag storage (appdata)</option>' + opts.map((s) => `<option value="${s.id}" title="${esc(s.path)}">${esc(s.name)}</option>`).join('');
    if (opts.some((s) => String(s.id) === cur)) sel.value = cur;
    $('#upload-target-row').classList.toggle('hidden', opts.length === 0);
    $('#upload-subfolder').classList.toggle('hidden', !sel.value);
  }
  $('#upload-target').addEventListener('change', renderUploadTargets);

  function upload(files) {
    if (!files.length) return;
    const fd = new FormData();
    Array.from(files).forEach((f) => fd.append('files', f));
    const target = $('#upload-target').value;
    if (target) { fd.append('source_id', target); fd.append('subfolder', $('#upload-subfolder').value.trim()); }
    const bar = $('#upload-progress'); bar.classList.remove('hidden'); bar.firstElementChild.style.width = '0';
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `${BASE}/api/v1/projects/${PID}/documents`);
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) bar.firstElementChild.style.width = (e.loaded / e.total * 100) + '%'; };
    xhr.onload = () => {
      bar.classList.add('hidden');
      let r = {}; try { r = JSON.parse(xhr.responseText); } catch (_) { /* ignore */ }
      if (xhr.status >= 400) { toast(r.detail || 'Upload failed', 'err'); return; }
      if (r.created.length) toast(`${r.created.length} file(s) added — indexing…`, 'ok');
      r.skipped.forEach((s) => toast(`${s.filename}: ${s.reason}`, 'err', 6000));
      loadDocs();
    };
    xhr.onerror = () => { bar.classList.add('hidden'); toast('Upload failed (network)', 'err'); };
    xhr.send(fd);
  }
  const dz = $('#dropzone');
  $('#file-input').addEventListener('change', (e) => { upload(e.target.files); e.target.value = ''; });
  ['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add('over'); }));
  ['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove('over'); }));
  dz.addEventListener('drop', (e) => upload(e.dataTransfer.files));
  document.addEventListener('keydown', (e) => {
    const tag = (e.target.tagName || '').toLowerCase();
    if ((e.key === 'u' || e.key === 'U') && !['input', 'textarea', 'select'].includes(tag) && !document.querySelector('dialog[open]') && !e.metaKey && !e.ctrlKey) {
      showTab('documents'); $('#file-input').click();
    }
  });
  $('#url-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    try { await api(`/projects/${PID}/documents/url`, { method: 'POST', body: { url: $('#url-input').value.trim() } });
      $('#url-input').value = ''; toast('Web page added — indexing…', 'ok'); loadDocs(); }
    catch (err) { toast(err.message, 'err'); }
  });

  // Search --------------------------------------------------------------------
  $('#search-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const q = $('#search-input').value.trim();
    const out = $('#search-results');
    out.innerHTML = '<span class="spinner"></span>';
    try {
      const r = await api(`/projects/${PID}/search?q=${encodeURIComponent(q)}&top_k=12`);
      const words = q.toLowerCase().match(/[\p{L}\p{N}]{3,}/gu) || [];
      const hl = (t) => { let s = esc(t); words.forEach((w) => { s = s.replace(new RegExp(`(${w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'gi'), '<mark>$1</mark>'); }); return s; };
      out.innerHTML = (r.warning ? `<div class="alert warn" style="margin-bottom:12px"><svg class="icon"><use href="#i-alert"/></svg><div class="body">${esc(r.warning)}</div></div>` : '') +
        (r.results.length ? `<div class="card">${r.results.map((h, i) => `
          <div class="result"><div class="row"><span class="cite">${i + 1}</span><strong class="truncate">${esc(h.filename)}</strong>
            <span class="faint small">${esc(h.location || '')}</span><span class="spacer"></span>
            ${h.keyword_rank ? `<span class="badge plain">keyword #${h.keyword_rank}</span>` : ''}${h.vector_rank ? `<span class="badge accent plain">semantic #${h.vector_rank}</span>` : ''}
            <button class="btn btn-sm btn-ghost" data-open-hit="${i}">Open</button></div>
            <div class="text">${hl(h.text)}</div></div>`).join('')}</div>`
          : '<div class="card empty"><svg class="icon"><use href="#i-search"/></svg><h3>No matches</h3><p>Try different words.</p></div>');
      out._hits = r.results;
    } catch (err) { out.innerHTML = `<div class="alert err"><div class="body">${esc(err.message)}</div></div>`; }
  });
  $('#search-results').addEventListener('click', (e) => {
    const b = e.target.closest('[data-open-hit]');
    if (b) { const h = $('#search-results')._hits[Number(b.dataset.openHit)]; openChunk({ ...h, n: Number(b.dataset.openHit) + 1 }); }
  });

  // Sources -------------------------------------------------------------------
  async function loadSources() {
    const { items } = await api(`/projects/${PID}/sources`);
    $('#src-count').textContent = items.length;
    $('#source-list').innerHTML = items.length ? items.map((s) => `
      <div class="card source-card">
        <div class="row"><svg class="icon"><use href="#i-${s.kind === 'smb' ? 'server' : 'folder'}"/></svg><h3 class="truncate">${esc(s.name)}</h3><span class="spacer"></span>
          ${s.kind === 'folder' && s.writable ? '<span class="badge plain" title="Uploads can be saved here">read/write</span>' : ''}
          <span class="badge ${s.enabled ? 'accent' : ''} plain">${s.kind === 'smb' ? 'SMB' : 'folder'}</span></div>
        <div class="path">${s.kind === 'smb' ? esc(`\\\\${s.smb_host}\\${s.smb_share}${s.path ? '\\' + s.path : ''}`) : esc(s.path)}</div>
        <div class="small muted">Sync: ${esc(s.schedule)} · last ${timeAgo(s.last_sync_at)}${s.extensions ? ' · ' + esc(s.extensions) : ''}</div>
        <div class="small ${s.last_status.startsWith('Error') ? '' : 'faint'}" style="${s.last_status.startsWith('Error') ? 'color:var(--err)' : ''}">${esc(s.last_status || 'Not synced yet')}</div>
        <div class="row row-wrap" style="margin-top:6px">
          <button class="btn btn-sm btn-primary" data-src-sync="${s.id}"><svg class="icon icon-sm"><use href="#i-refresh"/></svg>Sync now</button>
          <button class="btn btn-sm" data-src-test="${s.id}">Test</button>
          <button class="btn btn-sm" data-src-edit="${s.id}"><svg class="icon icon-sm"><use href="#i-edit"/></svg>Edit</button>
          <span class="spacer"></span>
          <button class="btn btn-sm btn-ghost btn-danger btn-icon" data-src-del="${s.id}" aria-label="Remove archive"><svg class="icon icon-sm"><use href="#i-trash"/></svg></button></div>
      </div>`).join('') : '<div class="card empty" style="grid-column:1/-1"><svg class="icon"><use href="#i-share"/></svg><h3>No archives connected</h3><p>Index a mounted folder or an SMB share and keep it in sync automatically.</p></div>';
    $('#source-list')._items = items;
    sourceItems = items; renderUploadTargets();
  }
  async function loadMappedFolders() {
    try {
      const { items } = await api('/folders');
      $('#mapped-folders').innerHTML = items.map((f) => `<option value="${esc(f.path)}">${f.writable ? 'read/write' : 'read-only'}</option>`).join('');
    } catch (_) { /* optional helper */ }
  }
  function kindFields() {
    const kind = $('#source-form').querySelector('input[name="kind"]:checked').value;
    $$('[data-kind]', $('#source-form')).forEach((el) => el.classList.toggle('hidden', el.dataset.kind !== kind));
  }
  $$('input[name="kind"]', $('#source-form')).forEach((r) => r.addEventListener('change', kindFields));
  function openSource(s) {
    const f = $('#source-form'); f.reset();
    f.id.value = s ? s.id : '';
    $('#dlg-source-title').textContent = s ? 'Edit archive' : 'Add archive';
    if (s) {
      f.name.value = s.name; f.querySelector(`input[name="kind"][value="${s.kind}"]`).checked = true;
      if (s.kind === 'folder') f.path.value = s.path; else f.smb_path.value = s.path;
      f.smb_host.value = s.smb_host; f.smb_share.value = s.smb_share; f.smb_username.value = s.smb_username;
      f.smb_password.value = s.smb_password; f.extensions.value = s.extensions; f.schedule.value = s.schedule; f.recursive.checked = s.recursive;
    }
    $$('input[name="kind"]', f).forEach((r) => (r.disabled = !!s));
    loadMappedFolders();
    kindFields(); $('#dlg-source').showModal(); f.name.focus();
  }
  $('#source-form').addEventListener('submit', async (e) => {
    if (e.submitter && e.submitter.value === 'cancel') return;
    e.preventDefault();
    const f = e.target;
    const kind = f.querySelector('input[name="kind"]:checked').value;
    const body = { name: f.name.value, path: kind === 'folder' ? f.path.value : f.smb_path.value, smb_host: f.smb_host.value,
      smb_share: f.smb_share.value, smb_username: f.smb_username.value, smb_password: f.smb_password.value,
      extensions: f.extensions.value, schedule: f.schedule.value, recursive: f.recursive.checked };
    try {
      let s;
      if (f.id.value) s = await api(`/sources/${f.id.value}`, { method: 'PATCH', body });
      else s = await api(`/projects/${PID}/sources`, { method: 'POST', body: { ...body, kind } });
      $('#dlg-source').close();
      const t = await api(`/sources/${s.id}/test`, { method: 'POST' });
      if (t.ok) { toast(`Archive reachable: ${t.files} files. Syncing…`, 'ok'); await api(`/sources/${s.id}/sync`, { method: 'POST' }); }
      else toast(t.error, 'err', 8000);
      loadSources(); setTimeout(loadSources, 3000);
    } catch (err) { toast(err.message, 'err'); }
  });
  $('#source-list').addEventListener('click', async (e) => {
    const items = $('#source-list')._items || [];
    const sync = e.target.closest('[data-src-sync]');
    if (sync) { await api(`/sources/${sync.dataset.srcSync}/sync`, { method: 'POST' }); toast('Sync started', 'ok'); setTimeout(loadSources, 2500); return; }
    const test = e.target.closest('[data-src-test]');
    if (test) {
      const t = await api(`/sources/${test.dataset.srcTest}/test`, { method: 'POST' });
      toast(t.ok ? `Reachable: ${t.files} supported files` : t.error, t.ok ? 'ok' : 'err', 7000); return;
    }
    const edit = e.target.closest('[data-src-edit]');
    if (edit) { openSource(items.find((x) => x.id === Number(edit.dataset.srcEdit))); return; }
    const del = e.target.closest('[data-src-del]');
    if (del && await confirmDialog('Remove this archive? Its documents are removed from the index (the files themselves are not touched).', { okText: 'Remove', danger: true })) {
      await api(`/sources/${del.dataset.srcDel}`, { method: 'DELETE' }); toast('Archive removed', 'ok'); loadSources();
    }
  });
  root.addEventListener('click', async (e) => {
    if (e.target.closest('[data-action="add-source"]')) openSource(null);
    if (e.target.closest('[data-action="delete-project"]')) {
      if (!(await confirmDialog(`Delete project "${project.name}" with all its documents and conversations?`, { okText: 'Delete project', danger: true }))) return;
      await api(`/projects/${PID}`, { method: 'DELETE' }); location.href = BASE + '/';
    }
  });

  // Init ----------------------------------------------------------------------
  (async function init() {
    try { await loadProject(); } catch (e) { toast(e.message, 'err'); }
    const params = new URLSearchParams(location.search);
    const tab = params.get('tab') || (project && project.stats.documents === 0 && project.stats.sources === 0 ? 'documents' : 'chat');
    await loadConversations().catch(() => {});
    await loadSources().catch(() => {});
    if (params.get('c')) openConversation(Number(params.get('c'))).catch(() => newChat());
    else emptyChat();
    showTab(tab);
  })();
})();
