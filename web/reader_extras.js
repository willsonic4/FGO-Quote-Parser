(function () {
  'use strict';

  const reducedMotion = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  const CARD_THEMES = {
    chaldea: { bg1: '#0b1017', bg2: '#1a2b3f', accent: '#d6ad65', accent2: '#f0d39b', text: '#f2f6fb', muted: '#a6b7cb', panel: 'rgba(9,15,23,0.78)' },
    moonlit: { bg1: '#071322', bg2: '#12365a', accent: '#7cc4ff', accent2: '#c9e8ff', text: '#eef7ff', muted: '#9bb8d6', panel: 'rgba(7,19,34,0.78)' },
    grail: { bg1: '#160b12', bg2: '#3a1724', accent: '#e0a15c', accent2: '#ffd6a3', text: '#fff3e8', muted: '#c9a9a0', panel: 'rgba(22,11,18,0.8)' }
  };

  const scene = {
    entries: [],
    index: 0,
    signature: '',
    typewriter: false,
    autoplay: false,
    typeTimer: null,
    autoTimer: null
  };
  let selectedRichIndex = null;
  let cardQuote = null;
  let cardRenderToken = 0;
  let lastCardFocus = null;
  let analyticsCache = { sig: '', data: null };
  const faceLookup = { byName: new Map(), byId: new Map(), signature: '' };

  function byId(id) {
    return document.getElementById(id);
  }

  function normalize(value) {
    return String(value || '').normalize('NFKC').trim().toLowerCase();
  }

  function monogram(name) {
    const clean = String(name || '').replace(/[\[\]{}()]/g, ' ').trim();
    if (!clean || /^[?？.…]+$/.test(clean)) return '?';
    const parts = clean.split(/\s+/).filter(Boolean);
    if (parts.length > 1 && /^[A-Za-z]/.test(clean)) {
      return (parts[0][0] + parts[1][0]).toUpperCase();
    }
    return Array.from(clean).slice(0, 1).join('').toUpperCase();
  }

  function getFaceUrl(speaker, speakerId) {
    const idKey = String(speakerId || '');
    if (idKey && faceLookup.byId.has(idKey)) return faceLookup.byId.get(idKey) || '';
    const nameKey = normalize(speaker);
    if (nameKey && faceLookup.byName.has(nameKey)) return faceLookup.byName.get(nameKey) || '';
    const rows = [
      ...Object.values(S.selected || {}),
      ...((S.searchState && S.searchState.servants && S.searchState.servants.rows) || [])
    ];
    const key = normalize(speaker);
    let match = rows.find(row => normalize(row.name) === key || normalize(row.name_en) === key);
    if (!match && speakerId && speakerId !== 'offscreen') {
      match = rows.find(row => String(row.id) === String(speakerId));
    }
    return (match && match.face) || '';
  }

  function buildSceneEntries(lines) {
    const entries = [];
    const isVoices = /_voices\.txt$/i.test(S.viewerName || '');
    let chapter = '';
    let headerName = '';
    let headerId = '';
    (lines || []).forEach((line, lineIndex) => {
      const t = line.trim();
      if (!t) return;
      if (t.startsWith('## ')) {
        chapter = t.slice(3).trim();
        return;
      }
      if (t.startsWith('# ')) {
        const header = t.match(/^#\s+(.+?)\s*\|\s*class=[^|]+\|\s*id=(\d+)/);
        if (header) {
          headerName = header[1].trim();
          headerId = header[2];
        }
        return;
      }
      if (t.startsWith('#')) return;
      const parsed = parseQuoteLine(line);
      if (parsed.kind === 'quote') {
        if (isVoices) {
          entries.push({
            speaker: headerName || parsed.speaker,
            speakerId: headerId || parsed.speakerId,
            voiceCategory: parsed.speaker,
            text: parsed.text,
            chapter,
            debug: parsed.debug,
            lineIndex
          });
        } else {
          entries.push({
            speaker: parsed.speaker,
            speakerId: parsed.speakerId,
            text: parsed.text,
            chapter,
            debug: parsed.debug,
            lineIndex
          });
        }
      } else if (parsed.text) {
        entries.push({ speaker: '', speakerId: '', text: parsed.text, chapter, debug: parsed.debug, narration: true, lineIndex });
      }
    });
    return entries;
  }

  function clearSceneTimers() {
    if (scene.typeTimer) {
      clearInterval(scene.typeTimer);
      scene.typeTimer = null;
    }
    if (scene.autoTimer) {
      clearTimeout(scene.autoTimer);
      scene.autoTimer = null;
    }
  }

  function updateSceneToggles() {
    const typeBtn = byId('scene-typewriter');
    const autoBtn = byId('scene-autoplay');
    if (typeBtn) {
      typeBtn.classList.toggle('active', scene.typewriter && !reducedMotion);
      typeBtn.setAttribute('aria-pressed', String(scene.typewriter && !reducedMotion));
      typeBtn.disabled = reducedMotion;
      if (reducedMotion) typeBtn.title = 'Typewriter is disabled because reduced motion is enabled';
    }
    if (autoBtn) {
      autoBtn.classList.toggle('active', scene.autoplay && !reducedMotion);
      autoBtn.setAttribute('aria-pressed', String(scene.autoplay && !reducedMotion));
      autoBtn.disabled = reducedMotion;
      if (reducedMotion) autoBtn.title = 'Auto-play is disabled because reduced motion is enabled';
    }
  }

  function updateScenePortrait(entry) {
    const img = byId('scene-portrait-img');
    const mono = byId('scene-monogram');
    if (!img || !mono) return;
    const faceUrl = getFaceUrl(entry.speaker, entry.speakerId);
    mono.textContent = monogram(entry.speaker || 'Narration');
    if (!faceUrl) {
      img.classList.add('hidden');
      img.removeAttribute('src');
      mono.classList.remove('hidden');
      return;
    }
    mono.classList.remove('hidden');
    img.classList.add('hidden');
    img.onload = () => {
      img.classList.remove('hidden');
      mono.classList.add('hidden');
    };
    img.onerror = () => {
      img.classList.add('hidden');
      mono.classList.remove('hidden');
    };
    img.src = faceProxyUrl(faceUrl);
  }

  function scheduleSceneAutoplay(entry) {
    if (scene.autoTimer) clearTimeout(scene.autoTimer);
    scene.autoTimer = null;
    if (!scene.autoplay || reducedMotion || !entry) return;
    const delay = Math.min(7000, 1500 + Array.from(entry.text || '').length * 38);
    scene.autoTimer = setTimeout(() => {
      if (scene.autoplay) stepScene(1, true);
    }, delay);
  }

  function finishSceneTyping() {
    if (!scene.typeTimer) return;
    clearInterval(scene.typeTimer);
    scene.typeTimer = null;
    const entry = scene.entries[scene.index];
    const textEl = byId('scene-text');
    if (textEl && entry) textEl.textContent = entry.text;
    scheduleSceneAutoplay(entry);
  }

  function renderSceneEntry() {
    clearSceneTimers();
    const entry = scene.entries[scene.index];
    if (!entry) return;
    const chapterEl = byId('scene-chapter');
    const counterEl = byId('scene-counter');
    const speakerEl = byId('scene-speaker');
    const voiceTag = byId('scene-voice-tag');
    const textEl = byId('scene-text');
    if (chapterEl) chapterEl.textContent = entry.chapter || 'Story';
    if (counterEl) counterEl.textContent = `${scene.index + 1} / ${scene.entries.length}`;
    if (speakerEl) {
      speakerEl.textContent = entry.speaker || 'Narration';
      const nameplate = speakerEl.parentElement;
      if (nameplate) nameplate.classList.toggle('narration', !entry.speaker);
    }
    if (voiceTag) {
      voiceTag.textContent = entry.voiceCategory || '';
      voiceTag.classList.toggle('hidden', !entry.voiceCategory);
    }
    updateScenePortrait(entry);
    if (!textEl) return;
    const chars = Array.from(entry.text || '');
    if (scene.typewriter && !reducedMotion) {
      textEl.textContent = '';
      let pos = 0;
      scene.typeTimer = setInterval(() => {
        pos += 1;
        textEl.textContent = chars.slice(0, pos).join('');
        if (pos >= chars.length) finishSceneTyping();
      }, 18);
    } else {
      textEl.textContent = entry.text || '';
      scheduleSceneAutoplay(entry);
    }
  }


  function renderScene() {
    const box = byId('scene-viewer');
    if (!box) return;
    const lines = S.viewerFilteredLines || [];
    const filter = (byId('viewer-filter')?.value || '').trim().toLowerCase();
    const sig = `${S.viewerPath || ''}::${filter}::${lines.length}`;
    const entries = buildSceneEntries(lines);
    if (sig !== scene.signature) {
      scene.signature = sig;
      scene.index = 0;
    }
    scene.entries = entries;
    if (!entries.length) {
      clearSceneTimers();
      const textEl = byId('scene-text');
      const speakerEl = byId('scene-speaker');
      const chapterEl = byId('scene-chapter');
      const counterEl = byId('scene-counter');
      const img = byId('scene-portrait-img');
      const mono = byId('scene-monogram');
      if (chapterEl) chapterEl.textContent = 'No scene lines';
      if (counterEl) counterEl.textContent = '0 / 0';
      if (speakerEl) {
        speakerEl.textContent = 'Narration';
        if (speakerEl.parentElement) speakerEl.parentElement.classList.add('narration');
      }
      const voiceTag = byId('scene-voice-tag');
      if (voiceTag) {
        voiceTag.textContent = '';
        voiceTag.classList.add('hidden');
      }
      if (textEl) textEl.textContent = 'No dialogue or narration lines match the current filter.';
      if (img) img.classList.add('hidden');
      if (mono) {
        mono.textContent = '…';
        mono.classList.remove('hidden');
      }
      const prev = byId('scene-prev');
      const next = byId('scene-next');
      if (prev) prev.disabled = true;
      if (next) next.disabled = true;
      return;
    }
    scene.index = Math.max(0, Math.min(scene.index, entries.length - 1));
    const prev = byId('scene-prev');
    const next = byId('scene-next');
    if (prev) prev.disabled = false;
    if (next) next.disabled = false;
    updateSceneToggles();
    renderSceneEntry();
  }

  function stopScene() {
    clearSceneTimers();
  }

  function jumpToChapterLine(lineIndex) {
    if (!scene.entries.length) renderScene();
    if (!scene.entries.length) return;
    const target = scene.entries.findIndex(entry => (entry.lineIndex ?? 0) >= lineIndex);
    if (target < 0) return;
    scene.index = target;
    renderSceneEntry();
  }

  function stepScene(delta, fromAuto = false) {
    if (!scene.entries.length) return;
    if (scene.typeTimer) {
      finishSceneTyping();
      return;
    }
    const next = scene.index + delta;
    if (next < 0 || next >= scene.entries.length) {
      if (fromAuto) {
        scene.autoplay = false;
        updateSceneToggles();
      }
      return;
    }
    scene.index = next;
    renderSceneEntry();
  }

  function toggleTypewriter() {
    if (reducedMotion) {
      toast('Typewriter is disabled because reduced motion is enabled.');
      return;
    }
    scene.typewriter = !scene.typewriter;
    updateSceneToggles();
    if (scene.entries.length) renderSceneEntry();
  }

  function toggleAutoplay() {
    if (reducedMotion) {
      toast('Auto-play is disabled because reduced motion is enabled.');
      return;
    }
    scene.autoplay = !scene.autoplay;
    updateSceneToggles();
    if (scene.autoplay && scene.entries.length) {
      if (scene.typeTimer) finishSceneTyping();
      else scheduleSceneAutoplay(scene.entries[scene.index]);
    } else if (scene.autoTimer) {
      clearTimeout(scene.autoTimer);
      scene.autoTimer = null;
    }
  }


  function getCurrentQuote() {
    if (S.viewerMode === 'scene') {
      const entry = scene.entries[scene.index];
      if (entry) {
        return {
          speaker: entry.speaker || '',
          speakerId: entry.speakerId || '',
          text: entry.text || '',
          chapter: entry.chapter || ''
        };
      }
    }
    const rich = byId('rich-viewer');
    if (rich) {
      let node = selectedRichIndex !== null
        ? rich.querySelector(`.rich-quote[data-line-index="${selectedRichIndex}"]`)
        : null;
      if (!node) node = rich.querySelector('.rich-quote');
      if (node) {
        return {
          speaker: node.dataset.speaker || '',
          speakerId: node.dataset.speakerId || '',
          text: node.dataset.text || '',
          chapter: node.dataset.chapter || ''
        };
      }
    }
    return null;
  }

  function openQuoteCard() {
    const quote = getCurrentQuote();
    if (!quote || !quote.text) {
      toast('Open a quote in Rich Reader or Scene Mode first.');
      return;
    }
    cardQuote = quote;
    lastCardFocus = document.activeElement;
    const modal = byId('quote-card-modal');
    if (!modal) return;
    const source = byId('quote-card-source');
    if (source) {
      source.textContent = `${quote.speaker || 'Narration'} · ${quote.chapter || 'Story'}`;
    }
    modal.classList.remove('hidden');
    renderQuoteCard();
    byId('quote-card-close')?.focus();
  }

  function closeQuoteCard() {
    const modal = byId('quote-card-modal');
    if (!modal || modal.classList.contains('hidden')) return;
    modal.classList.add('hidden');
    if (lastCardFocus && typeof lastCardFocus.focus === 'function') lastCardFocus.focus();
    lastCardFocus = null;
  }

  function loadCardImage(faceUrl) {
    if (!faceUrl) return Promise.resolve(null);
    return new Promise(resolve => {
      const img = new Image();
      let done = false;
      const finish = value => {
        if (done) return;
        done = true;
        resolve(value);
      };
      img.onload = () => finish(img);
      img.onerror = () => finish(null);
      img.src = faceProxyUrl(faceUrl);
      setTimeout(() => finish(null), 4500);
    });
  }

  function wrapCanvasText(ctx, text, maxWidth) {
    const out = [];
    const paragraphs = String(text || '').split(/\n/);
    paragraphs.forEach((para, paraIndex) => {
      if (!para) {
        out.push('');
        return;
      }
      const tokens = para.split(/(\s+)/).filter(Boolean);
      let line = '';
      const pushLong = token => {
        Array.from(token).forEach(ch => {
          const test = line + ch;
          if (ctx.measureText(test).width > maxWidth && line) {
            out.push(line);
            line = ch;
          } else {
            line = test;
          }
        });
      };
      tokens.forEach(token => {
        const test = line + token;
        if (ctx.measureText(test).width <= maxWidth) {
          line = test;
        } else if (!line) {
          pushLong(token);
        } else if (/^\s+$/.test(token)) {
          out.push(line);
          line = '';
        } else {
          out.push(line);
          line = '';
          if (ctx.measureText(token).width > maxWidth) pushLong(token);
          else line = token;
        }
      });
      if (line || paraIndex === paragraphs.length - 1) out.push(line);
    });
    return out.length ? out : [''];
  }


  function roundRectPath(ctx, x, y, w, h, r) {
    const radius = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.lineTo(x + w - radius, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + radius);
    ctx.lineTo(x + w, y + h - radius);
    ctx.quadraticCurveTo(x + w, y + h, x + w - radius, y + h);
    ctx.lineTo(x + radius, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - radius);
    ctx.lineTo(x, y + radius);
    ctx.quadraticCurveTo(x, y, x + radius, y);
    ctx.closePath();
  }

  function drawCoverImage(ctx, img, cx, cy, radius) {
    const size = radius * 2;
    const scale = Math.max(size / img.naturalWidth, size / img.naturalHeight);
    const dw = img.naturalWidth * scale;
    const dh = img.naturalHeight * scale;
    ctx.drawImage(img, cx - dw / 2, cy - dh / 2, dw, dh);
  }

  function drawQuoteCard(canvas, quote, themeName, portraitImg) {
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const W = canvas.width;
    const H = canvas.height;
    const theme = CARD_THEMES[themeName] || CARD_THEMES.chaldea;
    const sans = '"Segoe UI", Arial, sans-serif';
    const serif = '"Georgia", "Yu Gothic UI", "Meiryo", serif';

    const bg = ctx.createLinearGradient(0, 0, W, H);
    bg.addColorStop(0, theme.bg1);
    bg.addColorStop(0.55, theme.bg2);
    bg.addColorStop(1, theme.bg1);
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, W, H);

    const glow = ctx.createRadialGradient(W * 0.5, 300, 20, W * 0.5, 300, 620);
    glow.addColorStop(0, 'rgba(255,255,255,0.10)');
    glow.addColorStop(0.45, 'rgba(255,255,255,0.025)');
    glow.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = glow;
    ctx.fillRect(0, 0, W, H);

    ctx.save();
    ctx.globalAlpha = 0.55;
    ctx.strokeStyle = theme.accent;
    ctx.lineWidth = 3;
    roundRectPath(ctx, 34, 34, W - 68, H - 68, 28);
    ctx.stroke();
    ctx.globalAlpha = 0.2;
    roundRectPath(ctx, 48, 48, W - 96, H - 96, 20);
    ctx.stroke();
    ctx.restore();

    ctx.textBaseline = 'alphabetic';
    ctx.textAlign = 'left';
    ctx.fillStyle = theme.muted;
    ctx.font = `600 22px ${sans}`;
    ctx.fillText('CHALDEA ARCHIVE', 84, 108);
    ctx.textAlign = 'right';
    ctx.fillText('FGO QUOTE CARD', W - 84, 108);

    ctx.textAlign = 'left';
    ctx.fillStyle = theme.accent2;
    ctx.font = `700 27px ${sans}`;
    const chapter = (quote.chapter || 'Story').toUpperCase();
    ctx.fillText(chapter.length > 42 ? `${chapter.slice(0, 39)}...` : chapter, 84, 164);

    const cx = W / 2;
    const cy = 366;
    const radius = 150;
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, radius, 0, Math.PI * 2);
    ctx.closePath();
    ctx.clip();
    if (portraitImg && portraitImg.naturalWidth) {
      drawCoverImage(ctx, portraitImg, cx, cy, radius);
    } else {
      const pGrad = ctx.createLinearGradient(cx - radius, cy - radius, cx + radius, cy + radius);
      pGrad.addColorStop(0, theme.bg2);
      pGrad.addColorStop(1, theme.bg1);
      ctx.fillStyle = pGrad;
      ctx.fillRect(cx - radius, cy - radius, radius * 2, radius * 2);
      ctx.fillStyle = theme.accent;
      ctx.font = `700 122px ${serif}`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(monogram(quote.speaker || 'Narration'), cx, cy + 6);
      ctx.textBaseline = 'alphabetic';
    }
    ctx.restore();

    ctx.strokeStyle = theme.accent;
    ctx.lineWidth = 6;
    ctx.beginPath();
    ctx.arc(cx, cy, radius + 5, 0, Math.PI * 2);
    ctx.stroke();
    ctx.globalAlpha = 0.35;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(cx, cy, radius + 20, 0, Math.PI * 2);
    ctx.stroke();
    ctx.globalAlpha = 1;

    ctx.textAlign = 'center';
    ctx.fillStyle = theme.accent;
    ctx.font = `700 48px ${sans}`;
    ctx.fillText(quote.speaker || 'Narration', cx, 590, 820);
    ctx.strokeStyle = theme.accent;
    ctx.globalAlpha = 0.5;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(cx - 90, 616);
    ctx.lineTo(cx + 90, 616);
    ctx.stroke();
    ctx.globalAlpha = 1;

    const panelX = 88;
    const panelY = 646;
    const panelW = W - 176;
    const panelH = 560;
    ctx.fillStyle = theme.panel;
    roundRectPath(ctx, panelX, panelY, panelW, panelH, 24);
    ctx.fill();
    ctx.strokeStyle = theme.accent;
    ctx.globalAlpha = 0.28;
    ctx.lineWidth = 2;
    roundRectPath(ctx, panelX, panelY, panelW, panelH, 24);
    ctx.stroke();
    ctx.globalAlpha = 1;

    ctx.textAlign = 'left';
    ctx.fillStyle = theme.accent;
    ctx.globalAlpha = 0.34;
    ctx.font = `700 112px ${serif}`;
    ctx.fillText('“', 112, 750);
    ctx.globalAlpha = 1;

    const textX = 148;
    const textY = 716;
    const textW = panelW - 120;
    const textH = panelH - 92;
    const sizes = [52, 48, 44, 40, 36, 32, 28, 24];
    let chosen = null;
    for (const size of sizes) {
      const lineHeight = Math.round(size * 1.42);
      ctx.font = `500 ${size}px ${serif}`;
      const lines = wrapCanvasText(ctx, quote.text || '', textW);
      if (lines.length * lineHeight <= textH) {
        chosen = { size, lineHeight, lines };
        break;
      }
    }
    if (!chosen) {
      const size = 22;
      const lineHeight = 31;
      ctx.font = `500 ${size}px ${serif}`;
      chosen = { size, lineHeight, lines: wrapCanvasText(ctx, quote.text || '', textW).slice(0, Math.floor(textH / lineHeight)) };
    }
    ctx.fillStyle = theme.text;
    ctx.font = `500 ${chosen.size}px ${serif}`;
    ctx.textBaseline = 'top';
    chosen.lines.forEach((line, idx) => {
      ctx.fillText(line, textX, textY + idx * chosen.lineHeight);
    });
    ctx.textBaseline = 'alphabetic';

    ctx.textAlign = 'center';
    ctx.fillStyle = theme.muted;
    ctx.font = `500 20px ${sans}`;
    ctx.fillText('FGO Quote Parser · Local Archive', cx, 1274);
  }


  function canvasToBlob(canvas) {
    return new Promise((resolve, reject) => {
      canvas.toBlob(blob => {
        if (blob) resolve(blob);
        else reject(new Error('Could not encode PNG.'));
      }, 'image/png');
    });
  }

  function renderQuoteCard() {
    const canvas = byId('quote-card-canvas');
    if (!canvas || !cardQuote) return;
    const themeName = byId('quote-card-theme')?.value || 'chaldea';
    const quote = cardQuote;
    const token = ++cardRenderToken;
    drawQuoteCard(canvas, quote, themeName, null);
    const faceUrl = getFaceUrl(quote.speaker, quote.speakerId);
    loadCardImage(faceUrl).then(img => {
      if (!img || token !== cardRenderToken || cardQuote !== quote) return;
      drawQuoteCard(canvas, quote, themeName, img);
    });
  }

  async function downloadQuoteCard() {
    const canvas = byId('quote-card-canvas');
    if (!canvas || !cardQuote) return toast('Open a quote first.');
    try {
      const blob = await canvasToBlob(canvas);
      const url = URL.createObjectURL(blob);
      const name = String(cardQuote.speaker || 'quote').replace(/[^A-Za-z0-9]+/g, '_').replace(/^_|_$/g, '') || 'quote';
      const a = document.createElement('a');
      a.href = url;
      a.download = `fgo_quote_${name}.png`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast('Quote card PNG downloaded.');
    } catch (err) {
      toast(`Could not download card: ${err.message}`);
    }
  }

  async function copyQuoteCard() {
    const canvas = byId('quote-card-canvas');
    if (!canvas || !cardQuote) return toast('Open a quote first.');
    if (!navigator.clipboard || typeof ClipboardItem === 'undefined') {
      toast('Clipboard image copy is not supported in this browser; use Download PNG.');
      return;
    }
    try {
      const blob = await canvasToBlob(canvas);
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
      toast('Quote card copied to clipboard.');
    } catch (err) {
      toast('Could not copy image; use Download PNG instead.');
    }
  }


  function countWords(text) {
    const value = String(text || '').trim();
    if (!value) return 0;
    try {
      const matches = value.match(/[\p{L}\p{N}]+/gu);
      return matches ? matches.length : 0;
    } catch (_) {
      return value.split(/\s+/).filter(Boolean).length;
    }
  }

  function collectAnalytics() {
    const lines = S.viewerFullLines || [];
    const sig = `${S.viewerPath || ''}::${lines.length}::${lines[0] || ''}::${lines[lines.length - 1] || ''}`;
    if (analyticsCache.sig === sig && analyticsCache.data) return analyticsCache.data;
    const chapters = new Map();
    const speakers = new Map();
    let chapter = 'Uncategorized';
    let quoteCount = 0;
    let wordCount = 0;
    lines.forEach(line => {
      const t = line.trim();
      if (!t) return;
      if (t.startsWith('## ')) {
        chapter = t.slice(3).trim() || 'Uncategorized';
        if (!chapters.has(chapter)) chapters.set(chapter, 0);
        return;
      }
      if (t.startsWith('#')) return;
      const parsed = parseQuoteLine(line);
      if (parsed.kind === 'quote') {
        quoteCount += 1;
        const name = parsed.speaker || 'Unknown';
        speakers.set(name, (speakers.get(name) || 0) + 1);
        chapters.set(chapter, (chapters.get(chapter) || 0) + 1);
        wordCount += countWords(parsed.text);
      } else if (parsed.text) {
        wordCount += countWords(parsed.text);
      }
    });
    const chapterRows = [...chapters.entries()]
      .map(([name, count]) => ({ name, count }))
      .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
    const speakerRows = [...speakers.entries()]
      .map(([name, count]) => ({ name, count }))
      .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
    const data = {
      file: S.viewerName || '',
      lines: lines.length,
      quotes: quoteCount,
      words: wordCount,
      chapters: chapterRows,
      speakers: speakerRows
    };
    analyticsCache = { sig, data };
    return data;
  }

  function analyticsBars(items, max, cls) {
    if (!items.length) return '<div class="hint">No data yet.</div>';
    return items.slice(0, 10).map(item => {
      const pct = Math.max(3, Math.round((item.count / Math.max(1, max)) * 100));
      return `
        <div class="bar-row">
          <span class="bar-label" title="${esc(item.name)}">${esc(item.name)}</span>
          <span class="bar-track"><span class="bar-fill ${cls}" style="width:${pct}%"></span></span>
          <span class="bar-value">${item.count.toLocaleString()}</span>
        </div>`;
    }).join('');
  }

  function renderAnalytics() {
    const details = byId('analytics-details');
    const body = byId('analytics-body');
    const summary = byId('analytics-summary');
    if (!details || !body) return;
    const data = collectAnalytics();
    if (summary) {
      summary.textContent = data.lines
        ? `${data.quotes.toLocaleString()} quotes · ${data.chapters.length.toLocaleString()} chapters`
        : 'Open for file insights';
    }
    if (!details.open) return;
    if (!data.lines) {
      body.innerHTML = '<div class="hint">Open a quote file to see analytics.</div>';
      return;
    }
    const maxChapter = Math.max(1, ...data.chapters.map(item => item.count));
    const maxSpeaker = Math.max(1, ...data.speakers.map(item => item.count));
    body.innerHTML = `
      <div class="stat-grid">
        <div class="analytics-stat"><span>Lines</span><b>${data.lines.toLocaleString()}</b></div>
        <div class="analytics-stat"><span>Quotes</span><b>${data.quotes.toLocaleString()}</b></div>
        <div class="analytics-stat"><span>Words</span><b>${data.words.toLocaleString()}</b></div>
        <div class="analytics-stat"><span>Chapters</span><b>${data.chapters.length.toLocaleString()}</b></div>
      </div>
      <div class="analytics-actions">
        <button class="small ghost" onclick="ReaderExtras.exportAnalytics('csv')">Export CSV</button>
        <button class="small ghost" onclick="ReaderExtras.exportAnalytics('json')">Export JSON</button>
      </div>
      <div class="analytics-columns">
        <div class="analytics-block">
          <span class="eyebrow">Chapter density</span>
          ${analyticsBars(data.chapters, maxChapter, 'gold')}
        </div>
        <div class="analytics-block">
          <span class="eyebrow">Top speakers</span>
          ${analyticsBars(data.speakers, maxSpeaker, 'blue')}
        </div>
      </div>`;
  }

  function exportAnalytics(fmt) {
    const data = collectAnalytics();
    const base = (S.viewerName || 'quotes').replace(/\.[^.]+$/, '');
    let content = '';
    let mime = 'text/plain;charset=utf-8';
    let ext = fmt;
    if (fmt === 'json') {
      content = JSON.stringify(data, null, 2);
      mime = 'application/json;charset=utf-8';
    } else if (fmt === 'csv') {
      const cell = v => `"${String(v ?? '').replace(/"/g, '""')}"`;
      const rows = ['section,name,count'];
      rows.push(`summary,lines,${data.lines}`);
      rows.push(`summary,quotes,${data.quotes}`);
      rows.push(`summary,words,${data.words}`);
      data.chapters.forEach(item => rows.push(`chapter,${cell(item.name)},${item.count}`));
      data.speakers.forEach(item => rows.push(`speaker,${cell(item.name)},${item.count}`));
      content = '\uFEFF' + rows.join('\r\n') + '\r\n';
      mime = 'text/csv;charset=utf-8';
    } else {
      return;
    }
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${base}_analytics.${ext}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast(`Analytics exported as ${base}_analytics.${ext}.`);
  }


  function collectFaceLookupKeys() {
    const isVoices = /_voices\.txt$/i.test(S.viewerName || '');
    const names = new Set();
    const ids = new Set();
    (S.viewerFullLines || []).forEach(line => {
      const t = line.trim();
      if (!t) return;
      if (t.startsWith('# ') && !t.startsWith('## ')) {
        const header = t.match(/^#\s+(.+?)\s*\|\s*class=[^|]+\|\s*id=(\d+)/);
        if (header) {
          names.add(header[1].trim());
          ids.add(header[2]);
        }
        return;
      }
      if (isVoices || t.startsWith('#')) return;
      const parsed = parseQuoteLine(line);
      if (parsed.kind === 'quote') {
        if (parsed.speaker) names.add(parsed.speaker);
        if (/^\d+$/.test(parsed.speakerId || '')) ids.add(parsed.speakerId);
      }
    });
    Object.values(S.selected || {}).forEach(row => {
      if (row.name) names.add(row.name);
      if (row.name_en) names.add(row.name_en);
      if (row.id) ids.add(String(row.id));
    });
    return { names: [...names], ids: [...ids] };
  }

  async function refreshFaceLookup() {
    const region = byId('region')?.value || 'NA';
    const sig = `${S.viewerPath || ''}::${region}::${(S.viewerFullLines || []).length}`;
    if (faceLookup.signature === sig) return;
    faceLookup.signature = sig;
    faceLookup.byName.clear();
    faceLookup.byId.clear();
    const { names, ids } = collectFaceLookupKeys();
    if (!names.length && !ids.length) return;
    try {
      const res = await api('/api/face-lookup', { region, names, ids });
      if (faceLookup.signature !== sig) return;
      (res.rows || []).forEach(row => {
        const face = row.face || '';
        if (!face) return;
        if (row.id) faceLookup.byId.set(String(row.id), face);
        [row.name, row.name_en].forEach(name => {
          const key = normalize(name);
          if (key) faceLookup.byName.set(key, face);
        });
      });
      if (S.viewerMode === 'scene' && scene.entries.length) renderSceneEntry();
      const cardModal = byId('quote-card-modal');
      if (cardModal && !cardModal.classList.contains('hidden') && cardQuote) renderQuoteCard();
    } catch (_) {
      // Lookup is best-effort; monogram fallback remains.
    }
  }

  function onFileChanged() {
    selectedRichIndex = null;
    analyticsCache = { sig: '', data: null };
    faceLookup.signature = '';
    refreshFaceLookup();
    renderAnalytics();
  }

  function init() {
    updateSceneToggles();

    const richBox = byId('rich-viewer');
    if (richBox) {
      richBox.addEventListener('click', ev => {
        if (ev.target.closest('.speaker-pill, .speaker-id-pill, button, a')) return;
        const quoteEl = ev.target.closest('.rich-quote');
        if (!quoteEl) return;
        const index = Number(quoteEl.dataset.lineIndex);
        if (!Number.isFinite(index)) return;
        selectedRichIndex = index;
        richBox.querySelectorAll('.rich-quote.selected-quote').forEach(el => el.classList.remove('selected-quote'));
        quoteEl.classList.add('selected-quote');
      });
    }

    const analyticsDetails = byId('analytics-details');
    if (analyticsDetails) {
      analyticsDetails.addEventListener('toggle', renderAnalytics);
    }

    document.addEventListener('keydown', ev => {
      const cardModal = byId('quote-card-modal');
      const cardOpen = cardModal && !cardModal.classList.contains('hidden');
      if (cardOpen) {
        if (ev.key === 'Escape') {
          ev.preventDefault();
          closeQuoteCard();
          return;
        }
        if (ev.key === 'Tab') {
          const focusables = [...cardModal.querySelectorAll('button, input, select, textarea, [href], [tabindex]:not([tabindex="-1"])')]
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
        }
        return;
      }
      if (S.activeTab !== 'viewer' || S.viewerMode !== 'scene') return;
      const tag = (ev.target?.tagName || '').toLowerCase();
      if (['input', 'textarea', 'select', 'button', 'a'].includes(tag) || ev.target?.isContentEditable) return;
      if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
      if (ev.key === 'ArrowLeft') {
        ev.preventDefault();
        stepScene(-1);
      } else if (ev.key === 'ArrowRight') {
        ev.preventDefault();
        stepScene(1);
      } else if (ev.code === 'Space' || ev.key === ' ') {
        ev.preventDefault();
        if (scene.typeTimer) finishSceneTyping();
        else stepScene(1);
      }
    });

    renderAnalytics();
  }

  window.ReaderExtras = {
    init,
    renderScene,
    stopScene,
    jumpToChapterLine,
    stepScene,
    toggleTypewriter,
    toggleAutoplay,
    openQuoteCard,
    closeQuoteCard,
    renderQuoteCard,
    downloadQuoteCard,
    copyQuoteCard,
    exportAnalytics,
    onFileChanged
  };
})();

