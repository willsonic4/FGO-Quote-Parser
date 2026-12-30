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
  for (const name of ['reader_extras.js', 'pass2_extras.js', 'app.js']) {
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