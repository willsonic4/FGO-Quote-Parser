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
   - A console may appear briefly during setup. The server runs in the background with `pyw` or `pythonw` when available. If neither is available, keep the console open. Check `server_error.log` in the project folder if startup fails.
3. Click **Quit** to cancel active work and stop this server. Closing the last connected app tab instead lets any active job finish, then stops the server automatically. Allow around 10–12 seconds for disconnect detection and the reload grace period. Refreshing the page or keeping another app tab open keeps the server running. No system-wide Python shutdown is needed.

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
   - Run **Identity X-Ray** to check for ambiguous aliases, other variants and JP-only Servants before extracting. It uses local indexes; **Incomplete cache** means some checks could not run. An online extraction populates the script and figure indexes.
   - Save your setup under **Profiles** and click **▶ Run Extraction**. Run auto-saves the loaded profile, not a different name highlighted in the dropdown. Use **Load** to switch profiles. **Batch Run Saved Profiles** runs several profiles in sequence.
2. **Inspect, Export & Refine (`3. Read & Search Files` tab)**
   - Click **Quotes**, **Review**, **Report**, or **Voices** to inspect outputs in the paginated **Rich Reader** (or switch to **Raw Text**).
   - **Scene Mode** steps through dialogue with portraits, voice categories and optional autoplay. Use the arrow keys to navigate. Select a quote in Rich Reader or Scene Mode and open **Quote Card** to copy or download a PNG. Cards longer than 15 wrapped lines show an ellipsis and a preview warning.
   - **Analytics** summarizes the filtered lines by speaker and chapter, with CSV and JSON exports. Voice lines count under the Servant, not the voice category.
   - **Compare** shows two files side by side. Pair `_jp_raw.txt` with its merged sibling to align the JP-only section, including bilingual quotes. Search either column or filter by speaker. **Only differences** hides unchanged pairs; it does not detect untranslated text.
   - Use the **Chapter / Event jump dropdown** to hop directly to any `## ` section, click any **`[Speaker]` pill** to pre-fill a custom translation override in **4. Glossary**, click **🌐 Translate This File** to send it to the translator, or export filtered lines to **JSON**, **CSV**, or **Markdown**.
   - When viewing a `*_report.txt` file, use the inline **+ Force ID** and **+ Exclude** toggles to include missed story sprites or filter out unrelated figures, then re-run.
3. **Translate (`2. Translate` tab)**
   - Translate any file in `output/`—including dialogue, speaker names, and `## ` chapter/voice headers—to English, Korean, Traditional/Simplified Chinese, Japanese, Spanish, French, or German.
   - Translations are cached locally in `.fgo_cache/translations/` so re-runs skip already-translated lines. Use **Cache Info** in the top bar to inspect cache usage or clear the translation cache.
   - The selected engine and keys here are also used by **JP Catch-Up** during extraction.
4. **Customize Names (`4. Glossary` tab)**
   - Browse and search auto-generated Servant and cross-region Figure ID translations.
   - Add custom overrides (e.g., `アルトリア` → `Artoria`) scoped to a single target language or all languages (`*`). Custom rules are saved to `glossary.json`.

## Companion archives and Context Lens (v2.1)

New extractions keep the v2.0 TXT format. Each `name.txt` has a `name.archive.json` companion. Keep them together when moving files. The Reader verifies the TXT bytes against `manifest.txt_sha256`; older files and edited files still open normally, without evidence controls. Re-extract to rebuild a companion. Translating a matching pair produces a new pair.

In **Rich Reader** or **Scene Mode**, use the evidence pills alongside text search. **On-screen only** selects explicit slot or active talking figure matches. **Offscreen** selects offscreen attributions, not promoted or name-only matches. **Context** opens the Attribution Inspector and the cached source dialogue. Adjust the window from 0 to 25 turns on either side. Markers show choices and branches in script order, not a reconstruction of a single route. Context never downloads a missing script.

Schema 1 has a `manifest`, `story`, `voices`, and `lore`. Story IDs are `region:script_id:dialogue_index` (source positions can shift if the game script changes). Indices are zero-based. `line_index` is the rendered TXT position, or null for omitted rows. Bilingual records link earlier versions via `other_lines`. The primary archive includes review records and voice metadata; review positions are in the review companion, and voice positions refer to the voices TXT. Multiple performances can share one subtitle line. Reports and rejected lists have manifest-only companions. `none` denotes original Japanese, `official` a regional localization, and `machine` a translated body. Offline translation misses retain their source origin.

## Official voices and Profile Lore (v2.1)

Extract My Room or Battle voices, then open the **Voices** TXT and keep its matching archive alongside it. Use **Play** on a Rich Reader line or open **Scene Mode**. The player follows the official clip order and delays. Seek within the current clip, adjust volume or speed, or **Replay** from clip one. The take selector appears when multiple performances share a subtitle. Expand **Voice Details** for the original text, form, group and conditions. Unrecognized rules retain their raw fields.

Viewing a line checks the local cache only. Playing an uncached clip online saves it under `<cache>/<REGION>/Voices/`. Play all parts of each desired take online before going offline. Offline mode never downloads missing audio. **Cache Info → Clear Voice Cache** removes voice audio across regions, not metadata, scripts, faces, translations or extracted files.

**Profile Lore** appears when a verified companion contains cached profiles. It shows regional credits and official comments without contacting Atlas. Locked and JP comments start hidden each time the drawer opens. **Copy Profile Lore** includes only visible text. The app does not read your game account or infer which conditions you have completed.

## Project Structure

- `fgo_quotes.py` — Core v2 extraction, caching, glossary, and translation engine (also usable directly via CLI).
- `fgo_quotes_web.py` — Lightweight local HTTP server (Python stdlib only).
- `quote_archive.py` and `web/research_extras.js` — Evidence records, verification, Reader filters and Context Lens.
- `web/` — Browser UI (`index.html`, `style.css`, `app.js`), Scene Mode, cards and analytics (`reader_extras.js`), and Identity X-Ray and Compare (`pass2_extras.js`).
- `profiles/` — Reusable character extraction profiles (`*.json`). (created locally, ignored by Git).
- `RUN ME.bat` — One-click Windows launcher.
- `glossary.json` — Optional user-created custom glossary overrides (ignored by Git; copy from `glossary.example.json`).
- `glossary.example.json` — Template showing the custom glossary format.
- `.fgo_cache/` & `output/` — Local cache and generated quote files (ignored by Git).

## Optional CLI Usage

Run from the project folder. The first command creates its own profile and populates the cache; the second reuses them offline. The last command runs independently and requires internet access for uncached data and translation.

```bash
python fgo_quotes.py --region NA --profile altria_demo --save-profile --servant-id 100100 --group-chapters --deduplicate --include-chara-id --out output/altria_demo_NA.txt
python fgo_quotes.py --region NA --profile altria_demo --offline --out output/altria_demo_offline.txt
python fgo_quotes.py --region NA --servant-id 800100 --jp-catchup --out output/mash_NA.txt
```

<img width="2537" height="1232" alt="image" src="https://github.com/user-attachments/assets/c77df3ee-29aa-4193-b3f3-6c12b958d372" />

<img width="2557" height="1236" alt="image" src="https://github.com/user-attachments/assets/3a2fec47-8db6-40b5-8ea3-9e60e6b5f329" />

<img width="2540" height="1237" alt="image" src="https://github.com/user-attachments/assets/41fc73b7-709b-4aca-953a-db82471c0055" />

<img width="2535" height="1231" alt="image" src="https://github.com/user-attachments/assets/51c61cda-6266-4683-9682-e348df59999e" />

