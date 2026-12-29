"""
fgo_quotes_web.py -- Local browser interface for FGO Quote Parser (zero extra installs).

Double-click CLICK ME.bat or run:
    python fgo_quotes_web.py
"""

import json
import os
import subprocess
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.chdir(HERE)

import fgo_quotes  # noqa: E402

SETTINGS_FILE = HERE / "gui_settings.json"
OUTPUT_DIR = HERE / "output"


def open_path(path: str) -> bool:
    if not path or not Path(path).exists():
        return False
    if sys.platform.startswith("win"):
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])
    return True


def load_settings() -> dict:
    defaults = {
        "region": "NA",
        "cache_dir": str(HERE / ".fgo_cache"),
        "out_file": "",
    }
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            defaults.update({k: v for k, v in data.items() if k in defaults and isinstance(v, str)})
    except Exception:  # noqa: BLE001
        pass
    if defaults["region"] not in fgo_quotes.REGIONS:
        defaults["region"] = "NA"
    return defaults


def save_settings(region: str, cache_dir: str, out_file: str) -> None:
    try:
        SETTINGS_FILE.write_text(
            json.dumps({"region": region, "cache_dir": cache_dir, "out_file": out_file}, indent=2),
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001
        pass


def list_output_files() -> list:
    if not OUTPUT_DIR.exists():
        return []
    files = sorted(OUTPUT_DIR.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"name": p.name, "path": str(p), "size": p.stat().st_size} for p in files]


class JobState:
    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.job_type = ""
        self.logs: list = []
        self.progress = {"current": 0, "total": 0, "stage": "Ready."}
        self.last_out = ""
        self.last_translated = ""
        self.cancel_event = threading.Event()

    def reset_for(self, job_type: str):
        with self.lock:
            self.running = True
            self.job_type = job_type
            self.progress = {"current": 0, "total": 0, "stage": f"Starting {job_type}..."}
            self.cancel_event.clear()

    def append_log(self, msg: str):
        with self.lock:
            self.logs.append(msg)
            if len(self.logs) > 2000:
                self.logs = self.logs[-1500:]

    def set_progress(self, current: int, total: int, stage: str):
        with self.lock:
            self.progress = {"current": current, "total": total, "stage": stage}

    def finish(self, stage: str):
        with self.lock:
            self.running = False
            self.job_type = ""
            self.progress["stage"] = stage

    def snapshot(self, since: int = 0) -> dict:
        with self.lock:
            return {
                "running": self.running,
                "job_type": self.job_type,
                "progress": dict(self.progress),
                "logs": self.logs[since:],
                "log_total": len(self.logs),
                "last_out": self.last_out,
                "last_translated": self.last_translated,
            }


STATE = JobState()
SERVER_REF = {"server": None}


def _split_list(value: str) -> list:
    return [v for v in (value or "").replace(",", " ").split() if v]


def _split_names(value: str) -> list:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def _send_json(self, payload: dict, status: int = 200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str):
        body = html.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        if parsed.path == "/":
            self._send_html(HTML_PAGE)
            return

        if parsed.path == "/api/init":
            settings = load_settings()
            self._send_json({
                "settings": settings,
                "regions": list(fgo_quotes.REGIONS),
                "region_lang": fgo_quotes.REGION_LANG,
                "target_languages": [
                    {"code": k, "label": v["label"]} for k, v in fgo_quotes.TARGET_LANGUAGES.items()
                ],
                "profiles": fgo_quotes.list_profiles(),
                "output_files": list_output_files(),
                "output_dir": str(OUTPUT_DIR),
                "profiles_dir": str(fgo_quotes.PROFILES_DIR),
                "status": STATE.snapshot(0),
            })
            return

        if parsed.path == "/api/status":
            since = int((qs.get("since") or ["0"])[0])
            snap = STATE.snapshot(since)
            snap["profiles"] = fgo_quotes.list_profiles()
            snap["output_files"] = list_output_files()
            self._send_json(snap)
            return

        if parsed.path == "/api/profile":
            name = (qs.get("name") or [""])[0].strip()
            region = (qs.get("region") or ["NA"])[0].strip()
            cache_dir = (qs.get("cache_dir") or [str(HERE / ".fgo_cache")])[0].strip()
            if not name or not fgo_quotes.profile_path(name).exists():
                self._send_json({"error": f"Profile '{name}' not found."}, status=404)
                return
            data = fgo_quotes.load_profile(name, log_fn=STATE.append_log)
            lookup = fgo_quotes.get_servant_lookup(region, cache_dir, cached_only=True, log_fn=STATE.append_log)
            jp_lookup = (
                fgo_quotes.get_servant_lookup("JP", cache_dir, cached_only=True, log_fn=STATE.append_log)
                if region != "JP" else {}
            )
            resolved = []
            for sid in data.get("servant_ids", []):
                sid_s = str(sid)
                if sid_s in lookup:
                    row = dict(lookup[sid_s])
                    row["jp_only"] = False
                elif sid_s in jp_lookup:
                    row = dict(jp_lookup[sid_s])
                    row["jp_only"] = True
                else:
                    row = {"id": sid_s, "name": f"Servant {sid_s}", "className": "?", "name_en": "", "jp_only": False}
                resolved.append(row)
            self._send_json({"profile": data, "resolved_servants": resolved})
            return

        if parsed.path == "/api/file":
            path_str = (qs.get("path") or [""])[0].strip()
            if not path_str:
                self._send_json({"error": "No file path provided."}, status=400)
                return
            target = Path(path_str).resolve()
            if not target.exists() or not target.is_file():
                self._send_json({"error": f"File does not exist yet: {path_str}"}, status=404)
                return
            try:
                text = target.read_text(encoding="utf-8", errors="replace")
            except OSError as err:
                self._send_json({"error": str(err)}, status=500)
                return
            lines = text.splitlines()
            self._send_json({
                "path": str(target),
                "name": target.name,
                "line_count": len(lines),
                "char_count": len(text),
                "content": text,
            })
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            body = self._read_json()
        except Exception as err:  # noqa: BLE001
            self._send_json({"error": f"Invalid JSON: {err}"}, status=400)
            return

        if parsed.path == "/api/search/servants":
            q = (body.get("query") or "").strip()
            region = body.get("region") or "NA"
            cache_dir = body.get("cache_dir") or str(HERE / ".fgo_cache")
            refresh = bool(body.get("refresh", False))
            include_jp = bool(body.get("include_jp", False))
            if not q:
                self._send_json({"rows": [], "message": "Enter a servant name, class, or ID."})
                return
            try:
                rows = fgo_quotes.find_servant_records(
                    region, q, cache_dir, refresh, include_jp=include_jp, log_fn=STATE.append_log
                )
                jp_cnt = sum(1 for r in rows if r.get("jp_only"))
                extra = f" (including {jp_cnt} JP-only)" if jp_cnt else ""
                self._send_json({"rows": rows, "message": f"Found {len(rows)} servant(s) in {region}{extra}."})
            except Exception as err:  # noqa: BLE001
                self._send_json({"error": str(err)}, status=500)
            return

        if parsed.path == "/api/search/figures":
            q = (body.get("query") or "").strip()
            region = body.get("region") or "NA"
            cache_dir = body.get("cache_dir") or str(HERE / ".fgo_cache")
            rows, msg = fgo_quotes.search_figure_records(region, q, cache_dir)
            self._send_json({"rows": rows, "message": msg})
            return

        if parsed.path == "/api/profile/save":
            name = fgo_quotes.slugify((body.get("name") or "").strip())
            data = body.get("data") or {}
            if not (data.get("servant_ids") or data.get("chara_ids") or data.get("aliases")):
                self._send_json({"error": "Select at least one Servant, Force figure ID, or Extra alias first."}, status=400)
                return
            path = fgo_quotes.save_profile(name, data, log_fn=STATE.append_log)
            self._send_json({"name": path.stem, "path": str(path), "profiles": fgo_quotes.list_profiles()})
            return

        if parsed.path == "/api/profile/delete":
            name = (body.get("name") or "").strip()
            path = fgo_quotes.profile_path(name)
            if path.exists():
                path.unlink(missing_ok=True)
                STATE.append_log(f"[profile] Deleted '{name}'.")
            self._send_json({"profiles": fgo_quotes.list_profiles()})
            return

        if parsed.path == "/api/run":
            if STATE.running:
                self._send_json({"error": "A job is already running."}, status=409)
                return
            region = body.get("region") or "NA"
            cache_dir = body.get("cache_dir") or str(HERE / ".fgo_cache")
            servant_ids = [str(x) for x in (body.get("servant_ids") or [])]
            chara_ids = _split_list(body.get("force_ids") or "")
            aliases = _split_names(body.get("aliases") or "")
            if not (servant_ids or chara_ids or aliases):
                self._send_json({"error": "Select a Servant, enter a Force figure ID, or add an Extra alias."}, status=400)
                return

            prof_raw = (body.get("profile_name") or "").strip()
            prof_slug = fgo_quotes.slugify(prof_raw) if prof_raw else None
            out = (body.get("out_file") or "").strip()
            if not out:
                base = prof_slug or (servant_ids[0] if servant_ids else "quotes")
                out = str(OUTPUT_DIR / f"{base}_{region}.txt")

            config = fgo_quotes.ExtractionConfig(
                region=region,
                cache_dir=cache_dir,
                refresh_metadata=bool(body.get("refresh", False)),
                profile=prof_slug,
                save_profile=bool(prof_slug),
                servant_ids=servant_ids,
                chara_ids=chara_ids,
                exclude_chara_ids=_split_list(body.get("exclude_ids") or ""),
                exclude_names=_split_names(body.get("exclude_names") or ""),
                aliases=aliases,
                story_figures=body.get("story_mode") or "auto",
                voice_myroom=bool(body.get("voice_myroom", True)),
                voice_battle=bool(body.get("voice_battle", True)),
                voice_form=(body.get("voice_form") or "").strip(),
                include_offscreen=bool(body.get("include_offscreen", True)),
                promote_same_script=bool(body.get("promote", False)),
                include_jp_catchup=bool(body.get("include_jp_catchup", False)),
                translate_engine=body.get("translate_engine") or "google",
                translate_api_key=body.get("translate_api_key") or "",
                translate_llm_url=body.get("translate_llm_url") or "http://localhost:11434/v1",
                translate_llm_model=body.get("translate_llm_model") or "llama3.1",
                translate_bilingual=bool(body.get("translate_bilingual", False)),
                out=out,
                include_source=bool(body.get("include_source", False)),
            )

            save_settings(region, cache_dir, out)
            STATE.reset_for("extraction")
            STATE.last_out = out
            catchup_txt = " + JP catch-up" if (config.include_jp_catchup and region != "JP") else ""
            STATE.append_log(f"[app] Starting {region}{catchup_txt} extraction -> {out}")

            def work():
                try:
                    fgo_quotes.run_extraction(
                        config,
                        on_log=STATE.append_log,
                        on_progress=STATE.set_progress,
                        cancel_event=STATE.cancel_event,
                    )
                    STATE.finish("Finished extraction.")
                except fgo_quotes.CancelledError:
                    STATE.append_log("[app] Extraction cancelled.")
                    STATE.finish("Cancelled.")
                except Exception as err:  # noqa: BLE001
                    STATE.append_log(f"[error] {type(err).__name__}: {err}")
                    STATE.finish(f"Error: {err}")

            threading.Thread(target=work, daemon=True).start()
            self._send_json({"started": True, "out": out})
            return

        if parsed.path == "/api/translate":
            if STATE.running:
                self._send_json({"error": "A job is already running."}, status=409)
                return
            input_path = (body.get("input_path") or "").strip()
            if not input_path or not Path(input_path).exists():
                self._send_json({"error": f"Input file not found: {input_path}"}, status=400)
                return
            engine = body.get("engine") or "google"
            cache_dir = body.get("cache_dir") or str(HERE / ".fgo_cache")
            target_lang = (body.get("target_lang") or "en").strip()
            api_key = body.get("api_key") or ""
            llm_url = body.get("llm_url") or "http://localhost:11434/v1"
            llm_model = body.get("llm_model") or "llama3.1"
            bilingual = bool(body.get("bilingual", False))
            translate_speakers = bool(body.get("translate_speakers", True))
            lang_tag = fgo_quotes.slugify(target_lang)
            out_path = (body.get("output_path") or "").strip() or fgo_quotes.sibling_file(input_path, f"_{lang_tag}")

            STATE.reset_for("translation")
            STATE.append_log(f"[translate] Starting {engine} translation ({target_lang}) of {Path(input_path).name} -> {Path(out_path).name}")

            def work():
                try:
                    res = fgo_quotes.translate_quote_file(
                        input_path=input_path,
                        output_path=out_path,
                        engine=engine,
                        cache_dir=cache_dir,
                        target_lang=target_lang,
                        api_key=api_key,
                        llm_url=llm_url,
                        llm_model=llm_model,
                        bilingual=bilingual,
                        translate_speakers=translate_speakers,
                        on_log=STATE.append_log,
                        on_progress=STATE.set_progress,
                        cancel_event=STATE.cancel_event,
                    )
                    STATE.last_translated = res["out"]
                    STATE.finish("Finished translation.")
                except fgo_quotes.CancelledError:
                    STATE.append_log("[translate] Translation cancelled (progress saved to cache).")
                    STATE.finish("Cancelled.")
                except Exception as err:  # noqa: BLE001
                    STATE.append_log(f"[error] {type(err).__name__}: {err}")
                    STATE.finish(f"Error: {err}")

            threading.Thread(target=work, daemon=True).start()
            self._send_json({"started": True, "out": out_path})
            return

        if parsed.path == "/api/cancel":
            STATE.cancel_event.set()
            STATE.append_log("[app] Cancellation requested...")
            self._send_json({"cancelling": True})
            return

        if parsed.path == "/api/open":
            path = (body.get("path") or "").strip()
            ok = open_path(path)
            if not ok:
                self._send_json({"error": f"Path does not exist yet: {path}"}, status=404)
            else:
                self._send_json({"opened": path})
            return

        if parsed.path == "/api/shutdown":
            STATE.cancel_event.set()
            self._send_json({"bye": True})
            threading.Thread(target=lambda: SERVER_REF["server"].shutdown(), daemon=True).start()
            return

        self.send_error(HTTPStatus.NOT_FOUND)


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>FGO Quote Parser</title>
<style>
  :root {
    --bg: #0f1218; --panel: #171c26; --panel2: #1f2634; --border: #2c3547;
    --text: #e6ecf5; --muted: #93a0b8; --accent: #4e8cff; --accent-h: #6ba0ff;
    --green: #38b87c; --red: #e05263; --amber: #e6a844;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg); color: var(--text); font-size: 14px;
  }
  header {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 12px 20px; background: var(--panel); border-bottom: 1px solid var(--border);
    position: sticky; top: 0; z-index: 10;
  }
  .brand { font-size: 17px; font-weight: 700; display: flex; align-items: center; gap: 10px; }
  .pill { font-size: 11px; padding: 2px 8px; border-radius: 99px; background: var(--panel2); color: var(--muted); border: 1px solid var(--border); }
  .badge-jp { font-size: 10.5px; padding: 1px 6px; border-radius: 99px; background: #3b2d14; color: #ffcf75; border: 1px solid #8a6220; margin-left: 5px; font-weight: 600; }
  .tabs { display: flex; gap: 6px; }
  .tab {
    background: transparent; color: var(--muted); border: 1px solid transparent;
    padding: 7px 14px; border-radius: 8px; cursor: pointer; font-weight: 600;
  }
  .tab.active { background: var(--panel2); color: var(--text); border-color: var(--border); }
  .tab:hover { color: var(--text); }
  main { max-width: 1360px; margin: 0 auto; padding: 16px 20px 32px; }
  .panel {
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
    padding: 14px; margin-bottom: 14px;
  }
  .panel h3 { margin: 0 0 10px; font-size: 14px; color: var(--text); display: flex; align-items: center; justify-content: space-between; gap: 10px; }
  .grid-2 { display: grid; grid-template-columns: 1.15fr 1fr; gap: 14px; }
  @media (max-width: 960px) { .grid-2 { grid-template-columns: 1fr; } }
  .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 8px; }
  .row:last-child { margin-bottom: 0; }
  label.field { display: flex; flex-direction: column; gap: 4px; flex: 1; min-width: 140px; font-size: 12px; color: var(--muted); }
  input[type="text"], input[type="password"], select {
    background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 7px 10px; font-size: 13px; width: 100%;
  }
  input:focus, select:focus { outline: none; border-color: var(--accent); }
  button {
    background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 7px 12px; cursor: pointer; font-size: 13px; font-weight: 500;
  }
  button:hover:not(:disabled) { border-color: var(--accent); }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 600; }
  button.primary:hover:not(:disabled) { background: var(--accent-h); }
  button.danger { background: #3b1d24; border-color: var(--red); color: #ffadb7; }
  button.small { padding: 4px 8px; font-size: 12px; }
  .check { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; font-size: 13px; cursor: pointer; }
  .check input { width: auto; accent-color: var(--accent); }
  .catchup-box {
    background: #142033; border: 1px solid #2b456e; border-radius: 8px;
    padding: 9px 11px; margin: 8px 0;
  }
  .subtabs { display: flex; gap: 6px; margin-bottom: 10px; }
  .subtab { font-size: 12px; padding: 5px 10px; border-radius: 6px; background: var(--bg); border: 1px solid var(--border); color: var(--muted); cursor: pointer; }
  .subtab.active { background: var(--accent); color: #fff; border-color: var(--accent); }
  .table-wrap { max-height: 260px; overflow-y: auto; border: 1px solid var(--border); border-radius: 6px; background: var(--bg); }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #1d2330; }
  th { position: sticky; top: 0; background: var(--panel2); color: var(--muted); font-weight: 600; }
  tr:hover td { background: #161d2b; }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; min-height: 36px; padding: 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--bg); }
  .chip {
    display: inline-flex; align-items: center; gap: 6px; background: #1e2d47; border: 1px solid #35507d;
    color: #dbe8ff; padding: 4px 8px; border-radius: 99px; font-size: 12px;
  }
  .chip button { background: transparent; border: none; color: #9ec0ff; padding: 0 2px; font-weight: 700; cursor: pointer; }
  .hint { font-size: 11.5px; color: var(--muted); }
  .progress-wrap { background: var(--bg); border: 1px solid var(--border); border-radius: 99px; height: 10px; overflow: hidden; margin: 8px 0 6px; }
  .progress-bar { height: 100%; width: 0%; background: linear-gradient(90deg, var(--accent), var(--green)); transition: width 0.2s; }
  pre.log, pre.viewer {
    background: var(--bg); border: 1px solid var(--border); border-radius: 6px; padding: 10px;
    font-family: Consolas, "Cascadia Code", monospace; font-size: 12px; line-height: 1.45;
    overflow: auto; margin: 0; white-space: pre-wrap; word-break: break-word;
  }
  pre.log { height: 170px; }
  pre.viewer { height: 520px; }
  .hidden { display: none !important; }
  .toast {
    position: fixed; bottom: 18px; right: 20px; background: var(--panel2); border: 1px solid var(--accent);
    color: var(--text); padding: 10px 14px; border-radius: 8px; box-shadow: 0 8px 24px rgba(0,0,0,0.45);
    font-size: 13px; z-index: 99;
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <span>FGO Quote Parser</span>
    <span class="pill" id="header-status">Ready</span>
  </div>
  <div class="tabs">
    <button class="tab active" onclick="switchTab('extract', this)">1. Extract</button>
    <button class="tab" onclick="switchTab('translate', this)">2. Translate</button>
    <button class="tab" onclick="switchTab('viewer', this)">3. Read & Search Files</button>
  </div>
  <button class="small" onclick="quitApp()" title="Stop the local server">Quit</button>
</header>

<main>
  <!-- Top global bar -->
  <div class="panel">
    <div class="row">
      <label class="field" style="max-width:110px">Region
        <select id="region" onchange="onRegionChange()"></select>
      </label>
      <label class="field">Cache folder
        <input type="text" id="cache_dir" />
      </label>
      <label class="check" style="margin-top:16px">
        <input type="checkbox" id="refresh" /> Re-download metadata
      </label>
      <button style="margin-top:14px" onclick="openPath('output_dir')">Open Output Folder</button>
    </div>
  </div>

  <!-- TAB 1: EXTRACT -->
  <section id="tab-extract">
    <div class="grid-2">
      <!-- Left: Search + Selection -->
      <div>
        <div class="panel">
          <h3>
            <span>Find Characters</span>
            <span class="hint" id="search-msg">Search servants or NPC figure IDs (works across languages)</span>
          </h3>
          <div class="subtabs">
            <button class="subtab active" id="sub-servants" onclick="setSearchMode('servants')">Find Servant</button>
            <button class="subtab" id="sub-figures" onclick="setSearchMode('figures')">Find NPC / Figure ID</button>
          </div>
          <div class="row">
            <input type="text" id="search-q" placeholder="e.g. Morgan, Olga, 4000100..." onkeydown="if(event.key==='Enter') doSearch()" />
            <button class="primary" onclick="doSearch()">Search</button>
          </div>
          <div class="table-wrap">
            <table>
              <thead id="search-head"></thead>
              <tbody id="search-body"></tbody>
            </table>
          </div>
        </div>

        <div class="panel">
          <h3>
            <span>Selected Servants (merged into one run)</span>
            <button class="small" onclick="clearSelected()">Clear all</button>
          </h3>
          <div class="chips" id="selected-chips"></div>
          <div class="hint" style="margin-top:6px">
            Tip: In <b>Find NPC / Figure ID</b>, you can search in English even when Region is <b>JP</b> (cross-references cached regions + auto-translates your search term).
          </div>
        </div>
      </div>

      <!-- Right: Options + Profiles + Run -->
      <div>
        <div class="panel">
          <h3>Options</h3>
          <label class="check"><input type="checkbox" id="voice_myroom" checked /> Include My Room voice lines (Bond, conversations, level-up)</label>
          <label class="check"><input type="checkbox" id="voice_battle" checked /> Include Battle voice lines (Attacks, skills, Noble Phantasms)</label>
          <label class="check"><input type="checkbox" id="include_offscreen" checked /> Include off-screen dialogue (quotes without on-screen sprite)</label>
          <label class="check"><input type="checkbox" id="promote" /> Promote uncertain lines from scripts with confirmed lines</label>
          <label class="check"><input type="checkbox" id="include_source" /> Include source tags in output files (for debugging)</label>

          <div class="catchup-box" id="catchup-wrap">
            <label class="check" style="margin:0;font-weight:600">
              <input type="checkbox" id="include_jp_catchup" onchange="onCatchupToggle()" />
              <span id="catchup-label">Merge JP-only scripts (auto-translated to English)</span>
            </label>
            <div class="hint" style="margin-top:4px">
              Keeps all official <b id="catchup-reg">NA</b> lines as your base, then appends & translates only newer JP scripts not yet released on this server. Uses the engine/keys from the <b>Translate</b> tab.
            </div>
          </div>

          <div class="row" style="margin-top:8px">
            <span class="hint" style="min-width:115px">Story-only figures:</span>
            <label class="check" style="margin:0"><input type="radio" name="story_mode" value="auto" checked /> auto</label>
            <label class="check" style="margin:0"><input type="radio" name="story_mode" value="all" /> all</label>
            <label class="check" style="margin:0"><input type="radio" name="story_mode" value="none" /> none</label>
          </div>

          <div class="row" style="margin-top:8px">
            <label class="field">Voice form filter <input type="text" id="voice_form" placeholder="e.g. Morgan, Stage 3, or 2" /></label>
            <label class="field">Force figure IDs <input type="text" id="force_ids" placeholder="e.g. 98005000 1098334800" /></label>
          </div>
          <div class="row">
            <label class="field">Exclude figure IDs <input type="text" id="exclude_ids" placeholder="space or comma separated" /></label>
            <label class="field">Exclude names <input type="text" id="exclude_names" placeholder="e.g. Summer Lion King, Aesc" /></label>
          </div>
          <div class="row">
            <label class="field">Extra aliases (comma separated) <input type="text" id="aliases" placeholder="e.g. オルガマリー, 所長" /></label>
          </div>
        </div>

        <div class="panel">
          <h3>Profiles</h3>
          <div class="row">
            <select id="profile-select" style="flex:1"></select>
            <button onclick="loadProfile()">Load</button>
            <button onclick="saveProfile()">Save</button>
            <button onclick="newProfile()">+ New</button>
            <button class="danger" onclick="deleteProfile()">Delete</button>
            <button onclick="openPath('profiles_dir')">Folder</button>
          </div>
        </div>

        <div class="panel">
          <h3>Output & Run</h3>
          <div class="row">
            <input type="text" id="out_file" placeholder="output/character_NA.txt" />
          </div>
          <div class="row">
            <button class="primary" id="btn-run" onclick="runExtraction()">▶ Run Extraction</button>
            <button class="danger" id="btn-cancel" onclick="cancelJob()" disabled>■ Cancel</button>
            <button onclick="viewSibling('')">Quotes</button>
            <button onclick="viewSibling('_review')">Review</button>
            <button onclick="viewSibling('_report')">Report</button>
            <button onclick="viewSibling('_voices')">Voices</button>
          </div>
          <div class="progress-wrap"><div class="progress-bar" id="progress-bar"></div></div>
          <div class="hint" id="progress-text">Ready.</div>
        </div>
      </div>
    </div>
  </section>

  <!-- TAB 2: TRANSLATE -->
  <section id="tab-translate" class="hidden">
    <div class="panel">
      <h3>Auto-Translate Extracted File (Also Configures JP Catch-Up Engine)</h3>
      <div class="row">
        <label class="field">File to translate (from output/)
          <select id="tr-file"></select>
        </label>
        <label class="field" style="max-width:200px">Target Language
          <select id="tr-lang"></select>
        </label>
        <label class="field" style="max-width:260px">Translation Engine
          <select id="tr-engine" onchange="onEngineChange()">
            <option value="google">Google Translate (Free — no API key)</option>
            <option value="deepl">DeepL API (Free Developer 1M chars / Pro)</option>
            <option value="llm">Local AI / OpenAI-Compatible (Ollama, LM Studio)</option>
          </select>
        </label>
      </div>

      <div id="tr-deepl-box" class="row hidden">
        <label class="field">DeepL API Key (stored only in your browser, never committed to GitHub)
          <input type="password" id="tr-deepl-key" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx:fx" oninput="localStorage.setItem('fgo_deepl_key', this.value)" />
        </label>
      </div>

      <div id="tr-llm-box" class="row hidden">
        <label class="field">Base URL
          <input type="text" id="tr-llm-url" value="http://localhost:11434/v1" oninput="localStorage.setItem('fgo_llm_url', this.value)" />
        </label>
        <label class="field" style="max-width:220px">Model Name
          <input type="text" id="tr-llm-model" value="llama3.1" oninput="localStorage.setItem('fgo_llm_model', this.value)" />
        </label>
        <label class="field" style="max-width:240px">API Key (optional for Ollama)
          <input type="password" id="tr-llm-key" placeholder="optional" oninput="localStorage.setItem('fgo_llm_key', this.value)" />
        </label>
      </div>

      <div class="row">
        <label class="check" style="margin:0"><input type="checkbox" id="tr-speakers" checked /> Translate speaker names</label>
        <label class="check" style="margin:0"><input type="checkbox" id="tr-bilingual" /> Bilingual output (keep original line above translation)</label>
      </div>

      <div class="row" style="margin-top:10px">
        <button class="primary" id="btn-tr-run" onclick="runTranslate()">🌐 Start Translation</button>
        <button class="danger" id="btn-tr-cancel" onclick="cancelJob()" disabled>■ Cancel</button>
        <button onclick="openLastTranslated()">Open Translated File</button>
      </div>
      <div class="progress-wrap"><div class="progress-bar" id="tr-progress-bar"></div></div>
      <div class="hint" id="tr-progress-text">Translations are cached locally in .fgo_cache/translations/ so re-runs skip already-translated lines.</div>
    </div>
  </section>

  <!-- TAB 3: VIEWER -->
  <section id="tab-viewer" class="hidden">
    <div class="panel">
      <h3>
        <span>Read & Filter Output Files</span>
        <span class="hint" id="viewer-meta">Select a file below</span>
      </h3>
      <div class="row">
        <select id="viewer-select" style="flex:1" onchange="loadViewerFile(this.value)"></select>
        <input type="text" id="viewer-filter" style="max-width:280px" placeholder="Filter lines..." oninput="renderViewer()" />
        <button onclick="openPath('viewer')">Open in Notepad</button>
        <button onclick="copyViewer()">Copy</button>
      </div>
      <pre class="viewer" id="viewer-box"></pre>
    </div>
  </section>

  <!-- Shared Log -->
  <div class="panel">
    <h3>
      <span>Activity Log</span>
      <button class="small" onclick="document.getElementById('log-box').textContent=''">Clear</button>
    </h3>
    <pre class="log" id="log-box"></pre>
  </div>
</main>

<div id="toast" class="toast hidden"></div>

<script>
const S = {
  searchMode: 'servants',
  searchRows: [],
  selected: {},
  logCursor: 0,
  outputDir: '',
  profilesDir: '',
  regionLang: {},
  outputFiles: [],
  lastTranslated: '',
  viewerFullLines: [],
  viewerPath: '',
};

function esc(s) {
  const amp = String.fromCharCode(38);
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': amp + 'amp;',
    '<': amp + 'lt;',
    '>': amp + 'gt;',
    '"': amp + 'quot;',
    "'": amp + '#39;'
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
  const data = await res.json();
  if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function switchTab(name, btn) {
  ['extract', 'translate', 'viewer'].forEach(t => {
    document.getElementById('tab-' + t).classList.toggle('hidden', t !== name);
  });
  document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
}

function setSearchMode(mode) {
  S.searchMode = mode;
  document.getElementById('sub-servants').classList.toggle('active', mode === 'servants');
  document.getElementById('sub-figures').classList.toggle('active', mode === 'figures');
  document.getElementById('search-q').placeholder = mode === 'servants'
    ? 'e.g. Morgan, Olga, 4000100...'
    : 'e.g. olga, President, 98005000, オルガマリー...';
  S.searchRows = [];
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

  // Keep Translate tab default target language aligned with the selected non-JP region
  if (region !== 'JP') {
    const trLang = document.getElementById('tr-lang');
    if ([...trLang.options].some(o => o.value === info.code)) {
      trLang.value = info.code;
    }
  }
}

function onRegionChange() {
  const region = document.getElementById('region').value;
  const outEl = document.getElementById('out_file');
  if (outEl.value) {
    outEl.value = outEl.value.replace(/_(NA|JP|KR|TW|CN)(\.txt)$/i, `_${region}$2`);
  }
  updateCatchupUI();
}

function onCatchupToggle() {
  if (S.searchMode === 'servants' && document.getElementById('search-q').value.trim()) {
    doSearch();
  }
}

async function doSearch() {
  const q = document.getElementById('search-q').value.trim();
  if (!q) return;
  document.getElementById('search-msg').textContent = 'Searching...';
  try {
    const endpoint = S.searchMode === 'servants' ? '/api/search/servants' : '/api/search/figures';
    const data = await api(endpoint, {
      query: q,
      region: document.getElementById('region').value,
      cache_dir: document.getElementById('cache_dir').value,
      refresh: document.getElementById('refresh').checked,
      include_jp: document.getElementById('include_jp_catchup').checked,
    });
    S.searchRows = data.rows || [];
    document.getElementById('search-msg').textContent = data.message || '';
    renderSearchTable();
  } catch (err) {
    document.getElementById('search-msg').textContent = err.message;
    toast(err.message);
  }
}

function renderSearchTable() {
  const head = document.getElementById('search-head');
  const body = document.getElementById('search-body');
  if (S.searchMode === 'servants') {
    head.innerHTML = '<tr><th>ID</th><th>No.</th><th>Class</th><th>Name</th><th></th></tr>';
    body.innerHTML = S.searchRows.map((r, i) => `
      <tr ondblclick="addServant(${i})">
        <td><code>${esc(r.id)}</code></td>
        <td>${esc(r.collectionNo)}</td>
        <td>${esc(r.className)}</td>
        <td>
          ${esc(r.name)}${r.name_en ? ` <span class="hint">(${esc(r.name_en)})</span>` : ''}
          ${r.jp_only ? '<span class="badge-jp">JP only</span>' : ''}
        </td>
        <td><button class="small" onclick="addServant(${i})">+ Add</button></td>
      </tr>`).join('');
  } else {
    head.innerHTML = '<tr><th>Figure ID</th><th>Uses</th><th>Bound Names (Active + Cross-Region)</th><th></th></tr>';
    body.innerHTML = S.searchRows.map(r => `
      <tr>
        <td><code>${esc(r.id)}</code></td>
        <td>${esc(r.total)}</td>
        <td>${esc(r.names)}</td>
        <td><button class="small" onclick="addForceId('${esc(r.id)}')">+ Force ID</button></td>
      </tr>`).join('');
  }
}

function addServant(idx) {
  const r = S.searchRows[idx];
  if (!r) return;
  S.selected[r.id] = r;
  renderSelected();
}

function addForceId(fid) {
  const el = document.getElementById('force_ids');
  const existing = el.value.replace(/,/g, ' ').split(/\s+/).filter(Boolean);
  if (!existing.includes(fid)) {
    existing.push(fid);
    el.value = existing.join(' ');
    toast(`Added figure ID ${fid} to Force figure IDs.`);
  }
}

function removeServant(id) {
  delete S.selected[id];
  renderSelected();
}

function clearSelected() {
  S.selected = {};
  renderSelected();
}

function renderSelected() {
  const box = document.getElementById('selected-chips');
  const items = Object.values(S.selected);
  if (!items.length) {
    box.innerHTML = '<span class="hint">No servants selected.</span>';
    return;
  }
  box.innerHTML = items.map(r => `
    <span class="chip">
      ${esc(r.id)} — ${esc(r.name_en || r.name)} [${esc(r.className)}]${r.jp_only ? '<span class="badge-jp">JP</span>' : ''}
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
  const sel = document.getElementById('profile-select');
  const cur = keepValue !== undefined ? keepValue : sel.value;
  sel.innerHTML = '<option value="">(no profile selected)</option>' +
    profiles.map(p => `<option value="${esc(p)}">${esc(p)}</option>`).join('');
  if (profiles.includes(cur)) sel.value = cur;
}

function fillOutputLists(files) {
  S.outputFiles = files || [];
  const trSel = document.getElementById('tr-file');
  const vwSel = document.getElementById('viewer-select');
  const trCur = trSel.value;
  const vwCur = vwSel.value;
  const opts = S.outputFiles.map(f => `<option value="${esc(f.path)}">${esc(f.name)} (${(f.size/1024).toFixed(1)} KB)</option>`).join('');
  trSel.innerHTML = opts || '<option value="">(no files in output/ yet)</option>';
  vwSel.innerHTML = '<option value="">Select a file...</option>' + opts;
  if (S.outputFiles.some(f => f.path === trCur)) trSel.value = trCur;
  if (S.outputFiles.some(f => f.path === vwCur)) vwSel.value = vwCur;
}

async function loadProfile() {
  const name = document.getElementById('profile-select').value;
  if (!name) return toast('Pick a profile first.');
  try {
    const region = document.getElementById('region').value;
    const cache_dir = document.getElementById('cache_dir').value;
    const res = await api(`/api/profile?name=${encodeURIComponent(name)}®ion=${encodeURIComponent(region)}&cache_dir=${encodeURIComponent(cache_dir)}`);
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
    document.getElementById('promote').checked = !!p.promote_same_script;
    document.getElementById('include_jp_catchup').checked = !!p.include_jp_catchup;
    setStoryMode(p.story_figures || 'auto');
    const sep = S.outputDir.includes('\\') ? '\\' : '/';
    document.getElementById('out_file').value = `${S.outputDir}${sep}${name}_${region}.txt`;
    toast(`Loaded profile '${name}'.`);
  } catch (err) { toast(err.message); }
}

function newProfile() {
  const name = prompt('Enter a name for the new profile (e.g. olga_marie):');
  if (!name || !name.trim()) return;
  const slug = name.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '') || 'servant';
  const region = document.getElementById('region').value;
  clearSelected();
  ['force_ids','exclude_ids','exclude_names','aliases','voice_form'].forEach(id => document.getElementById(id).value = '');
  document.getElementById('voice_myroom').checked = true;
  document.getElementById('voice_battle').checked = true;
  document.getElementById('include_offscreen').checked = true;
  document.getElementById('include_source').checked = false;
  document.getElementById('promote').checked = false;
  document.getElementById('include_jp_catchup').checked = false;
  setStoryMode('auto');
  const sel = document.getElementById('profile-select');
  if (![...sel.options].some(o => o.value === slug)) {
    sel.insertAdjacentHTML('beforeend', `<option value="${esc(slug)}">${esc(slug)}</option>`);
  }
  sel.value = slug;
  const sep = S.outputDir.includes('\\') ? '\\' : '/';
  document.getElementById('out_file').value = `${S.outputDir}${sep}${slug}_${region}.txt`;
  toast(`New profile '${slug}' ready.`);
}

async function saveProfile() {
  let name = document.getElementById('profile-select').value;
  if (!name) {
    name = prompt('Enter profile name to save:');
    if (!name || !name.trim()) return;
  }
  const items = Object.values(S.selected);
  const data = {
    label: items.map(r => `${r.name_en || r.name} (${r.className})`).join(' + '),
    servant_ids: Object.keys(S.selected),
    chara_ids: document.getElementById('force_ids').value.replace(/,/g, ' ').split(/\s+/).filter(Boolean),
    exclude_chara_ids: document.getElementById('exclude_ids').value.replace(/,/g, ' ').split(/\s+/).filter(Boolean),
    exclude_names: document.getElementById('exclude_names').value.split(',').map(s => s.trim()).filter(Boolean),
    aliases: document.getElementById('aliases').value.split(',').map(s => s.trim()).filter(Boolean),
    voice_myroom: document.getElementById('voice_myroom').checked,
    voice_battle: document.getElementById('voice_battle').checked,
    voice_form: document.getElementById('voice_form').value.trim(),
    include_offscreen: document.getElementById('include_offscreen').checked,
    include_source: document.getElementById('include_source').checked,
    promote_same_script: document.getElementById('promote').checked,
    include_jp_catchup: document.getElementById('include_jp_catchup').checked,
    story_figures: getStoryMode() === 'auto' ? '' : getStoryMode(),
  };
  try {
    const res = await api('/api/profile/save', { name, data });
    fillProfileList(res.profiles, res.name);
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
    toast(`Deleted profile '${name}'.`);
  } catch (err) { toast(err.message); }
}

async function runExtraction() {
  const trEngine = document.getElementById('tr-engine').value;
  const trKey = trEngine === 'deepl'
    ? document.getElementById('tr-deepl-key').value
    : document.getElementById('tr-llm-key').value;
  try {
    const res = await api('/api/run', {
      region: document.getElementById('region').value,
      cache_dir: document.getElementById('cache_dir').value,
      refresh: document.getElementById('refresh').checked,
      profile_name: document.getElementById('profile-select').value,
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
      include_jp_catchup: document.getElementById('include_jp_catchup').checked,
      translate_engine: trEngine,
      translate_api_key: trKey,
      translate_llm_url: document.getElementById('tr-llm-url').value,
      translate_llm_model: document.getElementById('tr-llm-model').value,
      translate_bilingual: document.getElementById('tr-bilingual').checked,
      include_source: document.getElementById('include_source').checked,
      out_file: document.getElementById('out_file').value,
    });
    document.getElementById('out_file').value = res.out;
    toast('Extraction started.');
  } catch (err) { toast(err.message); }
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
    });
    toast('Translation started.');
  } catch (err) { toast(err.message); }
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
  switchTab('viewer', document.querySelectorAll('.tab')[2]);
  loadViewerFile(p);
}

function openLastTranslated() {
  if (!S.lastTranslated) return toast('Translate a file first.');
  switchTab('viewer', document.querySelectorAll('.tab')[2]);
  loadViewerFile(S.lastTranslated);
}

async function loadViewerFile(path) {
  if (!path) return;
  try {
    const res = await api(`/api/file?path=${encodeURIComponent(path)}`);
    S.viewerPath = res.path;
    S.viewerFullLines = (res.content || '').split('\n');
    document.getElementById('viewer-meta').textContent = `${res.name} — ${res.line_count} lines (${(res.char_count/1000).toFixed(1)}k chars)`;
    const sel = document.getElementById('viewer-select');
    if ([...sel.options].some(o => o.value === res.path)) sel.value = res.path;
    renderViewer();
  } catch (err) { toast(err.message); }
}

function renderViewer() {
  const q = document.getElementById('viewer-filter').value.trim().toLowerCase();
  const lines = q ? S.viewerFullLines.filter(l => l.toLowerCase().includes(q)) : S.viewerFullLines;
  document.getElementById('viewer-box').textContent = lines.join('\n');
}

function copyViewer() {
  navigator.clipboard.writeText(document.getElementById('viewer-box').textContent || '');
  toast('Copied visible text to clipboard.');
}

async function openPath(kind) {
  let path = '';
  if (kind === 'output_dir') path = S.outputDir;
  else if (kind === 'profiles_dir') path = S.profilesDir;
  else if (kind === 'viewer') path = S.viewerPath;
  if (!path) return toast('Nothing selected yet.');
  try { await api('/api/open', { path }); } catch (err) { toast(err.message); }
}

async function quitApp() {
  try { await api('/api/shutdown', {}); } catch (_) {}
  document.body.innerHTML = '<div style="padding:40px;text-align:center;color:#93a0b8"><h2>FGO Quote Parser stopped.</h2><p>You can close this browser tab.</p></div>';
}

async function pollStatus() {
  try {
    const st = await api(`/api/status?since=${S.logCursor}`);
    if (st.logs && st.logs.length) {
      const box = document.getElementById('log-box');
      box.textContent += (box.textContent ? '\n' : '') + st.logs.join('\n');
      box.scrollTop = box.scrollHeight;
      S.logCursor = st.log_total;
    }
    const pct = st.progress.total > 0 ? Math.min(100, Math.round((st.progress.current / st.progress.total) * 100)) : (st.running ? 10 : 0);
    const label = st.progress.total > 0
      ? `[${st.progress.stage}] ${st.progress.current}/${st.progress.total} (${pct}%)`
      : st.progress.stage;

    document.getElementById('header-status').textContent = st.running ? label : 'Ready';
    document.getElementById('btn-run').disabled = st.running;
    document.getElementById('btn-cancel').disabled = !st.running;
    document.getElementById('btn-tr-run').disabled = st.running;
    document.getElementById('btn-tr-cancel').disabled = !st.running;

    if (st.job_type === 'translation' || (!st.running && st.last_translated !== S.lastTranslated)) {
      document.getElementById('tr-progress-bar').style.width = `${st.running ? pct : 100}%`;
      document.getElementById('tr-progress-text').textContent = label;
    } else {
      document.getElementById('progress-bar').style.width = `${st.running ? pct : (st.progress.stage.startsWith('Finished') ? 100 : 0)}%`;
      document.getElementById('progress-text').textContent = label;
    }

    if (st.last_translated) S.lastTranslated = st.last_translated;
    if (st.output_files && st.output_files.length !== S.outputFiles.length) {
      fillOutputLists(st.output_files);
    }
    if (st.profiles) fillProfileList(st.profiles);
  } catch (_) {}
}

async function init() {
  const data = await api('/api/init');
  S.outputDir = data.output_dir;
  S.profilesDir = data.profiles_dir;
  S.regionLang = data.region_lang || {};

  const regSel = document.getElementById('region');
  regSel.innerHTML = data.regions.map(r => `<option value="${r}">${r}</option>`).join('');
  regSel.value = data.settings.region || 'NA';
  document.getElementById('cache_dir').value = data.settings.cache_dir || '';
  document.getElementById('out_file').value = data.settings.out_file || '';

  const trLang = document.getElementById('tr-lang');
  trLang.innerHTML = (data.target_languages || []).map(l => `<option value="${esc(l.code)}">${esc(l.label)}</option>`).join('');

  const savedEng = localStorage.getItem('fgo_tr_engine');
  if (savedEng) document.getElementById('tr-engine').value = savedEng;
  document.getElementById('tr-deepl-key').value = localStorage.getItem('fgo_deepl_key') || '';
  document.getElementById('tr-llm-url').value = localStorage.getItem('fgo_llm_url') || 'http://localhost:11434/v1';
  document.getElementById('tr-llm-model').value = localStorage.getItem('fgo_llm_model') || 'llama3.1';
  document.getElementById('tr-llm-key').value = localStorage.getItem('fgo_llm_key') || '';
  onEngineChange();

  updateCatchupUI();
  fillProfileList(data.profiles, '');
  fillOutputLists(data.output_files);
  renderSelected();
  setSearchMode('servants');
  setInterval(pollStatus, 700);
}

init();
</script>
</body>
</html>
"""


def main():
    port = 8765
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]

    SERVER_REF["server"] = server
    url = f"http://127.0.0.1:{port}/"
    print(f"FGO Quote Parser running at {url}  (press Ctrl+C or click Quit in the browser to stop)")
    threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        STATE.cancel_event.set()
        server.server_close()


if __name__ == "__main__":
    main()
