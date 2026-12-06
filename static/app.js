(() => {
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const api = async (path, body) => {
    const res = await fetch(path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : undefined);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    return data;
  };
  const SEV = ['critical', 'major', 'minor', 'info'];
  const SEV_COLOR = { critical: '#ff6b6b', major: '#f0883e', minor: '#e3b341', info: '#58a6ff' };
  const VERDICT = { request_changes: '● Changes requested', comment: '● Comments', approve: '✓ Approved' };
  const timeAgo = (ts) => {
    const s = (Date.now() - ts) / 1000;
    return s < 60 ? 'just now' : s < 3600 ? `${Math.round(s / 60)}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago` : new Date(ts).toLocaleDateString();
  };

  let mode = 'samples';
  let samples = [];
  let picked = null;
  let current = null;
  const filter = new Set(SEV);

  // ---------- status + history ----------
  async function loadStatus() {
    const s = await api('/api/status');
    $('#pills').innerHTML = `
      <span class="pill ${s.llm ? 'on' : ''}"><i></i>LLM: ${s.llm || 'off · rules only'}</span>
      <span class="pill ${s.github ? 'on' : ''}"><i></i>GitHub: ${s.github ? 'connected' : 'public only'}</span>
      <span class="pill"><i style="background:var(--brand)"></i>${s.stats.reviews} reviews · ${s.stats.cacheHits} cache hits</span>`;
    $('#llmLabel').title = s.llm ? `Uses ${s.llm}` : 'Set OPENAI_API_KEY, AZURE_OPENAI_* or ANTHROPIC_API_KEY to enable';
    if (!s.llm) { $('#useLLM').checked = false; $('#useLLM').disabled = true; $('#llmLabel').style.opacity = 0.55; }
  }
  async function loadHistory() {
    const h = await api('/api/reviews');
    $('#history').innerHTML = h.length ? h.map((r) => `
      <li data-id="${r.id}" class="${current && current.id === r.id ? 'on' : ''}">
        <div class="t"><i class="dot ${r.verdict}"></i><span>${esc(r.title)}</span></div>
        <div class="m">risk ${r.risk} · ${r.counts.critical + r.counts.major + r.counts.minor + r.counts.info} issues · ${timeAgo(r.createdAt)}</div>
      </li>`).join('') : '<li class="muted small" style="cursor:default">No reviews yet</li>';
  }

  // ---------- input ----------
  async function loadSamples() {
    samples = await api('/api/samples');
    $('#samples').innerHTML = samples.map((s, i) => {
      const files = [...s.diff.matchAll(/^diff --git a\/(\S+)/gm)].map((m) => m[1]);
      const add = (s.diff.match(/^\+(?!\+\+)/gm) || []).length;
      const del = (s.diff.match(/^-(?!--)/gm) || []).length;
      return `<button class="sample ${i === 0 ? 'on' : ''}" data-i="${i}"><b>${esc(s.name)}</b>
        <div class="files">${files.map(esc).join('<br>')}</div>
        <div class="delta"><span class="add-c">+${add}</span> <span class="del-c">−${del}</span></div></button>`;
    }).join('');
    picked = samples[0];
  }
  $('#samples').onclick = (e) => {
    const b = e.target.closest('.sample');
    if (!b) return;
    document.querySelectorAll('.sample').forEach((x) => x.classList.toggle('on', x === b));
    picked = samples[Number(b.dataset.i)];
  };
  $('#modeTabs').onclick = (e) => {
    const b = e.target.closest('button');
    if (!b) return;
    mode = b.dataset.mode;
    document.querySelectorAll('#modeTabs button').forEach((x) => x.classList.toggle('on', x === b));
    document.querySelectorAll('.mode').forEach((m) => (m.hidden = m.dataset.mode !== mode));
  };

  async function run() {
    const btn = $('#runBtn');
    $('#error').hidden = true;
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span>Reviewing…';
    try {
      const useLLM = $('#useLLM').checked;
      const repoPath = $('#useCtx').checked ? $('#repoPath').value.trim() : null;
      let res;
      if (mode === 'pr') res = await api('/api/review/pr', { url: $('#prUrl').value, useLLM });
      else if (mode === 'paste') res = await api('/api/review', { diff: $('#diffInput').value, repoPath, useLLM });
      else res = await api('/api/review', { diff: picked.diff, repoPath, useLLM, title: picked.name });
      show(res);
      loadHistory(); loadStatus();
    } catch (err) {
      $('#error').hidden = false;
      $('#error').textContent = err.message;
    } finally {
      btn.disabled = false;
      btn.innerHTML = '<svg viewBox="0 0 24 24"><path d="M5 3l14 9-14 9z"/></svg>Run review';
    }
  }
  $('#runBtn').onclick = run;
  $('#newBtn').onclick = () => { current = null; $('#resultView').hidden = true; $('#inputView').hidden = false; loadHistory(); };
  $('#history').onclick = async (e) => {
    const li = e.target.closest('li[data-id]');
    if (li) show(await api(`/api/reviews/${li.dataset.id}`));
  };

  // ---------- result ----------
  function show(r) {
    current = r;
    $('#inputView').hidden = true;
    $('#resultView').hidden = false;
    const v = $('#verdict');
    v.className = `verdict ${r.verdict}`;
    v.textContent = VERDICT[r.verdict];
    $('#rTitle').textContent = r.title;
    $('#rSummary').textContent = r.summary;
    const e = r.engine;
    $('#engine').innerHTML = [
      `${r.stats.files} files`, `+${r.stats.additions} −${r.stats.deletions}`,
      `rules ✓`, e.llm ? `${e.llm} ${e.llmMs} ms` : 'LLM off', e.llmError ? `LLM error → rules only` : null,
      e.contextChunks ? `${e.contextChunks} repo chunks indexed` : null, `${e.totalMs} ms`, r.cached ? 'cache hit' : null,
    ].filter(Boolean).map((x) => `<span>${esc(x)}</span>`).join('');
    const g = $('#gFg');
    const col = r.risk >= 60 ? '#ff6b6b' : r.risk >= 25 ? '#f0883e' : r.risk > 0 ? '#e3b341' : '#3fb950';
    g.style.stroke = col;
    requestAnimationFrame(() => (g.style.strokeDashoffset = String(157.08 * (1 - r.risk / 100))));
    $('#riskNum').textContent = r.risk;
    $('#riskNum').style.color = col;
    renderFilters();
    renderFiles();
    renderContext();
    document.querySelectorAll('#history li').forEach((li) => li.classList.toggle('on', li.dataset.id === r.id));
    window.scrollTo({ top: 0 });
  }

  function renderFilters() {
    const r = current;
    const cats = Object.entries(r.byCategory).map(([c, n]) => `<span class="fchip" style="cursor:default">${esc(c)} <span class="n">${n}</span></span>`).join('');
    $('#filters').innerHTML = SEV.map((s) => `<button class="fchip ${filter.has(s) ? 'on' : ''}" data-sev="${s}"><i style="background:${SEV_COLOR[s]}"></i>${s} <span class="n">${r.counts[s]}</span></button>`).join('')
      + (cats ? `<span style="width:12px"></span>${cats}` : '');
  }
  $('#filters').onclick = (e) => {
    const b = e.target.closest('[data-sev]');
    if (!b) return;
    const s = b.dataset.sev;
    if (filter.has(s)) filter.delete(s); else filter.add(s);
    renderFilters(); renderFiles();
  };

  function renderFiles() {
    const r = current;
    const byLine = {};
    for (const f of r.findings) {
      if (!filter.has(f.severity)) continue;
      (byLine[`${f.path}:${f.line}`] ||= []).push(f);
    }
    const html = r.files.map((file) => {
      const issues = r.findings.filter((f) => f.path === file.path).length;
      let rows = '';
      for (const h of file.hunks) {
        rows += `<tr class="hunk"><td colspan="4">${esc(h.header)}</td></tr>`;
        for (const ln of h.lines) {
          const notes = ln.k === 'add' ? byLine[`${file.path}:${ln.n}`] : null;
          const worst = notes ? notes.map((n) => n.severity).sort((a, b) => SEV.indexOf(a) - SEV.indexOf(b))[0] : null;
          rows += `<tr class="${ln.k} ${notes ? `flagged sev-${worst}` : ''}"><td class="ln">${ln.o ?? ''}</td><td class="ln">${ln.n ?? ''}</td>
            <td class="sg">${ln.k === 'add' ? '+' : ln.k === 'del' ? '−' : ''}</td><td>${esc(ln.t) || ' '}</td></tr>`;
          if (notes) {
            rows += `<tr class="note"><td colspan="4">${notes.map((n, i) => `
              <div class="finding sev-${n.severity}" style="animation-delay:${i * 60}ms">
                <div class="f-top"><span class="sev">${n.severity}</span><span>${esc(n.category)}</span><span>· ${esc(n.rule)}</span>
                  <span class="src">${n.source === 'llm' ? '✦ AI' : 'rule'}</span></div>
                <div class="f-msg">${esc(n.message)}</div>
                ${n.suggestion ? `<div class="f-fix"><b>Suggestion:</b> ${esc(n.suggestion)}</div>` : ''}
              </div>`).join('')}</td></tr>`;
          }
        }
      }
      return `<div class="file card">
        <div class="fhead"><b>${esc(file.path)}</b><span class="st">${esc(file.status)}</span><span class="st">${esc(file.language)}</span>
          <span class="issues">${issues ? `${issues} issue${issues > 1 ? 's' : ''}` : 'no issues'}</span>
          <span class="delta"><span class="add-c">+${file.additions}</span> <span class="del-c">−${file.deletions}</span></span></div>
        <table class="diff"><colgroup><col style="width:50px"><col style="width:50px"><col style="width:20px"><col></colgroup>${rows}</table></div>`;
    }).join('');
    $('#files').innerHTML = (r.findings.length ? '' : '<div class="card clean"><div class="big">🎉</div><b>No issues found.</b><br>Clean change – approved by the automated checks.</div>') + html;
  }

  function renderContext() {
    const c = current.context;
    $('#ctxPanel').hidden = false;
    $('#ctxList').innerHTML = c.length ? c.map((x) => `
      <div class="ctx-item">
        <div class="h"><span>${esc(x.path)}:${x.start}</span><span class="muted">bm25 ${x.score}</span></div>
        <div class="terms">${x.matched.map((m) => `<span>${esc(m)}</span>`).join('')}</div>
        <pre>${esc(x.snippet)}</pre>
      </div>`).join('') : '<p class="muted small">No repository context was used. Tick “Retrieve related code” and give a local repo path to let the reviewer see code outside the diff.</p>';
  }

  loadStatus();
  loadSamples();
  loadHistory();
})();
