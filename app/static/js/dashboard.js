(function () {
  'use strict';
  const { api, esc, BASE, toast, $, timeAgo } = window.DocRag;

  function badge(el, ok, text) { el.className = 'badge ' + (ok ? 'ok' : 'err'); el.textContent = text; }

  async function loadStatus() {
    try {
      const s = await api('/status');
      $('[data-stat="projects"]').textContent = s.counts.projects;
      $('[data-stat="documents"]').textContent = s.counts.documents;
      $('[data-stat="chunks"]').textContent = s.counts.chunks.toLocaleString();
      $('[data-stat="queue"]').textContent = s.queue.queued;
      badge($('#st-qdrant'), s.qdrant.ok, s.qdrant.ok ? 'online' : 'offline');
      $('#st-qdrant-d').textContent = s.qdrant.ok
        ? `${s.qdrant.points ?? 0} vectors${s.qdrant.vector_size ? ' · ' + s.qdrant.vector_size + ' dims' : ''} · ${s.qdrant.url}`
        : `Unreachable at ${s.qdrant.url}`;
      badge($('#st-ollama'), s.ollama.ok, s.ollama.ok ? 'online' : 'offline');
      const embedOk = s.ollama.models.some((m) => m.split(':')[0] === s.index.embedding_model.split(':')[0]);
      $('#st-ollama-d').textContent = s.ollama.ok
        ? `${s.index.embedding_model}${embedOk ? '' : ' (not pulled yet)'} · ${s.counts.unembedded} waiting`
        : `Unreachable at ${s.ollama.url} — keyword search still works`;
      const names = { ollama: 'Ollama', openai: 'OpenAI', anthropic: 'Claude' };
      $('#st-llm').textContent = names[s.llm_provider] || s.llm_provider;
      $('#st-llm-d').textContent = 'Default for new questions · change in Settings';
      if (s.index.needs_reindex) {
        $('#reindex-banner').classList.remove('hidden');
        $('#reindex-text').textContent = `The embedding model changed (${s.index.indexed_model || '?'} → ${s.index.embedding_model}). Vectors must be rebuilt for semantic search.`;
      }
    } catch (e) { toast(e.message, 'err'); }
  }

  async function loadProjects() {
    const grid = $('#project-grid');
    try {
      const { items } = await api('/projects');
      grid.innerHTML = items.map((p) => `
        <a class="card project-card" href="${BASE}/projects/${p.id}" style="--pc:${esc(p.color)}">
          <div class="row"><h3 class="truncate">${esc(p.name)}</h3><span class="spacer"></span>
            ${p.stats.pending ? `<span class="badge info pulse">indexing ${p.stats.pending}</span>` : ''}
            ${p.stats.errors ? `<span class="badge err">${p.stats.errors} errors</span>` : ''}</div>
          <div class="desc">${esc(p.description || 'No description')}</div>
          <div class="meta"><span><svg class="icon icon-sm"><use href="#i-file"/></svg>${p.stats.documents} docs</span>
            <span><svg class="icon icon-sm"><use href="#i-chat"/></svg>${p.stats.conversations} chats</span>
            <span><svg class="icon icon-sm"><use href="#i-refresh"/></svg>${timeAgo(p.updated_at)}</span></div>
        </a>`).join('') + `<button class="new-card" data-action="new-project"><svg class="icon"><use href="#i-plus"/></svg>New project</button>`;
    } catch (e) { grid.innerHTML = `<div class="alert err"><div class="body">${esc(e.message)}</div></div>`; }
  }

  document.addEventListener('click', async (e) => {
    if (!e.target.closest('[data-action="reindex"]')) return;
    try { const r = await api('/index/reindex', { method: 'POST' }); toast(`Re-indexing ${r.queued} documents`, 'ok'); $('#reindex-banner').classList.add('hidden'); }
    catch (err) { toast(err.message, 'err'); }
  });

  if (new URLSearchParams(location.search).get('welcome')) toast('Password saved. Welcome to DocRag!', 'ok');
  loadStatus(); loadProjects();
  setInterval(() => { if (!document.hidden) { loadStatus(); loadProjects(); } }, 15000);
})();
