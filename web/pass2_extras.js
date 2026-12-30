(function () {
  'use strict';

  const compare = {
    secondaryPath: '',
    secondaryName: '',
    secondaryLines: null,
    loadedFor: '',
    token: 0,
    pageLimit: 400,
    speaker: '',
    diffOnly: false
  };

  function byId(id) {
    return document.getElementById(id);
  }

  function normalize(value) {
    return String(value || '').normalize('NFKC').trim().toLowerCase();
  }

  function splitIds(value) {
    return String(value || '').replace(/,/g, ' ').split(/\s+/).filter(Boolean);
  }

  function splitNames(value) {
    return String(value || '').split(',').map(s => s.trim()).filter(Boolean);
  }

  function preflightButton(fid) {
    return `
      <span class="preflight-id-actions">
        <button class="xs ghost" onclick="Pass2Extras.forceId('${fid}')">+ Force ID</button>
        <button class="xs danger" onclick="Pass2Extras.excludeId('${fid}')">+ Exclude</button>
      </span>`;
  }

  let preflightToken = 0;

  function invalidatePreflight() {
    preflightToken++;
    byId('preflight-results')?.classList.add('hidden');
    byId('preflight-badge')?.classList.add('hidden');
    const button = byId('btn-preflight');
    if (button) button.disabled = false;
  }

  function renderPreflight(data) {
    const results = byId('preflight-results');
    const badge = byId('preflight-badge');
    if (!results) return;
    const ambiguous = data.ambiguous_aliases || [];
    const conflicts = data.variant_conflicts || [];
    const jpOnly = data.jp_only_servants || [];
    const warnings = data.warnings || [];
    const findings = ambiguous.length + conflicts.length + jpOnly.length;
    if (badge) {
      badge.textContent = data.incomplete ? 'Incomplete cache' : findings ? `${findings} finding${findings === 1 ? '' : 's'}` : 'Clear';
      badge.classList.remove('hidden');
      badge.classList.toggle('danger', findings > 0);
      badge.classList.toggle('warn', findings === 0);
    }

    const ambiguousHtml = ambiguous.map(row => `
      <div class="preflight-row">
        <div><code>${esc(row.alias)}</code> <span class="hint">bound to ${row.figure_ids.length} figure IDs</span></div>
        <div class="preflight-id-list">
          ${row.figure_ids.slice(0, 6).map(fid => `<span class="preflight-id-chip"><code>${esc(fid)}</code>${preflightButton(esc(fid))}</span>`).join('')}
          ${row.figure_ids.length > 6 ? `<span class="hint">+${row.figure_ids.length - 6} more</span>` : ''}
        </div>
      </div>`).join('');

    const conflictHtml = conflicts.map(row => `
      <div class="preflight-row">
        <div><code>${esc(row.figure_id)}</code> <span class="hint">owned by servant ${esc(row.owners.join(', '))}</span></div>
        <div class="hint">${esc((row.names || []).join(', '))}</div>
        <div>${preflightButton(esc(row.figure_id))}</div>
      </div>`).join('');

    const jpHtml = jpOnly.map(row => `
      <div class="preflight-row">
        <div><b>${esc(row.name)}</b> <code>${esc(row.id)}</code></div>
        <div class="hint">Not in this region yet — enable “Merge JP-only scripts” for catch-up.</div>
      </div>`).join('');

    results.classList.remove('hidden');
    results.innerHTML = `
      <div class="preflight-stats">
        <div class="analytics-stat"><span>Candidate scripts</span><b>${Number(data.candidate_scripts || 0).toLocaleString()}</b></div>
        <div class="analytics-stat"><span>Indexed scripts</span><b>${Number(data.indexed_scripts || 0).toLocaleString()}</b></div>
        <div class="analytics-stat"><span>Allowed figure IDs</span><b>${Number((data.allowed_figure_ids || []).length).toLocaleString()}</b></div>
        <div class="analytics-stat"><span>Findings</span><b>${findings.toLocaleString()}</b></div>
      </div>
      ${warnings.length ? `<div class="preflight-warnings">${warnings.map(w => `<div>⚠ ${esc(w)}</div>`).join('')}</div>` : ''}
      ${ambiguous.length ? `<div class="preflight-section"><div class="eyebrow">Ambiguous aliases</div>${ambiguousHtml}</div>` : ''}
      ${conflicts.length ? `<div class="preflight-section"><div class="eyebrow">Unselected variant / figure conflicts</div>${conflictHtml}</div>` : ''}
      ${jpOnly.length ? `<div class="preflight-section"><div class="eyebrow">JP-only servants</div>${jpHtml}</div>` : ''}
      ${!data.incomplete && !ambiguous.length && !conflicts.length && !jpOnly.length ? '<div class="hint">No identity issues detected in the cached script index.</div>' : ''}`;
  }

  async function runPreflight() {
    invalidatePreflight();
    const token = preflightToken;
    const btn = byId('btn-preflight');
    const results = byId('preflight-results');
    if (btn) btn.disabled = true;
    if (results) {
      results.classList.remove('hidden');
      results.innerHTML = '<div class="hint">Scanning local script index and figure ownership...</div>';
    }
    const payload = {
      region: byId('region')?.value || 'NA',
      servant_ids: Object.keys(S.selected || {}),
      chara_ids: splitIds(byId('force_ids')?.value),
      exclude_chara_ids: splitIds(byId('exclude_ids')?.value),
      exclude_names: splitNames(byId('exclude_names')?.value),
      aliases: splitNames(byId('aliases')?.value),
      story_figures: typeof getStoryMode === 'function' ? getStoryMode() : 'auto'
    };
    try {
      const data = await api('/api/preflight', payload);
      if (token === preflightToken) renderPreflight(data);
    } catch (err) {
      if (token !== preflightToken) return;
      if (results) results.innerHTML = `<div class="hint">Preflight failed: ${esc(err.message)}</div>`;
      toast(err.message);
    } finally {
      if (btn && token === preflightToken) btn.disabled = false;
    }
  }

  function moveId(id, addFieldId, removeFieldId, verb) {
    const addEl = byId(addFieldId);
    if (!addEl) return;
    const value = String(id);
    const ids = splitIds(addEl.value);
    if (!ids.includes(value)) {
      ids.push(value);
      addEl.value = ids.join(' ');
    }
    const removeEl = byId(removeFieldId);
    if (removeEl) {
      removeEl.value = splitIds(removeEl.value).filter(item => item !== value).join(' ');
    }
    if (typeof syncIdDependentViews === 'function') syncIdDependentViews();
    toast(`${verb} figure ID ${value}.`);
  }

  function forceId(id) {
    moveId(id, 'force_ids', 'exclude_ids', 'Forced');
  }

  function excludeId(id) {
    moveId(id, 'exclude_ids', 'force_ids', 'Excluded');
  }

  function sibling(name) {
    const stem = String(name || '').replace(/\.txt$/i, '').toLowerCase();
    const root = stem.replace(/_(jp_raw|en|ja|ko|zh-tw|zh-cn|es|fr|de)$/, '');
    return { root, raw: stem.endsWith('_jp_raw'), base: root === stem };
  }

  function suggestCompareFile(files) {
    const primary = sibling(S.viewerName);
    const siblings = files.filter(file => sibling(file.name).root === primary.root);
    return (siblings.find(file => primary.raw ? sibling(file.name).base : sibling(file.name).raw)
      || siblings.find(file => sibling(file.name).base) || siblings[0])?.path || '';
  }

  function populateCompareFiles() {
    const select = byId('compare-file');
    if (!select) return '';
    const files = (S.outputFiles || []).filter(file => file.path !== S.viewerPath);
    const previous = compare.secondaryPath || select.value;
    select.innerHTML = '<option value="">Choose a second file...</option>' +
      files.map(file => `<option value="${esc(file.path)}">${esc(file.name)}</option>`).join('');
    let chosen = files.some(file => file.path === previous) ? previous : suggestCompareFile(files);
    if (!chosen) chosen = '';
    select.value = chosen;
    compare.secondaryPath = chosen;
    const hit = files.find(file => file.path === chosen);
    compare.secondaryName = hit ? hit.name : '';
    if (!chosen) {
      compare.secondaryLines = null;
      compare.loadedFor = '';
    }
    return chosen;
  }

  function clearComparePlaceholder(message) {
    const list = byId('compare-list');
    const more = byId('compare-load-more');
    if (list) list.innerHTML = `<div class="compare-empty">${esc(message)}</div>`;
    if (more) {
      more.innerHTML = '';
      more.classList.add('hidden');
    }
  }

  function parseCompareSide(lines) {
    return (lines || []).map((line, index) => {
      const t = line.trim();
      if (!t) return { kind: 'blank', speaker: '', speakerId: '', text: '', raw: line, index };
      if (t.startsWith('## ')) return { kind: 'chapter', speaker: '', speakerId: '', text: t.slice(3).trim(), raw: line, index };
      if (t.startsWith('#')) return { kind: 'comment', speaker: '', speakerId: '', text: t, raw: line, index };
      const parsed = parseQuoteLine(line);
      if (parsed.kind === 'quote') {
        return { kind: 'quote', speaker: parsed.speaker, speakerId: parsed.speakerId, text: parsed.text, raw: line, index };
      }
      return { kind: 'plain', speaker: '', speakerId: '', text: parsed.text || t, raw: line, index };
    });
  }

  function isCompareDiff(left, right) {
    const lt = (left.text || '').trim();
    const rt = (right.text || '').trim();
    if (!lt && !rt) return false;
    if (lt !== rt) return true;
    return left.kind !== right.kind || left.speaker !== right.speaker || left.speakerId !== right.speakerId;
  }

  async function loadCompareFile(path) {
    if (!path) return;
    const token = ++compare.token;
    const list = byId('compare-list');
    if (list) list.innerHTML = '<div class="compare-empty">Loading comparison file...</div>';
    try {
      const res = await api(`/api/file?path=${encodeURIComponent(path)}`);
      if (token !== compare.token) return;
      const raw = res.content || '';
      compare.secondaryLines = raw === '' ? [] : raw.replace(/\r?\n$/, '').split('\n');
      compare.secondaryName = res.name || '';
      compare.secondaryPath = res.path || path;
      compare.loadedFor = compare.secondaryPath;
      compare.pageLimit = 400;
      if (S.viewerMode === 'compare') renderCompareRows();
    } catch (err) {
      if (token !== compare.token) return;
      clearComparePlaceholder(`Could not load comparison file: ${err.message}`);
      toast(err.message);
    }
  }


  function updateCompareSpeakerOptions(left, right) {
    const select = byId('compare-speaker');
    if (!select) return;
    const names = new Set();
    [...left, ...right].forEach(side => {
      if (side.kind === 'quote' && side.speaker) names.add(side.speaker);
    });
    const sorted = [...names].sort((a, b) => a.localeCompare(b));
    if (compare.speaker && !names.has(compare.speaker)) compare.speaker = '';
    select.innerHTML = '<option value="">All speakers</option>' +
      sorted.map(name => `<option value="${esc(name)}">${esc(name)}</option>`).join('');
    select.value = compare.speaker || '';
  }

  function compareCell(side) {
    if (!side || side.kind === 'missing') return '<span class="compare-missing">—</span>';
    if (side.kind === 'blank') return '<span class="compare-blank">·</span>';
    if (side.kind === 'chapter') return `<div class="compare-chapter">${esc(side.text)}</div>`;
    if (side.kind === 'comment') return `<div class="compare-comment">${esc(side.text)}</div>`;
    if (side.kind === 'quote') {
      return `<div class="compare-quote"><span class="compare-speaker">${esc(side.speaker)}</span><span class="compare-text">${esc(side.text)}</span></div>`;
    }
    return `<div class="compare-plain">${esc(side.text)}</div>`;
  }

  function isJpRawSibling(leftName, rightName) {
    const left = sibling(leftName);
    const right = sibling(rightName);
    return left.root === right.root && left.raw !== right.raw;
  }

  // Collapse only source-verified bilingual groups, not ordinary adjacent dialogue.
  function translatedRows(rows, source) {
    if (rows.length <= source.length) return rows;
    const result = [];
    for (let i = 0; i < rows.length; i++) {
      const original = source[result.length];
      const row = rows[i];
      if (row.kind === 'quote' && row.raw.trim() === original?.raw.trim() &&
          rows[i + 1]?.kind === 'quote' && (!rows[i + 2] || rows[i + 2].kind === 'blank')) {
        result.push(rows[i + 1]);
        i += 2;
      } else {
        result.push(row);
      }
    }
    return result;
  }

  function findJpOnlyMarker(lines) {
    const rows = lines || [];
    for (let i = 0; i < rows.length; i += 1) {
      if (/^#\s*===\s*JP-only quotes\b/i.test(String(rows[i] || '').trim())) return i;
    }
    return -1;
  }

  function renderCompareRows() {
    const list = byId('compare-list');
    const more = byId('compare-load-more');
    const leftMeta = byId('compare-left-meta');
    const rightMeta = byId('compare-right-meta');
    if (!list || !more) return;
    if (!compare.secondaryLines) {
      clearComparePlaceholder('Choose a second file from output/ to compare.');
      return;
    }
    const rawLeftLines = S.viewerFullLines || [];
    const rawRightLines = compare.secondaryLines || [];
    let left = parseCompareSide(rawLeftLines);
    let right = parseCompareSide(rawRightLines);
    let alignedSide = '';
    if (isJpRawSibling(S.viewerName, compare.secondaryName)) {
      const leftIsRaw = /_jp_raw\.txt$/i.test(S.viewerName || '');
      const rightIsRaw = /_jp_raw\.txt$/i.test(compare.secondaryName || '');
      if (!leftIsRaw && rightIsRaw) {
        const marker = findJpOnlyMarker(rawLeftLines);
        if (marker >= 0) {
          left = parseCompareSide(rawLeftLines.slice(marker + 1));
          alignedSide = 'left';
        }
      } else if (leftIsRaw && !rightIsRaw) {
        const marker = findJpOnlyMarker(rawRightLines);
        if (marker >= 0) {
          right = parseCompareSide(rawRightLines.slice(marker + 1));
          alignedSide = 'right';
        }
      }
    }
    if (left.length > right.length) left = translatedRows(left, right);
    else right = translatedRows(right, left);
    updateCompareSpeakerOptions(left, right);
    if (leftMeta) leftMeta.textContent = `${S.viewerName || 'Primary'}${alignedSide === 'left' ? ' · JP-only section' : ''} · ${left.length.toLocaleString()} lines`;
    if (rightMeta) rightMeta.textContent = `${compare.secondaryName || 'Secondary'}${alignedSide === 'right' ? ' · JP-only section' : ''} · ${right.length.toLocaleString()} lines`;
    const empty = { kind: 'missing', speaker: '', speakerId: '', text: '', raw: '', index: -1 };
    const maxLen = Math.max(left.length, right.length);
    const query = normalize(byId('viewer-filter')?.value);
    const speakerKey = normalize(compare.speaker);
    const rows = [];
    for (let i = 0; i < maxLen; i += 1) {
      const l = left[i] || empty;
      const r = right[i] || empty;
      if (query && !normalize(l.raw).includes(query) && !normalize(r.raw).includes(query)) continue;
      if (speakerKey && normalize(l.speaker) !== speakerKey && normalize(r.speaker) !== speakerKey) continue;
      const diff = isCompareDiff(l, r);
      if (compare.diffOnly && !diff) continue;
      rows.push({ left: l, right: r, diff });
    }
    if (!rows.length) {
      list.innerHTML = '<div class="compare-empty">No rows match the current comparison filters.</div>';
      more.innerHTML = '';
      more.classList.add('hidden');
      return;
    }
    const shown = rows.slice(0, compare.pageLimit);
    list.innerHTML = shown.map(row => {
      const missing = row.left.kind === 'missing' || row.right.kind === 'missing';
      return `<div class="compare-row${row.diff ? ' is-diff' : ''}${missing ? ' is-missing' : ''}">
        <div class="compare-cell">${compareCell(row.left)}</div>
        <div class="compare-cell">${compareCell(row.right)}</div>
      </div>`;
    }).join('');
    const remaining = rows.length - shown.length;
    if (remaining > 0) {
      const nextChunk = Math.min(400, remaining);
      more.innerHTML = `
        <button class="primary small" onclick="Pass2Extras.loadMoreCompare(false)">Load ${nextChunk} more (${remaining} remaining)</button>
        <button class="small" onclick="Pass2Extras.loadMoreCompare(true)">Load all</button>`;
      more.classList.remove('hidden');
    } else {
      more.innerHTML = '';
      more.classList.add('hidden');
    }
  }


  function renderCompare() {
    if (!S.viewerName || S.viewerMode !== 'compare') return;
    const chosen = populateCompareFiles();
    if (!chosen) {
      const leftMeta = byId('compare-left-meta');
      const rightMeta = byId('compare-right-meta');
      if (leftMeta) leftMeta.textContent = `${S.viewerName || 'Primary'} · ${(S.viewerFullLines || []).length.toLocaleString()} lines`;
      if (rightMeta) rightMeta.textContent = 'Secondary file';
      clearComparePlaceholder('Choose a second file from output/ to compare. Sibling _jp_raw.txt or _en.txt files are suggested automatically.');
      return;
    }
    if (compare.loadedFor !== chosen || !compare.secondaryLines) {
      loadCompareFile(chosen);
      return;
    }
    renderCompareRows();
  }

  function onCompareFileChange(path) {
    compare.secondaryPath = path || '';
    compare.secondaryLines = null;
    compare.loadedFor = '';
    compare.pageLimit = 400;
    compare.speaker = '';
    if (!path) {
      renderCompare();
      return;
    }
    loadCompareFile(path);
  }

  function onCompareSpeakerChange(value) {
    compare.speaker = value || '';
    compare.pageLimit = 400;
    if (compare.secondaryLines) renderCompareRows();
  }

  function onCompareDiffChange(checked) {
    compare.diffOnly = !!checked;
    compare.pageLimit = 400;
    if (compare.secondaryLines) renderCompareRows();
  }

  function loadMoreCompare(loadAll) {
    compare.pageLimit = loadAll ? Number.MAX_SAFE_INTEGER : compare.pageLimit + 400;
    if (compare.secondaryLines) renderCompareRows();
  }

  function reloadCompare() {
    compare.secondaryLines = null;
    compare.loadedFor = '';
    compare.token += 1;
    if (S.viewerMode !== 'compare') return;
    if (compare.secondaryPath) loadCompareFile(compare.secondaryPath);
    else renderCompare();
  }

  function onPrimaryFileChanged() {
    compare.secondaryPath = '';
    compare.secondaryName = '';
    compare.secondaryLines = null;
    compare.loadedFor = '';
    compare.token += 1;
    compare.pageLimit = 400;
    compare.speaker = '';
    compare.diffOnly = false;
    const diff = byId('compare-diff-only');
    if (diff) diff.checked = false;
    const file = byId('compare-file');
    if (file) file.value = '';
    const speaker = byId('compare-speaker');
    if (speaker) speaker.value = '';
    if (S.viewerMode === 'compare') renderCompare();
  }

  function onOutputFilesChanged() {
    if (S.viewerMode === 'compare') renderCompare();
  }

  function init() {
    // Compare mode uses inline handlers; nothing else to bind.
  }

  window.Pass2Extras = {
    init,
    invalidatePreflight,
    runPreflight,
    renderPreflight,
    forceId,
    excludeId,
    renderCompare,
    reloadCompare,
    onCompareFileChange,
    onCompareSpeakerChange,
    onCompareDiffChange,
    loadMoreCompare,
    onPrimaryFileChanged,
    onOutputFilesChanged
  };
})();

