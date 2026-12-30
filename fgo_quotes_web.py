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
import tempfile
import threading
import time
import traceback
import unicodedata
import webbrowser
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.chdir(HERE)

def _log_startup_error():
    with (HERE / "server_error.log").open("a", encoding="utf-8") as handle:
        traceback.print_exc(file=handle)


try:
    import fgo_quotes  # noqa: E402
    import quote_archive
    import research_export
except BaseException:
    if __name__ == "__main__":
        _log_startup_error()
    raise

SETTINGS_FILE = HERE / "gui_settings.json"
OUTPUT_DIR = HERE / "output"
WEB_DIR = HERE / "web"

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/reader_extras.js": ("reader_extras.js", "application/javascript; charset=utf-8"),
    "/pass2_extras.js": ("pass2_extras.js", "application/javascript; charset=utf-8"),
    "/research_extras.js": ("research_extras.js", "application/javascript; charset=utf-8"),
}

_SETTINGS_LOCK = threading.Lock()
_GLOSSARY_EDIT_LOCK = threading.Lock()
MAX_JSON_BODY = 2 * 1024 * 1024
_TRANSLATION_COUNT_CACHE: Dict[str, Tuple[int, int, int]] = {}


def _resolve_path(value: str) -> Optional[Path]:
    try:
        return Path(value).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _is_within(path: Path, root: Path) -> bool:
    try:
        p = os.path.normcase(os.path.abspath(str(path)))
        r = os.path.normcase(os.path.abspath(str(root)))
        return os.path.commonpath([p, r]) == r
    except (OSError, ValueError):
        return False


def _path_is_allowed(target: Path) -> bool:
    if target == fgo_quotes.GLOSSARY_FILE.resolve():
        return True
    return any(
        _is_within(target, root)
        for root in (OUTPUT_DIR.resolve(), fgo_quotes.PROFILES_DIR.resolve())
    )


def _profile_file(name: str) -> Optional[Path]:
    if not fgo_quotes.is_valid_profile_name(name):
        return None
    try:
        path = fgo_quotes.profile_path(name)
    except ValueError:
        return None
    if path.parent != fgo_quotes.PROFILES_DIR.resolve():
        return None
    return path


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
    with _SETTINGS_LOCK:
        cur = load_settings()
        if region is not None and region in fgo_quotes.REGIONS:
            cur["region"] = region
        if cache_dir is not None:
            cur["cache_dir"] = cache_dir
        if out_file is not None:
            cur["out_file"] = out_file
        if offline is not None:
            cur["offline"] = bool(offline)
        fgo_quotes._atomic_write_json(SETTINGS_FILE, cur, indent=2)
    return cur


def _configured_cache_dir() -> str:
    raw = str(load_settings().get("cache_dir") or (HERE / ".fgo_cache")).strip()
    resolved = _resolve_path(raw) if raw else None
    return str(resolved or (HERE / ".fgo_cache").resolve())


def _effective_offline(request_flag: bool = False) -> bool:
    return bool(load_settings().get("offline", False)) or bool(request_flag)


_LOCAL_JSON_CACHE: Dict[str, Tuple[Tuple[int, int], Any]] = {}
_LOCAL_JSON_LOCK = threading.Lock()


def _load_local_json(path: Path) -> Any:
    """Read a cached JSON file without ever touching the network."""
    if not path.exists() or not path.is_file():
        return None
    try:
        stat = path.stat()
    except OSError:
        return None
    key = str(path.resolve())
    sig = (stat.st_mtime_ns, stat.st_size)
    cacheable = stat.st_size <= 8 * 1024 * 1024
    if cacheable:
        with _LOCAL_JSON_LOCK:
            cached = _LOCAL_JSON_CACHE.get(key)
            if cached and cached[0] == sig:
                return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if cacheable:
        with _LOCAL_JSON_LOCK:
            _LOCAL_JSON_CACHE[key] = (sig, data)
    return data


def _norm_name(value: str) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()


_INTERNAL_FIGURE_MARKERS = (
    "演出用", "拡大", "シルエット", "ダミー", "エフェクト",
    "_effects", "_closeup", "_enlarged", "(silhouette",
)


def _is_noise_figure_name(value: str) -> bool:
    key = unicodedata.normalize("NFKC", str(value or "")).strip().casefold()
    if not key or fgo_quotes.is_masked_name(key) or key in fgo_quotes.GENERIC_NAMES:
        return True
    return any(marker in key for marker in _INTERNAL_FIGURE_MARKERS)


def _servant_rows(cache_dir: str, region: str) -> List[dict]:
    exports = Path(cache_dir) / region / "Exports"
    basic = _load_local_json(exports / "basic_servant.json")
    if not isinstance(basic, list):
        return []
    english = _load_local_json(exports / "basic_servant_lang_en.json")
    english_names = {
        item.get("id"): item.get("name", "")
        for item in (english if isinstance(english, list) else [])
        if isinstance(item, dict)
    }
    rows: List[dict] = []
    for record in basic:
        if not isinstance(record, dict) or "id" not in record:
            continue
        sid = str(record.get("id"))
        rows.append({
            "id": sid,
            "name": str(record.get("name", "") or ""),
            "name_en": str(record.get("_name_en") or english_names.get(record.get("id"), "") or ""),
            "face": str(record.get("face", "") or ""),
            "className": str(record.get("className", "") or ""),
            "rarity": int(record.get("rarity") or 0),
        })
    return rows


def _as_id_list(value: Any, limit: int = 200) -> List[str]:
    if isinstance(value, str):
        items = re.split(r"[\s,]+", value)
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        items = []
    out: List[str] = []
    for item in items:
        text = str(item).strip()
        if text.isdigit() and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _as_name_list(value: Any, limit: int = 200) -> List[str]:
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        items = []
    out: List[str] = []
    for item in items:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _build_preflight(
    cache_dir: str,
    region: str,
    servant_ids: List[str],
    chara_ids: List[str],
    exclude_chara_ids: List[str],
    exclude_names: List[str],
    aliases: List[str],
    story_figures: str,
) -> dict:
    exports = Path(cache_dir) / region / "Exports"
    script_index = _load_local_json(exports / "script_index.json")
    figure_index = _load_local_json(exports / "figure_index.json")
    nice_servants = _load_local_json(exports / "nice_servant.json")
    script_index = script_index if isinstance(script_index, dict) else {}
    figure_index = figure_index if isinstance(figure_index, dict) else {}
    warnings: List[str] = []

    selected_ids = {str(x) for x in servant_ids}
    forced_ids = set(chara_ids)
    excluded_ids = set(exclude_chara_ids)
    selected_aliases: set = set()
    allowed = {}
    dropped = {}
    variant_tags = set()
    records = nice_servants if isinstance(nice_servants, list) else []
    nice_by_id = {str(r["id"]): r for r in records if isinstance(r, dict) and "id" in r}
    if not nice_by_id:
        warnings.append("Missing nice_servant.json; figure ownership checks are limited.")
    figure_owners = fgo_quotes.build_servant_figure_ownership(records)
    for sid in servant_ids:
        record = _load_local_json(exports / f"servant_{sid}.json") or nice_by_id.get(sid)
        if not isinstance(record, dict):
            warnings.append(f"Missing cached {region} servant record for {sid}.")
            continue
        variant_tags.update(fgo_quotes._variant_tags(record.get("name", "")))
        variant_tags.update(fgo_quotes._variant_tags(record.get("className", "")))
        for fid, origin in fgo_quotes.servant_figure_ids(record).items():
            if story_figures == "none" and fgo_quotes.is_story_origin(origin):
                dropped[fid] = origin
            else:
                allowed.setdefault(fid, origin)
        selected_aliases.update(fgo_quotes.normalize_name(n, False) for n in fgo_quotes.servant_names(record))

    fgo_quotes.apply_figure_overrides(allowed, dropped, forced_ids, excluded_ids)
    excluded_names_norm = {fgo_quotes.normalize_name(n, False) for n in exclude_names}
    user_aliases = {fgo_quotes.normalize_name(n, False) for n in aliases}
    # Use the same binding counts as extraction (figure_index can be truncated).
    name_to_ids = defaultdict(Counter)
    id_to_names = defaultdict(Counter)
    scripts = []
    for entry in script_index.values():
        if not isinstance(entry, dict):
            continue
        ids = set()
        for pair in entry.get("c") or []:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            cid, name = str(pair[0]), str(pair[1] or "")
            ids.add(cid)
            name_to_ids[fgo_quotes.normalize_name(name, False)][cid] += 1
            id_to_names[cid][name] += 1
        scripts.append((ids, entry.get("s") or []))

    figure_mode = bool(selected_ids or forced_ids)
    if figure_mode:
        effective_aliases, _, ambiguous_aliases = fgo_quotes.resolve_identity(
            allowed, excluded_ids, dropped, figure_owners, selected_ids, forced_ids,
            id_to_names, name_to_ids, user_aliases, selected_aliases, excluded_names_norm,
            variant_tags, story_figures,
        )
    else:
        effective_aliases = user_aliases - excluded_names_norm
        ambiguous_aliases = {}
    allowed_ids = set(allowed)
    relevant_ids = allowed_ids | excluded_ids
    relevant_names = effective_aliases | excluded_names_norm
    candidate_scripts = sum(
        1 for ids, speakers in scripts
        if not figure_mode or ids & relevant_ids or any(sp.casefold() in relevant_names for sp in speakers if sp)
    )
    ambiguous = [
        {"alias": name, "figure_ids": sorted(name_to_ids[name]),
         "selected": sorted(set(name_to_ids[name]) & allowed_ids)}
        for name in sorted(ambiguous_aliases)
    ]
    ambiguous.sort(key=lambda row: (-len(row["figure_ids"]), row["alias"]))

    seen_fids = set(id_to_names)
    conflicts = []
    for fid, owners in figure_owners.items():
        if fid in allowed_ids or fid not in seen_fids or (owners & selected_ids):
            continue
        names = []
        for pair in figure_index.get(fid, []) or []:
            if isinstance(pair, (list, tuple)) and pair:
                names.append(str(pair[0]))
        matched = []
        for name in names:
            if _is_noise_figure_name(name):
                continue
            key = fgo_quotes.normalize_name(name, False)
            if not key:
                continue
            if any(fgo_quotes.names_compatible(key, alias) for alias in effective_aliases):
                matched.append(name)
        if matched:
            conflicts.append({
                "figure_id": fid,
                "owners": sorted(owners),
                "names": matched[:4],
            })
    conflicts.sort(key=lambda row: row["figure_id"])

    jp_only = []
    if region != "JP":
        region_rows = _servant_rows(cache_dir, region)
        jp_rows = _servant_rows(cache_dir, "JP")
        region_ids = {row["id"] for row in region_rows}
        jp_by_id = {row["id"]: row for row in jp_rows}
        for sid in sorted(selected_ids):
            if region_rows and sid not in region_ids and sid in jp_by_id:
                jp_only.append({"id": sid, "name": jp_by_id[sid]["name"]})
        if not region_rows:
            warnings.append(f"No cached basic_servant.json for {region}.")
        if not jp_rows:
            warnings.append("No cached JP basic_servant.json for JP-only check.")

    if not script_index:
        warnings.append(f"No cached script_index.json for {region}.")
    if not figure_index:
        warnings.append(f"No cached figure_index.json for {region}.")

    return {
        "region": region,
        "candidate_scripts": candidate_scripts,
        "indexed_scripts": len(script_index),
        "allowed_figure_ids": sorted(allowed_ids),
        "ambiguous_aliases": ambiguous[:40],
        "variant_conflicts": conflicts[:40],
        "jp_only_servants": jp_only,
        "warnings": warnings,
        "incomplete": bool(warnings),
    }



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


_VOICE_TYPES = {'.mp3': 'audio/mpeg', '.ogg': 'audio/ogg', '.wav': 'audio/wav'}
_VOICE_LOCK = threading.Lock()
_VOICE_GENERATION = 0
_VOICE_LIMIT = 32 * 1024 * 1024


def _voice_dir(root: Path, region: str) -> Path:
    folder = root / region / 'Voices'
    if folder.resolve() != folder or folder.is_symlink() or folder.parent.is_symlink():
        raise ValueError('Unsafe voice cache directory.')
    return folder


def _resolve_voice_target(url: str, cache_dir: str) -> Path:
    # Match the original string: URL parsers can silently strip control characters,
    # empty query delimiters and fragments. Never put remote filenames on disk.
    match = re.fullmatch(r'https://static\.atlasacademy\.io/([A-Z]{2})/Audio/'
                         r'(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?i:mp3|wav|ogg)', url)
    if not match or match[1] not in fgo_quotes.REGIONS or '..' in url:
        raise ValueError('Expected an official Atlas voice audio URL.')
    folder = _voice_dir(Path(cache_dir).resolve(), match[1])
    name = quote_archive.fingerprint(url.encode('ascii')) + Path(url).suffix.lower()
    path = folder / name
    if path.is_symlink() or path.resolve() != path:
        raise ValueError('Unsafe voice cache file.')
    return path


def _voice_files(root, region):
    try:
        folder = _voice_dir(root, region)
        for path in folder.glob('*'):
            try:
                if (path.suffix.lower() in _VOICE_TYPES and not path.is_symlink()
                        and path.is_file() and path.resolve() == path):
                    yield path, path.stat().st_size
            except (OSError, RuntimeError):
                continue
    except (ValueError, RuntimeError, OSError):
        return


def _clear_voice_cache(cache_dir):
    global _VOICE_GENERATION
    count = size = 0
    root = Path(cache_dir).resolve()
    with _VOICE_LOCK:
        # A download already in progress must not repopulate a cleared cache.
        _VOICE_GENERATION += 1
        for region in fgo_quotes.REGIONS:
            for path, length in list(_voice_files(root, region)):
                try:
                    path.unlink()
                except OSError:
                    continue
                count += 1
                size += length
    return count, size


def _fetch_voice(url, dest, cancel=None):
    generation = _VOICE_GENERATION
    if _effective_offline() or (cancel and cancel.is_set()):
        return False
    with fgo_quotes._get_session().get(url, timeout=15, allow_redirects=False, stream=True) as response:
        if response.status_code != 200 or response.is_redirect:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile(dir=dest.parent, suffix='.tmp', delete=False)
        try:
            with tmp:
                for chunk in response.iter_content(65536):
                    if cancel and cancel.is_set():
                        return False
                    if tmp.tell() + len(chunk) > _VOICE_LIMIT:
                        return False
                    tmp.write(chunk)
                if not tmp.tell():
                    return False
            with _VOICE_LOCK:
                if generation != _VOICE_GENERATION or dest.resolve() != dest or (cancel and cancel.is_set()):
                    return False
                os.replace(tmp.name, dest)
            return True
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _voice_range(header, size):
    """Single inclusive byte interval, or None for an unsatisfiable range."""
    match = re.fullmatch(r'bytes=([0-9]{0,20})-([0-9]{0,20})', header.strip(), re.I)
    if not match or not any(match.groups()):
        return None
    left, right = match.groups()
    start = int(left) if left else max(0, size - int(right))
    end = min(size - 1, int(right)) if left and right else size - 1
    return (start, end) if start <= end else None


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
        voice_count = voice_bytes = 0
        for _, length in _voice_files(root, reg):
            voice_count += 1
            voice_bytes += length

        war_file = exp_dir / "nice_war.json"
        last_updated = int(war_file.stat().st_mtime) if war_file.exists() else 0
        reg_files = exp_count + scr_count + face_count + voice_count
        reg_bytes = exp_bytes + scr_bytes + face_bytes + voice_bytes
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
            "voices_count": voice_count,
            "voices_bytes": voice_bytes,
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
    active_cache_keys = set()
    if tr_dir.exists() and tr_dir.is_dir():
        for p in sorted(tr_dir.glob("*.json")):
            if not p.is_file():
                continue
            try:
                stat = p.stat()
                sz = stat.st_size
                sig = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                sz = 0
                sig = None
            cache_key = str(p.resolve())
            active_cache_keys.add(cache_key)
            entries = 0
            if sig is not None:
                cached = _TRANSLATION_COUNT_CACHE.get(cache_key)
                if cached and cached[0] == sig[0] and cached[1] == sig[1]:
                    entries = cached[2]
                else:
                    try:
                        data = json.loads(p.read_text(encoding="utf-8"))
                        if isinstance(data, dict):
                            entries = len(data)
                    except Exception:  # noqa: BLE001
                        entries = 0
                    _TRANSLATION_COUNT_CACHE[cache_key] = (sig[0], sig[1], entries)
            tr_files.append({"name": p.name, "bytes": sz, "entries": entries})
            tr_total_bytes += sz
            tr_total_entries += entries
    for cache_key in list(_TRANSLATION_COUNT_CACHE):
        if cache_key not in active_cache_keys:
            _TRANSLATION_COUNT_CACHE.pop(cache_key, None)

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


@lru_cache(maxsize=12)
def _context_script(path: Path, mtime_ns: int, size: int):
    """The stat signature invalidates entries on script refresh."""
    boundaries = {}
    dialogue = fgo_quotes.parse_script(path.read_text(encoding="utf-8"), boundaries=boundaries)
    return dialogue, boundaries


def _script_context(body: dict) -> dict:
    region, sid = body.get("region"), body.get("script_id")
    index, window = body.get("dialogue_index"), body.get("window", 6)
    if region not in fgo_quotes.REGIONS:
        raise ValueError("Invalid region.")
    if not isinstance(sid, str) or len(sid) > 251 or not re.fullmatch(r"[A-Za-z0-9_]+", sid):
        raise ValueError("Invalid script ID.")
    if type(index) is not int or index < 0 or type(window) is not int or window < 0:
        raise ValueError("Expected a non-negative dialogue index and window.")
    window = min(window, 25)
    root = Path(_configured_cache_dir()).resolve()
    scripts = root / region / "Script"
    # Atlas uses two- and four-character prefix directories. Never search
    # arbitrary cache subtrees or pass a missing file through a downloader.
    for folder in (scripts / sid[:2] / sid[:4], scripts / sid[:2], scripts):
        candidate = folder / f"{sid}.txt"
        path = candidate.resolve()
        if not _is_within(path, root) or not _is_within(path, scripts) or path != candidate:
            raise PermissionError("Unsafe cache path.")
        if path.is_file():
            stat = path.stat()
            dialogue, markers = _context_script(path, stat.st_mtime_ns, stat.st_size)
            break
    else:
        raise FileNotFoundError("Script not cached.")
    if index >= len(dialogue):
        raise ValueError("Dialogue index not found in cached script.")
    start, stop = max(0, index - window), min(len(dialogue), index + window + 1)
    entries = []
    for row in dialogue[start:stop]:
        entries.extend(markers.get(row.index, ()))
        entries.append({"kind": "dialogue", "dialogue_index": row.index, "speaker": row.speaker,
                        "text": row.text, "active": row.index == index})
    entries.extend(markers.get(stop, ()))
    return {"region": region, "script_id": sid, "dialogue_index": index, "window": window, "entries": entries}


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
        self.log_total = 0
        self.job_id = 0
        self.saved_profile = ""
        self.progress = {"current": 0, "total": 0, "stage": "Ready."}
        self.last_out = ""
        self.last_translated = ""
        self.cancel_event = threading.Event()

    def try_start(self, job_type: str) -> Optional[threading.Event]:
        with self.lock:
            if self.running:
                return None
            cancel_event = threading.Event()
            self.cancel_event = cancel_event
            self.running = True
            self.job_id += 1
            self.saved_profile = ""
            self.job_type = job_type
            self.progress = {"current": 0, "total": 0, "stage": f"Starting {job_type}..."}
            return cancel_event

    def set_last_out(self, path: str):
        with self.lock:
            self.last_out = path

    def set_last_translated(self, path: str):
        with self.lock:
            self.last_translated = path

    def append_log(self, msg: str):
        with self.lock:
            self.log_total += 1
            self.logs.append(msg)
            if len(self.logs) > 2000:
                self.logs = self.logs[-1500:]

    def set_progress(self, current: int, total: int, stage: str):
        with self.lock:
            self.progress = {"current": current, "total": total, "stage": stage}

    def finish(self, stage: str, saved_profile: str = ""):
        with self.lock:
            self.running = False
            self.saved_profile = saved_profile
            self.progress["stage"] = stage

    def snapshot(self, since: int = 0) -> dict:
        with self.lock:
            since = max(0, int(since or 0))
            first = self.log_total - len(self.logs)
            log_reset = since < first or since > self.log_total
            logs = self.logs[:] if log_reset else self.logs[since - first:]
            return {
                "running": self.running,
                "job_type": self.job_type,
                "progress": dict(self.progress),
                "logs": logs,
                "log_total": self.log_total,
                "job_id": self.job_id,
                "saved_profile": self.saved_profile,
                "log_reset": log_reset,
                "last_out": self.last_out,
                "last_translated": self.last_translated,
            }


STATE = JobState()


def _research_source(body):
    raw = body.get('path')
    if not isinstance(raw, str) or not raw or Path(raw).suffix.lower() != '.txt':
        raise ValueError('Choose a TXT file with a verified archive.')
    path = Path(raw)
    root = OUTPUT_DIR.resolve()
    if ('..' in path.parts or ':' in path.name or not _is_within(path, root)):
        raise PermissionError
    target = _resolve_path(raw)
    if not target or path.is_symlink() or target.suffix.lower() != '.txt':
        raise PermissionError
    sidecar = quote_archive.companion(target)
    for file in (target, sidecar.resolve()):
        if not _path_is_allowed(file) or not _is_within(file, root):
            raise PermissionError
    data = quote_archive.verified(target) if target.is_file() else None
    if not data or body.get('txt_sha256', data['manifest']['txt_sha256']) != data['manifest']['txt_sha256']:
        raise ValueError('Missing or outdated archive. Reopen the TXT or re-extract it.')
    return target, data


def _cache_voices(records, cancel):
    counts = Counter()
    stage = 'Failed'
    try:
        cache_dir = _configured_cache_dir()
        targets = {}
        for record in records:
            if cancel.is_set():
                break
            urls = record.get('audio_assets')
            if not isinstance(urls, list):
                continue
            for url in urls:
                if not isinstance(url, str) or url in targets:
                    continue
                try:
                    targets[url] = _resolve_voice_target(url, cache_dir)
                except (OSError, ValueError, RuntimeError):
                    continue
        total = len(targets)
        STATE.set_progress(0, total, 'Caching voices')
        queue = iter(targets.items())
        lock = threading.Lock()

        def worker():
            while not cancel.is_set():
                with lock:
                    item = next(queue, None)
                if item is None:
                    return
                url, dest = item
                if _effective_offline():
                    cancel.set()
                    return
                try:
                    if dest.is_file() and dest.stat().st_size > 0:
                        result = 'skipped'
                    elif _fetch_voice(url, dest, cancel):
                        result = 'cached'
                    elif cancel.is_set():
                        return
                    else:
                        result = 'failed'
                except (OSError, ValueError, RuntimeError):
                    result = 'failed'
                with lock:
                    counts[result] += 1
                    STATE.set_progress(sum(counts.values()), total, 'Caching voices')

        # Only two live workers; no backlog of futures to drain on Cancel.
        with ThreadPoolExecutor(max_workers=2) as pool:
            workers = [pool.submit(worker) for _ in range(2)]
            for task in workers:
                task.result()
        stage = 'Cancelled' if cancel.is_set() else 'Finished'
    finally:
        summary = (f"{stage} voice cache: {counts['cached']} cached, "
                   f"{counts['skipped']} skipped, {counts['failed']} failed")
        STATE.append_log('[voices] ' + summary)
        STATE.finish(summary)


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


class BrowserTabs:
    """Count open browser connections per server, not per machine or process name."""

    def __init__(self, server, grace=8):
        self.server = server
        self.grace = grace
        self.lock = threading.Lock()
        self.count = 0
        self.timer = None
        self.stopped = threading.Event()

    def connect(self):
        with self.lock:
            self.count += 1
            if self.timer:
                self.timer.cancel()
                self.timer = None

    def disconnect(self):
        with self.lock:
            self.count -= 1
            if not self.count and not self.stopped.is_set():
                self._schedule_check()

    def _schedule_check(self):
        self.timer = threading.Timer(self.grace, self._stop_if_idle)
        self.timer.daemon = True
        self.timer.start()

    def _stop_if_idle(self):
        with self.lock:
            if self.count or self.stopped.is_set() or self.timer is not threading.current_thread():
                return
            # Let an already-running extraction or translation finish on tab close.
            if STATE.running:
                self._schedule_check()
                return
            self.stopped.set()
        self.server.shutdown()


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

    def _validate_local_request(self) -> bool:
        port = self.server.server_address[1]
        allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in allowed_hosts:
            self._send_json({"error": "Forbidden: invalid Host header."}, status=403)
            return False
        origin = (self.headers.get("Origin") or "").strip().rstrip("/").lower()
        if origin:
            allowed_origins = {f"http://{value}" for value in allowed_hosts}
            if origin not in allowed_origins:
                self._send_json({"error": "Forbidden: cross-origin request rejected."}, status=403)
                return False
        return True

    def _read_json(self) -> dict:
        raw_length = self.headers.get("Content-Length", "0") or "0"
        try:
            length = int(raw_length)
        except ValueError as err:
            raise ValueError("Invalid Content-Length header.") from err
        if length < 0 or length > MAX_JSON_BODY:
            raise ValueError(f"Request body too large (maximum {MAX_JSON_BODY} bytes).")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def _try_send_json_error(self, message: str, status: int = 500) -> None:
        try:
            self._send_json({"error": message}, status=status)
        except Exception:  # noqa: BLE001
            pass

    def do_GET(self) -> None:
        if not self._validate_local_request():
            return
        try:
            self._handle_get()
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as err:  # noqa: BLE001
            self._try_send_json_error(f"{type(err).__name__}: {err}", status=500)

    def _serve_voice(self, qs):
        urls = qs.get('url', [])
        url = urls[0] if len(urls) == 1 else ''
        try:
            dest = _resolve_voice_target(url, _configured_cache_dir())
        except (ValueError, OSError, RuntimeError):
            self._send_json({'error': 'Invalid voice URL or cache path.'}, status=400)
            return
        offline = _effective_offline(_parse_bool_qs(qs, 'offline'))
        try:
            cached = dest.is_file() and dest.stat().st_size > 0
        except OSError:
            cached = False
        if _parse_bool_qs(qs, 'check'):
            self._send_json({'cached': cached, 'offline': offline})
            return
        if not cached:
            if offline:
                self._send_json({'error': 'Voice not cached (offline mode).'}, status=404)
                return
            try:
                fetched = _fetch_voice(url, dest)
            except (OSError, ValueError, RuntimeError):
                fetched = False
            if not fetched:
                self._send_json({'error': 'Voice unavailable.'}, status=404)
                return
        try:
            handle = dest.open('rb')
        except OSError:
            self._send_json({'error': 'Voice cache unavailable.'}, status=404)
            return
        with handle:
            size = os.fstat(handle.fileno()).st_size
            header = self.headers.get('Range')
            interval = _voice_range(header, size) if header is not None else (0, size - 1)
            if interval is None:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{size}')
                self.send_header('Accept-Ranges', 'bytes')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            start, end = interval
            remaining = end - start + 1
            self.send_response(206 if header is not None else 200)
            self.send_header('Accept-Ranges', 'bytes')
            if header is not None:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.send_header('Content-Length', str(remaining))
            self.send_header('Content-Type', _VOICE_TYPES[dest.suffix])
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            handle.seek(start)
            while remaining > 0:
                chunk = handle.read(min(remaining, 65536))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _handle_get(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        if parsed.path in STATIC_FILES:
            filename, content_type = STATIC_FILES[parsed.path]
            self._send_static(filename, content_type)
            return

        if parsed.path == '/api/tab' and hasattr(self.server, 'tabs'):
            # Browser-managed connection survives background timer throttling.
            tabs = self.server.tabs
            tabs.connect()
            try:
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                while not tabs.stopped.is_set():
                    self.wfile.write(b': connected\n\n')
                    if tabs.stopped.wait(2):
                        break
            except OSError:
                pass  # Normal page close or reload.
            finally:
                tabs.disconnect()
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
            is_offline = _effective_offline(_parse_bool_qs(qs, "offline", default=False))
            if is_offline:
                self._send_json({"updates": {}, "offline": True})
                return
            cache_dir = _configured_cache_dir()
            updates = fgo_quotes.check_atlas_updates(cache_dir)
            self._send_json({"updates": updates})
            return

        if parsed.path == "/api/cache/stats":
            self._send_json(_collect_cache_stats(_configured_cache_dir()))
            return

        if parsed.path == '/api/voice':
            self._serve_voice(qs)
            return

        if parsed.path == "/api/face":
            face_url = (qs.get("url") or [""])[0].strip()
            cache_dir = _configured_cache_dir()
            region_hint = (qs.get("region") or [""])[0].strip()
            is_offline = _effective_offline(_parse_bool_qs(qs, "offline", default=False))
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
                self._send_json({"error": "Face thumbnail not cached (offline mode)."}, status=404)
                return
            try:
                resp = fgo_quotes._get_session().get(face_url, timeout=15, allow_redirects=False)
                if resp.is_redirect or 300 <= resp.status_code < 400:
                    self._send_json({"error": "Face thumbnail redirect blocked."}, status=404)
                    return
                if resp.status_code != 200 or not resp.content:
                    self._send_json({"error": "Face thumbnail unavailable."}, status=404)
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
                self._send_json({"error": "Could not fetch face thumbnail."}, status=404)
            return

        if parsed.path == "/api/glossary":
            target_lang = (qs.get("target_lang") or ["en"])[0].strip() or "en"
            cache_dir = _configured_cache_dir()
            self._send_json(_build_glossary_payload(cache_dir, target_lang))
            return

        if parsed.path == "/api/status":
            try:
                since = int((qs.get("since") or ["0"])[0])
            except (TypeError, ValueError):
                since = 0
            snap = STATE.snapshot(since)
            snap["profiles"] = fgo_quotes.list_profiles()
            snap["output_files"] = list_output_files()
            self._send_json(snap)
            return

        if parsed.path == "/api/profile":
            name = (qs.get("name") or [""])[0].strip()
            region = (qs.get("region") or ["NA"])[0].strip()
            cache_dir = _configured_cache_dir()
            path = _profile_file(name)
            if not path or not path.exists():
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

        if parsed.path in ("/api/file", "/api/archive"):
            path_str = (qs.get("path") or [""])[0].strip()
            if not path_str:
                self._send_json({"error": "No file path provided."}, status=400)
                return
            target = _resolve_path(path_str)
            if target is None:
                self._send_json({"error": "Invalid file path."}, status=400)
                return
            if not _path_is_allowed(target):
                self._send_json({"error": "File path is outside the allowed folders."}, status=403)
                return
            if parsed.path == "/api/archive":
                if target.suffix.lower() != ".txt":
                    self._send_json({"error": "Expected a TXT file."}, status=400)
                    return
                sidecar = quote_archive.companion(target).resolve()
                if not _path_is_allowed(sidecar) or not all(
                        _is_within(p, OUTPUT_DIR.resolve()) for p in (target, sidecar)):
                    self._send_json({"error": "Expected a file inside output."}, status=403)
                    return
                data = quote_archive.verified(target) if target.is_file() else None
                self._send_json({**data, "available": True} if data else {"available": False})
                return
            if not target.exists() or not target.is_file():
                self._send_json({"error": f"File does not exist yet: {path_str}"}, status=404)
                return
            try:
                content = target.read_bytes()
                text = content.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
            except OSError as err:
                self._send_json({"error": str(err)}, status=500)
                return
            lines = text.splitlines()
            self._send_json({
                "path": str(target),
                "name": target.name,
                "line_count": len(lines),
                "char_count": len(text),
                "txt_sha256": quote_archive.fingerprint(content),
                "content": text,
            })
            return

        if parsed.path.startswith("/api/"):
            self._send_json({"error": "Not found."}, status=404)
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        if not self._validate_local_request():
            return
        try:
            self._handle_post()
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as err:  # noqa: BLE001
            self._try_send_json_error(f"{type(err).__name__}: {err}", status=500)

    def _research_post(self, route, body):
        target, data = _research_source(body)
        if route == '/api/voices/cache-all':
            if data['manifest']['kind'] != 'voices' or not data['voices']:
                raise ValueError('Open a verified Voices TXT to cache audio.')
            if _effective_offline(body.get('offline')):
                self._send_json({'error': 'Disable Offline mode to cache audio.'}, status=409)
                return
            cancel = STATE.try_start('voice_cache')
            if cancel is None:
                self._send_json({'error': 'Another job is running.'}, status=409)
                return
            job_id = STATE.snapshot()['job_id']
            try:
                threading.Thread(target=_cache_voices, args=(data['voices'], cancel), daemon=True).start()
            except RuntimeError:
                STATE.finish('Failed to start voice cache.')
                raise
            self._send_json({'started': True, 'job_id': job_id})
            return

        opts = research_export.options(body)
        fmt = opts['format']
        download = route == '/api/research/export'
        glossary = {}
        if fmt == 'json' or (fmt == 'zip' and download):
            lang = body.get('target_lang') or 'en'
            if not isinstance(lang, str) or lang not in fgo_quotes.TARGET_LANGUAGES:
                raise ValueError('Unknown glossary language.')
            glossary = fgo_quotes.get_combined_glossary(_configured_cache_dir(), lang)
        result = research_export.build(data, opts, glossary, download=download)
        if not download:
            self._send_json(result)
            return
        stem = re.sub('[^a-zA-Z0-9_-]+', '_', target.stem)[:72].strip('_-') or 'character'
        self.send_response(200)
        self.send_header('Content-Type', research_export.FORMATS[fmt] + ('' if fmt == 'zip' else '; charset=utf-8'))
        self.send_header('Content-Disposition', f'attachment; filename="{stem}_research.{fmt}"')
        self.send_header('Content-Length', str(len(result)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(result)

    def _handle_post(self):
        parsed = urlparse(self.path)
        try:
            body = self._read_json()
        except Exception as err:  # noqa: BLE001
            self._send_json({"error": f"Invalid JSON: {err}"}, status=400)
            return

        if parsed.path in ('/api/research/preview', '/api/research/export', '/api/voices/cache-all'):
            try:
                self._research_post(parsed.path, body)
            except (PermissionError, OSError, RuntimeError):
                self._send_json({'error': 'Expected a readable TXT and archive inside output.'}, status=403)
            except ValueError as err:
                self._send_json({'error': str(err)}, status=400)
            return

        if parsed.path == "/api/context":
            try:
                self._send_json(_script_context(body))
            except PermissionError:
                self._send_json({"error": "Unsafe script cache path."}, status=403)
            except (OSError, UnicodeError, RuntimeError):
                self._send_json({"error": "Script not cached or unreadable."}, status=404)
            except ValueError as err:
                self._send_json({"error": str(err)}, status=400)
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

        if parsed.path == '/api/cache/clear-voices':
            state = STATE.snapshot()
            if state['running'] and state['job_type'] == 'voice_cache':
                self._send_json({'error': 'Cancel voice caching before clearing audio.'}, status=409)
                return
            cache_dir = _configured_cache_dir()
            count, size = _clear_voice_cache(cache_dir)
            STATE.append_log(f'[cache] Cleared {count} voice clip(s), {size / 1024:.1f} KB.')
            self._send_json({'cleared_files': count, 'cleared_bytes': size,
                             'stats': _collect_cache_stats(cache_dir)})
            return

        if parsed.path == "/api/cache/clear-translations":
            cache_dir = _configured_cache_dir()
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
            cache_dir = _configured_cache_dir()
            offline = _effective_offline(bool(body.get("offline", False)))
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
            cache_dir = _configured_cache_dir()
            offline = _effective_offline(bool(body.get("offline", False)))
            rows, msg = fgo_quotes.search_figure_records(region, q, cache_dir, offline=offline)
            self._send_json({"rows": rows, "message": msg})
            return

        if parsed.path == "/api/face-lookup":
            region = str(body.get("region") or "NA").strip().upper()
            if region not in fgo_quotes.REGIONS:
                region = "NA"
            names = _as_name_list(body.get("names"), 500)
            wanted_names = {_norm_name(name) for name in names if name}
            wanted_ids = set(_as_id_list(body.get("servant_ids"), 500))
            figure_ids = set(_as_id_list(body.get("figure_ids"), 500))
            cache_dir = _configured_cache_dir()
            rows = _servant_rows(cache_dir, region)
            figure_map = {}
            if figure_ids:
                records = _load_local_json(Path(cache_dir) / region / "Exports" / "nice_servant.json")
                if isinstance(records, list):
                    owners = fgo_quotes.build_servant_figure_ownership(records, include_story=True)
                    for fid in figure_ids:
                        candidates = owners.get(fid, set())
                        if len(candidates) == 1:
                            figure_map[fid] = next(iter(candidates))
                    wanted_ids.update(figure_map.values())
            matched = []
            seen = set()
            for row in rows:
                if (
                    row["id"] in wanted_ids
                    or _norm_name(row["name"]) in wanted_names
                    or _norm_name(row["name_en"]) in wanted_names
                ) and row["id"] not in seen:
                    seen.add(row["id"])
                    matched.append(row)
            self._send_json({"region": region, "rows": matched, "figure_map": figure_map, "available": bool(rows)})
            return

        if parsed.path == "/api/preflight":
            region = str(body.get("region") or "NA").strip().upper()
            if region not in fgo_quotes.REGIONS:
                region = "NA"
            story_figures = str(body.get("story_figures") or "auto").strip().lower()
            if story_figures not in ("auto", "all", "none"):
                story_figures = "auto"
            result = _build_preflight(
                _configured_cache_dir(),
                region,
                _as_id_list(body.get("servant_ids"), 100),
                _as_id_list(body.get("chara_ids"), 200),
                _as_id_list(body.get("exclude_chara_ids"), 200),
                _as_name_list(body.get("exclude_names"), 200),
                _as_name_list(body.get("aliases"), 200),
                story_figures,
            )
            self._send_json(result)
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
            path = _profile_file(name)
            if not path:
                self._send_json({"error": "Invalid profile name."}, status=400)
                return
            if path.exists():
                path.unlink(missing_ok=True)
                STATE.append_log(f"[profile] Deleted '{name}'.")
            self._send_json({"profiles": fgo_quotes.list_profiles()})
            return

        if parsed.path == "/api/run":
            region = body.get("region") or "NA"
            cache_dir = _configured_cache_dir()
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
            out_path = _resolve_path(out)
            if out_path is None or not _path_is_allowed(out_path):
                self._send_json({"error": "Output path is outside the allowed folders."}, status=400)
                return
            out = str(out_path)

            offline = _effective_offline(bool(body.get("offline", False)))
            config = fgo_quotes.ExtractionConfig(
                region=region,
                cache_dir=cache_dir,
                refresh_metadata=False if offline else bool(body.get("refresh", False)),
                offline=offline,
                profile=prof_slug,
                save_profile=bool(prof_slug and body.get("loaded_profile") == prof_raw),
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

            cancel_event = STATE.try_start("extraction")
            if cancel_event is None:
                self._send_json({"error": "A job is already running."}, status=409)
                return
            job_id = STATE.job_id
            try:
                save_settings(region, cache_dir, out, offline)
            except Exception:
                STATE.finish("Error: could not save settings.")
                raise
            STATE.set_last_out(out)
            catchup_txt = " + JP catch-up" if (config.include_jp_catchup and region != "JP") else ""
            off_txt = " [offline]" if offline else ""
            STATE.append_log(f"[app] Starting {region}{catchup_txt}{off_txt} extraction -> {out}")

            def work():
                try:
                    result = fgo_quotes.run_extraction(
                        config,
                        on_log=STATE.append_log,
                        on_progress=STATE.set_progress,
                        cancel_event=cancel_event,
                    )
                    failed = result.get("failed_scripts", 0)
                    stage = f"Incomplete: {failed} script(s) failed." if failed else "Finished extraction."
                    STATE.finish(stage, prof_slug if config.save_profile else "")
                except fgo_quotes.CancelledError:
                    STATE.append_log("[app] Extraction cancelled.")
                    STATE.finish("Cancelled.")
                except Exception as err:  # noqa: BLE001
                    STATE.append_log(f"[error] {type(err).__name__}: {err}")
                    STATE.finish(f"Error: {err}")

            threading.Thread(target=work, daemon=True).start()
            self._send_json({"started": True, "out": out, "job_id": job_id})
            return

        if parsed.path == "/api/batch":
            raw_profiles = [str(p).strip() for p in (body.get("profiles") or []) if str(p).strip()]
            valid_profiles = [
                p for p in raw_profiles
                if (profile_path := _profile_file(p)) is not None and profile_path.exists()
            ]
            if not valid_profiles:
                self._send_json({"error": "Select at least one saved profile for Batch Run."}, status=400)
                return
            region = body.get("region") or "NA"
            cache_dir = _configured_cache_dir()
            offline = _effective_offline(bool(body.get("offline", False)))
            refresh = False if offline else bool(body.get("refresh", False))
            tr_engine = body.get("translate_engine") or "google"
            tr_api_key = body.get("translate_api_key") or ""
            tr_llm_url = body.get("translate_llm_url") or "http://localhost:11434/v1"
            tr_llm_model = body.get("translate_llm_model") or "llama3.1"
            tr_bilingual = bool(body.get("translate_bilingual", False))

            cancel_event = STATE.try_start("batch")
            if cancel_event is None:
                self._send_json({"error": "A job is already running."}, status=409)
                return
            try:
                save_settings(region=region, cache_dir=cache_dir, offline=offline)
            except Exception:
                STATE.finish("Error: could not save settings.")
                raise
            off_txt = " [offline]" if offline else ""
            STATE.append_log(f"[batch] Starting {len(valid_profiles)} profile(s) in {region}{off_txt}: {', '.join(valid_profiles)}")

            def work():
                ok_count = 0
                total_p = len(valid_profiles)
                try:
                    for idx, prof_name in enumerate(valid_profiles, 1):
                        if cancel_event.is_set():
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
                            result = fgo_quotes.run_extraction(
                                cfg,
                                on_log=STATE.append_log,
                                on_progress=lambda c, t, st, p=prof_name, i=idx: STATE.set_progress(c, t, f"Batch {i}/{total_p} ({p}) {st}"),
                                cancel_event=cancel_event,
                            )
                            STATE.set_last_out(out_p)
                            if not result.get("failed_scripts"):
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
            input_path = (body.get("input_path") or "").strip()
            input_resolved = _resolve_path(input_path) if input_path else None
            if input_resolved is None or not _path_is_allowed(input_resolved):
                self._send_json({"error": "Input file is outside the allowed folders."}, status=403)
                return
            if not input_resolved.exists() or not input_resolved.is_file():
                self._send_json({"error": f"Input file not found: {input_path}"}, status=400)
                return
            input_path = str(input_resolved)
            engine = body.get("engine") or "google"
            cache_dir = _configured_cache_dir()
            target_lang = (body.get("target_lang") or "en").strip()
            api_key = body.get("api_key") or ""
            llm_url = body.get("llm_url") or "http://localhost:11434/v1"
            llm_model = body.get("llm_model") or "llama3.1"
            bilingual = bool(body.get("bilingual", False))
            translate_speakers = bool(body.get("translate_speakers", True))
            offline = _effective_offline(bool(body.get("offline", False)))
            lang_tag = fgo_quotes.slugify(target_lang)
            out_path: str = (
                (body.get("output_path") or "").strip()
                or fgo_quotes.sibling_file(input_path, f"_{lang_tag}")
                or f"{input_path}_{lang_tag}.txt"
            )
            out_resolved = _resolve_path(out_path)
            if out_resolved is None or not _path_is_allowed(out_resolved):
                self._send_json({"error": "Output path is outside the allowed folders."}, status=403)
                return
            out_path = str(out_resolved)

            cancel_event = STATE.try_start("translation")
            if cancel_event is None:
                self._send_json({"error": "A job is already running."}, status=409)
                return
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
                        cancel_event=cancel_event,
                        offline=offline,
                    )
                    STATE.set_last_translated(res["out"])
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
            cache_dir = _configured_cache_dir()
            if not src or not dst:
                self._send_json({"error": "Enter both a source term and a preferred translation."}, status=400)
                return
            lang_key = fgo_quotes._lang_spec(target_lang)["google"]
            bucket_key = "*" if scope == "*" else lang_key
            with _GLOSSARY_EDIT_LOCK:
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
            cache_dir = _configured_cache_dir()
            lang_key = fgo_quotes._lang_spec(target_lang)["google"]
            with _GLOSSARY_EDIT_LOCK:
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
            if not path:
                self._send_json({"error": "No path provided."}, status=400)
                return
            resolved = _resolve_path(path)
            if resolved is None:
                self._send_json({"error": "Invalid path."}, status=400)
                return
            if not _path_is_allowed(resolved):
                self._send_json({"error": "Path is outside the allowed folders."}, status=403)
                return
            if resolved in (OUTPUT_DIR.resolve(), fgo_quotes.PROFILES_DIR.resolve()):
                try:
                    resolved.mkdir(parents=True, exist_ok=True)
                except OSError as err:
                    self._send_json({"error": f"Could not create folder: {err}"}, status=500)
                    return
            if resolved == fgo_quotes.GLOSSARY_FILE.resolve():
                try:
                    with _GLOSSARY_EDIT_LOCK:
                        if not resolved.exists():
                            fgo_quotes._atomic_write_text(resolved, "{}\n")
                            STATE.append_log(f"[glossary] Created empty glossary file: {resolved}")
                except OSError:
                    pass
            ok = open_path(str(resolved))
            if not ok:
                self._send_json({"error": f"Path does not exist yet: {resolved}"}, status=404)
            else:
                self._send_json({"opened": str(resolved)})
            return

        if parsed.path == "/api/shutdown":
            STATE.cancel_event.set()
            # ThreadingHTTPServer runs handlers outside the serve_forever thread.
            # A browser closing its tab during the response must not prevent Quit.
            try:
                self._send_json({"bye": True})
            finally:
                self.server.shutdown()
            return

        if parsed.path.startswith("/api/"):
            self._send_json({"error": "Not found."}, status=404)
        else:
            self.send_error(HTTPStatus.NOT_FOUND)


def main():
    port = 8765
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]

    url = f"http://127.0.0.1:{port}/"
    if sys.stdout is not None:
        print(f"FGO Quote Parser running at {url}  (press Ctrl+C or click Quit in the browser to stop)")
    server.tabs = BrowserTabs(server)
    opener = threading.Timer(0.4, lambda: webbrowser.open(url))
    opener.daemon = True
    opener.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        opener.cancel()
        server.tabs.stopped.set()
        STATE.cancel_event.set()
        server.server_close()
        deadline = time.monotonic() + 3
        while STATE.running and time.monotonic() < deadline:
            time.sleep(0.05)


if __name__ == "__main__":
    try:
        main()
        # After Quit the socket is closed and cancellation has been requested.
        # Python still joins ThreadPoolExecutor workers at interpreter exit, even
        # after shutdown(wait=False). Bound stalled HTTP retries in this standalone
        # process only; never terminate a launcher or another Python instance.
        exit_guard = threading.Timer(10, os._exit, args=(0,))
        exit_guard.daemon = True
        exit_guard.start()
    except Exception:
        _log_startup_error()
        raise
