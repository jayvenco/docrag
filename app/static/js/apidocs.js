(function () {
  'use strict';
  const { esc, BASE, $ } = window.DocRag;
  const base = location.origin + BASE + '/api/v1';
  $('#api-base-url').textContent = base;
  $('#api-example').textContent = `TOKEN=drg_…\nBASE=${base}\n\ncurl -s -H "Authorization: Bearer $TOKEN" $BASE/projects\n\ncurl -s -X POST -H "Authorization: Bearer $TOKEN" \\\n  -H "Content-Type: application/json" \\\n  -d '{"question":"What is the notice period?"}' \\\n  $BASE/projects/1/chat`;

  function schemaToText(s, spec, depth = 0) {
    if (!s) return '';
    if (s.$ref) s = spec.components.schemas[s.$ref.split('/').pop()];
    if (s.anyOf) return s.anyOf.map((x) => schemaToText(x, spec, depth)).filter(Boolean).join(' | ');
    if (s.type === 'array') return schemaToText(s.items, spec, depth) + '[]';
    if (s.type === 'object' && s.properties && depth < 1) {
      const req = new Set(s.required || []);
      return '{\n' + Object.entries(s.properties).map(([k, v]) => `  ${k}${req.has(k) ? '' : '?'}: ${schemaToText(v, spec, depth + 1)}`).join('\n') + '\n}';
    }
    if (s.type === 'object' && s.properties) return 'object';
    return s.type || (s.title ? s.title : 'any');
  }

  fetch(BASE + '/api/openapi.json').then((r) => r.json()).then((spec) => {
    const groups = {};
    Object.entries(spec.paths).forEach(([path, ops]) => {
      Object.entries(ops).forEach(([method, op]) => {
        const tag = (op.tags && op.tags[0]) || 'Other';
        (groups[tag] = groups[tag] || []).push({ path, method, op });
      });
    });
    $('#endpoints').innerHTML = Object.entries(groups).map(([tag, eps]) => `
      <h2 style="margin:20px 0 10px">${esc(tag)}</h2>
      ${eps.map(({ path, method, op }) => {
        const params = (op.parameters || []).map((p) => `<tr><td class="mono">${esc(p.name)}</td><td>${esc(p.in)}</td><td>${p.required ? 'yes' : ''}</td><td class="mono small">${esc(schemaToText(p.schema, spec))}</td><td class="small">${esc(p.description || '')}</td></tr>`).join('');
        let body = '';
        const content = op.requestBody && op.requestBody.content;
        if (content) {
          const [ct, c] = Object.entries(content)[0];
          body = `<p class="small" style="margin:10px 0 4px"><strong>Body</strong> <code>${esc(ct)}</code></p><pre><code>${esc(schemaToText(c.schema, spec))}</code></pre>`;
        }
        return `<details class="endpoint"><summary><span class="method ${method}">${method.toUpperCase()}</span><span class="path">${esc(path)}</span><span class="muted small truncate">${esc(op.summary || '')}</span></summary>
          <div class="body">${op.description ? `<p class="small">${esc(op.description)}</p>` : ''}
          ${params ? `<table class="table"><thead><tr><th>Parameter</th><th>In</th><th>Required</th><th>Type</th><th>Description</th></tr></thead><tbody>${params}</tbody></table>` : ''}
          ${body}<p class="small faint" style="margin:8px 0 0">Responses: ${Object.keys(op.responses || {}).join(', ')}</p></div></details>`;
      }).join('')}`).join('');
  }).catch(() => { $('#endpoints').innerHTML = '<div class="alert err"><div class="body">Could not load the OpenAPI spec.</div></div>'; });
})();
