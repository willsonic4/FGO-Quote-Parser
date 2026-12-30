const VIEWER_PAGE_SIZE = 400;
const MAX_LOG_LINES = 600;

const CLASS_DISPLAY_MAP = {
  saber: 'Saber',
  archer: 'Archer',
  lancer: 'Lancer',
  rider: 'Rider',
  caster: 'Caster',
  assassin: 'Assassin',
  berserker: 'Berserker',
  shielder: 'Shielder',
  ruler: 'Ruler',
  avenger: 'Avenger',
  moonCancer: 'Moon Cancer',
  alterEgo: 'Alter Ego',
  foreigner: 'Foreigner',
  pretender: 'Pretender',
  beast: 'Beast',
  beastI: 'Beast I',
  beastII: 'Beast II',
  beastIIIL: 'Beast III/L',
  beastIIIR: 'Beast III/R',
  beastIV: 'Beast IV',
  beastEresh: 'Beast',
  unBeast: 'Un-Beast',
  grandCaster: 'Grand Caster',
  all: 'All',
  extra: 'Extra',
};

const S = {
  activeTab: 'extract',
  lastFocusedBeforeModal: null,
  searchMode: 'servants',
  searchRows: [],
  searchState: {
    servants: { query: '', rows: [], message: 'Search servants by name, class, or ID.', region: '' },
    figures: { query: '', rows: [], message: 'Search story/NPC figure IDs across cached regions.', region: '' },
  },
  selected: {},
  logCursor: 0,
  logLines: [],
  logAutoScroll: true,
  isRunning: false,
  lastProgressLabel: 'Ready',
  loadedProfile: '',
  pendingSave: null,
  savedProfileSig: '',
  polling: false,
  startingJob: false,
  jobEpoch: 0,
  outputDir: '',
  profilesDir: '',
  glossaryFile: '',
  regionLang: {},
  outputFiles: [],
  profiles: [],
  lastTranslated: '',
  viewerFullLines: [],
  viewerRecords: [],
  filteredRecords: [],
  viewerFilteredLines: [],
  viewerVisibleText: '',
  viewerPath: '',
  viewerName: '',
  viewerRequest: 0,
  viewerMode: 'rich',
  viewerPageLimit: VIEWER_PAGE_SIZE,
  viewerFilterTimer: null,
  viewerChapters: [],
  translateLangUserSelected: false,
  glossaryEntries: [],
  glossaryLangKey: 'en',
  glossaryLoaded: false,
};

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;'
  }[c]));
}

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.remove('hidden');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add('hidden'), 3400);
}

async function api(url, body) {
  const opts = body !== undefined
    ? { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body) }
    : { method: 'GET' };
  const res = await fetch(url, opts);
  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch (_) {
    data = { error: `HTTP ${res.status}: ${text.slice(0, 200) || res.statusText}` };
  }
  if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function isOffline() {
  const el = document.getElementById('offline_mode');
  return !!(el && el.checked);
}

function formatClassName(raw) {
  const s = String(raw || '').trim();
  if (!s) return '?';
  if (CLASS_DISPLAY_MAP[s]) return CLASS_DISPLAY_MAP[s];
  const low = s.toLowerCase();
  for (const [k, v] of Object.entries(CLASS_DISPLAY_MAP)) {
    if (k.toLowerCase() === low) return v;
  }
  return s
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, ch => ch.toUpperCase());
}

function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function parseIdList(val) {
  return String(val || '').replace(/,/g, ' ').split(/\s+/).filter(Boolean);
}

function getForceIdSet() {
  return new Set(parseIdList(document.getElementById('force_ids')?.value));
}

function getExcludeIdSet() {
  return new Set(parseIdList(document.getElementById('exclude_ids')?.value));
}

function rarityBadge(rarity) {
  const r = Number(rarity);
  if (!Number.isFinite(r) || r <= 0) return '';
  const cls = `r${Math.min(5, Math.max(0, Math.round(r)))}`;
  return `<span class="badge-rarity ${cls}" title="${r}-star Servant">★${r}</span>`;
}

function faceProxyUrl(url) {
  if (!url) return '';
  const cacheDir = document.getElementById('cache_dir')?.value || '';
  const region = document.getElementById('region')?.value || 'NA';
  const params = new URLSearchParams({
    url,
    cache_dir: cacheDir,
    region,
    offline: isOffline() ? '1' : '0',
  });
  return `/api/face?${params.toString()}`;
}

function faceImg(url, cls) {
  if (!url) return '';
  return `<img class="${cls}" src="${esc(faceProxyUrl(url))}" alt="" loading="lazy" onerror="this.style.display='none'" />`;
}

function initTheme() {
  const select = document.getElementById('ui-theme');
  const apply = value => {
    select.value = Array.from(select.options).some(option => option.value === value) ? value : 'astral';
    document.documentElement.dataset.theme = select.value;
  };
  let saved;
  try { saved = localStorage.getItem('fgo_ui_theme'); } catch (_) { /* Use the default. */ }
  apply(saved);
  select.addEventListener('change', () => {
    apply(select.value);
    try { localStorage.setItem('fgo_ui_theme', select.value); } catch (_) { /* Session only. */ }
  });
}

function switchTab(name, btn) {
  if (name !== 'viewer') {
    window.ReaderExtras?.stopScene();
    window.ResearchExtras?.stopVoice();
  } else {
    window.ResearchExtras?.checkVoice();
  }
  S.activeTab = name;
  ['extract', 'translate', 'viewer', 'glossary'].forEach(t => {
    document.getElementById('tab-' + t).classList.toggle('hidden', t !== name);
  });
  document.querySelectorAll('.tab').forEach(b => {
    b.classList.remove('active');
    b.removeAttribute('aria-current');
  });
  const targetBtn = btn || document.querySelector(`.tab[data-tab="${name}"]`);
  if (targetBtn) {
    targetBtn.classList.add('active');
    targetBtn.setAttribute('aria-current', 'page');
  }
  if (name === 'glossary' && !S.glossaryLoaded) {
    loadGlossary();
  }
}

function updateHeaderPill() {
  const pill = document.getElementById('header-status');
  if (!pill) return;
  const off = isOffline();
  pill.classList.toggle('offline', off);
  if (S.isRunning) {
    pill.textContent = off ? `Offline · ${S.lastProgressLabel}` : S.lastProgressLabel;
  } else {
    pill.textContent = off ? 'Offline (cache only)' : 'Ready';
  }
}

function updateWorkspaceBadge() {
  const refresh = document.getElementById('refresh');
  const badge = document.getElementById('workspace-refresh-badge');
  if (badge) badge.classList.toggle('hidden', !(refresh && refresh.checked));
}

function applyOfflineUI() {
  const off = isOffline();
  window.ResearchExtras?.updateCacheButton();
  const refEl = document.getElementById('refresh');
  const refWrap = document.getElementById('refresh-wrap');
  if (refEl) {
    if (off) refEl.checked = false;
    refEl.disabled = off;
  }
  if (refWrap) {
    refWrap.classList.toggle('disabled', off);
    refWrap.title = off ? 'Disabled while Offline mode is active' : '';
  }
  if (off) {
    document.getElementById('update-banner')?.classList.add('hidden');
  }
  updateWorkspaceBadge();
  updateHeaderPill();
}

async function onOfflineToggle() {
  window.ResearchExtras?.stopVoice();
  applyOfflineUI();
  const off = isOffline();
  try {
    await api('/api/settings', {
      region: document.getElementById('region').value,
      cache_dir: document.getElementById('cache_dir').value,
      offline: off,
    });
  } catch (err) {
    document.getElementById('offline_mode').checked = !off;
    applyOfflineUI();
    window.ResearchExtras?.checkVoice();
    toast(`Could not save offline setting: ${err.message}`);
    return;
  }
  workspaceChanged();
  renderSearchTable();
  renderSelected();
  toast(off ? 'Offline mode enabled (local cache only).' : 'Offline mode disabled (online access restored).');
  if (!off) {
    checkUpdates();
  }
}

async function saveCacheDirSetting(showSuccess = true) {
  const cacheDir = document.getElementById('cache_dir').value.trim();
  if (!cacheDir) {
    toast('Cache folder cannot be empty.');
    return false;
  }
  try {
    await api('/api/settings', {
      region: document.getElementById('region').value,
      cache_dir: cacheDir,
      offline: isOffline(),
    });
    workspaceChanged();
    if (showSuccess) toast('Cache folder saved.');
    return true;
  } catch (err) {
    toast(`Could not save cache folder: ${err.message}`);
    return false;
  }
}

function onTranslateLangChange() {
  S.translateLangUserSelected = true;
}

function formatSearchMessage(st) {
  const activeReg = document.getElementById('region')?.value || 'NA';
  if (st.rows.length && st.region && st.region !== activeReg) {
    return `${st.message} (showing ${st.region} results — click Search for ${activeReg})`;
  }
  return st.message || '';
}

function setSearchMode(mode) {
  const qEl = document.getElementById('search-q');
  const prevMode = S.searchMode;
  const prevQuery = qEl.value;
  if (S.searchState[prevMode]) {
    S.searchState[prevMode].query = prevQuery;
  }

  S.searchMode = mode;
  document.getElementById('sub-servants').classList.toggle('active', mode === 'servants');
  document.getElementById('sub-figures').classList.toggle('active', mode === 'figures');
  qEl.placeholder = mode === 'servants'
    ? 'e.g. Morgan, Olga, 4000100...'
    : 'e.g. olga, President, 98005000, オルガマリー...';

  const st = S.searchState[mode];
  if (!st.query.trim() && prevQuery.trim() && prevMode !== mode) {
    st.query = prevQuery.trim();
  }
  qEl.value = st.query || '';
  S.searchRows = st.rows || [];
  document.getElementById('search-msg').textContent = formatSearchMessage(st);
  renderSearchTable();
}

function updateCatchupUI() {
  const region = document.getElementById('region').value;
  const info = S.regionLang[region] || { code: 'en', label: 'English' };
  const wrap = document.getElementById('catchup-wrap');
  wrap.classList.toggle('hidden', region === 'JP');
  document.getElementById('catchup-label').textContent =
    `Merge JP-only scripts (auto-translated to ${info.label})`;
  document.getElementById('catchup-reg').textContent = region;

  if (region !== 'JP' && !S.translateLangUserSelected) {
    const trLang = document.getElementById('tr-lang');
    if ([...trLang.options].some(o => o.value === info.code)) {
      trLang.value = info.code;
    }
  }
}

function workspaceChanged() {
  window.ResearchExtras?.checkVoice();
  window.Pass2Extras?.invalidatePreflight();
  window.ReaderExtras?.refreshFaceLookup();
}

function onRegionChange() {
  workspaceChanged();
  const region = document.getElementById('region').value;
  const outEl = document.getElementById('out_file');
  if (outEl.value) {
    outEl.value = outEl.value.replace(/_(NA|JP|KR|TW|CN)(\.txt)$/i, `_${region}$2`);
  }
  updateCatchupUI();
  const st = S.searchState[S.searchMode];
  if (st) {
    document.getElementById('search-msg').textContent = formatSearchMessage(st);
  }
}

function onCatchupToggle() {
  updateUnsavedIndicator();
  if (S.searchMode === 'servants' && document.getElementById('search-q').value.trim()) {
    doSearch();
  }
}

async function doSearch() {
  const mode = S.searchMode;
  const q = document.getElementById('search-q').value.trim();
  if (!q) return;
  const region = document.getElementById('region').value;
  S.searchState[mode].query = q;
  document.getElementById('search-msg').textContent = 'Searching...';
  try {
    const endpoint = mode === 'servants' ? '/api/search/servants' : '/api/search/figures';
    const data = await api(endpoint, {
      query: q,
      region,
      cache_dir: document.getElementById('cache_dir').value,
      refresh: isOffline() ? false : document.getElementById('refresh').checked,
      include_jp: document.getElementById('include_jp_catchup').checked,
      offline: isOffline(),
    });
    S.searchState[mode] = {
      query: q,
      rows: data.rows || [],
      message: data.message || '',
      region,
    };
    if (S.searchMode === mode) {
      S.searchRows = S.searchState[mode].rows;
      document.getElementById('search-msg').textContent = formatSearchMessage(S.searchState[mode]);
      renderSearchTable();
    }
  } catch (err) {
    S.searchState[mode].message = err.message;
    if (S.searchMode === mode) {
      document.getElementById('search-msg').textContent = err.message;
    }
    toast(err.message);
  }
}

function renderSearchTable() {
  const head = document.getElementById('search-head');
  const body = document.getElementById('search-body');
  const st = S.searchState[S.searchMode] || { message: '' };
  if (S.searchMode === 'servants') {
    head.innerHTML = '<tr><th>Servant</th><th>Class</th><th>No.</th><th>ID</th><th></th></tr>';
    if (!S.searchRows.length) {
      body.innerHTML = `<tr><td colspan="5" class="empty-cell">${esc(st.message || 'Search for a Servant by name, class, collection number, or ID.')}</td></tr>`;
      return;
    }
    body.innerHTML = S.searchRows.map((r, i) => {
      const isAdded = !!S.selected[r.id];
      const btnCls = isAdded ? 'small success' : 'small';
      const btnTxt = isAdded ? '✓ Added' : '+ Add';
      return `
      <tr ondblclick="addServant(${i})">
        <td>
          <div class="servant-cell">
            <span class="portrait">${faceImg(r.face, 'face-thumb')}</span>
            <div>
              <span class="servant-name">${esc(r.name)}</span>${r.name_en ? ` <span class="hint">(${esc(r.name_en)})</span>` : ''}
              ${rarityBadge(r.rarity)}
              ${r.jp_only ? '<span class="badge-jp">JP only</span>' : ''}
            </div>
          </div>
        </td>
        <td><span class="badge-origin origin-servant">${esc(formatClassName(r.className))}</span></td>
        <td>${esc(r.collectionNo)}</td>
        <td><code>${esc(r.id)}</code></td>
        <td><button class="${btnCls}" onclick="toggleServant(${i})">${btnTxt}</button></td>
      </tr>`;
    }).join('');
  } else {
    const forceSet = getForceIdSet();
    const excludeSet = getExcludeIdSet();
    head.innerHTML = '<tr><th>Figure ID</th><th>Uses</th><th>Bound Names (Active + Cross-Region)</th><th></th></tr>';
    if (!S.searchRows.length) {
      body.innerHTML = `<tr><td colspan="4" class="empty-cell">${esc(st.message || 'Search for an NPC or story figure ID across cached regions.')}</td></tr>`;
      return;
    }
    body.innerHTML = S.searchRows.map(r => {
      const fid = String(r.id);
      const isForced = forceSet.has(fid);
      const isExcluded = excludeSet.has(fid);
      return `
      <tr>
        <td><code>${esc(fid)}</code></td>
        <td>${esc(r.total)}</td>
        <td>${esc(r.names)}</td>
        <td>
          <div class="search-btn-group">
            <button class="xs ${isForced ? 'success' : ''}" onclick="toggleForceId('${esc(fid)}')">${isForced ? '✓ Forced' : '+ Force ID'}</button>
            <button class="xs ${isExcluded ? 'danger' : ''}" onclick="toggleExcludeId('${esc(fid)}')">${isExcluded ? '✓ Excluded' : '+ Exclude'}</button>
          </div>
        </td>
      </tr>`;
    }).join('');
  }
}

function updateAdvancedBadge() {
  let active = 0;
  ['force_ids', 'exclude_ids', 'exclude_names', 'aliases', 'voice_form'].forEach(id => {
    const el = document.getElementById(id);
    if (el && el.value.trim()) active += 1;
  });
  ['promote', 'include_chara_id', 'include_source'].forEach(id => {
    if (document.getElementById(id)?.checked) active += 1;
  });
  const badge = document.getElementById('advanced-badge');
  if (!badge) return;
  badge.textContent = `${active} active`;
  badge.classList.toggle('hidden', active === 0);
}

function syncIdDependentViews() {
  if (S.searchMode === 'figures' && S.searchRows.length) {
    renderSearchTable();
  }
  if (S.viewerName.toLowerCase().endsWith('_report.txt')) {
    renderViewer();
  }
  updateAdvancedBadge();
  updateUnsavedIndicator();
}

function addServant(idx) {
  const r = S.searchRows[idx];
  if (!r) return;
  S.selected[r.id] = r;
  renderSelected();
  renderSearchTable();
  updateUnsavedIndicator();
}

function toggleServant(idx) {
  const r = S.searchRows[idx];
  if (!r) return;
  if (S.selected[r.id]) {
    delete S.selected[r.id];
  } else {
    S.selected[r.id] = r;
  }
  renderSelected();
  renderSearchTable();
  updateUnsavedIndicator();
}

function toggleFigureId(fid, field, add) {
  const el = document.getElementById(field);
  const ids = parseIdList(el.value);
  if (!ids.includes(fid)) return add(fid);
  el.value = ids.filter(id => id !== fid).join(' ');
  syncIdDependentViews();
  toast(`Removed figure ID ${fid}.`);
}

function toggleForceId(fid) {
  toggleFigureId(fid, 'force_ids', Pass2Extras.forceId);
}

function toggleExcludeId(fid) {
  toggleFigureId(fid, 'exclude_ids', Pass2Extras.excludeId);
}

function removeServant(id) {
  delete S.selected[id];
  renderSelected();
  if (S.searchMode === 'servants') renderSearchTable();
  updateUnsavedIndicator();
}

function clearSelected() {
  S.selected = {};
  renderSelected();
  if (S.searchMode === 'servants') renderSearchTable();
  updateUnsavedIndicator();
}

function renderSelected() {
  const box = document.getElementById('selected-chips');
  const count = document.getElementById('selected-count');
  const items = Object.values(S.selected);
  if (count) count.textContent = String(items.length);
  if (!items.length) {
    box.innerHTML = '<span class="hint">Add Servants from the registry to build your roster.</span>';
    return;
  }
  box.innerHTML = items.map(r => `
    <span class="chip">
      <span class="portrait">${faceImg(r.face, 'chip-face')}</span>
      <span>${esc(r.name_en || r.name)} <span class="hint">#${esc(r.id)} · ${esc(formatClassName(r.className))}</span></span>
      ${rarityBadge(r.rarity)}
      ${r.jp_only ? '<span class="badge-jp">JP</span>' : ''}
      <button onclick="removeServant('${esc(r.id)}')" title="Remove">×</button>
    </span>`).join('');
}

function getStoryMode() {
  const el = document.querySelector('input[name="story_mode"]:checked');
  return el ? el.value : 'auto';
}

function setStoryMode(val) {
  const el = document.querySelector(`input[name="story_mode"][value="${val || 'auto'}"]`);
  if (el) el.checked = true;
}

function fillProfileList(profiles, keepValue) {
  const list = profiles || [];
  const changed = list.length !== S.profiles.length || list.some((p, i) => p !== S.profiles[i]);
  S.profiles = list;

  const sel = document.getElementById('profile-select');
  const cur = keepValue !== undefined ? keepValue : sel.value;
  if (changed || !sel.options.length) {
    sel.innerHTML = '<option value="">(no profile selected)</option>' +
      list.map(p => `<option value="${esc(p)}">${esc(p)}</option>`).join('');
  }
  if (list.includes(cur)) sel.value = cur;

  if (changed || !document.getElementById('batch-list').children.length) {
    renderBatchList(list);
  }
}

function renderBatchList(profiles) {
  const box = document.getElementById('batch-list');
  const checkedSet = new Set(
    [...box.querySelectorAll('input[type="checkbox"]:checked')].map(el => el.value)
  );
  if (!profiles || !profiles.length) {
    box.innerHTML = '<span class="hint">No saved profiles yet.</span>';
    return;
  }
  box.innerHTML = profiles.map(p => `
    <label class="batch-item">
      <input type="checkbox" value="${esc(p)}" ${checkedSet.has(p) ? 'checked' : ''} />
      <span>${esc(p)}</span>
    </label>`).join('');
}

function selectAllBatch(checked) {
  document.querySelectorAll('#batch-list input[type="checkbox"]').forEach(el => {
    el.checked = !!checked;
  });
}

function fillOutputLists(files) {
  S.outputFiles = files || [];
  const trSel = document.getElementById('tr-file');
  const vwSel = document.getElementById('viewer-select');
  const trCur = trSel.value;
  const vwCur = vwSel.value;
  const opts = S.outputFiles.map(f => `<option value="${esc(f.path)}">${esc(f.name)} (${(f.size / 1024).toFixed(1)} KB)</option>`).join('');
  trSel.innerHTML = opts || '<option value="">(no files in output/ yet)</option>';
  vwSel.innerHTML = '<option value="">Select a file...</option>' + opts;
  document.getElementById('translate-empty')?.classList.toggle('hidden', S.outputFiles.length > 0);
  window.Pass2Extras?.onOutputFilesChanged?.();
  if (S.outputFiles.some(f => f.path === trCur)) trSel.value = trCur;
  if (S.outputFiles.some(f => f.path === vwCur)) vwSel.value = vwCur;
}

function getProfileSnapshotSig() {
  return JSON.stringify({
    servant_ids: Object.keys(S.selected).sort(),
    chara_ids: parseIdList(document.getElementById('force_ids')?.value),
    exclude_chara_ids: parseIdList(document.getElementById('exclude_ids')?.value),
    exclude_names: (document.getElementById('exclude_names')?.value || '').split(',').map(s => s.trim()).filter(Boolean),
    aliases: (document.getElementById('aliases')?.value || '').split(',').map(s => s.trim()).filter(Boolean),
    voice_myroom: !!document.getElementById('voice_myroom')?.checked,
    voice_battle: !!document.getElementById('voice_battle')?.checked,
    voice_form: (document.getElementById('voice_form')?.value || '').trim(),
    include_offscreen: !!document.getElementById('include_offscreen')?.checked,
    include_source: !!document.getElementById('include_source')?.checked,
    include_chara_id: !!document.getElementById('include_chara_id')?.checked,
    promote_same_script: !!document.getElementById('promote')?.checked,
    group_by_chapter: !!document.getElementById('group_by_chapter')?.checked,
    deduplicate: !!document.getElementById('deduplicate')?.checked,
    include_jp_catchup: !!document.getElementById('include_jp_catchup')?.checked,
    story_figures: getStoryMode(),
  });
}

function setLoadedProfile(name, signature) {
  S.loadedProfile = name;
  S.pendingSave = null;
  document.getElementById('loaded-profile').textContent = name ? `Loaded: ${name}` : 'No profile loaded';
  workspaceChanged();
  markProfileClean(signature);
}

function markProfileClean(signature = getProfileSnapshotSig()) {
  S.savedProfileSig = signature;
  updateUnsavedIndicator();
}

function updateUnsavedIndicator() {
  window.Pass2Extras?.invalidatePreflight();
  const saveBtn = document.getElementById('btn-profile-save');
  const badge = document.getElementById('profile-unsaved-hint');
  if (!saveBtn) return;
  const dirty = S.savedProfileSig !== getProfileSnapshotSig();
  saveBtn.textContent = dirty ? 'Save *' : 'Save';
  saveBtn.classList.toggle('has-unsaved', dirty);
  if (badge) badge.classList.toggle('hidden', !dirty);
}

async function loadProfile() {
  const name = document.getElementById('profile-select').value;
  if (!name) return toast('Pick a profile first.');
  try {
    const region = document.getElementById('region').value;
    const cache_dir = document.getElementById('cache_dir').value;
    const res = await api(`/api/profile?name=${encodeURIComponent(name)}&region=${encodeURIComponent(region)}&cache_dir=${encodeURIComponent(cache_dir)}`);
    const p = res.profile;
    S.selected = {};
    (res.resolved_servants || []).forEach(r => S.selected[r.id] = r);
    renderSelected();
    document.getElementById('force_ids').value = (p.chara_ids || []).join(' ');
    document.getElementById('exclude_ids').value = (p.exclude_chara_ids || []).join(' ');
    document.getElementById('exclude_names').value = (p.exclude_names || []).join(', ');
    document.getElementById('aliases').value = (p.aliases || []).join(', ');
    document.getElementById('voice_form').value = p.voice_form || '';
    if ('voice_myroom' in p || 'voice_battle' in p) {
      document.getElementById('voice_myroom').checked = !!p.voice_myroom;
      document.getElementById('voice_battle').checked = !!p.voice_battle;
    } else {
      const legacy = p.voice_lines !== undefined ? !!p.voice_lines : true;
      document.getElementById('voice_myroom').checked = legacy;
      document.getElementById('voice_battle').checked = legacy;
    }
    document.getElementById('include_offscreen').checked = p.include_offscreen !== undefined ? !!p.include_offscreen : true;
    document.getElementById('include_source').checked = !!p.include_source;
    document.getElementById('include_chara_id').checked = !!p.include_chara_id;
    document.getElementById('promote').checked = !!p.promote_same_script;
    document.getElementById('group_by_chapter').checked = !!p.group_by_chapter;
    document.getElementById('deduplicate').checked = !!p.deduplicate;
    document.getElementById('include_jp_catchup').checked = !!p.include_jp_catchup;
    setStoryMode(p.story_figures || 'auto');
    const sep = S.outputDir.includes('\\') ? '\\' : '/';
    document.getElementById('out_file').value = `${S.outputDir}${sep}${name}_${region}.txt`;
    renderSearchTable();
    if (S.viewerName.toLowerCase().endsWith('_report.txt')) renderViewer();
    setLoadedProfile(name, getProfileSnapshotSig());
    updateAdvancedBadge();
    toast(`Loaded profile '${name}'.`);
  } catch (err) { toast(err.message); }
}

function newProfile() {
  const name = prompt('Enter a name for the new profile (e.g. olga_marie):');
  if (!name || !name.trim()) return;
  const slug = name.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '') || 'servant';
  const region = document.getElementById('region').value;
  S.selected = {};
  renderSelected();
  ['force_ids', 'exclude_ids', 'exclude_names', 'aliases', 'voice_form'].forEach(id => document.getElementById(id).value = '');
  document.getElementById('voice_myroom').checked = true;
  document.getElementById('voice_battle').checked = true;
  document.getElementById('include_offscreen').checked = true;
  document.getElementById('include_source').checked = false;
  document.getElementById('include_chara_id').checked = false;
  document.getElementById('promote').checked = false;
  document.getElementById('group_by_chapter').checked = false;
  document.getElementById('deduplicate').checked = false;
  document.getElementById('include_jp_catchup').checked = false;
  setStoryMode('auto');
  const sel = document.getElementById('profile-select');
  if (![...sel.options].some(o => o.value === slug)) {
    sel.insertAdjacentHTML('beforeend', `<option value="${esc(slug)}">${esc(slug)}</option>`);
  }
  sel.value = slug;
  const sep = S.outputDir.includes('\\') ? '\\' : '/';
  document.getElementById('out_file').value = `${S.outputDir}${sep}${slug}_${region}.txt`;
  renderSearchTable();
  setLoadedProfile('', '');
  updateAdvancedBadge();
  toast(`New profile '${slug}' ready.`);
}

async function saveProfile() {
  let name = document.getElementById('profile-select').value;
  if (!name) {
    name = prompt('Enter profile name to save:');
    if (!name || !name.trim()) return;
  }
  if (name !== S.loadedProfile && S.profiles.includes(name) &&
      !confirm(`Replace profile '${name}' with the current settings?`)) return;
  const signature = getProfileSnapshotSig();
  const items = Object.values(S.selected);
  const data = {
    label: items.map(r => `${r.name_en || r.name} (${formatClassName(r.className)})`).join(' + '),
    servant_ids: Object.keys(S.selected),
    chara_ids: parseIdList(document.getElementById('force_ids').value),
    exclude_chara_ids: parseIdList(document.getElementById('exclude_ids').value),
    exclude_names: document.getElementById('exclude_names').value.split(',').map(s => s.trim()).filter(Boolean),
    aliases: document.getElementById('aliases').value.split(',').map(s => s.trim()).filter(Boolean),
    voice_myroom: document.getElementById('voice_myroom').checked,
    voice_battle: document.getElementById('voice_battle').checked,
    voice_form: document.getElementById('voice_form').value.trim(),
    include_offscreen: document.getElementById('include_offscreen').checked,
    include_source: document.getElementById('include_source').checked,
    include_chara_id: document.getElementById('include_chara_id').checked,
    promote_same_script: document.getElementById('promote').checked,
    group_by_chapter: document.getElementById('group_by_chapter').checked,
    deduplicate: document.getElementById('deduplicate').checked,
    include_jp_catchup: document.getElementById('include_jp_catchup').checked,
    story_figures: getStoryMode() === 'auto' ? '' : getStoryMode(),
  };
  try {
    const res = await api('/api/profile/save', { name, data });
    fillProfileList(res.profiles, res.name);
    setLoadedProfile(res.name, signature);
    toast(`Saved profile '${res.name}'.`);
  } catch (err) { toast(err.message); }
}

async function deleteProfile() {
  const name = document.getElementById('profile-select').value;
  if (!name) return toast('Select a profile to delete.');
  if (!confirm(`Delete profile '${name}'?`)) return;
  try {
    const res = await api('/api/profile/delete', { name });
    fillProfileList(res.profiles, '');
    if (S.loadedProfile === name) setLoadedProfile('', '');
    toast(`Deleted profile '${name}'.`);
  } catch (err) { toast(err.message); }
}

function getTranslateSettings() {
  const engine = document.getElementById('tr-engine').value;
  const api_key = engine === 'deepl'
    ? document.getElementById('tr-deepl-key').value
    : document.getElementById('tr-llm-key').value;
  return {
    translate_engine: engine,
    translate_api_key: api_key,
    translate_llm_url: document.getElementById('tr-llm-url').value,
    translate_llm_model: document.getElementById('tr-llm-model').value,
    translate_bilingual: document.getElementById('tr-bilingual').checked,
  };
}

function startJobRequest() {
  S.jobEpoch++;
  S.startingJob = true;
  setRunButtonsBusy(true);
}

function setRunButtonsBusy(running) {
  S.isRunning = !!running;
  window.ResearchExtras?.updateCacheButton();
  S.lastProgressLabel = running ? 'Starting...' : 'Ready';
  ['btn-run', 'btn-batch-run', 'btn-tr-run', 'offline_mode', 'btn-profile-save', 'btn-profile-delete'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.disabled = !!running;
  });
  ['btn-cancel', 'btn-tr-cancel'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.disabled = !running;
  });
  updateHeaderPill();
}

async function runExtraction() {
  const name = S.loadedProfile;
  const signature = getProfileSnapshotSig();
  const tr = getTranslateSettings();
  const offline = isOffline();
  startJobRequest();
  try {
    const res = await api('/api/run', {
      region: document.getElementById('region').value,
      cache_dir: document.getElementById('cache_dir').value,
      refresh: offline ? false : document.getElementById('refresh').checked,
      offline,
      profile_name: name,
      loaded_profile: name,
      servant_ids: Object.keys(S.selected),
      force_ids: document.getElementById('force_ids').value,
      exclude_ids: document.getElementById('exclude_ids').value,
      exclude_names: document.getElementById('exclude_names').value,
      aliases: document.getElementById('aliases').value,
      story_mode: getStoryMode(),
      voice_myroom: document.getElementById('voice_myroom').checked,
      voice_battle: document.getElementById('voice_battle').checked,
      voice_form: document.getElementById('voice_form').value,
      include_offscreen: document.getElementById('include_offscreen').checked,
      promote: document.getElementById('promote').checked,
      group_by_chapter: document.getElementById('group_by_chapter').checked,
      deduplicate: document.getElementById('deduplicate').checked,
      include_jp_catchup: document.getElementById('include_jp_catchup').checked,
      ...tr,
      include_source: document.getElementById('include_source').checked,
      include_chara_id: document.getElementById('include_chara_id').checked,
      out_file: document.getElementById('out_file').value,
    });
    document.getElementById('out_file').value = res.out;
    S.pendingSave = name ? { name, signature, jobId: res.job_id } : null;
    toast('Extraction started.');
  } catch (err) {
    setRunButtonsBusy(false);
    toast(err.message);
  } finally {
    S.startingJob = false;
  }
}

async function runBatch() {
  const profiles = [...document.querySelectorAll('#batch-list input[type="checkbox"]:checked')]
    .map(el => el.value);
  if (!profiles.length) return toast('Select at least one profile for Batch Run.');
  const tr = getTranslateSettings();
  const offline = isOffline();
  startJobRequest();
  try {
    await api('/api/batch', {
      profiles,
      region: document.getElementById('region').value,
      cache_dir: document.getElementById('cache_dir').value,
      refresh: offline ? false : document.getElementById('refresh').checked,
      offline,
      ...tr,
    });
    toast(`Batch run started (${profiles.length} profile${profiles.length > 1 ? 's' : ''}).`);
  } catch (err) {
    setRunButtonsBusy(false);
    toast(err.message);
  } finally {
    S.startingJob = false;
  }
}

function onEngineChange() {
  const eng = document.getElementById('tr-engine').value;
  localStorage.setItem('fgo_tr_engine', eng);
  document.getElementById('tr-deepl-box').classList.toggle('hidden', eng !== 'deepl');
  document.getElementById('tr-llm-box').classList.toggle('hidden', eng !== 'llm');
}

async function runTranslate() {
  const input_path = document.getElementById('tr-file').value;
  if (!input_path) return toast('Pick a file to translate first.');
  const engine = document.getElementById('tr-engine').value;
  const api_key = engine === 'deepl'
    ? document.getElementById('tr-deepl-key').value
    : document.getElementById('tr-llm-key').value;
  startJobRequest();
  try {
    await api('/api/translate', {
      input_path,
      engine,
      target_lang: document.getElementById('tr-lang').value,
      cache_dir: document.getElementById('cache_dir').value,
      api_key,
      llm_url: document.getElementById('tr-llm-url').value,
      llm_model: document.getElementById('tr-llm-model').value,
      bilingual: document.getElementById('tr-bilingual').checked,
      translate_speakers: document.getElementById('tr-speakers').checked,
      offline: isOffline(),
    });
    toast('Translation started.');
  } catch (err) {
    setRunButtonsBusy(false);
    toast(err.message);
  } finally {
    S.startingJob = false;
  }
}

async function cancelJob() {
  try { await api('/api/cancel', {}); } catch (err) { toast(err.message); }
}

function siblingPath(base, suffix) {
  if (!base) return '';
  if (!suffix) return base;
  return base.replace(/(\.[^.\\/]+)$/, `${suffix}$1`);
}

function viewSibling(suffix) {
  const p = siblingPath(document.getElementById('out_file').value.trim(), suffix);
  if (!p) return toast('Run an extraction first.');
  switchTab('viewer');
  loadViewerFile(p);
}

function openLastTranslated() {
  if (!S.lastTranslated) return toast('Translate a file first.');
  switchTab('viewer');
  loadViewerFile(S.lastTranslated);
}

async function loadViewerFile(path) {
  window.ResearchExtras?.stopVoice();
  const request = ++S.viewerRequest;
  if (!path) return;
  try {
    const [res, archive] = await Promise.all([
      api(`/api/file?path=${encodeURIComponent(path)}`),
      window.ResearchExtras?.loadArchive(path),
    ]);
    if (request !== S.viewerRequest) return;
    S.viewerPath = res.path;
    S.viewerName = res.name || '';
    clearTimeout(S.viewerFilterTimer);
    S.viewerFilterTimer = null;
    const rawContent = res.content || '';
    S.viewerFullLines = rawContent === '' ? [] : rawContent.replace(/\r?\n$/, '').split('\n');
    S.viewerRecords = parseViewerRecords(S.viewerFullLines, S.viewerName);
    window.ResearchExtras?.setArchive(archive, res.txt_sha256);
    S.viewerPageLimit = VIEWER_PAGE_SIZE;
    document.getElementById('viewer-meta').textContent = `${res.name} — ${res.line_count} lines (${(res.char_count / 1000).toFixed(1)}k chars)`;
    const sel = document.getElementById('viewer-select');
    if ([...sel.options].some(o => o.value === res.path)) sel.value = res.path;
    renderViewer();
    window.ReaderExtras?.onFileChanged?.();
    window.Pass2Extras?.onPrimaryFileChanged?.();
  } catch (err) { if (request === S.viewerRequest) toast(err.message); }
}

function onViewerFilterInput() {
  clearTimeout(S.viewerFilterTimer);
  S.viewerFilterTimer = setTimeout(() => {
    S.viewerFilterTimer = null;
    S.viewerPageLimit = VIEWER_PAGE_SIZE;
    renderViewer();
  }, 150);
}

function setViewerMode(mode) {
  S.viewerMode = mode === 'raw' ? 'raw' : (mode === 'scene' ? 'scene' : (mode === 'compare' ? 'compare' : 'rich'));
  ['rich', 'raw', 'scene', 'compare'].forEach(m => {
    const button = document.getElementById('btn-mode-' + m);
    button?.classList.toggle('active', S.viewerMode === m);
    button?.setAttribute('aria-pressed', String(S.viewerMode === m));
  });
  renderViewer();
}

function loadMoreViewerLines(loadAll = false) {
  if (loadAll) {
    S.viewerPageLimit = S.viewerFilteredLines.length;
  } else {
    S.viewerPageLimit += VIEWER_PAGE_SIZE;
  }
  renderViewer();
}

function updateChapterDropdown(lines, isReport) {
  const chapSel = document.getElementById('viewer-chapter');
  if (!chapSel) return;
  if (isReport) {
    S.viewerChapters = [];
    chapSel.classList.add('hidden');
    return;
  }
  const chapters = [];
  lines.forEach((line, idx) => {
    const t = line.trim();
    if (t.startsWith('## ')) {
      const title = t.slice(3).trim();
      if (title) chapters.push({ idx, title });
    }
  });
  S.viewerChapters = chapters;
  if (!chapters.length) {
    chapSel.classList.add('hidden');
    chapSel.innerHTML = '';
    return;
  }
  chapSel.classList.remove('hidden');
  chapSel.innerHTML = `<option value="">Jump to Chapter / Event (${chapters.length})...</option>` +
    chapters.map(c => {
      const label = c.title.length > 68 ? c.title.slice(0, 65) + '...' : c.title;
      return `<option value="${c.idx}">${esc(label)}</option>`;
    }).join('');
}

function jumpToViewerChapter(idxStr) {
  if (idxStr === '') return;
  const idx = Number(idxStr);
  if (!Number.isFinite(idx) || idx < 0) return;
  if (S.viewerMode === 'scene') {
    window.ReaderExtras?.jumpToChapterLine?.(S.filteredRecords[idx]?.lineIndex ?? idx);
    return;
  }
  if (S.viewerMode === 'compare') return;
  if (idx >= S.viewerPageLimit) {
    S.viewerPageLimit = idx + VIEWER_PAGE_SIZE;
    renderViewer();
  }
  if (S.viewerMode === 'rich') {
    const target = document.getElementById(`rich-chapter-${idx}`);
    if (target) {
      target.scrollIntoView({ block: 'start' });
      target.classList.add('flash');
      setTimeout(() => target.classList.remove('flash'), 1200);
    }
  } else {
    const preBox = document.getElementById('viewer-box');
    const shownTotal = Math.max(1, Math.min(S.viewerFilteredLines.length, S.viewerPageLimit));
    preBox.scrollTop = Math.floor((idx / shownTotal) * preBox.scrollHeight);
  }
}

function parseQuoteLine(line) {
  let work = line;
  let debug = '';
  const dm = work.match(/(\s+\[chara_id:[^\]]*\](?:\s+\[[^\]]*\])*)$/);
  if (dm) {
    debug = dm[1].trim();
    work = work.slice(0, dm.index);
  }
  const qm = work.match(/^\[([^\]]+)\](?:\s*\[(\d+|offscreen)\])?\s*(.*)$/);
  if (qm) {
    return { kind: 'quote', speaker: qm[1], speakerId: qm[2] || '', text: qm[3], debug };
  }
  return { kind: 'plain', speaker: '', speakerId: '', text: work, debug };
}

function parseViewerRecords(lines, fileName) {
  const voices = /_voices(?:_[a-z]{2,3}(?:-[a-z]+)?)?\.txt$/i.test(fileName);
  let chapter = '';
  let speaker = '';
  let speakerId = '';
  return lines.map((line, lineIndex) => {
    const t = line.trim();
    const parsed = parseQuoteLine(line);
    if (!t) parsed.kind = 'blank';
    else if (t.startsWith('## ')) {
      chapter = t.slice(3).trim();
      parsed.kind = 'chapter';
    } else if (t.startsWith('#')) {
      parsed.kind = 'comment';
      const header = voices && t.match(/^#\s+(.+?)\s*\|\s*class=[^|]+\|\s*id=(\d+)/);
      if (header) {
        chapter = '';
        speaker = header[1].trim();
        speakerId = header[2];
      }
    } else if (voices && parsed.kind === 'quote') {
      parsed.voiceCategory = parsed.speaker;
      parsed.speaker = speaker;
      parsed.speakerId = speakerId;
    }
    return { ...parsed, line, lineIndex, chapter };
  });
}

function openSpeakerInGlossary(speaker) {
  if (!speaker) return;
  switchTab('glossary');
  const srcEl = document.getElementById('gl-src');
  const dstEl = document.getElementById('gl-dst');
  const searchEl = document.getElementById('gl-search');
  if (srcEl) srcEl.value = speaker;
  if (searchEl) searchEl.value = speaker;
  if (S.glossaryLoaded) renderGlossaryTable();
  if (dstEl) {
    dstEl.value = '';
    dstEl.focus();
  }
  toast(`Pre-filled '${speaker}' in Glossary.`);
}

function translateCurrentViewerFile() {
  if (!S.viewerPath) return toast('Open a file first.');
  const trSel = document.getElementById('tr-file');
  if (trSel) {
    if (![...trSel.options].some(o => o.value === S.viewerPath)) {
      trSel.insertAdjacentHTML('afterbegin', `<option value="${esc(S.viewerPath)}">${esc(S.viewerName || S.viewerPath)}</option>`);
    }
    trSel.value = S.viewerPath;
  }
  switchTab('translate');
  toast(`Ready to translate ${S.viewerName || 'selected file'}.`);
}

function parseReportLines(lines) {
  let section = '';
  return lines.map(line => {
    const t = line.trim();
    if (t.startsWith('Figure IDs treated as this character')) section = 'allowed';
    else if (t.startsWith('Figure IDs NOT treated as this character')) section = 'dropped';
    else if (t.startsWith('Name ambiguity')) section = 'ambiguity';
    else if (t.startsWith('Confirmed quotes per figure ID')) section = 'confirmed_id';
    else if (t.startsWith('Name matched but attributed to another figure')) section = 'rejected_id';
    else if (
      t.startsWith('Selected servants:') || t.startsWith('Aliases used:') ||
      t.startsWith('Results:') || t.startsWith('Confirmed quotes per displayed name:') ||
      t.startsWith('Review reasons:') || t.startsWith('Linked scripts:') ||
      t.startsWith('Failed downloads:') || t.startsWith('===')
    ) {
      section = 'other';
    }
    const fids = [];
    if (section === 'allowed' || section === 'dropped' || section === 'confirmed_id' || section === 'rejected_id') {
      const m = line.match(/^\s*-\s+(\d{5,})\s*:/);
      if (m) fids.push(m[1]);
    } else if (section === 'ambiguity') {
      const seen = new Set();
      for (const m of line.matchAll(/(\d{5,})\((?:SELECTED|EXCLUDED|other)\)/g)) {
        if (!seen.has(m[1])) { seen.add(m[1]); fids.push(m[1]); }
      }
    }
    return { line, section, fids };
  });
}

function loadMoreViewerControls(shownCount, totalCount) {
  const remaining = totalCount - shownCount;
  if (remaining <= 0) return '';
  const nextChunk = Math.min(VIEWER_PAGE_SIZE, remaining);
  return `
    <div class="rich-load-more">
      <button class="primary small" onclick="loadMoreViewerLines(false)">Load ${nextChunk} more (${remaining} remaining)</button>
      <button class="small" onclick="loadMoreViewerLines(true)">Load all</button>
    </div>`;
}

function closeExportMenu() {
  document.getElementById('export-menu')?.removeAttribute('open');
}

function renderViewer() {
  window.ResearchExtras?.resetPlayer();
  const q = document.getElementById('viewer-filter').value.trim().toLowerCase();
  const isReport = S.viewerName.toLowerCase().endsWith('_report.txt');
  const preBox = document.getElementById('viewer-box');
  const rawLoadMore = document.getElementById('raw-load-more');
  const richBox = document.getElementById('rich-viewer');
  const richHint = document.getElementById('rich-hint-bar');
  const modeToggle = document.getElementById('viewer-mode-toggle');
  const repBox = document.getElementById('report-viewer');
  const repBar = document.getElementById('report-bar');
  const viewerEmpty = document.getElementById('viewer-empty');
  const sceneBox = document.getElementById('scene-viewer');
  const compareBox = document.getElementById('compare-viewer');
  const quoteCardBtn = document.getElementById('btn-quote-card');
  const analyticsBox = document.getElementById('analytics-details');

  if (viewerEmpty) viewerEmpty.classList.toggle('hidden', !!S.viewerName);
  if (!S.viewerName) {
    preBox.classList.add('hidden');
    rawLoadMore.classList.add('hidden');
    rawLoadMore.innerHTML = '';
    richBox.classList.add('hidden');
    richHint.classList.add('hidden');
    modeToggle.classList.add('hidden');
    repBar.classList.add('hidden');
    repBox.classList.add('hidden');
    sceneBox?.classList.add('hidden');
    compareBox?.classList.add('hidden');
    quoteCardBtn?.classList.add('hidden');
    analyticsBox?.classList.add('hidden');
    window.ReaderExtras?.stopScene?.();
    return;
  }

  const sourceRecords = q ? S.viewerRecords.filter(row => row.line.toLowerCase().includes(q)) : S.viewerRecords;
  S.filteredRecords = window.ResearchExtras?.filterRecords(sourceRecords) ?? sourceRecords;
  if (isReport) {
    updateChapterDropdown([], true);
    const annotated = parseReportLines(S.viewerFullLines);
    const filtered = q ? annotated.filter(item => item.line.toLowerCase().includes(q)) : annotated;
    S.viewerFilteredLines = filtered.map(item => item.line);
    S.viewerVisibleText = S.viewerFilteredLines.join('\n');
    preBox.classList.add('hidden');
    rawLoadMore.classList.add('hidden');
    rawLoadMore.innerHTML = '';
    richBox.classList.add('hidden');
    richHint.classList.add('hidden');
    modeToggle.classList.add('hidden');
    repBar.classList.remove('hidden');
    repBox.classList.remove('hidden');
    sceneBox?.classList.add('hidden');
    compareBox?.classList.add('hidden');
    quoteCardBtn?.classList.add('hidden');
    analyticsBox?.classList.add('hidden');
    window.ReaderExtras?.stopScene?.();

    const forceSet = getForceIdSet();
    const excludeSet = getExcludeIdSet();
    const shownCount = Math.min(filtered.length, S.viewerPageLimit);
    const shownItems = filtered.slice(0, shownCount);
    repBox.innerHTML = shownItems.map(item => {
      if (!item.fids.length) {
        return `<div class="report-line"><span class="report-line-text">${esc(item.line) || '&nbsp;'}</span></div>`;
      }
      const multi = item.fids.length > 1;
      const btns = item.fids.map(fid => {
        const tag = multi ? ` ${fid}` : '';
        const isForced = forceSet.has(fid);
        const isExcluded = excludeSet.has(fid);
        return `
          <button class="xs ${isForced ? 'success' : ''}" onclick="toggleForceId('${esc(fid)}')" title="Toggle ${esc(fid)} in Force figure IDs">${isForced ? '✓ Forced' : '+ Force ID'}${esc(tag)}</button>
          <button class="xs ${isExcluded ? 'danger' : ''}" onclick="toggleExcludeId('${esc(fid)}')" title="Toggle ${esc(fid)} in Exclude figure IDs">${isExcluded ? '✓ Excluded' : '+ Exclude'}${esc(tag)}</button>`;
      }).join('');
      return `<div class="report-line"><span class="report-line-text">${esc(item.line)}</span><span class="report-actions">${btns}</span></div>`;
    }).join('') + loadMoreViewerControls(shownCount, filtered.length);
    return;
  }

  const lines = S.filteredRecords === S.viewerRecords ? S.viewerFullLines : S.filteredRecords.map(row => row.line);
  S.viewerFilteredLines = lines;
  S.viewerVisibleText = lines.join('\n');
  updateChapterDropdown(lines, S.viewerMode === 'compare');
  window.ReaderExtras?.onRecordsFiltered();

  repBar.classList.add('hidden');
  repBox.classList.add('hidden');
  modeToggle.classList.remove('hidden');
  analyticsBox?.classList.remove('hidden');

  if (S.viewerMode === 'scene') {
    preBox.classList.add('hidden');
    rawLoadMore.classList.add('hidden');
    rawLoadMore.innerHTML = '';
    richBox.classList.add('hidden');
    richHint.classList.add('hidden');
    compareBox?.classList.add('hidden');
    sceneBox?.classList.remove('hidden');
    quoteCardBtn?.classList.remove('hidden');
    window.ReaderExtras?.renderScene?.();
    return;
  }

  if (S.viewerMode === 'compare') {
    preBox.classList.add('hidden');
    rawLoadMore.classList.add('hidden');
    rawLoadMore.innerHTML = '';
    richBox.classList.add('hidden');
    richHint.classList.add('hidden');
    sceneBox?.classList.add('hidden');
    quoteCardBtn?.classList.add('hidden');
    window.ReaderExtras?.stopScene?.();
    compareBox?.classList.remove('hidden');
    window.Pass2Extras?.renderCompare?.();
    return;
  }

  if (S.viewerMode === 'raw') {
    richBox.classList.add('hidden');
    richHint.classList.add('hidden');
    sceneBox?.classList.add('hidden');
    compareBox?.classList.add('hidden');
    quoteCardBtn?.classList.add('hidden');
    window.ReaderExtras?.stopScene?.();
    preBox.classList.remove('hidden');
    const shownCount = Math.min(lines.length, S.viewerPageLimit);
    preBox.textContent = lines.slice(0, shownCount).join('\n');
    rawLoadMore.innerHTML = loadMoreViewerControls(shownCount, lines.length);
    rawLoadMore.classList.toggle('hidden', shownCount >= lines.length);
    return;
  }

  preBox.classList.add('hidden');
  rawLoadMore.classList.add('hidden');
  rawLoadMore.innerHTML = '';
  sceneBox?.classList.add('hidden');
  compareBox?.classList.add('hidden');
  quoteCardBtn?.classList.remove('hidden');
  window.ReaderExtras?.stopScene?.();
  richBox.classList.remove('hidden');
  richHint.classList.remove('hidden');

  if (!lines.length) {
    richBox.innerHTML = '<div class="hint">No lines to display.</div>';
    document.getElementById('rich-page-info').textContent = '0 lines';
    return;
  }

  const shownCount = Math.min(lines.length, S.viewerPageLimit);
  const slice = lines.slice(0, shownCount);
  const parts = slice.map((line, idx) => {
    const t = line.trim();
    if (!t) return '<div class="rich-blank"></div>';
    if (t.startsWith('## ')) {
      const currentChapter = t.slice(3).trim();
      return `<div class="rich-chapter" id="rich-chapter-${idx}">${esc(currentChapter)}</div>`;
    }
    if (t.startsWith('#')) {
      return `<div class="rich-comment">${esc(t)}</div>`;
    }
    const parsed = S.filteredRecords[idx];
    if (parsed.kind === 'quote') {
      const idPill = parsed.speakerId
        ? `<button type="button" class="speaker-id-pill${parsed.speakerId === 'offscreen' ? ' offscreen' : ''}" data-chara-id="${esc(parsed.speakerId)}" title="Character/Figure ID: ${esc(parsed.speakerId)} (click to copy)">[${esc(parsed.speakerId)}]</button>`
        : '';
      return `<div class="rich-quote" data-line-index="${parsed.lineIndex}" data-speaker="${esc(parsed.speaker)}" data-speaker-id="${esc(parsed.speakerId)}" data-chapter="${esc(parsed.chapter)}" data-text="${esc(parsed.text)}"><button type="button" class="speaker-pill" data-speaker="${esc(parsed.speaker)}" title="Click to override '${esc(parsed.speaker)}' in Glossary">${esc(parsed.speaker)}</button>${idPill}${parsed.voiceCategory ? `<span class="hint">${esc(parsed.voiceCategory)}</span>` : ''}<span class="rich-text" tabindex="0" role="button" title="Select for Quote Card">${esc(parsed.text)}${parsed.debug ? `<span class="rich-debug">${esc(parsed.debug)}</span>` : ''}</span>${window.ResearchExtras?.contextButton?.(parsed) || ''}</div>`;
    }
    return `<div class="rich-plain">${esc(line)}</div>`;
  });

  const moreControls = loadMoreViewerControls(shownCount, lines.length);
  if (moreControls) parts.push(moreControls);
  richBox.innerHTML = parts.join('');
  document.getElementById('rich-page-info').textContent = `Showing ${shownCount.toLocaleString()} of ${lines.length.toLocaleString()} lines`;
}

function exportViewer(fmt) {
  closeExportMenu();
  if (!S.viewerPath || !S.viewerFilteredLines.length) {
    return toast('Load a file first before exporting.');
  }
  const baseName = (S.viewerName || 'quotes').replace(/\.[^.]+$/, '');
  const records = [];
  S.filteredRecords.forEach(parsed => {
    if (parsed.kind !== 'quote' && parsed.kind !== 'plain') return;
    records.push({
      line: parsed.lineIndex + 1,
      chapter: parsed.chapter,
      speaker: parsed.speaker,
      ...(parsed.voiceCategory ? { voice_category: parsed.voiceCategory } : {}),
      ...(parsed.speakerId ? { character_id: parsed.speakerId } : {}),
      text: parsed.text,
      ...(parsed.debug ? { source: parsed.debug } : {}),
    });
  });

  let content = '';
  let mime = 'text/plain;charset=utf-8';
  const ext = fmt;

  if (fmt === 'json') {
    content = JSON.stringify(records, null, 2);
    mime = 'application/json;charset=utf-8';
  } else if (fmt === 'csv') {
    const csvCell = v => `"${String(v ?? '').replace(/"/g, '""')}"`;
    const fields = ['chapter', 'speaker'];
    if (records.some(r => r.character_id)) fields.push('character_id');
    if (records.some(r => r.voice_category)) fields.push('voice_category');
    fields.push('text');
    const rows = [fields.join(','), ...records.map(r => fields.map(key => csvCell(r[key])).join(','))];
    content = '\uFEFF' + rows.join('\r\n') + '\r\n';
    mime = 'text/csv;charset=utf-8';
  } else if (fmt === 'md') {
    const md = [`# ${baseName}`, ''];
    let lastChap = null;
    records.forEach(r => {
      if (r.chapter && r.chapter !== lastChap) {
        md.push('', `## ${r.chapter}`, '');
        lastChap = r.chapter;
      }
      if (r.voice_category) md.push(`*${r.voice_category}*`);
      if (r.speaker && r.character_id) {
        md.push(`- **${r.speaker}** \`[${r.character_id}]\`: ${r.text}`);
      } else if (r.speaker) {
        md.push(`- **${r.speaker}:** ${r.text}`);
      } else {
        md.push(`- ${r.text}`);
      }
    });
    content = md.join('\n').replace(/\n{3,}/g, '\n\n') + '\n';
    mime = 'text/markdown;charset=utf-8';
  } else {
    return;
  }

  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `${baseName}.${ext}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  toast(`Exported ${records.length} line(s) as ${baseName}.${ext}.`);
}

function copyViewer() {
  navigator.clipboard.writeText(S.viewerVisibleText || '');
  toast('Copied visible text to clipboard.');
}

async function openPath(kind) {
  let path = '';
  if (kind === 'output_dir') path = S.outputDir;
  else if (kind === 'profiles_dir') path = S.profilesDir;
  else if (kind === 'viewer') path = S.viewerPath;
  else if (kind === 'glossary_file') path = S.glossaryFile;
  if (!path) return toast('Nothing selected yet.');
  try { await api('/api/open', { path }); } catch (err) { toast(err.message); }
}

function applyGlossaryPayload(res) {
  S.glossaryEntries = res.entries || [];
  S.glossaryLangKey = res.lang_key || 'en';
  S.glossaryLoaded = true;
  if (res.glossary_file) S.glossaryFile = res.glossary_file;
  const c = res.counts || { custom: 0, servant: 0, figure: 0 };
  const statsEl = document.getElementById('glossary-stats');
  if (statsEl) {
    statsEl.innerHTML = `
      <span class="stat-chip"><b>${Number(res.total) || 0}</b> terms</span>
      <span class="stat-chip custom"><b>${Number(c.custom) || 0}</b> custom</span>
      <span class="stat-chip servant"><b>${Number(c.servant) || 0}</b> servants</span>
      <span class="stat-chip figure"><b>${Number(c.figure) || 0}</b> figures</span>`;
  }
  renderGlossaryTable();
}

async function loadGlossary() {
  const lang = document.getElementById('gl-lang').value || 'en';
  const cache_dir = document.getElementById('cache_dir').value;
  document.getElementById('glossary-stats').textContent = 'Loading glossary...';
  try {
    const res = await api(`/api/glossary?target_lang=${encodeURIComponent(lang)}&cache_dir=${encodeURIComponent(cache_dir)}`);
    applyGlossaryPayload(res);
  } catch (err) {
    document.getElementById('glossary-stats').textContent = err.message;
    toast(err.message);
  }
}

function renderGlossaryTable() {
  const q = (document.getElementById('gl-search').value || '').trim().toLowerCase();
  const originFilter = document.getElementById('gl-origin').value || 'all';
  const filtered = S.glossaryEntries.filter(e => {
    if (originFilter !== 'all' && e.kind !== originFilter) return false;
    if (!q) return true;
    return (
      e.source.toLowerCase().includes(q) ||
      e.target.toLowerCase().includes(q) ||
      e.origin.toLowerCase().includes(q)
    );
  });
  S.glossaryFiltered = filtered;

  const limit = 400;
  const slice = filtered.slice(0, limit);
  const body = document.getElementById('gl-body');
  if (!slice.length) {
    body.innerHTML = `<tr><td colspan="4" class="empty-cell">No matching glossary entries. <button class="xs ghost" onclick="clearGlossaryFilters()">Clear filters</button></td></tr>`;
  } else {
    body.innerHTML = slice.map((e, i) => {
      const badgeCls = e.kind === 'custom' ? 'origin-custom' : (e.kind === 'servant' ? 'origin-servant' : 'origin-figure');
      const badgeTxt = e.kind === 'custom' ? `custom (${e.scope})` : e.origin;
      const actions = e.kind === 'custom'
        ? `<button class="xs" onclick="prefillGlossary(${i})">Edit</button> <button class="xs danger" onclick="deleteGlossaryByIdx(${i})">Delete</button>`
        : `<button class="xs" onclick="prefillGlossary(${i})">Override</button>`;
      return `
        <tr>
          <td><code>${esc(e.source)}</code></td>
          <td>${esc(e.target)}</td>
          <td><span class="badge-origin ${badgeCls}">${esc(badgeTxt)}</span></td>
          <td>${actions}</td>
        </tr>`;
    }).join('');
  }

  const footer = document.getElementById('gl-footer');
  footer.textContent = filtered.length > limit
    ? `Showing first ${limit} of ${filtered.length} matching entries — type in Search Terms to narrow results.`
    : `Showing ${filtered.length} matching ${filtered.length === 1 ? 'entry' : 'entries'}.`;
}

function clearGlossaryFilters() {
  const searchEl = document.getElementById('gl-search');
  const originEl = document.getElementById('gl-origin');
  if (searchEl) searchEl.value = '';
  if (originEl) originEl.value = 'all';
  renderGlossaryTable();
}

function prefillGlossary(idx) {
  const e = (S.glossaryFiltered || [])[idx];
  if (!e) return;
  document.getElementById('gl-src').value = e.source;
  document.getElementById('gl-dst').value = e.target;
  document.getElementById('gl-scope').value = e.scope === '*' ? '*' : 'lang';
  document.getElementById('gl-dst').focus();
}

async function addGlossaryEntry() {
  const source = document.getElementById('gl-src').value.trim();
  const target = document.getElementById('gl-dst').value.trim();
  const scope = document.getElementById('gl-scope').value || 'lang';
  const target_lang = document.getElementById('gl-lang').value || 'en';
  const cache_dir = document.getElementById('cache_dir').value;
  if (!source || !target) return toast('Enter both a source term and a preferred translation.');
  try {
    const res = await api('/api/glossary/set', { source, target, scope, target_lang, cache_dir });
    applyGlossaryPayload(res);
    document.getElementById('gl-src').value = '';
    document.getElementById('gl-dst').value = '';
    toast(`Saved glossary override: ${source} -> ${target}`);
  } catch (err) { toast(err.message); }
}

async function deleteGlossaryByIdx(idx) {
  const e = (S.glossaryFiltered || [])[idx];
  if (!e) return;
  const target_lang = document.getElementById('gl-lang').value || 'en';
  const cache_dir = document.getElementById('cache_dir').value;
  try {
    const res = await api('/api/glossary/delete', {
      source: e.source,
      raw_key: e.raw_key,
      scope: e.scope,
      target_lang,
      cache_dir,
    });
    applyGlossaryPayload(res);
    toast(`Deleted custom override for '${e.source}'.`);
  } catch (err) { toast(err.message); }
}

function classifyLogLine(line) {
  const s = String(line || '');
  const low = s.toLowerCase();
  if (low.includes('[error]') || low.includes('[batch error]') || low.includes('error:') || low.includes('traceback')) {
    return 'log-error';
  }
  if (low.includes('[offline]')) {
    return 'log-offline';
  }
  if (low.includes('[warning]') || low.includes('[skip]') || low.includes('cancelled')) {
    return 'log-warn';
  }
  if (low.includes('[done]') || low.includes('finished') || low.includes('wrote ') || low.includes('saved ')) {
    return 'log-ok';
  }
  if (/^\[(app|batch|translate|glossary|profile|cache|jp-catchup|voices)/i.test(s.trim())) {
    return 'log-info';
  }
  return 'log-default';
}

function updateLogSummary() {
  const dot = document.getElementById('log-status-dot');
  const statusEl = document.getElementById('log-summary-status');
  const badge = document.getElementById('log-error-badge');
  const lastEl = document.getElementById('log-last-line');
  const errorCount = S.logLines.filter(line => classifyLogLine(line) === 'log-error').length;
  const running = !!S.isRunning;
  if (dot) {
    dot.classList.toggle('running', running);
    dot.classList.toggle('error', !running && errorCount > 0);
  }
  if (statusEl) {
    statusEl.textContent = running
      ? (S.lastProgressLabel || 'Working...')
      : (errorCount ? 'Completed with errors' : 'Ready');
  }
  if (badge) {
    badge.textContent = `${errorCount} error${errorCount === 1 ? '' : 's'}`;
    badge.classList.toggle('hidden', errorCount === 0);
  }
  if (lastEl) {
    lastEl.textContent = S.logLines.length ? S.logLines[S.logLines.length - 1] : 'No activity yet.';
  }
}

function appendLogLines(lines) {
  if (!lines || !lines.length) return;
  const box = document.getElementById('log-box');
  if (!box) return;
  const frag = document.createDocumentFragment();
  lines.forEach(line => {
    S.logLines.push(line);
    const div = document.createElement('div');
    div.className = `log-line ${classifyLogLine(line)}`;
    div.textContent = line;
    frag.appendChild(div);
  });
  box.appendChild(frag);
  while (box.childElementCount > MAX_LOG_LINES) {
    box.removeChild(box.firstElementChild);
  }
  if (S.logLines.length > MAX_LOG_LINES) {
    S.logLines = S.logLines.slice(-MAX_LOG_LINES);
  }
  if (S.logAutoScroll) {
    box.scrollTop = box.scrollHeight;
  }
  updateLogSummary();
}

function copyLog() {
  navigator.clipboard.writeText(S.logLines.join('\n'));
  toast('Copied activity log to clipboard.');
}

function clearLog() {
  S.logLines = [];
  const box = document.getElementById('log-box');
  if (box) box.innerHTML = '';
  S.logAutoScroll = true;
  document.getElementById('log-scroll-pill')?.classList.add('hidden');
  updateLogSummary();
}

function resumeLogAutoScroll() {
  const box = document.getElementById('log-box');
  S.logAutoScroll = true;
  document.getElementById('log-scroll-pill')?.classList.add('hidden');
  if (box) box.scrollTop = box.scrollHeight;
}

async function checkUpdates() {
  if (isOffline()) return;
  try {
    const cache_dir = document.getElementById('cache_dir').value;
    const res = await api(`/api/updates?cache_dir=${encodeURIComponent(cache_dir)}&offline=0`);
    const updates = res.updates || {};
    const stale = Object.entries(updates)
      .filter(([, info]) => info && info.update_available)
      .map(([reg]) => reg);
    if (stale.length && !isOffline()) {
      document.getElementById('update-banner-text').textContent =
        `Atlas Academy game data update available for: ${stale.join(', ')}. Enable "Re-download metadata" on your next run to fetch new scripts.`;
      document.getElementById('update-banner').classList.remove('hidden');
    }
  } catch (_) {
    // Non-blocking: ignore offline / timeout errors
  }
}

function enableRefreshFromBanner() {
  if (isOffline()) return toast('Disable Offline mode first to re-download metadata.');
  document.getElementById('refresh').checked = true;
  updateWorkspaceBadge();
  document.getElementById('update-banner').classList.add('hidden');
  toast('Enabled "Re-download metadata" for your next run.');
}

function dismissUpdateBanner() {
  document.getElementById('update-banner').classList.add('hidden');
}

function formatTimestamp(ts) {
  if (!ts) return '—';
  try {
    return new Date(ts * 1000).toLocaleString();
  } catch (_) {
    return '—';
  }
}

function renderCacheStats(stats) {
  const pathEl = document.getElementById('cache-modal-path');
  const bodyEl = document.getElementById('cache-modal-body');
  if (pathEl) pathEl.textContent = `Cache folder: ${stats.cache_dir || ''}`;
  const tr = stats.translations || { file_count: 0, entry_count: 0, total_bytes: 0, files: [] };
  const regions = stats.regions || {};

  const regionRows = Object.entries(regions).map(([reg, info]) => {
    const badges = [
      info.has_servants ? 'Servants' : null,
      info.has_war ? 'Wars' : null,
      info.has_script_index ? 'Index' : null,
      info.has_figure_index ? 'NPCs' : null,
    ].filter(Boolean).join(', ') || 'Empty';
    return `
      <tr>
        <td><b>${esc(reg)}</b></td>
        <td>${(info.scripts_count || 0).toLocaleString()} <span class="hint">(${formatBytes(info.scripts_bytes)})</span></td>
        <td>${(info.exports_count || 0).toLocaleString()} <span class="hint">(${formatBytes(info.exports_bytes)})</span></td>
        <td>${(info.faces_count || 0).toLocaleString()} <span class="hint">(${formatBytes(info.faces_bytes)})</span></td>
        <td>${(info.voices_count || 0).toLocaleString()} <span class="hint">(${formatBytes(info.voices_bytes)})</span></td>
        <td class="hint">${esc(badges)}${info.last_updated ? `<br/>Updated: ${esc(formatTimestamp(info.last_updated))}` : ''}</td>
        <td><b>${formatBytes(info.total_bytes)}</b></td>
      </tr>`;
  }).join('');

  const trFilesHtml = tr.files && tr.files.length
    ? tr.files.map(f => `<li><code>${esc(f.name)}</code> — ${(f.entries || 0).toLocaleString()} cached string(s) (${formatBytes(f.bytes)})</li>`).join('')
    : '<li class="hint">No cached translations yet.</li>';

  bodyEl.innerHTML = `
    <div class="cache-summary-grid">
      <div class="cache-stat-card"><div class="cache-stat-label">Total Cache Size</div><div class="cache-stat-val">${formatBytes(stats.total_bytes)}</div></div>
      <div class="cache-stat-card"><div class="cache-stat-label">Total Cached Files</div><div class="cache-stat-val">${(stats.total_files || 0).toLocaleString()}</div></div>
      <div class="cache-stat-card"><div class="cache-stat-label">Translation Entries</div><div class="cache-stat-val">${(tr.entry_count || 0).toLocaleString()} <span class="hint">(${formatBytes(tr.total_bytes)})</span></div></div>
    </div>
    <div class="table-wrap" style="max-height:240px;margin-bottom:10px">
      <table>
        <thead>
          <tr><th>Region</th><th>Scripts</th><th>Exports</th><th>Faces</th><th>Voices</th><th>Metadata</th><th>Size</th></tr>
        </thead>
        <tbody>${regionRows}</tbody>
      </table>
    </div>
    <div class="hint" style="margin-bottom:4px"><b>Translation Cache Files (${tr.file_count || 0}):</b></div>
    <ul style="margin:0;padding-left:18px;font-size:12px;line-height:1.6">${trFilesHtml}</ul>
  `;
  const clearBtn = document.getElementById('btn-clear-tr-cache');
  if (clearBtn) clearBtn.disabled = !(tr.file_count > 0);
  document.getElementById('btn-clear-voices').disabled = !Object.values(regions).some(info => info.voices_count);
}

async function refreshCacheStats() {
  const bodyEl = document.getElementById('cache-modal-body');
  if (bodyEl) bodyEl.innerHTML = '<div class="hint">Scanning local cache...</div>';
  try {
    const cache_dir = document.getElementById('cache_dir').value;
    const stats = await api(`/api/cache/stats?cache_dir=${encodeURIComponent(cache_dir)}`);
    renderCacheStats(stats);
  } catch (err) {
    if (bodyEl) bodyEl.innerHTML = `<div class="hint">Failed to load cache info: ${esc(err.message)}</div>`;
    toast(err.message);
  }
}

async function openCacheModal() {
  const modal = document.getElementById('cache-modal');
  if (!modal) return;
  S.lastFocusedBeforeModal = document.activeElement;
  modal.classList.remove('hidden');
  document.getElementById('cache-modal-close')?.focus();
  await saveCacheDirSetting(false);
  refreshCacheStats();
}

function closeCacheModal() {
  const modal = document.getElementById('cache-modal');
  if (!modal || modal.classList.contains('hidden')) return;
  modal.classList.add('hidden');
  if (S.lastFocusedBeforeModal && typeof S.lastFocusedBeforeModal.focus === 'function') {
    S.lastFocusedBeforeModal.focus();
  }
  S.lastFocusedBeforeModal = null;
}

async function clearTranslationCache() {
  if (!confirm('Clear all cached translations in .fgo_cache/translations/?\n\nYour downloaded FGO scripts, metadata, and face icons will NOT be touched.')) {
    return;
  }
  try {
    const cache_dir = document.getElementById('cache_dir').value;
    const res = await api('/api/cache/clear-translations', { cache_dir });
    if (res.stats) renderCacheStats(res.stats);
    toast(`Cleared ${res.cleared_files || 0} translation cache file(s).`);
  } catch (err) {
    toast(err.message);
  }
}

async function clearVoiceCache() {
  if (!confirm('Clear all cached voice clips? Scripts, faces, metadata and translations will be kept.')) return;
  window.ResearchExtras?.stopVoice();
  try {
    const res = await api('/api/cache/clear-voices', {});
    renderCacheStats(res.stats);
    window.ResearchExtras?.checkVoice();
    toast(`Cleared ${res.cleared_files} voice clip(s).`);
  } catch (err) { toast(err.message); }
}

let tabConnection, pollTimer;
function connectTab() {
  if (!tabConnection && window.EventSource) tabConnection = new EventSource('/api/tab');
}
function disconnectTab() {
  window.ResearchExtras?.stopVoice();
  tabConnection?.close();
  tabConnection = null;
}

async function quitApp() {
  window.ResearchExtras?.stopVoice();
  try { await api('/api/shutdown', {}); }
  catch (err) { toast(`Could not confirm shutdown: ${err.message}`); return; }
  clearInterval(pollTimer);
  window.removeEventListener('pageshow', connectTab);
  window.removeEventListener('pagehide', disconnectTab);
  window.ResearchExtras?.resetPlayer();
  disconnectTab();
  document.body.innerHTML = '<div style="padding:40px;text-align:center;color:#93a0b8"><h2>FGO Quote Parser stopped.</h2><p>You can close this browser tab.</p></div>';
}

async function pollStatus() {
  if (S.polling || S.startingJob) return;
  S.polling = true;
  const epoch = S.jobEpoch;
  try {
    const st = await api(`/api/status?since=${S.logCursor}`);
    if (epoch !== S.jobEpoch) return;
    const pending = S.pendingSave;
    if (pending && !st.running && st.job_id >= pending.jobId) {
      S.pendingSave = null;
      if (st.job_id === pending.jobId && st.saved_profile === pending.name && S.loadedProfile === pending.name) {
        markProfileClean(pending.signature);
      }
    }
    if (st.log_reset) clearLog();
    if (st.logs && st.logs.length) {
      appendLogLines(st.logs);
    }
    if (Number.isFinite(st.log_total)) S.logCursor = st.log_total;
    const pct = st.progress.total > 0
      ? Math.min(100, Math.round((st.progress.current / st.progress.total) * 100))
      : (st.running ? 10 : 0);
    const label = st.progress.total > 0
      ? `[${st.progress.stage}] ${st.progress.current}/${st.progress.total} (${pct}%)`
      : st.progress.stage;

    setRunButtonsBusy(st.running);
    window.ResearchExtras?.cacheProgress(st);
    S.lastProgressLabel = label || 'Ready';
    updateHeaderPill();
    updateLogSummary();
    if (st.job_type === 'translation') {
      document.getElementById('tr-progress-bar').style.width = `${st.running ? pct : (st.progress.stage.startsWith('Finished') ? 100 : 0)}%`;
      document.getElementById('tr-progress-text').textContent = label;
    } else {
      document.getElementById('progress-bar').style.width = `${st.running ? pct : (st.progress.stage.startsWith('Finished') ? 100 : 0)}%`;
      document.getElementById('progress-text').textContent = label;
    }

    if (st.last_translated) S.lastTranslated = st.last_translated;
    if (st.output_files) {
      const prevSig = S.outputFiles.map(f => `${f.name}:${f.size}`).join('|');
      const nextSig = st.output_files.map(f => `${f.name}:${f.size}`).join('|');
      if (prevSig !== nextSig) fillOutputLists(st.output_files);
    }
    if (st.profiles) fillProfileList(st.profiles);
  } catch (_) {
    // A transient connection failure is retried on the next tick.
  } finally {
    S.polling = false;
  }
}

function bindInteractiveListeners() {
  const logBox = document.getElementById('log-box');
  if (logBox) {
    logBox.addEventListener('scroll', () => {
      const atBottom = (logBox.scrollHeight - logBox.scrollTop - logBox.clientHeight) <= 24;
      S.logAutoScroll = atBottom;
      document.getElementById('log-scroll-pill')?.classList.toggle('hidden', atBottom);
    });
  }
  const logDock = document.getElementById('log-dock');
  if (logDock) {
    if (localStorage.getItem('fgo_log_open') === '0') logDock.open = false;
    logDock.addEventListener('toggle', () => {
      localStorage.setItem('fgo_log_open', logDock.open ? '1' : '0');
    });
  }

  const richBox = document.getElementById('rich-viewer');
  if (richBox) {
    richBox.addEventListener('keydown', ev => {
      if (ev.target.matches('.rich-text') && (ev.key === 'Enter' || ev.key === ' ')) {
        ev.preventDefault();
        ev.target.click();
      }
    });
    richBox.addEventListener('click', ev => {
      const pill = ev.target.closest('.speaker-pill');
      if (pill && pill.dataset.speaker) {
        openSpeakerInGlossary(pill.dataset.speaker);
        return;
      }
      const idPill = ev.target.closest('.speaker-id-pill');
      if (idPill && idPill.dataset.charaId) {
        navigator.clipboard.writeText(idPill.dataset.charaId);
        toast(`Copied ID '${idPill.dataset.charaId}' to clipboard.`);
      }
    });
  }

  ['force_ids', 'exclude_ids'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('input', syncIdDependentViews);
  });
  ['exclude_names', 'aliases', 'voice_form'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('input', () => {
      updateAdvancedBadge();
      updateUnsavedIndicator();
    });
  });
  ['include_source', 'include_chara_id', 'promote'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('change', () => {
      updateAdvancedBadge();
      updateUnsavedIndicator();
    });
  });
  ['voice_myroom', 'voice_battle', 'include_offscreen', 'group_by_chapter', 'deduplicate'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('change', updateUnsavedIndicator);
  });
  document.querySelectorAll('input[name="story_mode"]').forEach(el => {
    el.addEventListener('change', updateUnsavedIndicator);
  });

  const trLangEl = document.getElementById('tr-lang');
  if (trLangEl) trLangEl.addEventListener('change', onTranslateLangChange);

  document.addEventListener('click', ev => {
    const menu = document.getElementById('export-menu');
    if (menu && menu.open && !menu.contains(ev.target)) {
      menu.removeAttribute('open');
    }
  });

  document.addEventListener('keydown', ev => {
    if (document.querySelector('dialog[open]')) return;
    const modal = document.getElementById('cache-modal');
    const modalOpen = modal && !modal.classList.contains('hidden');
    if (ev.key === 'Escape') {
      if (modalOpen) {
        closeCacheModal();
      } else {
        closeExportMenu();
      }
      return;
    }
    if (modalOpen && ev.key === 'Tab') {
      const focusables = [...modal.querySelectorAll('button, input, select, textarea, [href], [tabindex]:not([tabindex="-1"])')]
        .filter(el => !el.disabled && el.offsetParent !== null);
      if (focusables.length) {
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (ev.shiftKey && document.activeElement === first) {
          ev.preventDefault();
          last.focus();
        } else if (!ev.shiftKey && document.activeElement === last) {
          ev.preventDefault();
          first.focus();
        }
      }
      return;
    }
    if (ev.altKey && !ev.ctrlKey && !ev.metaKey && ['1', '2', '3', '4'].includes(ev.key)) {
      ev.preventDefault();
      switchTab(['extract', 'translate', 'viewer', 'glossary'][Number(ev.key) - 1]);
      return;
    }
    const tag = (ev.target?.tagName || '').toLowerCase();
    const typing = tag === 'input' || tag === 'textarea' || tag === 'select' || ev.target?.isContentEditable;
    if (!typing && !modalOpen && ev.key === '/') {
      ev.preventDefault();
      const focusIds = { extract: 'search-q', translate: 'tr-file', viewer: 'viewer-filter', glossary: 'gl-search' };
      document.getElementById(focusIds[S.activeTab])?.focus();
      return;
    }
    if ((ev.ctrlKey || ev.metaKey) && ev.key === 'Enter' && !S.isRunning && !modalOpen) {
      if (S.activeTab === 'extract') {
        ev.preventDefault();
        runExtraction();
      } else if (S.activeTab === 'translate') {
        ev.preventDefault();
        runTranslate();
      }
    }
  });
}

async function init() {
  initTheme();
  connectTab();
  window.addEventListener('pagehide', disconnectTab);
  window.addEventListener('pageshow', connectTab);
  const data = await api('/api/init');
  S.outputDir = data.output_dir;
  S.profilesDir = data.profiles_dir;
  S.glossaryFile = data.glossary_file || '';
  S.regionLang = data.region_lang || {};

  const regSel = document.getElementById('region');
  regSel.innerHTML = data.regions.map(r => `<option value="${r}">${r}</option>`).join('');
  regSel.value = data.settings.region || 'NA';
  document.getElementById('cache_dir').value = data.settings.cache_dir || '';
  document.getElementById('out_file').value = data.settings.out_file || '';
  document.getElementById('offline_mode').checked = !!data.settings.offline;
  applyOfflineUI();

  const langOpts = (data.target_languages || []).map(l => `<option value="${esc(l.code)}">${esc(l.label)}</option>`).join('');
  document.getElementById('tr-lang').innerHTML = langOpts;
  document.getElementById('gl-lang').innerHTML = langOpts;

  const savedEng = localStorage.getItem('fgo_tr_engine');
  if (savedEng) document.getElementById('tr-engine').value = savedEng;
  document.getElementById('tr-deepl-key').value = localStorage.getItem('fgo_deepl_key') || '';
  document.getElementById('tr-llm-url').value = localStorage.getItem('fgo_llm_url') || 'http://localhost:11434/v1';
  document.getElementById('tr-llm-model').value = localStorage.getItem('fgo_llm_model') || 'llama3.1';
  document.getElementById('tr-llm-key').value = localStorage.getItem('fgo_llm_key') || '';
  onEngineChange();

  bindInteractiveListeners();
  window.ReaderExtras?.init?.();
  window.Pass2Extras?.init?.();
  window.ResearchExtras?.init();
  updateCatchupUI();
  fillProfileList(data.profiles, '');
  fillOutputLists(data.output_files);
  renderSelected();
  setSearchMode('servants');
  markProfileClean();
  updateAdvancedBadge();
  updateLogSummary();
  if (!isOffline()) {
    checkUpdates();
  }
  pollStatus();
  pollTimer = setInterval(pollStatus, 700);
}

init();






