(function () {
  'use strict';
  const byId = id => document.getElementById(id);
  const byLine = new Map();
  const takes = new Map();
  let profiles = [];
  let visibleLore = '';
  let filterKey = 'all';
  let active = null;
  let windowSize = 6;
  let contextRequest = 0;
  let excerpt = '';
  let source = null;
  let cacheJob = null;
  let packRequest = 0;
  let packTimer = null;
  let previewOptions = null;

  async function loadArchive(path) {
    if (!/\.txt$/i.test(path)) return null;
    try { return await api(`/api/archive?path=${encodeURIComponent(path)}`); }
    catch (_) { return { available: false }; }
  }
  function setArchive(value, txtHash) {
    close();
    resetPlayer();
    source = null;
    if (byId('pack-drawer').open) byId('pack-drawer').close();
    resetPreview();
    byId('btn-research-pack').classList.add('hidden');
    byId('voice-cache-all').classList.add('hidden');
    takes.clear();
    profiles = [];
    visibleLore = '';
    if (byId('lore-drawer').open) byId('lore-drawer').close();
    byId('lore-content').innerHTML = '';
    byId('btn-profile-lore').classList.add('hidden');
    byLine.clear();
    filterKey = 'all';
    renderPills();
    if (!txtHash || !value?.available || value.schema_version !== 1 || value.manifest?.txt_sha256 !== txtHash) return;
    source = { path: S.viewerPath, txt_sha256: txtHash };
    const methods = new Set((value.story || []).filter(r => r.status === 'confirmed').map(r => r.attribution));
    const voices = value.voices || [];
    const battle = r => ['battle', 'treasureDevice'].includes(r.voice_group);
    const available = { story: methods.has('slot') || methods.has('talk'), offscreen: methods.has('offscreen'),
      myroom: voices.some(r => !battle(r)), battle: voices.some(battle), lore: !!value.lore?.length };
    for (const [key, enabled] of Object.entries(available)) {
      const box = byId(`pack-${key}`);
      box.disabled = !enabled;
      box.checked = enabled && (key === 'story' || key === 'myroom' ||
        (!available.story && !available.myroom && (key === 'battle' || (!available.battle && key === 'lore'))));
    }
    byId('pack-machine').checked = false;
    byId('btn-research-pack').classList.toggle('hidden', !Object.values(available).some(Boolean));
    byId('voice-cache-all').classList.toggle('hidden', value.manifest.kind !== 'voices' || !voices.length);
    updateCacheButton();
    if (Array.isArray(value.lore)) profiles = value.lore.filter(row => row && typeof row === 'object');
    byId('btn-profile-lore').classList.toggle('hidden', !profiles.length);
    // The main story archive also carries voice evidence, but its indices belong to the voices TXT.
    if (value.manifest.kind === 'voices' && Array.isArray(value.voices)) {
      for (const take of value.voices) {
        const versions = Array.isArray(take?.other_lines) ? take.other_lines : [];
        for (const version of [...versions, take]) {
          const index = version?.line_index;
          if (!Number.isInteger(index) || S.viewerRecords[index]?.kind !== 'quote') continue;
          if (!takes.has(index)) takes.set(index, []);
          takes.get(index).push(take);
        }
      }
    }
    if (value.manifest.kind !== 'story' || !Array.isArray(value.story)) return;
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
    if (takes.has(parsed.lineIndex)) {
      return `<button type="button" class="small ghost context-action" onclick="ResearchExtras.playLine(${parsed.lineIndex}, this)">Play</button>`;
    }
    if (!byLine.has(parsed.lineIndex)) return '';
    return `<button type="button" class="small ghost context-action" onclick="ResearchExtras.openForLine(${parsed.lineIndex})">Context</button>`;
  }
  function syncScene(parsed) {
    resetPlayer();
    if (takes.has(parsed?.lineIndex)) showVoice(parsed.lineIndex);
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
  // Atlas uses different condition shapes for subtitle unlocks, play rules and profile comments.
  function conditionLabel(condition) {
    const { condType, value, condValue, condValues, targetId, condMessage } = condition || {};
    const n = value ?? condValue ?? condValues?.[0];
    let label;
    switch (condType) {
      case 'none': label = 'Unlocked'; break;
      case 'birthDay': case 'birthday': label = 'Birthday'; break;
      case 'friendship': case 'svtFriendship': case 'bond': label = `Bond level ${n ?? '?'}`; break;
      case 'limitCount': case 'limitCountCommon': case 'svtLimit': case 'ascension': label = `Ascension ${n ?? '?'}`; break;
      case 'questClear': label = `Clear quest ${targetId || n || '?'}`; break;
      case 'svtGet': label = `Obtain Servant ${targetId || n || '?'}`; break;
      default: {
        // Do not include hidden comment text in an unknown condition badge.
        const { comment, ...raw } = condition || {};
        label = JSON.stringify(typeof condition === 'object' ? raw : condition);
      }
    }
    if (targetId && ['svtFriendship', 'svtLimit'].includes(condType)) label += ` · Servant ${targetId}`;
    return condMessage ? `${label} · ${condMessage}` : label;
  }

  function renderLore() {
    const reveal = byId('lore-spoilers').checked;
    const lines = [];
    byId('lore-status').textContent = '';
    byId('lore-content').innerHTML = profiles.map(profile => {
      const title = `${profile.name || 'Servant'} · ${profile.region}`;
      const credits = `Voice: ${profile.cv || 'Unknown'} · Illustrator: ${profile.illustrator || 'Unknown'}`;
      lines.push(title, credits);
      const comments = Array.isArray(profile.comments) ? profile.comments : [];
      const body = comments.filter(Boolean).map(row => {
        if (!reveal && (profile.region === 'JP' || row.condType !== 'none' || row.condMessage)) {
          const lock = profile.region === 'JP' ? 'JP' : 'Locked';
          return `<article class="hint"><span class="lore-badge">${lock}</span> Hidden · reveal spoilers to read</article>`;
        }
        const badge = conditionLabel(row);
        lines.push(`[${badge}]`, row.comment || '');
        return `<article><span class="lore-badge">${esc(badge)}</span><p>${esc(row.comment)}</p></article>`;
      }).join('');
      lines.push('');
      return `<section class="lore-profile"><h3>${esc(title)}</h3><div class="hint">${esc(credits)}</div>${body || '<p>No cached comments.</p>'}</section>`;
    }).join('');
    visibleLore = lines.join('\n').trim();
  }

  function openLore() {
    if (!profiles.length) return;
    ReaderExtras.stopScene();
    stopVoice();
    checkVoice();
    byId('lore-spoilers').checked = false;
    renderLore();
    byId('lore-content').scrollTop = 0;
    byId('lore-drawer').showModal();
  }

  async function copyLore() {
    try {
      await navigator.clipboard.writeText(visibleLore);
      byId('lore-status').textContent = 'Visible profile lore copied.';
    } catch (_) { byId('lore-status').textContent = 'Clipboard unavailable. Select text to copy.'; }
  }

  // One movable control strip and one live HTMLAudioElement. Each clip has its
  // own element so queued media events from a previous take cannot advance it.
  let lineTakes = [];
  let take = null;
  let clips = [];
  let clip = 0;
  let audio = null;
  let playing = false;
  let delayTimer = null;
  let delayLeft = 0;
  let delayStart = 0;
  let checkId = 0;

  function voiceUrl() {
    return `/api/voice?url=${encodeURIComponent(clips[clip])}&offline=${isOffline() ? 1 : 0}`;
  }

  async function checkVoice() {
    const id = ++checkId;
    if (!clips.length) return;
    const status = byId('voice-status');
    status.textContent = 'Checking cache…';
    try {
      const info = await api(voiceUrl() + '&check=1');
      if (id !== checkId) return;
      status.textContent = info.cached ? (info.offline ? 'Cached · offline' : 'Cached')
        : (info.offline ? 'Offline · clip not cached' : 'Not cached · downloads on play');
    } catch (_) {
      if (id === checkId) status.textContent = 'Cache status unavailable';
    }
  }

  function clock(seconds) {
    return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
  }

  function updateTime() {
    const duration = Number.isFinite(audio?.duration) ? audio.duration : 0;
    const position = audio?.currentTime || 0;
    const seek = byId('voice-seek');
    seek.disabled = !duration;
    seek.max = duration;
    seek.value = position;
    byId('voice-clock').textContent = `${clock(position)} / ${clock(duration)}`;
  }

  function setPlaying(on) {
    playing = on;
    byId('voice-play').textContent = on ? 'Pause' : 'Play';
  }

  function releaseClip() {
    ++checkId;
    clearTimeout(delayTimer);
    delayTimer = null;
    delayLeft = 0;
    if (audio) {
      const old = audio;
      audio = null;
      old.onended = old.onerror = old.ontimeupdate = old.onloadedmetadata = old.onplaying = null;
      old.pause();
      old.removeAttribute('src');
      old.load();
    }
    setPlaying(false);
    updateTime();
  }

  function stopVoice() {
    if (!take) return;
    releaseClip();
    selectClip(0);
    if (clips.length) byId('voice-status').textContent = 'Stopped';
  }

  function resetPlayer() {
    if (!take) return;
    releaseClip();
    lineTakes = [];
    take = null;
    clips = [];
    const player = byId('voice-player');
    player.classList.add('hidden');
    byId('scene-voice-slot').appendChild(player);
  }

  function selectClip(index) {
    clip = index;
    byId('voice-clip').textContent = clips.length ? `Clip ${clip + 1} / ${clips.length}` : 'No audio';
    const seconds = Number(take.delay?.[clip]);
    delayLeft = Number.isFinite(seconds) ? Math.min(60000, Math.max(0, seconds * 1000)) : 0;
  }

  function resumeClip() {
    if (!clips.length) return;
    ReaderExtras.stopScene();
    setPlaying(true);
    if (delayLeft > 0) {
      delayStart = performance.now();
      delayTimer = setTimeout(() => {
        delayTimer = null;
        delayLeft = 0;
        resumeClip();
      }, delayLeft);
      return;
    }
    ++checkId;
    const media = audio || new Audio();
    const fail = () => {
      if (media !== audio) return;
      releaseClip();
      byId('voice-status').textContent = isOffline() ? 'Offline · clip missing or unreadable' : 'Clip unavailable · press Play to retry';
    };
    if (!audio) {
      audio = media;
      byId('voice-status').textContent = 'Loading clip…';
      media.onerror = fail;
      media.ontimeupdate = media.onloadedmetadata = updateTime;
      media.onplaying = () => {
        if (audio === media) byId('voice-status').textContent = isOffline() ? 'Cached · offline' : 'Cached';
      };
      media.onended = () => {
        if (audio !== media || !playing) return;
        const next = clip + 1;
        releaseClip();
        if (next < clips.length) {
          selectClip(next);
          checkVoice();
          resumeClip();
        } else {
          selectClip(0);
          checkVoice();
        }
      };
      media.src = voiceUrl();
      media.volume = Number(byId('voice-volume').value);
      media.playbackRate = Number(byId('voice-speed').value);
    }
    media.play().catch(error => {
      if (error.name !== 'AbortError') fail();
    });
  }

  function toggleVoice() {
    if (!playing) return resumeClip();
    if (delayTimer !== null) {
      clearTimeout(delayTimer);
      delayTimer = null;
      delayLeft = Math.max(0, delayLeft - (performance.now() - delayStart));
    }
    setPlaying(false);
    audio?.pause();
  }

  function chooseTake(index) {
    releaseClip();
    take = lineTakes[index];
    clips = Array.isArray(take.audio_assets) ? take.audio_assets : [];
    selectClip(0);
    const rules = items => Array.isArray(items) && items.length ? items.map(conditionLabel).join(' · ') : 'None listed';
    byId('voice-details').textContent = [
      `Form: ${take.form_label || 'Not specified'} · Group: ${take.voice_group || 'Unknown'}`,
      `Original: ${take.original_text || take.subtitle || 'Not provided'}`,
      `Unlock: ${rules(take.conds)}`, `Playback: ${rules(take.play_conds)}`,
    ].join('\n');
    byId('voice-play').disabled = byId('voice-replay').disabled = !clips.length;
    byId('voice-status').textContent = clips.length ? '' : 'No official assets listed';
    checkVoice();
  }

  function showVoice(index) {
    lineTakes = takes.get(index);
    const selector = byId('voice-take');
    selector.innerHTML = lineTakes.map((_, i) => `<option value="${i}">Take ${i + 1}</option>`).join('');
    selector.classList.toggle('hidden', lineTakes.length < 2);
    const row = S.viewerRecords[index];
    byId('voice-title').textContent = row.voiceCategory || row.speaker || 'Official voice';
    byId('voice-player').classList.remove('hidden');
    chooseTake(0);
  }

  function playLine(index, button) {
    if (!takes.has(index)) return;
    const quote = button.closest('.rich-quote');
    if (quote.nextElementSibling === byId('voice-player')) return toggleVoice();
    resetPlayer();
    quote.after(byId('voice-player'));
    showVoice(index);
    byId('voice-player').scrollIntoView?.({ block: 'nearest' });
    resumeClip();
  }

  function updateCacheButton() {
    const button = byId('voice-cache-all');
    button.disabled = isOffline() || !!S.isRunning;
    button.title = isOffline() ? 'Disable Offline mode to download clips' : 'Cache missing clips from this file only';
  }

  async function cacheAll() {
    if (!source || S.isRunning || isOffline() || byId('voice-cache-all').classList.contains('hidden')) return;
    if (!confirm(`Download every missing voice clip in ${S.viewerName}, including alternative takes? This can use substantial disk space and bandwidth.`)) return;
    startJobRequest();
    try {
      const result = await api('/api/voices/cache-all', source);
      cacheJob = result.job_id;
    } catch (error) {
      setRunButtonsBusy(false);
      toast(error.message);
    } finally {
      S.startingJob = false;
      pollStatus();
    }
  }

  function cacheProgress(state) {
    const caching = state.running && state.job_type === 'voice_cache';
    byId('voice-cache-cancel').classList.toggle('hidden', !caching);
    byId('voice-cache-all').textContent = caching
      ? `Caching ${state.progress.current}/${state.progress.total}` : 'Cache All Audio';
    if (caching) cacheJob = state.job_id;
    else if (cacheJob !== null && state.job_id >= cacheJob) {
      if (state.job_id === cacheJob) toast(state.progress.stage);
      cacheJob = null;
      checkVoice();
    }
  }

  function resetPreview() {
    ++packRequest;
    clearTimeout(packTimer);
    previewOptions = null;
    for (const id of ['preview', 'status', 'counts', 'digest']) byId(`pack-${id}`).textContent = '';
    byId('pack-download').disabled = byId('pack-copy').disabled = true;
  }

  function schedulePreview(immediate = false) {
    resetPreview();
    const fmt = byId('pack-format').value;
    const lore = byId('pack-lore').checked && fmt !== 'txt';
    byId('pack-lore').disabled = !profiles.length || fmt === 'txt';
    byId('pack-spoilers').disabled = !lore;
    if (!lore) byId('pack-spoilers').checked = false;
    byId('pack-master').disabled = !['txt', 'zip'].includes(fmt);
    const opts = { ...source, format: fmt, mode: byId('pack-mode').value,
      budget: Number(byId('pack-budget').value), target_lang: byId('tr-lang').value || 'en' };
    for (const key of ['story', 'offscreen', 'myroom', 'battle', 'lore', 'spoilers', 'machine', 'master']) {
      const input = byId(`pack-${key}`);
      opts[key] = input.checked && !input.disabled;
    }
    if (!Number.isInteger(opts.budget) || opts.budget < 1 || opts.budget > 10000000) {
      byId('pack-counts').textContent = 'Enter a whole character budget from 1 to 10,000,000.';
      return;
    }
    byId('pack-counts').textContent = 'Building local preview…';
    if (immediate) return previewPack(opts, packRequest);
    packTimer = setTimeout(() => previewPack(opts, packRequest), 220);
  }

  async function previewPack(opts, request) {
    try {
      const result = await api('/api/research/preview', opts);
      if (request !== packRequest) return;
      previewOptions = opts;
      const { dialogue, matching, lore } = result.counts;
      byId('pack-counts').textContent = `${dialogue}/${matching} dialogue lines · ${lore} profile sections · ` +
        `${result.characters}/${opts.budget} characters · ${result.estimated_tokens} estimated tokens\n` +
        `Formatted preview: ${result.preview_characters} characters · ${result.preview_estimated_tokens} estimated tokens`;
      byId('pack-digest').textContent = result.highlights;
      byId('pack-preview').textContent = result.preview;
      byId('pack-preview').scrollTop = 0;
      const empty = opts.format === 'json' ? !result.counts.entries : (!dialogue && !lore);
      byId('pack-status').textContent = empty ? 'No matches fit. Check sources and budget.' :
        (opts.format === 'json' ? `${result.counts.entries} lore and glossary entries.` : '');
      byId('pack-copy').disabled = !result.preview;
      byId('pack-download').disabled = empty;
    } catch (error) {
      if (request === packRequest) byId('pack-counts').textContent = error.message;
    }
  }

  function openPack() {
    if (!source) return;
    ReaderExtras.stopScene();
    stopVoice();
    checkVoice();
    byId('pack-source').textContent = S.viewerName;
    byId('pack-spoilers').checked = false;
    byId('pack-drawer').showModal();
    return schedulePreview(true);
  }

  async function downloadPack() {
    const opts = previewOptions;
    if (!opts) return;
    byId('pack-download').disabled = true;
    try {
      const response = await fetch('/api/research/export', { method: 'POST',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(opts) });
      if (!response.ok) throw new Error((await response.json()).error || 'Download failed.');
      const blob = await response.blob();
      if (opts !== previewOptions) return;
      const link = document.createElement('a');
      link.download = response.headers.get('Content-Disposition')?.match(/filename="([\w.-]+)"/)?.[1] || `research.${opts.format}`;
      link.href = URL.createObjectURL(blob);
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) {
      if (opts === previewOptions) byId('pack-status').textContent = error.message;
    } finally {
      if (opts === previewOptions) byId('pack-download').disabled = false;
    }
  }

  function init() {
    byId('pack-options').oninput = () => schedulePreview();
    byId('pack-drawer').onclose = resetPreview;
    byId('pack-download').onclick = downloadPack;
    byId('pack-copy').onclick = async () => {
      try {
        await navigator.clipboard.writeText(byId('pack-preview').textContent);
        byId('pack-status').textContent = 'Preview copied.';
      } catch (_) { byId('pack-status').textContent = 'Select the preview to copy manually.'; }
    };
    byId('voice-take').onchange = event => chooseTake(Number(event.target.value));
    byId('voice-play').onclick = toggleVoice;
    byId('voice-replay').onclick = () => { stopVoice(); resumeClip(); };
    byId('voice-volume').oninput = event => { if (audio) audio.volume = Number(event.target.value); };
    byId('voice-speed').onchange = event => { if (audio) audio.playbackRate = Number(event.target.value); };
    byId('voice-seek').oninput = event => { if (audio) audio.currentTime = Number(event.target.value); };
    byId('lore-spoilers').onchange = renderLore;
    byId('research-filters')?.addEventListener('click', event => {
      const button = event.target.closest('button[data-attribution]');
      if (button) setAttributionFilter(button.dataset.attribution);
    });
    byId('context-drawer').addEventListener('cancel', close);
  }
  window.ResearchExtras = { init, loadArchive, setArchive, filterRecords, contextButton, setAttributionFilter,
    openPack, cacheAll, cacheProgress, updateCacheButton,
    openLore, copyLore, playLine, stopVoice, resetPlayer, checkVoice,
    syncScene, openForLine, close, copyWithContext, get filterKey() { return filterKey; },
    changeWindow(delta) { windowSize = Math.max(0, Math.min(25, windowSize + delta)); return refresh(); } };
})();