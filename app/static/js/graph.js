(function () {
  'use strict';
  // Knowledge graph tab: build status, query mode and an interactive entity graph (no libraries).
  const { api, esc, toast, confirmDialog, $ } = window.DocRag;
  const root = $('#project-root');
  if (!root || !$('#panel-graph')) return;
  const PID = Number(root.dataset.projectId);
  const TYPES = ['person', 'organization', 'location', 'event', 'product', 'concept', 'date', 'document', 'other'];
  const SVGNS = 'http://www.w3.org/2000/svg';
  let pollTimer = null;
  let loadedView = false;
  let state = null;

  // Status --------------------------------------------------------------------
  async function loadStatus() {
    try { state = await api(`/projects/${PID}/graph/status`); } catch (err) { toast(err.message, 'err'); return; }
    $('#graph-off').classList.toggle('hidden', state.enabled);
    $('#graph-on').classList.toggle('hidden', !state.enabled);
    if (!state.enabled) {
      $('#graph-estimate').textContent = state.chunks
        ? `${state.chunks} chunks → about ${state.chunks} model calls${state.model ? ` with ${state.model}` : ''}.` : '';
      return;
    }
    const doneCount = state.processed + state.failed;
    $('#graph-bar').style.width = state.chunks ? `${Math.round((100 * doneCount) / state.chunks)}%` : '0';
    const busy = state.running || state.queued;
    $('#graph-stats').innerHTML = [
      `<span><strong>${state.entities}</strong> entities</span>`,
      `<span><strong>${state.relations}</strong> relationships</span>`,
      `<span>${state.processed} of ${state.chunks} chunks processed</span>`,
      state.failed ? `<span class="badge warn">${state.failed} failed</span>` : '',
      busy ? '<span class="badge info pulse">extracting…</span>' : (state.remaining ? `<span class="badge warn">${state.remaining} waiting</span>` : ''),
      state.model ? `<span class="faint">model: ${esc(state.provider)} · ${esc(state.model)}</span>` : '',
    ].filter(Boolean).join('<span class="faint">·</span>');
    const errBox = $('#graph-error');
    errBox.classList.toggle('hidden', !state.last_error);
    $('.body', errBox).textContent = state.last_error ? `Last problem: ${state.last_error}` : '';
    $('#graph-mode').value = state.query_mode;
    clearTimeout(pollTimer);
    if (busy && !$('#panel-graph').classList.contains('hidden')) pollTimer = setTimeout(refresh, 4000);
  }
  async function refresh() {
    const before = state ? state.entities : -1;
    await loadStatus();
    if (state && state.enabled && (!loadedView || state.entities !== before)) loadView($('#graph-q').value.trim());
  }

  document.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-graph]');
    if (!b || !root.contains(b)) return;
    const action = b.dataset.graph;
    try {
      if (action === 'build') {
        await api(`/projects/${PID}/graph/build`, { method: 'POST' });
        toast('Building the knowledge graph in the background', 'ok');
      } else if (action === 'retry') {
        await api(`/projects/${PID}/graph/build?retry_failed=true`, { method: 'POST' });
        toast('Extraction continues', 'ok');
      } else if (action === 'clear') {
        if (!(await confirmDialog('Delete the knowledge graph of this project? Chat goes back to chunks only. Extraction results stay cached, so rebuilding unchanged documents is quick.', { okText: 'Delete graph' }))) return;
        await api(`/projects/${PID}/graph`, { method: 'DELETE' });
        loadedView = false;
        $('#graph-canvas').innerHTML = '';
        toast('Knowledge graph deleted', 'ok');
      }
      refresh();
    } catch (err) { toast(err.message, 'err', 7000); }
  });

  $('#graph-mode').addEventListener('change', async (e) => {
    try {
      await api(`/projects/${PID}`, { method: 'PATCH', body: { query_mode: e.target.value } });
      toast('Chat retrieval mode saved', 'ok');
    } catch (err) { toast(err.message, 'err'); }
  });

  // Graph view ----------------------------------------------------------------
  $('#graph-search').addEventListener('submit', (e) => { e.preventDefault(); loadView($('#graph-q').value.trim()); });
  $('#graph-legend').innerHTML = TYPES.map((t) => `<span><i class="gt-${t}"></i>${t}</span>`).join('');

  async function loadView(q) {
    let data;
    try { data = await api(`/projects/${PID}/graph?limit=150${q ? `&q=${encodeURIComponent(q)}` : ''}`); }
    catch (err) { toast(err.message, 'err'); return; }
    loadedView = true;
    draw(data, q);
  }

  function layout(nodes, edges, w, h) {
    // Small force-directed layout: repulsion between all nodes, springs on edges, pull to the centre.
    const idx = new Map(nodes.map((n, i) => [n.id, i]));
    const links = edges.map((e) => [idx.get(e.source), idx.get(e.target)]).filter(([a, b]) => a !== undefined && b !== undefined);
    nodes.forEach((n, i) => {
      const a = (i / nodes.length) * Math.PI * 2;
      const r = Math.min(w, h) * 0.35 * Math.sqrt((i + 1) / nodes.length);
      n.x = w / 2 + r * Math.cos(a); n.y = h / 2 + r * Math.sin(a); n.vx = 0; n.vy = 0;
    });
    const k = Math.sqrt((w * h) / Math.max(nodes.length, 1)) * 0.6;
    for (let it = 0; it < 260; it++) {
      const t = 1 - it / 260;
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          const a = nodes[i], b = nodes[j];
          let dx = a.x - b.x, dy = a.y - b.y;
          const d2 = dx * dx + dy * dy || 0.01;
          const f = (k * k) / d2;
          dx *= f; dy *= f;
          a.vx += dx; a.vy += dy; b.vx -= dx; b.vy -= dy;
        }
      }
      links.forEach(([i, j]) => {
        const a = nodes[i], b = nodes[j];
        const dx = b.x - a.x, dy = b.y - a.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 0.01;
        const f = (d - k) / d * 0.08;
        a.vx += dx * f; a.vy += dy * f; b.vx -= dx * f; b.vy -= dy * f;
      });
      nodes.forEach((n) => {
        n.vx += (w / 2 - n.x) * 0.01; n.vy += (h / 2 - n.y) * 0.01;
        const v = Math.sqrt(n.vx * n.vx + n.vy * n.vy) || 1;
        const max = 12 * t + 0.5;
        n.x += (n.vx / v) * Math.min(v, max); n.y += (n.vy / v) * Math.min(v, max);
        n.vx *= 0.5; n.vy *= 0.5;
      });
    }
    // fit the result into the canvas (disconnected groups drift apart)
    const xs = nodes.map((n) => n.x), ys = nodes.map((n) => n.y);
    const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
    const pad = 40, labelRoom = 120;
    const s = Math.min((w - 2 * pad - labelRoom) / Math.max(maxX - minX, 1), (h - 2 * pad) / Math.max(maxY - minY, 1), 1.5);
    const ox = (w - labelRoom - (maxX - minX) * s) / 2, oy = (h - (maxY - minY) * s) / 2;
    nodes.forEach((n) => { n.x = ox + (n.x - minX) * s; n.y = oy + (n.y - minY) * s; });
    return links;
  }

  function el(name, attrs) {
    const node = document.createElementNS(SVGNS, name);
    Object.entries(attrs || {}).forEach(([key, v]) => node.setAttribute(key, v));
    return node;
  }

  function draw(data, q) {
    const box = $('#graph-canvas');
    box.innerHTML = '';
    if (!data.nodes.length) {
      box.innerHTML = `<div class="empty"><h3>${q ? 'No matching entities' : 'No entities yet'}</h3><p>${q ? 'Try another name.' : 'They appear here while chunks are processed.'}</p></div>`;
      return;
    }
    const w = box.clientWidth || 800, h = box.clientHeight || 560;
    const nodes = data.nodes.map((n) => ({ ...n }));
    const links = layout(nodes, data.edges, w, h);
    const svg = el('svg', { viewBox: `0 0 ${w} ${h}`, role: 'img' });
    const g = el('g');
    svg.appendChild(g);
    const maxDeg = Math.max(...nodes.map((n) => n.degree), 1);
    const lines = links.map(([i, j]) => {
      const line = el('line', { x1: nodes[i].x, y1: nodes[i].y, x2: nodes[j].x, y2: nodes[j].y });
      line._ends = [nodes[i].id, nodes[j].id];
      g.appendChild(line);
      return line;
    });
    const labelled = new Set(nodes.slice().sort((a, b) => b.degree - a.degree).slice(0, 40).map((n) => n.id));
    const groups = nodes.map((n) => {
      const r = 4 + 9 * Math.sqrt(n.degree / maxDeg);
      const node = el('g', { class: 'node', transform: `translate(${n.x},${n.y})`, tabindex: '0', role: 'button', 'aria-label': `${n.name} (${n.type})` });
      node.appendChild(el('circle', { r, class: `gt-${TYPES.includes(n.type) ? n.type : 'other'}` }));
      const label = el('text', { x: r + 3, y: 4 });
      label.textContent = n.name.length > 28 ? n.name.slice(0, 27) + '…' : n.name;
      if (!labelled.has(n.id)) label.style.display = 'none';
      node.appendChild(label);
      const title = el('title'); title.textContent = `${n.name} · ${n.type}`; node.appendChild(title);
      node._id = n.id; node._label = label;
      node.addEventListener('click', () => select(n.id));
      node.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); select(n.id); } });
      g.appendChild(node);
      return node;
    });
    box.appendChild(svg);

    function select(id) {
      const near = new Set([id]);
      lines.forEach((l) => { if (l._ends.includes(id)) l._ends.forEach((x) => near.add(x)); });
      lines.forEach((l) => l.classList.toggle('dim', !l._ends.includes(id)));
      groups.forEach((gr) => {
        gr.classList.toggle('dim', !near.has(gr._id));
        gr.classList.toggle('sel', gr._id === id);
        gr._label.style.display = near.has(gr._id) || labelled.has(gr._id) ? '' : 'none';
      });
      showEntity(id);
    }

    // pan and zoom
    let view = { x: 0, y: 0, s: 1 }, drag = null;
    const apply = () => g.setAttribute('transform', `translate(${view.x},${view.y}) scale(${view.s})`);
    svg.addEventListener('wheel', (ev) => {
      ev.preventDefault();
      const rect = svg.getBoundingClientRect();
      const mx = ((ev.clientX - rect.left) / rect.width) * w, my = ((ev.clientY - rect.top) / rect.height) * h;
      const f = ev.deltaY < 0 ? 1.15 : 1 / 1.15;
      const s = Math.min(6, Math.max(0.3, view.s * f));
      view.x = mx - ((mx - view.x) * s) / view.s; view.y = my - ((my - view.y) * s) / view.s; view.s = s;
      apply();
    }, { passive: false });
    svg.addEventListener('pointerdown', (ev) => {
      if (ev.target.closest('.node')) return;
      drag = { x: ev.clientX, y: ev.clientY, vx: view.x, vy: view.y };
      svg.classList.add('dragging'); svg.setPointerCapture(ev.pointerId);
    });
    svg.addEventListener('pointermove', (ev) => {
      if (!drag) return;
      const rect = svg.getBoundingClientRect();
      view.x = drag.vx + ((ev.clientX - drag.x) / rect.width) * w;
      view.y = drag.vy + ((ev.clientY - drag.y) / rect.height) * h;
      apply();
    });
    svg.addEventListener('pointerup', () => { drag = null; svg.classList.remove('dragging'); });
    svg.addEventListener('dblclick', () => { view = { x: 0, y: 0, s: 1 }; apply(); groups.forEach((gr) => { gr.classList.remove('dim', 'sel'); gr._label.style.display = labelled.has(gr._id) ? '' : 'none'; }); lines.forEach((l) => l.classList.remove('dim')); });
    if (data.total_entities > nodes.length) {
      const note = document.createElement('div');
      note.className = 'small faint';
      note.style.cssText = 'position:absolute;left:10px;bottom:8px';
      note.textContent = `Showing ${nodes.length} of ${data.total_entities} entities · scroll to zoom, drag to pan, double-click to reset`;
      box.appendChild(note);
    }
  }

  async function showEntity(id) {
    const box = $('#graph-detail');
    let d;
    try { d = await api(`/projects/${PID}/graph/entities/${id}`); } catch (err) { toast(err.message, 'err'); return; }
    const rels = d.relations.slice(0, 40).map((r) => `<li><button type="button" class="link" data-entity="${r.entity_id}">${esc(r.name)}</button>
      <span class="badge plain">${esc(r.type)}</span>${r.keywords ? ` <span class="small faint">${esc(r.keywords)}</span>` : ''}
      <div class="small muted">${esc(r.description)}</div></li>`).join('');
    const seen = new Set();
    const docs = d.mentions.filter((m) => { const key = m.filename + '|' + m.location; if (seen.has(key)) return false; seen.add(key); return true; })
      .slice(0, 20).map((m) => `<li><strong class="small">${esc(m.filename)}</strong>${m.location ? ` <span class="small faint">${esc(m.location)}</span>` : ''}
      <div class="small muted">${esc(m.description)}</div></li>`).join('');
    box.innerHTML = `<h3>${esc(d.name)}</h3><span class="badge plain"><i class="gt-${esc(d.type)}" style="display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:4px"></i>${esc(d.type)}</span>
      <p class="small" style="margin:10px 0">${esc(d.description) || '<span class="muted">No description.</span>'}</p>
      ${rels ? `<h4 class="small">Relationships (${d.relations.length})</h4><ul>${rels}</ul>` : ''}
      ${docs ? `<h4 class="small" style="margin-top:14px">Mentioned in</h4><ul>${docs}</ul>` : ''}`;
  }
  $('#graph-detail').addEventListener('click', (e) => {
    const b = e.target.closest('[data-entity]');
    if (!b) return;
    const id = Number(b.dataset.entity);
    const node = Array.from(document.querySelectorAll('#graph-canvas .node')).find((n) => n._id === id);
    if (node) node.dispatchEvent(new MouseEvent('click')); else showEntity(id);
  });

  // Tab activation ------------------------------------------------------------
  function onShow() { refresh(); }
  $('#tab-graph').addEventListener('click', onShow);
  if (new URLSearchParams(location.search).get('tab') === 'graph') setTimeout(onShow, 50);
})();
