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