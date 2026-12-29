"""
fgo_quotes_web.py -- Local browser interface for FGO Quote Parser (zero extra installs).

Double-click RUN ME.bat or run:
    python fgo_quotes_web.py
"""

import json
import os
import re
import subprocess
import sys
import threading
import unicodedata
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.chdir(HERE)

import fgo_quotes  # noqa: E402

SETTINGS_FILE = HERE / "gui_settings.json"
OUTPUT_DIR = HERE / "output"
WEB_DIR = HERE / "web"

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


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
    defaults: Dict[str, Any] = {
        "region": "NA",
        "cache_dir": str(HERE / ".fgo_cache"),
        "out_file": "",
        "offline": False,
    }
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k in ("region", "cache_dir", "out_file"):
                if isinstance(data.get(k), str):
                    defaults[k] = data[k]
            if isinstance(data.get("offline"), bool):
                defaults["offline"] = data["offline"]
    except Exception:  # noqa: BLE001
        pass
    if defaults["region"] not in fgo_quotes.REGIONS:
        defaults["region"] = "NA"
    return defaults


def save_settings(
    region: Optional[str] = None,
    cache_dir: Optional[str] = None,
    out_file: Optional[str] = None,
    offline: Optional[bool] = None,
) -> dict:
    cur = load_settings()
    if region is not None and region in fgo_quotes.REGIONS:
        cur["region"] = region
    if cache_dir is not None:
        cur["cache_dir"] = cache_dir
    if out_file is not None:
        cur["out_file"] = out_file
    if offline is not None:
        cur["offline"] = bool(offline)
    try:
        SETTINGS_FILE.write_text(
            json.dumps(cur, indent=2),
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001
        pass
    return cur


def _parse_bool_qs(qs: Dict[str, List[str]], key: str, default: bool = False) -> bool:
    vals = qs.get(key)
    if not vals:
        return default
    raw = (vals[0] or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


_SAFE_FACE_RE = re.compile(r"^[A-Za-z0-9._-]+\.png$", re.IGNORECASE)


def _resolve_face_target(url: str, cache_dir: str, region_hint: str = "") -> Tuple[Optional[Path], Optional[str]]:
    """Strictly validate an Atlas Academy face PNG URL and return its safe local cache Path."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme != "https" or parsed.netloc != "static.atlasacademy.io":
        return None, "Only https://static.atlasacademy.io URLs are permitted."
    if parsed.params or parsed.query or parsed.fragment:
        return None, "Unexpected URL parameters."
    raw_parts = [p for p in parsed.path.split("/") if p]
    if not raw_parts or any(p in (".", "..") or "\\" in p for p in raw_parts):
        return None, "Invalid image path."

    region = raw_parts[0].upper() if raw_parts[0].upper() in fgo_quotes.REGIONS else ""
    if not region:
        hint = (region_hint or "").strip().upper()
        region = hint if hint in fgo_quotes.REGIONS else "NA"

    raw_name = raw_parts[-1]
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).lstrip(".")
    if not safe_name or not _SAFE_FACE_RE.match(safe_name):
        return None, "Only PNG face assets are supported."

    faces_dir = (Path(cache_dir) / region / "Faces").resolve()
    dest = (faces_dir / safe_name).resolve()
    if dest.parent != faces_dir:
        return None, "Unsafe target path."
    return dest, None


def _dir_stats(directory: Path, ext_filter: Optional[str] = None) -> Tuple[int, int]:
    count = 0
    total_bytes = 0
    if not directory.exists() or not directory.is_dir():
        return 0, 0
    for root, _dirs, files in os.walk(directory):
        for fname in files:
            if ext_filter and not fname.lower().endswith(ext_filter):
                continue
            fpath = os.path.join(root, fname)
            try:
                total_bytes += os.path.getsize(fpath)
                count += 1
            except OSError:
                pass
    return count, total_bytes


def _collect_cache_stats(cache_dir: str) -> dict:
    root = Path(cache_dir).resolve()
    regions_out: Dict[str, dict] = {}
    grand_files = 0
    grand_bytes = 0

    for reg in fgo_quotes.REGIONS:
        reg_dir = root / reg
        exp_dir = reg_dir / "Exports"
        scr_dir = reg_dir / "Script"
        face_dir = reg_dir / "Faces"

        exp_count, exp_bytes = _dir_stats(exp_dir)
        scr_count, scr_bytes = _dir_stats(scr_dir, ".txt")
        face_count, face_bytes = _dir_stats(face_dir, ".png")

        war_file = exp_dir / "nice_war.json"
        last_updated = int(war_file.stat().st_mtime) if war_file.exists() else 0
        reg_files = exp_count + scr_count + face_count
        reg_bytes = exp_bytes + scr_bytes + face_bytes
        grand_files += reg_files
        grand_bytes += reg_bytes

        regions_out[reg] = {
            "has_data": reg_files > 0,
            "scripts_count": scr_count,
            "scripts_bytes": scr_bytes,
            "exports_count": exp_count,
            "exports_bytes": exp_bytes,
            "faces_count": face_count,
            "faces_bytes": face_bytes,
            "has_war": war_file.exists(),
            "has_servants": (exp_dir / "basic_servant.json").exists(),
            "has_script_index": (exp_dir / "script_index.json").exists(),
            "has_figure_index": (exp_dir / "figure_index.json").exists(),
            "last_updated": last_updated,
            "total_files": reg_files,
            "total_bytes": reg_bytes,
        }

    tr_dir = root / "translations"
    tr_files: List[dict] = []
    tr_total_bytes = 0
    tr_total_entries = 0
    if tr_dir.exists() and tr_dir.is_dir():
        for p in sorted(tr_dir.glob("*.json")):
            if not p.is_file():
                continue
            try:
                sz = p.stat().st_size
            except OSError:
                sz = 0
            entries = 0
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    entries = len(data)
            except Exception:  # noqa: BLE001
                entries = 0
            tr_files.append({"name": p.name, "bytes": sz, "entries": entries})
            tr_total_bytes += sz
            tr_total_entries += entries

    grand_files += len(tr_files)
    grand_bytes += tr_total_bytes

    return {
        "cache_dir": str(root),
        "exists": root.exists(),
        "regions": regions_out,
        "translations": {
            "file_count": len(tr_files),
            "entry_count": tr_total_entries,
            "total_bytes": tr_total_bytes,
            "files": tr_files,
        },
        "total_files": grand_files,
        "total_bytes": grand_bytes,
    }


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
SERVER_REF: Dict[str, Optional[ThreadingHTTPServer]] = {"server": None}


def _split_list(value: str) -> List[str]:
    return [v for v in (value or "").replace(",", " ").split() if v]


def _split_names(value: str) -> List[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _build_glossary_payload(cache_dir: str, target_lang: str) -> dict:
    spec = fgo_quotes._lang_spec(target_lang)
    lang_key = spec["google"]
    combined = fgo_quotes.get_combined_glossary(cache_dir, target_lang)
    user_all = fgo_quotes.load_user_glossary()
    global_bucket = {unicodedata.normalize("NFKC", k).strip(): k for k in user_all.get("*", {})}
    lang_bucket = {unicodedata.normalize("NFKC", k).strip(): k for k in user_all.get(lang_key, {})}

    entries: List[dict] = []
    counts = {"custom": 0, "servant": 0, "figure": 0}
    for src, info in combined.items():
        origin = str(info.get("source") or "")
        if origin == "custom":
            kind = "custom"
            scope = lang_key if src in lang_bucket else "*"
            raw_key = lang_bucket.get(src) or global_bucket.get(src) or src
        elif origin == "servant":
            kind = "servant"
            scope = ""
            raw_key = src
        else:
            kind = "figure"
            scope = ""
            raw_key = src
        counts[kind] += 1
        entries.append({
            "source": src,
            "raw_key": raw_key,
            "target": str(info.get("target") or ""),
            "origin": origin,
            "kind": kind,
            "scope": scope,
        })

    order = {"custom": 0, "servant": 1, "figure": 2}
    entries.sort(key=lambda e: (order.get(e["kind"], 9), e["source"].casefold()))
    return {
        "target_lang": target_lang,
        "lang_key": lang_key,
        "glossary_file": str(fgo_quotes.GLOSSARY_FILE),
        "counts": counts,
        "total": len(entries),
        "entries": entries,
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_static(self, filename: str, content_type: str) -> None:
        file_path = WEB_DIR / filename
        if not file_path.exists() or not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, f"Missing web asset: {filename}")
            return
        body = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        if parsed.path in STATIC_FILES:
            filename, content_type = STATIC_FILES[parsed.path]
            self._send_static(filename, content_type)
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
                "glossary_file": str(fgo_quotes.GLOSSARY_FILE),
                "status": STATE.snapshot(0),
            })
            return

        if parsed.path == "/api/updates":
            is_offline = _parse_bool_qs(qs, "offline", default=bool(load_settings().get("offline", False)))
            if is_offline:
                self._send_json({"updates": {}, "offline": True})
                return
            cache_dir = (qs.get("cache_dir") or [str(HERE / ".fgo_cache")])[0].strip()
            updates = fgo_quotes.check_atlas_updates(cache_dir)
            self._send_json({"updates": updates})
            return

        if parsed.path == "/api/cache/stats":
            cache_dir = (qs.get("cache_dir") or [str(HERE / ".fgo_cache")])[0].strip() or str(HERE / ".fgo_cache")
            self._send_json(_collect_cache_stats(cache_dir))
            return

        if parsed.path == "/api/face":
            face_url = (qs.get("url") or [""])[0].strip()
            cache_dir = (qs.get("cache_dir") or [str(HERE / ".fgo_cache")])[0].strip() or str(HERE / ".fgo_cache")
            region_hint = (qs.get("region") or [""])[0].strip()
            is_offline = _parse_bool_qs(qs, "offline", default=bool(load_settings().get("offline", False)))
            dest, err = _resolve_face_target(face_url, cache_dir, region_hint)
            if err or dest is None:
                self._send_json({"error": err or "Invalid face URL."}, status=400)
                return
            if dest.exists() and dest.is_file():
                try:
                    img_bytes = dest.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(img_bytes)))
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self.end_headers()
                    self.wfile.write(img_bytes)
                    return
                except OSError:
                    pass
            if is_offline:
                self.send_error(HTTPStatus.NOT_FOUND, "Face thumbnail not cached (offline mode)")
                return
            try:
                resp = fgo_quotes._get_session().get(face_url, timeout=15)
                if resp.status_code != 200 or not resp.content:
                    self.send_error(HTTPStatus.NOT_FOUND, "Face thumbnail unavailable")
                    return
                img_bytes = resp.content
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(f"{dest.name}.{threading.get_ident()}.tmp")
                tmp.write_bytes(img_bytes)
                try:
                    os.replace(tmp, dest)
                except OSError:
                    tmp.unlink(missing_ok=True)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(img_bytes)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(img_bytes)
            except Exception:  # noqa: BLE001
                self.send_error(HTTPStatus.NOT_FOUND, "Could not fetch face thumbnail")
            return

        if parsed.path == "/api/glossary":
            target_lang = (qs.get("target_lang") or ["en"])[0].strip() or "en"
            cache_dir = (qs.get("cache_dir") or [str(HERE / ".fgo_cache")])[0].strip()
            self._send_json(_build_glossary_payload(cache_dir, target_lang))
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
                    row = {"id": sid_s, "name": f"Servant {sid_s}", "className": "?", "name_en": "", "face": "", "rarity": 0, "jp_only": False}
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

        if parsed.path == "/api/settings":
            updated = save_settings(
                region=body.get("region") if isinstance(body.get("region"), str) else None,
                cache_dir=body.get("cache_dir") if isinstance(body.get("cache_dir"), str) else None,
                out_file=body.get("out_file") if isinstance(body.get("out_file"), str) else None,
                offline=bool(body["offline"]) if "offline" in body else None,
            )
            self._send_json({"settings": updated})
            return

        if parsed.path == "/api/cache/clear-translations":
            cache_dir = (body.get("cache_dir") or str(HERE / ".fgo_cache")).strip() or str(HERE / ".fgo_cache")
            tr_dir = (Path(cache_dir).resolve() / "translations").resolve()
            removed_files = 0
            removed_bytes = 0
            if tr_dir.exists() and tr_dir.is_dir():
                for p in list(tr_dir.glob("*.json")):
                    if not p.is_file() or p.resolve().parent != tr_dir:
                        continue
                    try:
                        sz = p.stat().st_size
                        p.unlink(missing_ok=True)
                        removed_files += 1
                        removed_bytes += sz
                    except OSError:
                        pass
            STATE.append_log(
                f"[cache] Cleared translation cache ({removed_files} file(s), {removed_bytes / 1024:.1f} KB)."
            )
            self._send_json({
                "cleared_files": removed_files,
                "cleared_bytes": removed_bytes,
                "stats": _collect_cache_stats(cache_dir),
            })
            return

        if parsed.path == "/api/search/servants":
            q = (body.get("query") or "").strip()
            region = body.get("region") or "NA"
            cache_dir = body.get("cache_dir") or str(HERE / ".fgo_cache")
            offline = bool(body.get("offline", False))
            refresh = False if offline else bool(body.get("refresh", False))
            include_jp = bool(body.get("include_jp", False))
            if not q:
                self._send_json({"rows": [], "message": "Enter a servant name, class, or ID."})
                return
            try:
                rows = fgo_quotes.find_servant_records(
                    region, q, cache_dir, refresh, include_jp=include_jp,
                    log_fn=STATE.append_log, offline=offline,
                )
                jp_cnt = sum(1 for r in rows if r.get("jp_only"))
                extra = f" (including {jp_cnt} JP-only)" if jp_cnt else ""
                off_note = " [offline]" if offline else ""
                self._send_json({"rows": rows, "message": f"Found {len(rows)} servant(s) in {region}{extra}{off_note}."})
            except Exception as err:  # noqa: BLE001
                self._send_json({"error": str(err)}, status=500)
            return

        if parsed.path == "/api/search/figures":
            q = (body.get("query") or "").strip()
            region = body.get("region") or "NA"
            cache_dir = body.get("cache_dir") or str(HERE / ".fgo_cache")
            offline = bool(body.get("offline", False))
            rows, msg = fgo_quotes.search_figure_records(region, q, cache_dir, offline=offline)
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

            offline = bool(body.get("offline", False))
            config = fgo_quotes.ExtractionConfig(
                region=region,
                cache_dir=cache_dir,
                refresh_metadata=False if offline else bool(body.get("refresh", False)),
                offline=offline,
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
                group_by_chapter=bool(body.get("group_by_chapter", False)),
                deduplicate=bool(body.get("deduplicate", False)),
                include_jp_catchup=bool(body.get("include_jp_catchup", False)),
                translate_engine=body.get("translate_engine") or "google",
                translate_api_key=body.get("translate_api_key") or "",
                translate_llm_url=body.get("translate_llm_url") or "http://localhost:11434/v1",
                translate_llm_model=body.get("translate_llm_model") or "llama3.1",
                translate_bilingual=bool(body.get("translate_bilingual", False)),
                out=out,
                include_source=bool(body.get("include_source", False)),
                include_chara_id=bool(body.get("include_chara_id", False)),
            )

            save_settings(region, cache_dir, out, offline)
            STATE.reset_for("extraction")
            STATE.last_out = out
            catchup_txt = " + JP catch-up" if (config.include_jp_catchup and region != "JP") else ""
            off_txt = " [offline]" if offline else ""
            STATE.append_log(f"[app] Starting {region}{catchup_txt}{off_txt} extraction -> {out}")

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

        if parsed.path == "/api/batch":
            if STATE.running:
                self._send_json({"error": "A job is already running."}, status=409)
                return
            raw_profiles = [str(p).strip() for p in (body.get("profiles") or []) if str(p).strip()]
            valid_profiles = [p for p in raw_profiles if fgo_quotes.profile_path(p).exists()]
            if not valid_profiles:
                self._send_json({"error": "Select at least one saved profile for Batch Run."}, status=400)
                return
            region = body.get("region") or "NA"
            cache_dir = body.get("cache_dir") or str(HERE / ".fgo_cache")
            offline = bool(body.get("offline", False))
            refresh = False if offline else bool(body.get("refresh", False))
            tr_engine = body.get("translate_engine") or "google"
            tr_api_key = body.get("translate_api_key") or ""
            tr_llm_url = body.get("translate_llm_url") or "http://localhost:11434/v1"
            tr_llm_model = body.get("translate_llm_model") or "llama3.1"
            tr_bilingual = bool(body.get("translate_bilingual", False))

            save_settings(region=region, cache_dir=cache_dir, offline=offline)
            STATE.reset_for("batch")
            off_txt = " [offline]" if offline else ""
            STATE.append_log(f"[batch] Starting {len(valid_profiles)} profile(s) in {region}{off_txt}: {', '.join(valid_profiles)}")

            def work():
                ok_count = 0
                total_p = len(valid_profiles)
                try:
                    for idx, prof_name in enumerate(valid_profiles, 1):
                        if STATE.cancel_event.is_set():
                            raise fgo_quotes.CancelledError("Batch cancelled by user.")
                        prof = fgo_quotes.load_profile(prof_name, log_fn=STATE.append_log)
                        if "voice_myroom" in prof or "voice_battle" in prof:
                            v_myroom = bool(prof.get("voice_myroom", False))
                            v_battle = bool(prof.get("voice_battle", False))
                        else:
                            v_legacy = bool(prof.get("voice_lines", True))
                            v_myroom = v_legacy
                            v_battle = v_legacy
                        out_p = str(OUTPUT_DIR / f"{prof_name}_{region}.txt")
                        cfg = fgo_quotes.ExtractionConfig(
                            region=region,
                            cache_dir=cache_dir,
                            refresh_metadata=bool(refresh and idx == 1),
                            offline=offline,
                            profile=prof_name,
                            save_profile=False,
                            servant_ids=[str(x) for x in (prof.get("servant_ids") or [])],
                            chara_ids=[str(x) for x in (prof.get("chara_ids") or [])],
                            exclude_chara_ids=[str(x) for x in (prof.get("exclude_chara_ids") or [])],
                            exclude_names=list(prof.get("exclude_names") or []),
                            aliases=list(prof.get("aliases") or []),
                            story_figures=prof.get("story_figures") or "auto",
                            voice_myroom=v_myroom,
                            voice_battle=v_battle,
                            voice_form=str(prof.get("voice_form") or ""),
                            include_offscreen=bool(prof.get("include_offscreen", True)),
                            promote_same_script=bool(prof.get("promote_same_script", False)),
                            group_by_chapter=bool(prof.get("group_by_chapter", False)),
                            deduplicate=bool(prof.get("deduplicate", False)),
                            include_jp_catchup=bool(prof.get("include_jp_catchup", False)),
                            translate_engine=tr_engine,
                            translate_api_key=tr_api_key,
                            translate_llm_url=tr_llm_url,
                            translate_llm_model=tr_llm_model,
                            translate_bilingual=tr_bilingual,
                            out=out_p,
                            include_source=bool(prof.get("include_source", False)),
                            include_chara_id=bool(prof.get("include_chara_id", False)),
                        )
                        STATE.append_log(f"[batch {idx}/{total_p}] Running '{prof_name}' -> {out_p}")
                        try:
                            fgo_quotes.run_extraction(
                                cfg,
                                on_log=STATE.append_log,
                                on_progress=lambda c, t, st, p=prof_name, i=idx: STATE.set_progress(c, t, f"Batch {i}/{total_p} ({p}) {st}"),
                                cancel_event=STATE.cancel_event,
                            )
                            STATE.last_out = out_p
                            ok_count += 1
                        except fgo_quotes.CancelledError:
                            raise
                        except Exception as per_err:  # noqa: BLE001
                            STATE.append_log(f"[batch error] '{prof_name}': {type(per_err).__name__}: {per_err}")
                    STATE.finish(f"Finished batch ({ok_count}/{total_p} succeeded).")
                except fgo_quotes.CancelledError:
                    STATE.append_log(f"[batch] Cancelled after {ok_count}/{total_p} profile(s).")
                    STATE.finish("Cancelled.")
                except Exception as err:  # noqa: BLE001
                    STATE.append_log(f"[error] {type(err).__name__}: {err}")
                    STATE.finish(f"Error: {err}")

            threading.Thread(target=work, daemon=True).start()
            self._send_json({"started": True, "profiles": valid_profiles})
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
            offline = bool(body.get("offline", False))
            lang_tag = fgo_quotes.slugify(target_lang)
            out_path: str = (
                (body.get("output_path") or "").strip()
                or fgo_quotes.sibling_file(input_path, f"_{lang_tag}")
                or f"{input_path}_{lang_tag}.txt"
            )

            STATE.reset_for("translation")
            off_txt = " [offline]" if offline else ""
            STATE.append_log(f"[translate] Starting {engine} translation ({target_lang}){off_txt} of {Path(input_path).name} -> {Path(out_path).name}")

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
                        offline=offline,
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

        if parsed.path == "/api/glossary/set":
            src = unicodedata.normalize("NFKC", str(body.get("source") or "")).strip()
            dst = str(body.get("target") or "").strip()
            target_lang = (body.get("target_lang") or "en").strip() or "en"
            scope = (body.get("scope") or "lang").strip()
            cache_dir = body.get("cache_dir") or str(HERE / ".fgo_cache")
            if not src or not dst:
                self._send_json({"error": "Enter both a source term and a preferred translation."}, status=400)
                return
            lang_key = fgo_quotes._lang_spec(target_lang)["google"]
            bucket_key = "*" if scope == "*" else lang_key
            user_all = fgo_quotes.load_user_glossary()
            user_all.setdefault(bucket_key, {})[src] = dst
            fgo_quotes.save_user_glossary(user_all)
            STATE.append_log(f"[glossary] Saved custom override ({bucket_key}): {src} -> {dst}")
            self._send_json(_build_glossary_payload(cache_dir, target_lang))
            return

        if parsed.path == "/api/glossary/delete":
            src = unicodedata.normalize("NFKC", str(body.get("source") or "")).strip()
            raw_key = str(body.get("raw_key") or src).strip()
            scope = str(body.get("scope") or "").strip()
            target_lang = (body.get("target_lang") or "en").strip() or "en"
            cache_dir = body.get("cache_dir") or str(HERE / ".fgo_cache")
            lang_key = fgo_quotes._lang_spec(target_lang)["google"]
            user_all = fgo_quotes.load_user_glossary()
            buckets = [scope] if scope else [lang_key, "*"]
            removed = False
            for bkey in buckets:
                bucket = user_all.get(bkey)
                if not isinstance(bucket, dict):
                    continue
                for k in list(bucket.keys()):
                    if k == raw_key or unicodedata.normalize("NFKC", k).strip() == src:
                        del bucket[k]
                        removed = True
                if not bucket:
                    user_all.pop(bkey, None)
            if removed:
                fgo_quotes.save_user_glossary(user_all)
                STATE.append_log(f"[glossary] Removed custom override: {src}")
            self._send_json(_build_glossary_payload(cache_dir, target_lang))
            return

        if parsed.path == "/api/cancel":
            STATE.cancel_event.set()
            STATE.append_log("[app] Cancellation requested...")
            self._send_json({"cancelling": True})
            return

        if parsed.path == "/api/open":
            path = (body.get("path") or "").strip()
            if path:
                try:
                    resolved = Path(path).resolve()
                    if resolved == fgo_quotes.GLOSSARY_FILE.resolve() and not resolved.exists():
                        resolved.write_text("{}\n", encoding="utf-8")
                        STATE.append_log(f"[glossary] Created empty glossary file: {resolved}")
                except OSError:
                    pass
            ok = open_path(path)
            if not ok:
                self._send_json({"error": f"Path does not exist yet: {path}"}, status=404)
            else:
                self._send_json({"opened": path})
            return

        if parsed.path == "/api/shutdown":
            STATE.cancel_event.set()
            self._send_json({"bye": True})
            srv = SERVER_REF.get("server")
            if srv is not None:
                threading.Thread(target=srv.shutdown, daemon=True).start()
            return

        self.send_error(HTTPStatus.NOT_FOUND)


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
