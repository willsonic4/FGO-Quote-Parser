// Run with node --test tests/reader.test.js. No DOM or canvas packages required.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function browser() {
  const nodes = new Map();
  const noop = () => {};
  function el(id) {
    if (!nodes.has(id)) {
      const classes = new Set();
      nodes.set(id, {
        value: '', checked: false, innerHTML: '', style: {}, options: [],
        setAttribute: noop, removeAttribute: noop, focus: noop, getContext: () => null,
        querySelector: () => null, showModal() { this.open = true; }, close() { this.open = false; },
        appendChild: noop, addEventListener: noop,
        classList: {
          add: key => classes.add(key), remove: key => classes.delete(key),
          contains: key => classes.has(key), toggle: (key, on) => on ? classes.add(key) : classes.delete(key),
        },
      });
    }
    return nodes.get(id);
  }
  const ctx = vm.createContext({
    Blob, URLSearchParams, encodeURIComponent, clearTimeout, setTimeout: noop,
    URL: { createObjectURL(blob) { ctx.blob = blob; return 'blob:test'; } },
    document: { getElementById: el, querySelector: () => null, querySelectorAll: () => [],
      body: { appendChild: noop }, createElement: () => ({ click: noop, remove: noop }) },
  });
  ctx.window = ctx;
  for (const name of ['reader_extras.js', 'pass2_extras.js', 'research_extras.js', 'app.js']) {
    const source = fs.readFileSync(path.join(__dirname, '..', 'web', name), 'utf8');
    vm.runInContext(source.replace(/^init\(\);$/m, ''), ctx, { filename: name });
  }
  const state = vm.runInContext('S', ctx);
  ctx.ResearchExtras.init();
  function view(name, lines, filter, mode = 'rich') {
    state.viewerName = state.viewerPath = name;
    state.viewerFullLines = lines;
    state.viewerRecords = ctx.parseViewerRecords(lines, name);
    state.viewerMode = mode;
    el('viewer-filter').value = filter;
    ctx.renderViewer();
  }
  return { ctx, el, state, view };
}

test('filtered translated voice lines keep Servant, ID, section, category and original position', async () => {
  const { ctx, el, view } = browser();
  el('analytics-details').open = true;
  view('demo_voices_en.txt', ['# Altria | class=saber | id=100100 | No. 2',
    '## Home', '[Greeting] Welcome', '[Bond Level 1] Hello'], 'hello');
  assert.match(el('rich-viewer').innerHTML, /data-line-index="3"/);
  assert.match(el('analytics-body').innerHTML, /Altria/);
  assert.doesNotMatch(el('analytics-body').innerHTML, /Bond Level/);
  ctx.exportViewer('json');
  assert.deepEqual(JSON.parse(await ctx.blob.text()), [{ line: 4, chapter: 'Home', speaker: 'Altria',
    character_id: '100100', voice_category: 'Bond Level 1', text: 'Hello' }]);
  ctx.setViewerMode('scene');
  assert.equal(el('scene-speaker').textContent, 'Altria');
  assert.equal(el('scene-chapter').textContent, 'Home');
  assert.equal(el('scene-voice-tag').textContent, 'Bond Level 1');
  ctx.ReaderExtras.openQuoteCard();
  assert.match(el('quote-card-source').textContent, /Altria.*Home.*Bond Level 1/);
  ctx.ReaderExtras.closeQuoteCard();
  el('viewer-filter').value = 'does not exist';
  ctx.renderViewer();
  ctx.ReaderExtras.openQuoteCard();
  assert.ok(el('quote-card-modal').classList.contains('hidden'));
});

test('story portrait uses figure namespace; stale face lookup is ignored', async () => {
  const { ctx, el, view } = browser();
  view('demo.txt', ['## Chapter', '[Altria] [1001000] Hello'], 'hello', 'scene');
  let resolveOld;
  ctx.api = () => new Promise(resolve => { resolveOld = resolve; });
  const old = ctx.ReaderExtras.refreshFaceLookup();
  ctx.api = async (_, body) => {
    assert.equal(body.figure_ids.join(), '1001000');
    assert.equal(body.servant_ids.length, 0);
    return { rows: [{ id: '100100', face: 'saber.png' }, { id: '1001000', face: 'douman.png' }],
      figure_map: { '1001000': '100100' } };
  };
  await ctx.ReaderExtras.refreshFaceLookup();
  resolveOld({ rows: [] });
  await old;
  assert.match(el('scene-portrait-img').src, /saber\.png/);
  assert.equal(el('scene-chapter').textContent, 'Chapter');
});

test('Compare aligns bilingual JP groups before filtering on either side', async () => {
  const { ctx, el, state, view } = browser();
  state.outputFiles = [{ name: 'demo_en.txt', path: 'translated' }];
  ctx.api = async () => ({ name: 'demo_en.txt', content:
    'Base\n# === JP-only quotes (2 lines) ===\n## Intro\n[A] one\n[B] uno\n\n[A] two\n[B] dos\n\n' });
  view('demo_jp_raw.txt', ['## Intro', '[A] one', '[A] two'], 'dos', 'compare');
  await new Promise(setImmediate);
  assert.ok(el('viewer-chapter').classList.contains('hidden'));
  assert.match(el('compare-list').innerHTML, /two/);
  assert.match(el('compare-list').innerHTML, /dos/);
  assert.doesNotMatch(el('compare-list').innerHTML, /uno/);
});

test('Run targets loaded A, not selected B, and confirms only the submitted snapshot', async () => {
  const { ctx, state, el } = browser();
  state.loadedProfile = 'a';
  el('profile-select').value = 'b';
  el('aliases').value = 'first';
  const submitted = ctx.getProfileSnapshotSig();
  let request;
  ctx.api = async (_, body) => { request = body; return { job_id: 3, out: 'a.txt' }; };
  await ctx.runExtraction();
  assert.equal(request.profile_name, 'a');
  assert.equal(request.loaded_profile, 'a');
  assert.equal(state.savedProfileSig, '');
  assert.ok(el('offline_mode').disabled);
  el('aliases').value = 'edited during run';
  let calls = 0;
  ctx.api = async () => {
    calls++;
    return { job_id: 3, running: false, saved_profile: 'a', progress: { stage: 'Finished' } };
  };
  await Promise.all([ctx.pollStatus(), ctx.pollStatus()]);
  assert.equal(calls, 1);
  assert.equal(state.savedProfileSig, submitted);
  assert.notEqual(state.savedProfileSig, ctx.getProfileSnapshotSig());
  assert.equal(el('offline_mode').disabled, false);
});

test('evidence pills compose with text search, pagination, Scene and Quote Card', () => {
  const { ctx, el, state, view } = browser();
  const research = ctx.ResearchExtras;
  view('demo.txt', ['## Chapter', '[A] Hello', '[B] Hello too', '[C] Source', '[D] Hello translated'], '');
  const story = ['slot', 'offscreen', 'talk'].map((attribution, i) => ({
    line_index: [1, 2, 4][i], script_id: '001', dialogue_index: 10 + i, attribution,
    translation_origin: i === 2 ? 'machine' : 'official',
  }));
  story[2].other_lines = [{ line_index: 3, translation_origin: 'none' }];
  research.setArchive({ available: true, schema_version: 1, manifest: { kind: 'story', txt_sha256: 'hash' }, story }, 'hash');
  research.setAttributionFilter('on-screen');
  assert.equal(state.filteredRecords.map(row => row.lineIndex).join(), '1,3,4');
  assert.match(el('rich-viewer').innerHTML, /openForLine\(3\)/);
  el('viewer-filter').value = 'hello';
  state.viewerPageLimit = 1;
  ctx.renderViewer();
  assert.match(el('rich-viewer').innerHTML, /Load 1 more/);
  ctx.loadMoreViewerLines(false);
  assert.match(el('rich-viewer').innerHTML, /openForLine\(4\)/);
  research.setAttributionFilter('offscreen');
  assert.equal(state.viewerVisibleText, '[B] Hello too');
  ctx.setViewerMode('scene');
  assert.equal(el('scene-speaker').textContent, 'B');
  assert.ok(!el('scene-context').classList.contains('hidden'));
  el('viewer-filter').value = '';
  research.setAttributionFilter('machine');
  assert.equal(state.viewerVisibleText, '[D] Hello translated');
  ctx.ReaderExtras.openQuoteCard();
  assert.match(el('quote-card-source').textContent, /D.*Chapter/);
  ctx.ReaderExtras.closeQuoteCard();
  el('viewer-filter').value = 'no match';
  ctx.renderViewer();
  assert.ok(el('scene-context').classList.contains('hidden'));
});

test('Context Lens copies labeled evidence and ignores stale responses and legacy files', async () => {
  const { ctx, el } = browser();
  const research = ctx.ResearchExtras;
  let copied, resolveOld;
  ctx.navigator = { clipboard: { writeText: async text => { copied = text; } } };
  const record = { line_index: 0, script_id: '001', region: 'JP', dialogue_index: 7,
    chapter: 'Story', attribution: 'talk', speaker: 'A', original_text: 'Source', text: 'Translated', translation_origin: 'machine' };
  const data = { available: true, schema_version: 1, manifest: { kind: 'story', txt_sha256: 'hash' }, story: [record] };
  ctx.api = async (url, body) => {
    if (url.startsWith('/api/file')) return { path: 'demo.txt', name: 'demo.txt', txt_sha256: 'hash', content: '[A] Translated\n' };
    if (url.startsWith('/api/archive')) return data;
    if (url === '/api/face-lookup') return {};
    assert.equal(url, '/api/context');
    assert.equal(body.dialogue_index, 7);
    if (body.window === 6) return new Promise(resolve => { resolveOld = resolve; });
    assert.equal(body.window, 11);
    return { entries: [{ kind: 'boundary', text: '？<test>' }, { active: true, speaker: 'A', text: 'Source' }] };
  };
  await ctx.loadViewerFile('demo.txt');
  assert.match(el('rich-viewer').innerHTML, /context-action/);
  const old = research.openForLine(0);
  await research.changeWindow(5);
  resolveOld({ entries: [] });
  await old;
  assert.match(el('context-entries').innerHTML, /context-line active/);
  assert.match(el('context-entries').innerHTML, /&lt;test&gt;/);
  assert.match(el('context-attribution').innerHTML, /talk/);
  await research.copyWithContext();
  assert.match(copied, /Script 001.*dialogue 7[\s\S]*Choice[\s\S]*▶ A: Source\nMachine translation: Translated/);
  data.manifest.txt_sha256 = 'stale';
  await ctx.loadViewerFile('demo.txt');
  assert.doesNotMatch(el('rich-viewer').innerHTML, /context-action/);
  assert.equal(el('context-drawer').open, false);
  data.available = false;
  await ctx.loadViewerFile('demo.txt');
  assert.ok(el('research-filters').classList.contains('hidden'));
  assert.match(el('rich-viewer').innerHTML, /Translated/);
});

test('verified multipart voice takes map both bilingual positions and cancel cleanly', async () => {
  const { ctx, el, view } = browser();
  const research = ctx.ResearchExtras;
  const media = [];
  let timer;
  ctx.setTimeout = (fn, ms) => (timer = { fn, ms });
  ctx.clearTimeout = id => { if (timer === id) timer = null; };
  ctx.performance = { now: () => 123 };
  ctx.Audio = class {
    constructor() { media.push(this); this.duration = 20; }
    play() { this.paused = false; this.onplaying(); return Promise.resolve(); }
    pause() { this.paused = true; }
    removeAttribute(key) { delete this[key]; }
    load() {}
  };
  ctx.api = async url => {
    assert.match(url, /^\/api\/voice\?.*&check=1$/);
    return { cached: true, offline: true };
  };
  el('offline_mode').checked = true;
  el('voice-speed').value = '1.25';
  el('voice-volume').value = '0.4';
  const base = 'https://static.atlasacademy.io/NA/Audio/ChrVoice_1/';
  const first = { line_index: 3, other_lines: [{ line_index: 2 }], audio_assets: [base + 'a.mp3', base + 'b.mp3'],
    delay: [0, 0.25], original_text: 'Original', form_label: 'First', voice_group: 'home',
    conds: [{ condType: 'friendship', value: 2 }, { condType: 'birthDay' }],
    play_conds: [{ condType: 'limitCount', value: 3 }, { condType: 'unknown', key: 42 }] };
  const data = { available: true, schema_version: 1, manifest: { kind: 'voices', txt_sha256: 'ok' },
    voices: [first, { ...first, audio_assets: [base + 'c.mp3'] }] };
  view('demo_voices_en.txt', ['# Altria | class=saber | id=100100', '## home', '[A] Source', '[B] Hello'], '');
  research.setArchive(data, 'ok');
  ctx.renderViewer();
  assert.match(el('rich-viewer').innerHTML, /playLine\(2, this\).*playLine\(3, this\)/s);
  research.playLine(3, { closest: () => ({ after() {} }) });
  assert.match(media[0].src, /^\/api\/voice\?.*a\.mp3&offline=1$/);
  ctx.setViewerMode('scene');
  assert.ok(media[0].paused && !media[0].src);
  await new Promise(setImmediate);
  assert.match(el('voice-status').textContent, /Cached · offline/);
  assert.match(el('voice-take').innerHTML, /Take 1.*Take 2/);
  assert.match(el('voice-details').textContent, /First.*home.*Original.*Bond level 2.*Birthday.*Ascension 3.*unknown.*42/s);
  el('voice-play').onclick();
  const clip = media[1];
  assert.equal(clip.playbackRate, 1.25);
  assert.equal(clip.volume, 0.4);
  el('voice-seek').oninput({ target: { value: 6 } });
  assert.equal(clip.currentTime, 6);
  clip.onended();
  assert.equal(timer.ms, 250);
  assert.equal(el('voice-clip').textContent, 'Clip 2 / 2');
  el('voice-play').onclick();
  assert.equal(timer, null);
  el('voice-play').onclick();
  timer.fn();
  assert.match(media[2].src, /b\.mp3/);
  el('voice-take').onchange({ target: { value: '1' } });
  assert.ok(media[2].paused);
  el('voice-replay').onclick();
  assert.match(media[3].src, /c\.mp3/);
  ctx.ReaderExtras.stepScene(1);
  assert.ok(media[3].paused);
  el('voice-play').onclick();
  ctx.switchTab('extract');
  assert.ok(media[4].paused);
  research.setArchive(data, 'bad');
  ctx.setViewerMode('rich');
  assert.doesNotMatch(el('rich-viewer').innerHTML, /playLine/);
  data.manifest.kind = 'story';
  research.setArchive(data, 'ok');
  ctx.renderViewer();
  assert.doesNotMatch(el('rich-viewer').innerHTML, /playLine/);
});

test('Profile Lore escapes official text and never copies hidden comments', async () => {
  const { ctx, el } = browser();
  let copied;
  ctx.navigator = { clipboard: { writeText: async value => { copied = value; } } };
  const research = ctx.ResearchExtras;
  const data = { available: true, schema_version: 1, manifest: { kind: 'story', txt_sha256: 'ok' }, lore: [
    { region: 'NA', name: 'Demo', cv: 'Actor', illustrator: 'Artist', comments: [
      { condType: 'none', comment: '<public>' }, { condType: 'svtFriendship', condValues: [3], comment: 'Secret' }] },
    { region: 'JP', name: 'Other', comments: [{ condType: 'none', comment: 'Spoiler' }] },
  ] };
  research.setArchive(data, 'ok');
  research.openLore();
  assert.ok(el('lore-drawer').open);
  assert.match(el('lore-content').innerHTML, /Demo.*Actor.*Artist.*&lt;public&gt;.*Other/);
  assert.doesNotMatch(el('lore-content').innerHTML, /Secret|Spoiler/);
  await research.copyLore();
  assert.match(copied, /<public>/);
  assert.doesNotMatch(copied, /Secret|Spoiler/);
  el('lore-spoilers').checked = true;
  el('lore-spoilers').onchange();
  await research.copyLore();
  assert.match(copied, /Bond level 3.*Secret.*Spoiler/s);
  research.setArchive(data, 'stale');
  assert.ok(el('btn-profile-lore').classList.contains('hidden'));
  assert.equal(el('lore-drawer').open, false);
});

test('Research Pack invalidates stale preview, excludes settings and resets spoilers', async () => {
  const { ctx, el, state } = browser();
  state.viewerPath = 'demo.txt';
  const archive = { available: true, schema_version: 1, manifest: { kind: 'story', txt_sha256: 'ok' },
    story: [{ status: 'confirmed', attribution: 'talk' }], lore: [{ name: 'Demo' }] };
  const research = ctx.ResearchExtras;
  research.setArchive(archive, 'ok');
  assert.equal(el('btn-research-pack').classList.contains('hidden'), false);
  el('pack-mode').value = 'representative';
  el('pack-budget').value = '24000';
  el('pack-format').value = 'md';
  el('pack-lore').checked = el('pack-spoilers').checked = true;
  el('tr-llm-key').value = 'private';
  let resolve, payload;
  ctx.api = (url, body) => { payload = body; return new Promise(done => { resolve = done; }); };
  const pending = research.openPack();
  assert.equal(payload.path, 'demo.txt');
  assert.equal(payload.spoilers, false);
  assert.equal(payload.story, true);
  assert.doesNotMatch(JSON.stringify(payload), /private/);
  research.setArchive(archive, 'stale');
  resolve({ counts: {}, preview: 'old' });
  await pending;
  assert.ok(el('btn-research-pack').classList.contains('hidden'));
  assert.equal(el('pack-preview').textContent, '');
  assert.equal(el('pack-download').disabled, true);
});

test('Cache All Audio requires verified Voices, online, idle and confirmation', async () => {
  const { ctx, el, state } = browser();
  const research = ctx.ResearchExtras;
  state.viewerPath = 'voices.txt';
  const archive = { available: true, schema_version: 1, manifest: { kind: 'story', txt_sha256: 'ok' }, voices: [{}] };
  research.setArchive(archive, 'ok');
  assert.ok(el('voice-cache-all').classList.contains('hidden'));
  archive.manifest.kind = 'voices';
  el('offline_mode').checked = true;
  research.setArchive(archive, 'ok');
  assert.ok(el('voice-cache-all').disabled);
  el('offline_mode').checked = false;
  ctx.setRunButtonsBusy(true);
  assert.ok(el('voice-cache-all').disabled);
  ctx.setRunButtonsBusy(false);
  let calls = 0;
  ctx.pollStatus = () => {};
  ctx.api = async (url, body) => {
    assert.equal(url, '/api/voices/cache-all');
    assert.equal(body.path, 'voices.txt');
    calls++;
    return { job_id: 5 };
  };
  ctx.confirm = () => false;
  await research.cacheAll();
  assert.equal(calls, 0);
  ctx.confirm = () => true;
  await research.cacheAll();
  assert.equal(calls, 1);
  assert.ok(el('voice-cache-all').disabled);
  assert.equal(state.startingJob, false);
});

test('Quit disconnects only the current server and unregisters page lifecycle callbacks', async () => {
  const { ctx } = browser();
  const removed = [];
  let closed = 0;
  ctx.EventSource = class {
    constructor(path) { assert.equal(path, '/api/tab'); }
    close() { closed++; }
  };
  ctx.clearInterval = () => {};
  ctx.removeEventListener = event => removed.push(event);
  ctx.api = async url => { assert.equal(url, '/api/shutdown'); return { bye: true }; };
  ctx.connectTab();
  ctx.connectTab();
  await ctx.quitApp();
  assert.equal(closed, 1);
  assert.deepEqual(removed, ['pageshow', 'pagehide']);
  assert.match(ctx.document.body.innerHTML, /Parser stopped/);
});

test('long cards draw a visible ellipsis and show a warning', () => {
  const { ctx, el, view } = browser();
  const text = [];
  const gradient = () => ({ addColorStop() {} });
  const canvas = new Proxy({ createLinearGradient: gradient, createRadialGradient: gradient,
    fillText: value => text.push(value), measureText: value => ({ width: value.length * 15 }) },
  { get: (obj, prop) => obj[prop] || (() => {}) });
  el('quote-card-canvas').getContext = () => canvas;
  el('quote-card-overflow').classList.add('hidden');
  view('test.txt', ['[Speaker] ' + 'word '.repeat(400)], '');
  ctx.ReaderExtras.openQuoteCard();
  assert.ok(text.some(line => line.endsWith('…')));
  assert.equal(el('quote-card-overflow').classList.contains('hidden'), false);
});