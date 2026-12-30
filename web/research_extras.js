(function () {
  'use strict';
  const byId = id => document.getElementById(id);
  const byLine = new Map();
  let filterKey = 'all';
  let active = null;
  let windowSize = 6;
  let contextRequest = 0;
  let excerpt = '';

  async function loadArchive(path) {
    if (!/\.txt$/i.test(path)) return null;
    try { return await api(`/api/archive?path=${encodeURIComponent(path)}`); }
    catch (_) { return { available: false }; }
  }
  function setArchive(value, txtHash) {
    close();
    byLine.clear();
    filterKey = 'all';
    renderPills();
    if (!txtHash || !value?.available || value.schema_version !== 1 || value.manifest?.kind !== 'story' ||
        value.manifest?.txt_sha256 !== txtHash || !Array.isArray(value.story)) return;
    for (const record of value.story) {
      if (!record?.script_id || !Number.isInteger(record.dialogue_index)) continue;
      const versions = Array.isArray(record.other_lines) ? record.other_lines : [];
      for (const version of [...versions, record]) {
        const index = version?.line_index;
        if (!Number.isInteger(index) || S.viewerRecords[index]?.kind !== 'quote') continue;
        byLine.set(index, version === record ? record : { ...record, ...version });
      }
    }
  }
  function renderPills() {
    document.querySelectorAll('#research-filters button[data-attribution]').forEach(button => {
      const on = button.dataset.attribution === filterKey;
      button.classList.toggle('active', on);
      button.setAttribute('aria-pressed', String(on));
    });
  }
  function setAttributionFilter(value) {
    if (!['all', 'on-screen', 'offscreen', 'machine'].includes(value)) return;
    filterKey = value;
    S.viewerPageLimit = VIEWER_PAGE_SIZE;
    renderPills();
    renderViewer();
  }
  function filterRecords(rows) {
    const enabled = byLine.size > 0 && ['rich', 'scene'].includes(S.viewerMode);
    byId('research-filters').classList.toggle('hidden', !enabled);
    if (!enabled || filterKey === 'all') return rows;
    return rows.filter(row => {
      const evidence = byLine.get(row.lineIndex);
      if (!evidence) return false;
      if (filterKey === 'machine') return evidence.translation_origin === 'machine';
      if (filterKey === 'on-screen') return ['slot', 'talk'].includes(evidence.attribution);
      return evidence.attribution === 'offscreen';
    });
  }
  function contextButton(parsed) {
    if (!byLine.has(parsed.lineIndex)) return '';
    return `<button type="button" class="small ghost context-action" onclick="ResearchExtras.openForLine(${parsed.lineIndex})">Context</button>`;
  }
  function syncScene(parsed) {
    const button = byId('scene-context');
    button.classList.toggle('hidden', !byLine.has(parsed?.lineIndex));
    button.onclick = parsed ? () => openForLine(parsed.lineIndex) : null;
  }
  function openForLine(lineIndex) {
    active = byLine.get(lineIndex);
    if (!active) return;
    ReaderExtras.stopScene();
    const values = [['Speaker', active.speaker], ['Figure ID', active.chara_id || 'None'],
      ['Attribution', active.attribution], ['Status', active.status], ['Script ID', active.script_id],
      ['Translation', active.translation_origin]];
    if (active.binding_name) values.push(['Binding', active.binding_name]);
    if (active.reason && active.reason !== active.attribution) values.push(['Reason', active.reason]);
    byId('context-attribution').innerHTML = values.map(([key, val]) =>
      `<span><b>${esc(key)}:</b> ${esc(val)}</span>`).join('');
    const drawer = byId('context-drawer');
    if (!drawer) return;
    if (!drawer.open) drawer.showModal();
    windowSize = 6;
    return refresh();
  }
  function close() {
    contextRequest++;
    active = null;
    excerpt = '';
    const drawer = byId('context-drawer');
    if (drawer.open) drawer.close();
  }
  async function refresh() {
    const status = byId('context-status');
    const list = byId('context-entries');
    const less = byId('context-less');
    const more = byId('context-more');
    if (!active || !list) return;
    const request = ++contextRequest;
    excerpt = '';
    byId('context-copy').disabled = true;
    status.textContent = 'Loading cached script context…';
    list.innerHTML = '';
    byId('context-size').textContent = `±${windowSize}`;
    less.disabled = windowSize <= 0;
    more.disabled = windowSize >= 25;
    try {
      const result = await api('/api/context', { region: active.region, script_id: active.script_id,
        dialogue_index: active.dialogue_index, window: windowSize });
      if (request !== contextRequest) return;
      const source = result.entries.find(row => row.active);
      if (!source || source.text !== (active.original_text ?? active.text) || source.speaker !== active.speaker) {
        throw new Error('Cached dialogue changed. Re-extract to refresh the source link.');
      }
      const title = `${active.region} · ${active.chapter} · Script ${active.script_id} · dialogue ${active.dialogue_index}`;
      status.textContent = title;
      const lines = [title];
      list.innerHTML = result.entries.map(row => {
        if (row.kind === 'boundary') {
          const label = `Choice / branch · ${row.text}`;
          lines.push(`[${label}]`);
          return `<div class="context-boundary">${esc(label)}</div>`;
        }
        const translation = row.active && active.translation_origin === 'machine' ? `\nMachine translation: ${active.text}` : '';
        lines.push(`${row.active ? '▶ ' : ''}${row.speaker}: ${row.text}${translation}`);
        return `<div class="context-line${row.active ? ' active' : ''}"><strong>${esc(row.speaker)}</strong><span>${esc(row.text + translation)}</span></div>`;
      }).join('');
      list.querySelector('.active')?.scrollIntoView({ block: 'center' });
      excerpt = lines.join('\n');
      byId('context-copy').disabled = false;
    } catch (error) {
      if (request === contextRequest) status.textContent = `Context unavailable: ${error.message}`;
    }
  }
  async function copyWithContext() {
    if (!excerpt) return;
    try {
      await navigator.clipboard.writeText(excerpt);
      byId('context-status').textContent = 'Context copied, including source and branch markers.';
    } catch (_) {
      byId('context-status').textContent = 'Clipboard unavailable. Select the dialogue and copy it manually.';
    }
  }
  function init() {
    byId('research-filters')?.addEventListener('click', event => {
      const button = event.target.closest('button[data-attribution]');
      if (button) setAttributionFilter(button.dataset.attribution);
    });
    byId('context-drawer').addEventListener('cancel', close);
  }
  window.ResearchExtras = { init, loadArchive, setArchive, filterRecords, contextButton, setAttributionFilter,
    syncScene, openForLine, close, copyWithContext, get filterKey() { return filterKey; },
    changeWindow(delta) { windowSize = Math.max(0, Math.min(25, windowSize + delta)); return refresh(); } };
})();