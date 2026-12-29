# FGO Quote Parser

A local, point-and-click browser app and v2 extraction engine for pulling Fate/Grand Order story dialogue, event scripts, and voice lines from the [Atlas Academy API](https://api.atlasacademy.io/)—with multi-region **JP catch-up**, built-in translation, a **3-layer dynamic glossary**, and reusable character profiles.

## Features

- **One-Click Local Browser App** — Double-click `RUN ME.bat` on Windows (or run `python fgo_quotes_web.py`). Zero frontend build steps, no Node/npm, no Flask/FastAPI—just Python's standard library + `requests`.
- **Accurate Variant & Character Isolation (v2 Engine)** — Uses exact Servant figure ownership from `nice_servant.json`, persistent `script_index.json` caching, and variant-tag checking so Artoria/Alter/Summer/Class variants stay cleanly separated.
- **Visual Servant Search & Cross-Region NPC Lookup** — Search Servants with locally cached Atlas face thumbnails (`.fgo_cache/<REGION>/Faces/`), readable class labels, and star rarity badges, or search story/NPC Figure IDs across cached regions (including English-to-JP query translation) with live `✓ Added`, `✓ Forced`, and `✓ Excluded` indicators.
- **Offline Mode & Local Cache Management** — Toggle **Offline mode (cache only)** in the top bar (or `--offline` in CLI) to run searches, extractions, face thumbnails, and cached/local-LLM translations strictly from local files with no external network calls (an explicitly configured loopback LLM endpoint is still allowed). Click **Cache Info** to inspect per-region script, metadata, face, and translation cache sizes or clear the translation cache.
- **Multi-Region + Auto-Translated JP Catch-Up** — Supports `NA`, `JP`, `KR`, `TW`, and `CN`. Keep official server scripts as your base and automatically append + translate only newer JP-only scripts and JP-only Servant voice lines.
- **Multiple Translation Engines (with Translated Chapter & Voice Headers)**:
  - **Google Translate** (free, no API key required)
  - **DeepL API** (Free Developer 500k/1M chars or Pro)
  - **Local AI / OpenAI-Compatible** (Ollama, LM Studio, or any `/v1/chat/completions` endpoint — continues working even in Offline mode when pointed at a loopback `localhost` endpoint)
  - Translates dialogue, speaker names, and `## ` story chapter/event & voice section headers automatically.
  - API keys are stored only in your browser's `localStorage` and are never written into the repository or server-side cache files.
- **3-Layer Dynamic Glossary (`4. Glossary` tab)** — Automatically maps JP speaker names using cached Servant records and cross-region Figure IDs, plus custom overrides saved to `glossary.json` (which always take highest priority).
- **Formatting & Batch Tools** — Optional **Group by Story Chapter / Event** headers, **Remove duplicate lines**, **Include character ID next to speaker name** (`[Name] [ID] quote`, or `--include-chara-id` in CLI), reusable JSON profiles in `profiles/` (with `* Unsaved` change tracking), and sequential **Batch Run** for updating multiple characters at once.
- **Upgraded Quote Reader, Exports & Report Inspector (`3. Read & Search Files` tab)** — Paginated **Rich Reader** with highlighted `## ` chapter headers, a **Chapter / Event jump dropdown**, clickable **`[Speaker]` pills** that jump straight to `4. Glossary` to add overrides, **Raw Text** toggle, one-click **Translate This File**, browser-side export to **JSON / CSV / Markdown**, and inline **+ Force ID** / **+ Exclude** buttons inside `_report.txt`.
- **Smart Activity Log & Non-Blocking Atlas Update Banner** — Color-coded activity log with **Copy**, auto-scroll pause when scrolled up, and automatic Atlas Academy `/info` update checks (automatically skipped in Offline mode).

## Quick Start (Windows)

1. Install **Python 3.9+** (make sure "Add Python to PATH" is checked).
2. Double-click **`RUN ME.bat`**.
   - It automatically installs `requests` if needed, starts the local server, and opens the app in your default browser.

### macOS / Linux (or Manual Launch)

```bash
pip install -r requirements.txt
python fgo_quotes_web.py
```

## Everyday Workflow

1. **Extract (`1. Extract` tab)**
   - Pick your **Region** (`NA`, `JP`, `KR`, `TW`, `CN`).
   - Search for a Servant (or switch to **Find NPC / Figure ID** for story-only characters like Olga Marie or Romani) and click **+ Add**.
   - Adjust options (My Room / Battle voice lines, off-screen dialogue, **Group by Story Chapter / Event**, **Remove duplicate lines**, or **Merge JP-only scripts**).
   - Save your setup under **Profiles** (or expand **Batch Run Saved Profiles** to run several at once) and click **▶ Run Extraction**.
2. **Inspect, Export & Refine (`3. Read & Search Files` tab)**
   - Click **Quotes**, **Review**, **Report**, or **Voices** to inspect outputs in the paginated **Rich Reader** (or switch to **Raw Text**).
   - Use the **Chapter / Event jump dropdown** to hop directly to any `## ` section, click any **`[Speaker]` pill** to pre-fill a custom translation override in **4. Glossary**, click **🌐 Translate This File** to send it to the translator, or export filtered lines to **JSON**, **CSV**, or **Markdown**.
   - When viewing a `*_report.txt` file, use the inline **+ Force ID** and **+ Exclude** toggles to include missed story sprites or filter out unrelated figures, then re-run.
3. **Translate (`2. Translate` tab)**
   - Translate any file in `output/`—including dialogue, speaker names, and `## ` chapter/voice headers—to English, Korean, Traditional/Simplified Chinese, Japanese, Spanish, French, or German.
   - Translations are cached locally in `.fgo_cache/translations/` so re-runs skip already-translated lines. Use **Cache Info** in the top bar to inspect cache usage or clear the translation cache.
   - The selected engine and keys here are also used by **JP Catch-Up** during extraction.
4. **Customize Names (`4. Glossary` tab)**
   - Browse and search auto-generated Servant and cross-region Figure ID translations.
   - Add custom overrides (e.g., `アルトリア` → `Artoria`) scoped to a single target language or all languages (`*`). Custom rules are saved to `glossary.json`.

## Project Structure

- `fgo_quotes.py` — Core v2 extraction, caching, glossary, and translation engine (also usable directly via CLI).
- `fgo_quotes_web.py` — Lightweight local HTTP server (Python stdlib only).
- `web/` — Frontend browser UI (`index.html`, `style.css`, `app.js`).
- `profiles/` — Reusable character extraction profiles (`*.json`). (created locally, ignored by Git).
- `RUN ME.bat` — One-click Windows launcher.
- `glossary.json` — Optional user-created custom glossary overrides (ignored by Git; copy from `glossary.example.json`).
- `glossary.example.json` — Template showing the custom glossary format.
- `.fgo_cache/` & `output/` — Local cache and generated quote files (ignored by Git).

## Optional CLI Usage

All features are accessible from the browser app, and `fgo_quotes.py` also supports command-line runs:

```bash
python fgo_quotes.py --region NA --servant-id 302000 --group-chapters --deduplicate --include-chara-id --out output/altria_lancer_NA.txt
python fgo_quotes.py --region NA --profile olga --jp-catchup --out output/olga_NA.txt
python fgo_quotes.py --region NA --profile olga --offline --out output/olga_NA.txt
```

