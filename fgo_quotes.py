"""
fgo_quotes.py  --  Atlas Academy FGO dialogue extractor & translator (v2 engine)

Browser App: python fgo_quotes_web.py  (or double-click RUN ME.bat)
CLI example: python fgo_quotes.py --region NA --servant-id 302000 --group-chapters --out output/altria_lancer_NA.txt
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import unicodedata

from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlparse

import quote_archive as archive

try:
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
except ImportError:
    sys.exit(
        "This script requires the requests package.\n"
        "Install it with:\n\n"
        "    python -m pip install requests\n"
    )


# ---------------------------------------------------------------------------
# Configuration & types
# ---------------------------------------------------------------------------

API_BASE = "https://api.atlasacademy.io"
STATIC_BASE = "https://static.atlasacademy.io"
ALLOWED_STATIC_HOSTS = {"static.atlasacademy.io"}
SCRIPT_DIR = Path(__file__).resolve().parent
PROFILES_DIR = SCRIPT_DIR / "profiles"
GLOSSARY_FILE = SCRIPT_DIR / "glossary.json"
REGIONS = ("NA", "JP", "KR", "TW", "CN")

REGION_LANG = {
    "NA": {"code": "en", "google": "en", "deepl": "EN-US", "llm": "English", "label": "English"},
    "JP": {"code": "ja", "google": "ja", "deepl": "JA", "llm": "Japanese", "label": "Japanese"},
    "KR": {"code": "ko", "google": "ko", "deepl": "KO", "llm": "Korean", "label": "Korean"},
    "TW": {"code": "zh-TW", "google": "zh-TW", "deepl": "ZH-HANT", "llm": "Traditional Chinese", "label": "Traditional Chinese"},
    "CN": {"code": "zh-CN", "google": "zh-CN", "deepl": "ZH-HANS", "llm": "Simplified Chinese", "label": "Simplified Chinese"},
}

LANG_TO_REGION = {v["code"].lower(): reg for reg, v in REGION_LANG.items()}

TARGET_LANGUAGES = {
    "en": {"google": "en", "deepl": "EN-US", "llm": "English", "label": "English"},
    "ko": {"google": "ko", "deepl": "KO", "llm": "Korean", "label": "Korean"},
    "zh-TW": {"google": "zh-TW", "deepl": "ZH-HANT", "llm": "Traditional Chinese", "label": "Traditional Chinese"},
    "zh-CN": {"google": "zh-CN", "deepl": "ZH-HANS", "llm": "Simplified Chinese", "label": "Simplified Chinese"},
    "ja": {"google": "ja", "deepl": "JA", "llm": "Japanese", "label": "Japanese"},
    "es": {"google": "es", "deepl": "ES", "llm": "Spanish", "label": "Spanish"},
    "fr": {"google": "fr", "deepl": "FR", "llm": "French", "label": "French"},
    "de": {"google": "de", "deepl": "DE", "llm": "German", "label": "German"},
}

AT_SIGN = "\uFF20"  # Full-width ＠ used by FGO speaker tags
QMARK = "\uFF1F"    # Full-width ？ used by some choice/terminator lines

GENERIC_NAMES = {
    "servant", "voice", "master", "{master}", "girl", "boy", "woman", "man", "?",
    "エフェクト用", "初期化用ダミー", "ダミー", "dummy", "effect",
}

VARIANT_QUALIFIERS = (
    "alter", "lily", "santa", "summer", "maid", "bride", "heroine x", "mysterious",
    "saber", "archer", "lancer", "rider", "caster", "assassin", "berserker",
    "ruler", "avenger", "moon cancer", "alter ego", "foreigner", "pretender", "beast",
    "オルタ", "リリィ", "サンタ", "水着", "メイド", "ブライド", "ヒロインx", "謎の",
    "セイバー", "アーチャー", "ランサー", "ライダー", "キャスター", "アサシン", "バーサーカー",
    "ルーラー", "アヴェンジャー", "ムーンキャンサー", "アルターエゴ", "フォーリナー", "プリテンダー",
)

LogFn = Callable[[str], None]
ProgressFn = Callable[[int, int, str], None]

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass


class CancelledError(Exception):
    """Raised when a running job is cancelled via cancel_event."""


def log(message: str) -> None:
    if sys.stderr is not None:
        print(message, file=sys.stderr)


def _is_allowed_static_url(url: str) -> bool:
    try:
        parsed = urlparse((url or "").strip())
        return (
            parsed.scheme == "https"
            and (parsed.hostname or "").lower() in ALLOWED_STATIC_HOSTS
            and not parsed.username
            and not parsed.password
            and not parsed.port
        )
    except ValueError:
        return False


def _atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as handle:
            handle.write(text)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, data, indent: Optional[int] = None) -> None:
    _atomic_write_text(Path(path), json.dumps(data, ensure_ascii=False, indent=indent))


# ---------------------------------------------------------------------------
# Thread-local HTTP session with retries
# ---------------------------------------------------------------------------

_THREAD_LOCAL = threading.local()


def _get_session() -> requests.Session:
    session = getattr(_THREAD_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        retry = Retry(
            total=4,
            connect=4,
            read=4,
            status=4,
            backoff_factor=0.6,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset(["GET", "POST"]),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=16, pool_maxsize=16)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _THREAD_LOCAL.session = session
    return session


# ---------------------------------------------------------------------------
# Text cleanup & speaker normalization
# ---------------------------------------------------------------------------

_RE_MASTER = re.compile(r"\[%1\]")
_RE_GENDER = re.compile(r"\[&([^:\]]+):([^\]]+)\]")
_RE_RUBY = re.compile(r"\[#([^:\]]+):[^\]]*\]")
_RE_HARD_BREAK = re.compile(r"\[r\]")
_RE_SOFT_BREAK = re.compile(r"\[sr\]")
_RE_LINE_SKIP = re.compile(r"\[line\s*\d+\]")
_RE_ANY_TAG = re.compile(r"\[[^\]]*\]")
_RE_WS = re.compile(r"\s+")

_RE_COLOR_TAG = re.compile(r"\[(?:[0-9A-Fa-f]{6}|-)\]")
_RE_IMAGE_TAG = re.compile(r"\[image\s+[^\]]*\]", re.IGNORECASE)
_RE_SERVANTNAME_TAG = re.compile(r"\[servantName\s+\d+:[^:\]]*:([^\]]*)\]")
_RE_TROUTE_TAG = re.compile(r"\[tRoute[^\]]*?,([^,\]]*)\]")
_RE_SPOT_SUFFIX = re.compile(r"=spot\[[^\]]*\]\s*$")
_RE_SLOT_PREFIX = re.compile(r"^([A-Z]{1,2}):(.+)$")
_RE_SLOT_TOKEN = re.compile(r"^[A-Z]{1,2}$")
_MASK_CHARS = set("?？■□…・.-_ ")


def clean_text(line: str) -> str:
    """Remove FGO script formatting tags while keeping readable dialogue."""
    line = _RE_MASTER.sub("{Master}", line)
    line = _RE_GENDER.sub(lambda m: f"{m.group(1)}/{m.group(2)}", line)
    line = _RE_RUBY.sub(r"\1", line)
    line = _RE_HARD_BREAK.sub(" ", line)
    line = _RE_SOFT_BREAK.sub(" ", line)
    line = _RE_LINE_SKIP.sub(" ", line)
    line = _RE_ANY_TAG.sub("", line)
    return _RE_WS.sub(" ", line).strip()


def fix_mojibake(value: str) -> str:
    if any(ch in value for ch in "ÃÂï"):
        try:
            return value.encode("cp1252").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return value
    return value


def split_speaker(raw: str) -> Tuple[Optional[str], str]:
    """'C：Morgan' -> ('C', 'Morgan');  'Altria=spot[A,B]' -> (None, 'Altria')."""
    value = unicodedata.normalize("NFKC", fix_mojibake(raw)).strip()
    value = _RE_COLOR_TAG.sub("", value)
    value = _RE_IMAGE_TAG.sub("", value)
    value = _RE_SERVANTNAME_TAG.sub(lambda m: m.group(1), value)
    value = _RE_TROUTE_TAG.sub(lambda m: m.group(1), value)
    value = _RE_RUBY.sub(r"\1", value)
    value = _RE_MASTER.sub("{Master}", value)
    value = _RE_SPOT_SUFFIX.sub("", value).strip()

    slot = None
    match = _RE_SLOT_PREFIX.match(value)
    if match:
        slot, value = match.group(1), match.group(2).strip()
    return slot, value


def normalize_name(raw: str, case_sensitive: bool = False) -> str:
    _slot, name = split_speaker(raw)
    return name if case_sensitive else name.casefold()


def is_masked_name(name: str) -> bool:
    return not name or all(ch in _MASK_CHARS for ch in name)


def _variant_tags(name: str) -> Set[str]:
    low = unicodedata.normalize("NFKC", name).casefold()
    return {q for q in VARIANT_QUALIFIERS if q in low}


def names_compatible(binding: str, speaker: str) -> bool:
    """Does the on-screen figure's charaSet name plausibly equal the speaker?"""
    if is_masked_name(speaker) or is_masked_name(binding):
        return True
    if binding == speaker:
        return True
    # Prevent distinct variants from matching each other (e.g. 'Altria' vs 'Altria Alter')
    b_tags = _variant_tags(binding)
    s_tags = _variant_tags(speaker)
    if (b_tags or s_tags) and b_tags != s_tags:
        return False
    if len(binding) >= 3 and len(speaker) >= 3 and (binding in speaker or speaker in binding):
        return True
    return False


# ---------------------------------------------------------------------------
# Script parsing
# ---------------------------------------------------------------------------

_RE_CHARASET = re.compile(
    r'^\[charaSet\s+(\S+)\s+(\d+)\s+(\d+)(?:\s+"?([^"\]]*?)"?)?\s*\]'
)
_RE_CHARATALK = re.compile(r"^\[charaTalk(?:\s+([^\]]*))?\]$")


@dataclass
class CharaBinding:
    slot: str
    chara_id: str
    name: str


def parse_chara_sets(text: str) -> List[CharaBinding]:
    bindings: List[CharaBinding] = []
    for raw_line in text.splitlines():
        match = _RE_CHARASET.match(raw_line.strip())
        if match:
            slot, chara_id, _flag, name = match.groups()
            bindings.append(CharaBinding(slot, chara_id, (name or "").strip()))
    return bindings


def scan_script_raw_index(text: str) -> Tuple[List[List[str]], List[str]]:
    """Lightweight scan returning ([[chara_id, raw_name], ...], [raw_speaker_name, ...])."""
    bindings: List[List[str]] = []
    speakers_seen: Set[str] = set()
    speakers: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("[charaSet"):
            match = _RE_CHARASET.match(line)
            if match:
                _slot, chara_id, _flag, name = match.groups()
                bindings.append([chara_id, (name or "").strip()])
        elif line.startswith((AT_SIGN, "@")):
            _slot, name = split_speaker(line[1:].strip())
            if name and name not in speakers_seen:
                speakers_seen.add(name)
                speakers.append(name)
    return bindings, speakers


@dataclass
class DialogueLine:
    speaker: str
    raw_speaker: str
    text: str
    index: int
    chara_id: Optional[str] = None
    slot: Optional[str] = None
    binding_name: str = ""
    confidence: str = "none"


def parse_script(text: str, boundaries: Optional[dict] = None) -> List[DialogueLine]:
    entries: List[DialogueLine] = []
    bindings: Dict[str, Tuple[str, str]] = {}
    active_slot: Optional[str] = None

    speaker: Optional[str] = None
    raw_speaker = ""
    chara_id: Optional[str] = None
    slot_used: Optional[str] = None
    binding_name = ""
    confidence = "none"
    buffer: List[str] = []
    index = 0

    def flush():
        nonlocal speaker, raw_speaker, chara_id, slot_used, binding_name
        nonlocal confidence, buffer, index
        if speaker is not None and buffer:
            joined = _RE_WS.sub(" ", " ".join(buffer)).strip()
            if joined:
                entries.append(DialogueLine(
                    speaker=speaker, raw_speaker=raw_speaker, text=joined, index=index,
                    chara_id=chara_id, slot=slot_used, binding_name=binding_name,
                    confidence=confidence,
                ))
                index += 1
        speaker, raw_speaker, chara_id, slot_used = None, "", None, None
        binding_name, confidence, buffer = "", "none", []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        match = _RE_CHARASET.match(line)
        if match:
            slot, cid, _flag, name = match.groups()
            bindings[slot] = (cid, (name or "").strip())
            continue

        match = _RE_CHARATALK.match(line)
        if match:
            arg = (match.group(1) or "").strip()
            if not arg or arg.lower() in ("off", "0"):
                flush()
                active_slot = None
            else:
                token = re.split(r"[\s,]+", arg)[0]
                if token in bindings or _RE_SLOT_TOKEN.match(token):
                    flush()
                    active_slot = token
            continue

        if line.startswith((AT_SIGN, "@")):
            flush()
            raw_speaker = line[1:].strip()
            prefix_slot, name = split_speaker(raw_speaker)
            speaker = name if name else None
            if prefix_slot and prefix_slot in bindings:
                chara_id, binding_name = bindings[prefix_slot]
                slot_used, confidence = prefix_slot, "slot"
            elif active_slot and active_slot in bindings:
                chara_id, binding_name = bindings[active_slot]
                slot_used, confidence = active_slot, "talk"
            continue

        if line == "[k]":
            flush()
            continue
        # Context annotations must not flush or renumber the v2.0 parser's dialogue.
        if boundaries is not None and (line.startswith(QMARK) or re.match(
                r"^\[(?:branch|label|choice|select|jump)(?:\s|\])", line, re.I)):
            position = index + int(bool(buffer))
            boundaries.setdefault(position, []).append({
                "kind": "boundary", "text": line,
            })
        if line.startswith(QMARK):
            continue
        if speaker is not None:
            cleaned = clean_text(line)
            if cleaned:
                buffer.append(cleaned)

    flush()
    return entries


# ---------------------------------------------------------------------------
# HTTP, metadata cache, & Atlas update check
# ---------------------------------------------------------------------------

def fetch_json(url: str, params=None, timeout: int = 120, offline: bool = False):
    if offline:
        raise RuntimeError(f"Offline mode: network request blocked ({url}).")
    response = _get_session().get(url, params=params, timeout=timeout)
    response.raise_for_status()
    return response.json()


def metadata_path(cache_dir: str, region: str, filename: str) -> Path:
    return Path(cache_dir) / region / "Exports" / filename


def fetch_json_cached(
    url: str,
    cache_dir: str,
    region: str,
    filename: str,
    refresh: bool = False,
    timeout: int = 300,
    label: str = "metadata",
    log_fn: LogFn = log,
    offline: bool = False,
):
    path = metadata_path(cache_dir, region, filename)
    if path.exists() and (offline or not refresh):
        try:
            log_fn(f"[{label}] Using cached {path}")
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError, UnicodeDecodeError) as err:
            if offline:
                raise RuntimeError(
                    f"Offline mode: cached file is unreadable ({path}): {err}"
                ) from err
            log_fn(f"[warning] Cached file is corrupt/unreadable ({err}); re-downloading {url}")
    if offline:
        raise RuntimeError(
            f"Offline mode: cached file missing ({path}). Disable Offline mode once to download it."
        )
    log_fn(f"[{label}] Downloading {url}")
    try:
        data = fetch_json(url, timeout=timeout, offline=False)
    except Exception as err:  # noqa: BLE001
        if path.exists():
            try:
                with path.open("r", encoding="utf-8") as handle:
                    cached = json.load(handle)
            except (OSError, ValueError, UnicodeDecodeError) as cache_err:
                raise RuntimeError(
                    f"Download failed ({err}); cached file is unreadable ({cache_err})"
                ) from err
            log_fn(f"[warning] Download failed ({err}); falling back to cached {path}")
            return cached
        raise
    _atomic_write_json(path, data)
    log_fn(f"[{label}] Saved to {path}")
    return data


def check_atlas_updates(cache_dir: str) -> Dict[str, dict]:
    """Compare Atlas Academy /info timestamps against cached nice_war.json mtime."""
    result: Dict[str, dict] = {}
    try:
        info = fetch_json(f"{API_BASE}/info", timeout=15)
    except Exception:  # noqa: BLE001
        return result
    if not isinstance(info, dict):
        return result
    for reg in REGIONS:
        reg_info = info.get(reg)
        if not isinstance(reg_info, dict):
            continue
        remote_ts = int(reg_info.get("timestamp") or 0)
        war_file = metadata_path(cache_dir, reg, "nice_war.json")
        local_ts = int(war_file.stat().st_mtime) if war_file.exists() else 0
        result[reg] = {
            "remote_ts": remote_ts,
            "local_ts": local_ts,
            "cached": war_file.exists(),
            "update_available": bool(war_file.exists() and remote_ts > local_ts + 300),
        }
    return result


def collect_script_urls(obj) -> Set[str]:
    found: Set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            value = node.get("script")
            if (isinstance(value, str) and value.lower().endswith(".txt")
                    and not value.upper().endswith("/NONE.TXT")):
                found.add(value)
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(obj)
    return found


def collect_all_txt_urls(obj) -> Set[str]:
    found: Set[str] = set()

    def walk(node):
        if isinstance(node, str):
            value = node.strip()
            if (value.startswith(("http://", "https://")) and value.lower().endswith(".txt")
                    and not value.upper().endswith("/NONE.TXT")):
                found.add(value)
        elif isinstance(node, dict):
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(obj)
    return found


def build_script_chapter_map(war_export: list) -> Dict[str, str]:
    """Map script_id -> 'War Name — Quest Name' from nice_war.json."""
    mapping: Dict[str, str] = {}
    if not isinstance(war_export, list):
        return mapping
    for war in war_export:
        if not isinstance(war, dict):
            continue
        war_name = (war.get("longName") or war.get("name") or f"War {war.get('id', '?')}").replace("\n", " ").strip()
        for spot in war.get("spots") or []:
            if not isinstance(spot, dict):
                continue
            for quest in spot.get("quests") or []:
                if not isinstance(quest, dict):
                    continue
                q_name = (quest.get("name") or "").replace("\n", " ").strip()
                label = f"{war_name} — {q_name}" if q_name else war_name
                for ps in quest.get("phaseScripts") or []:
                    if not isinstance(ps, dict):
                        continue
                    for sc in ps.get("scripts") or []:
                        if not isinstance(sc, dict):
                            continue
                        url = sc.get("script")
                        if isinstance(url, str) and url.lower().endswith(".txt"):
                            mapping.setdefault(script_id_from_url(url), label)
    return mapping


# ---------------------------------------------------------------------------
# Persistent script index & cross-language NPC figure index
# ---------------------------------------------------------------------------

def _script_index_path(cache_dir: str, region: str) -> Path:
    return metadata_path(cache_dir, region, "script_index.json")


def load_script_index(cache_dir: str, region: str) -> Dict[str, dict]:
    path = _script_index_path(cache_dir, region)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save_script_index(cache_dir: str, region: str, index: Dict[str, dict]) -> None:
    path = _script_index_path(cache_dir, region)
    _atomic_write_json(path, index)


def save_figure_index(cache_dir: str, region: str, id_to_names: Dict[str, Counter]) -> None:
    path = metadata_path(cache_dir, region, "figure_index.json")
    payload = {fid: counts.most_common(12) for fid, counts in id_to_names.items() if counts}
    _atomic_write_json(path, payload)


def _load_or_build_figure_index(cache_dir: str, region: str) -> Dict[str, List[List]]:
    idx_path = metadata_path(cache_dir, region, "figure_index.json")
    if idx_path.exists():
        try:
            data = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:  # noqa: BLE001
            pass

    script_root = Path(cache_dir) / region / "Script"
    if not script_root.exists():
        return {}
    id_to_names: Dict[str, Counter] = defaultdict(Counter)
    for txt_path in script_root.rglob("*.txt"):
        try:
            text = txt_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for b in parse_chara_sets(text):
            if b.name:
                id_to_names[b.chara_id][b.name] += 1
    if id_to_names:
        save_figure_index(cache_dir, region, id_to_names)
    return {fid: counts.most_common(12) for fid, counts in id_to_names.items() if counts}


_QUERY_TERMS_LOCK = threading.Lock()


def _read_query_terms(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _translate_search_term(
    query: str,
    target_google_lang: str,
    cache_dir: str,
    offline: bool = False,
) -> Optional[str]:
    cache_path = Path(cache_dir) / "translations" / "query_terms.json"
    cache_key = f"{target_google_lang}::{query.casefold()}"
    with _QUERY_TERMS_LOCK:
        cached = _read_query_terms(cache_path)
        if cache_key in cached:
            return cached[cache_key]
    if offline:
        return None
    try:
        res = _translate_google_free([query], target_lang=target_google_lang)
        translated = unicodedata.normalize("NFKC", res[0]).strip() if res else ""
        if translated and translated.casefold() != query.casefold():
            with _QUERY_TERMS_LOCK:
                cached = _read_query_terms(cache_path)
                cached[cache_key] = translated
                _atomic_write_json(cache_path, cached, indent=2)
            return translated
    except Exception:  # noqa: BLE001
        pass
    return None


def search_figure_records(
    region: str,
    query: str,
    cache_dir: str,
    offline: bool = False,
) -> Tuple[List[dict], str]:
    """Cross-language search for story/NPC figure IDs across all cached regions."""
    raw_q = query.strip()
    q_norm = unicodedata.normalize("NFKC", raw_q).casefold()
    if not q_norm:
        return [], "Enter a figure ID (e.g. 98005000) or character name (e.g. Olga, Romani, オルガマリー)."

    primary_index = _load_or_build_figure_index(cache_dir, region)
    other_indices: Dict[str, Dict[str, List[List]]] = {}
    for other_reg in REGIONS:
        if other_reg == region:
            continue
        other_data = _load_or_build_figure_index(cache_dir, other_reg)
        if other_data:
            other_indices[other_reg] = other_data

    if not primary_index and not other_indices:
        return [], "No cached scripts yet. Run one extraction first to build the NPC figure index."

    search_terms: Set[str] = {q_norm}
    alt_q = servant_search_text(raw_q)
    if alt_q:
        search_terms.add(alt_q)

    notes: List[str] = []

    if not q_norm.isdigit():
        try:
            lookup = get_servant_lookup(region, cache_dir, cached_only=True, log_fn=lambda _m: None)
            for row in lookup.values():
                en_s = servant_search_text(row.get("name_en", ""))
                loc_s = unicodedata.normalize("NFKC", row.get("name", "")).casefold()
                if en_s and alt_q in en_s and loc_s:
                    search_terms.add(loc_s)
                    for part in re.split(r"[\s\-・ー/]+", loc_s):
                        if len(part) >= 2:
                            search_terms.add(part)
        except Exception:  # noqa: BLE001
            pass

        target_lang = REGION_LANG.get(region, REGION_LANG["NA"])["google"]
        is_ascii_letters = any(ch.isalpha() for ch in raw_q) and all(ord(ch) < 128 for ch in raw_q)
        has_non_ascii = any(ord(ch) >= 128 for ch in raw_q)
        if (region != "NA" and is_ascii_letters) or (region == "NA" and has_non_ascii):
            translated = _translate_search_term(raw_q, target_lang, cache_dir, offline=offline)
            if translated:
                t_norm = translated.casefold()
                search_terms.add(t_norm)
                for part in re.split(r"[\s・\-]+", t_norm):
                    if len(part) >= 2:
                        search_terms.add(part)
                notes.append(f'translated "{raw_q}" → "{translated}"')

    all_fids = set(primary_index.keys())
    for idx in other_indices.values():
        all_fids |= set(idx.keys())

    matches: List[dict] = []
    cross_hits = 0

    for fid in all_fids:
        pri_pairs = primary_index.get(fid, [])
        id_hit = q_norm in fid
        pri_hit = any(
            term in unicodedata.normalize("NFKC", str(name)).casefold()
            for name, _ in pri_pairs
            for term in search_terms
        )

        other_hit_regions = []
        other_labels = []
        for oreg, oidx in other_indices.items():
            opairs = oidx.get(fid)
            if not opairs:
                continue
            if any(
                term in unicodedata.normalize("NFKC", str(name)).casefold()
                for name, _ in opairs
                for term in search_terms
            ):
                other_hit_regions.append(oreg)
            other_labels.append(f"{oreg}: {', '.join(f'{n} (x{c})' for n, c in opairs[:2])}")

        if not (id_hit or pri_hit or other_hit_regions):
            continue

        if other_hit_regions and not pri_hit and not id_hit:
            cross_hits += 1

        total = sum(int(c) for _, c in pri_pairs)
        if pri_pairs:
            display_names = ", ".join(f"{n} (x{c})" for n, c in pri_pairs[:4])
            if other_labels:
                display_names += "  |  " + "  |  ".join(other_labels[:2])
        else:
            total = sum(int(c) for oidx in other_indices.values() for _, c in oidx.get(fid, []))
            display_names = "  |  ".join(other_labels[:3])

        matches.append({
            "id": fid,
            "total": total,
            "in_region": bool(pri_pairs),
            "primary_name": pri_pairs[0][0] if pri_pairs else "",
            "names": display_names,
        })

    matches.sort(key=lambda r: (not r["in_region"], -r["total"], r["id"]))
    if cross_hits:
        notes.append(f"{cross_hits} matched via other cached regions")
    note_str = f" ({'; '.join(notes)})" if notes else ""
    return matches[:150], f"Found {len(matches)} figure ID(s){note_str}."


# ---------------------------------------------------------------------------
# Dynamic 3-Layer Glossary (Servants + Cross-Region Figures + glossary.json)
# ---------------------------------------------------------------------------

def load_user_glossary() -> Dict[str, Dict[str, str]]:
    if not GLOSSARY_FILE.exists():
        return {}
    try:
        data = json.loads(GLOSSARY_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): dict(v) for k, v in data.items() if isinstance(v, dict)}
    except Exception:  # noqa: BLE001
        pass
    return {}


def save_user_glossary(data: Dict[str, Dict[str, str]]) -> Path:
    _atomic_write_json(GLOSSARY_FILE, data, indent=2)
    return GLOSSARY_FILE


def _is_clean_glossary_name(name: str) -> bool:
    s = unicodedata.normalize("NFKC", name).strip()
    if not s or is_masked_name(s) or s.casefold() in GENERIC_NAMES:
        return False
    # Skip internal animation/staging suffixes like '_演出用', '(effects)', 'ダミー'
    bad_markers = ("演出用", "拡大", "シルエット", "ダミー", "エフェクト", "_effects", "_closeup", "_enlarged", "(silhouette")
    low = s.casefold()
    return not any(m in low for m in bad_markers)


def build_auto_glossary(cache_dir: str, target_lang: str = "en") -> Dict[str, dict]:
    """
    Build automatic JP -> target_lang name mappings from cached Atlas exports:
      Layer 1: Servant IDs (JP basic_servant.json -> EN or cached target-region basic_servant.json)
      Layer 2: Shared Figure IDs (JP figure_index.json -> cached target-region figure_index.json)
    Returns {source_term: {"target": str, "source": "servant"|"figure"}}.
    """
    auto: Dict[str, dict] = {}
    spec = _lang_spec(target_lang)
    target_reg = LANG_TO_REGION.get(spec["google"].lower(), "NA" if spec["google"].lower().startswith("en") else "")

    # Layer 1: Servants
    jp_servants = get_servant_lookup("JP", cache_dir, cached_only=True, log_fn=lambda _m: None)
    if jp_servants:
        if target_reg == "NA":
            for row in jp_servants.values():
                jp_n = unicodedata.normalize("NFKC", row.get("name", "")).strip()
                en_n = unicodedata.normalize("NFKC", row.get("name_en", "")).strip()
                if jp_n and en_n and jp_n != en_n:
                    auto.setdefault(jp_n, {"target": en_n, "source": "servant"})
        elif target_reg and target_reg != "JP":
            tgt_servants = get_servant_lookup(target_reg, cache_dir, cached_only=True, log_fn=lambda _m: None)
            for sid, jp_row in jp_servants.items():
                tgt_row = tgt_servants.get(sid)
                if not tgt_row:
                    continue
                jp_n = unicodedata.normalize("NFKC", jp_row.get("name", "")).strip()
                tgt_n = unicodedata.normalize("NFKC", tgt_row.get("name", "")).strip()
                if jp_n and tgt_n and jp_n != tgt_n:
                    auto.setdefault(jp_n, {"target": tgt_n, "source": "servant"})

    # Layer 2: Cross-region Figure IDs (covers NPCs, Director Olga, Romani, Crypters, etc.)
    if target_reg and target_reg != "JP":
        jp_figs = _load_or_build_figure_index(cache_dir, "JP")
        tgt_figs = _load_or_build_figure_index(cache_dir, target_reg)
        if jp_figs and tgt_figs:
            for fid, jp_pairs in jp_figs.items():
                tgt_pairs = tgt_figs.get(fid)
                if not tgt_pairs:
                    continue
                jp_clean = [n for n, _ in jp_pairs if _is_clean_glossary_name(n)]
                tgt_clean = [n for n, _ in tgt_pairs if _is_clean_glossary_name(n)]
                if not jp_clean or not tgt_clean:
                    continue
                jp_primary = unicodedata.normalize("NFKC", jp_clean[0]).strip()
                tgt_primary = unicodedata.normalize("NFKC", tgt_clean[0]).strip()
                if jp_primary != tgt_primary:
                    auto.setdefault(jp_primary, {"target": tgt_primary, "source": f"figure {fid}"})

    return auto


_GLOSSARY_CACHE_LOCK = threading.Lock()
_GLOSSARY_CACHE: Dict[Tuple[str, str], Tuple[tuple, Dict[str, dict]]] = {}


def _file_signature(path: Path) -> Tuple[str, Optional[int], Optional[int]]:
    try:
        stat = path.stat()
        return str(path), stat.st_mtime_ns, stat.st_size
    except OSError:
        return str(path), None, None


def _glossary_cache_signature(cache_dir: str, target_lang: str) -> tuple:
    spec = _lang_spec(target_lang)
    target_reg = LANG_TO_REGION.get(
        spec["google"].lower(), "NA" if spec["google"].lower().startswith("en") else ""
    )
    regions = {"JP"}
    if target_reg and target_reg != "JP":
        regions.add(target_reg)
    paths = [GLOSSARY_FILE]
    for reg in sorted(regions):
        paths.extend([
            metadata_path(cache_dir, reg, "basic_servant.json"),
            metadata_path(cache_dir, reg, "basic_servant_lang_en.json"),
            metadata_path(cache_dir, reg, "figure_index.json"),
        ])
    return tuple(_file_signature(path) for path in paths)


def get_combined_glossary(cache_dir: str, target_lang: str = "en") -> Dict[str, dict]:
    """Return merged {src: {target, source}} with user glossary.json taking highest priority."""
    cache_key = (str(Path(cache_dir).resolve()), target_lang)
    signature = _glossary_cache_signature(cache_dir, target_lang)
    with _GLOSSARY_CACHE_LOCK:
        cached = _GLOSSARY_CACHE.get(cache_key)
        if cached and cached[0] == signature:
            return dict(cached[1])

    combined = build_auto_glossary(cache_dir, target_lang)
    spec = _lang_spec(target_lang)
    user_all = load_user_glossary()
    lang_key = spec["google"]
    for bucket in (user_all.get("*", {}), user_all.get(lang_key, {})):
        for src, dst in bucket.items():
            if src and dst:
                combined[unicodedata.normalize("NFKC", src).strip()] = {"target": dst.strip(), "source": "custom"}

    final_signature = _glossary_cache_signature(cache_dir, target_lang)
    with _GLOSSARY_CACHE_LOCK:
        _GLOSSARY_CACHE[cache_key] = (final_signature, dict(combined))
    return combined


# ---------------------------------------------------------------------------
# Exports / servant lookup
# ---------------------------------------------------------------------------

def load_basic_servants(
    region: str,
    cache_dir: str,
    refresh: bool = False,
    log_fn: LogFn = log,
    offline: bool = False,
) -> List[dict]:
    data = fetch_json_cached(
        f"{API_BASE}/export/{region}/basic_servant.json",
        cache_dir, region, "basic_servant.json", refresh,
        timeout=120, label="find-servant", log_fn=log_fn, offline=offline,
    )
    if not isinstance(data, list):
        raise RuntimeError("basic_servant.json was not a JSON list.")
    if region != "NA":
        try:
            english = fetch_json_cached(
                f"{API_BASE}/export/{region}/basic_servant_lang_en.json",
                cache_dir, region, "basic_servant_lang_en.json", refresh,
                timeout=120, label="find-servant", log_fn=log_fn, offline=offline,
            )
            english_names = {i.get("id"): i.get("name", "") for i in english if isinstance(i, dict)}
            for item in data:
                if isinstance(item, dict):
                    item["_name_en"] = english_names.get(item.get("id"), "")
        except Exception as error:
            log_fn(f"[find-servant] English names unavailable: {error}")
    return data


def get_servant_lookup(
    region: str,
    cache_dir: str,
    refresh: bool = False,
    cached_only: bool = False,
    log_fn: LogFn = log,
    offline: bool = False,
) -> Dict[str, dict]:
    """Return {servant_id: {id, collectionNo, className, name, name_en, face, rarity}}."""
    if (cached_only or offline) and not metadata_path(cache_dir, region, "basic_servant.json").exists():
        return {}
    rows: Dict[str, dict] = {}
    for record in load_basic_servants(region, cache_dir, refresh, log_fn=log_fn, offline=(offline or cached_only)):
        if not isinstance(record, dict):
            continue
        sid = str(record.get("id", ""))
        if not sid:
            continue
        rows[sid] = {
            "id": sid,
            "collectionNo": str(record.get("collectionNo", "")),
            "className": str(record.get("className", "")),
            "name": str(record.get("name", "")),
            "name_en": str(record.get("_name_en", "") or ""),
            "face": str(record.get("face", "") or ""),
            "rarity": int(record.get("rarity") or 0),
        }
    return rows


def load_nice_servant_export(
    region: str,
    cache_dir: str,
    refresh: bool,
    log_fn: LogFn = log,
    offline: bool = False,
) -> list:
    data = fetch_json_cached(
        f"{API_BASE}/export/{region}/nice_servant.json",
        cache_dir, region, "nice_servant.json", refresh,
        timeout=600, label="servant export", log_fn=log_fn, offline=offline,
    )
    if not isinstance(data, list):
        raise RuntimeError("nice_servant.json was not a JSON list.")
    return data


def build_servant_figure_ownership(nice_servants: list, *, include_story: bool = False) -> Dict[str, Set[str]]:
    """
    Map figures to owning Servants. Only portrait lookup includes shared story sprites.
    Eliminates Artoria/variant bleed across 7-digit, 8-digit, and costume figure IDs.
    """
    owners: Dict[str, Set[str]] = defaultdict(set)
    for rec in nice_servants:
        if not isinstance(rec, dict) or "id" not in rec:
            continue
        sid = str(rec["id"])
        for fid, origin in servant_figure_ids(rec).items():
            if include_story or not is_story_origin(origin):
                owners[fid].add(sid)
    return owners


def load_war_export(
    region: str,
    cache_dir: str,
    refresh: bool,
    log_fn: LogFn = log,
    offline: bool = False,
):
    errors = []
    for filename in ("nice_war.json", "nice_war_lang_en.json"):
        try:
            data = fetch_json_cached(
                f"{API_BASE}/export/{region}/{filename}",
                cache_dir, region, filename, refresh,
                timeout=600, label="war export", log_fn=log_fn, offline=offline,
            )
            return data, filename
        except (requests.RequestException, ValueError, RuntimeError) as error:
            errors.append(f"{filename}: {error}")
    raise RuntimeError("Could not load the Atlas war export.\n" + "\n".join(errors))


def servant_search_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().strip()
    return value.replace("artoria", "altria").replace("arturia", "altria")


def find_servant_records(
    region: str,
    query: str,
    cache_dir: str,
    refresh: bool,
    include_jp: bool = False,
    log_fn: LogFn = log,
    offline: bool = False,
) -> List[dict]:
    """Structured lookup: [{id, collectionNo, className, name, name_en, face, rarity, jp_only}, ...]."""
    q_clean = servant_search_text(query)
    if not q_clean:
        raise ValueError("The servant search cannot be empty.")

    base_ids: Set[str] = set()

    def collect_for(reg: str, jp_only_flag: bool) -> Dict[str, dict]:
        found: Dict[str, dict] = {}
        for record in load_basic_servants(reg, cache_dir, refresh, log_fn=log_fn, offline=offline):
            if not isinstance(record, dict):
                continue
            servant_id = str(record.get("id", ""))
            if not jp_only_flag:
                base_ids.add(servant_id)
            name = str(record.get("name", ""))
            name_en = str(record.get("_name_en", "") or "")
            class_name = str(record.get("className", ""))
            collection_no = str(record.get("collectionNo", ""))
            haystack = servant_search_text(" ".join([name, name_en, class_name]))
            if q_clean == servant_id or q_clean == collection_no or q_clean in haystack:
                found[servant_id] = {
                    "id": servant_id,
                    "collectionNo": collection_no,
                    "className": class_name,
                    "name": name,
                    "name_en": name_en,
                    "face": str(record.get("face", "") or ""),
                    "rarity": int(record.get("rarity") or 0),
                    "jp_only": jp_only_flag,
                }
        return found

    rows = collect_for(region, False)
    if include_jp and region != "JP":
        try:
            jp_rows = collect_for("JP", True)
            for sid, r in jp_rows.items():
                if sid not in rows:
                    r["jp_only"] = sid not in base_ids
                    rows[sid] = r
        except Exception as error:  # noqa: BLE001
            log_fn(f"[find-servant] Could not check JP servants: {error}")

    return sorted(
        rows.values(),
        key=lambda r: (bool(r.get("jp_only")), r["name"].casefold(), r["className"], r["id"]),
    )


def find_servants(
    region: str,
    query: str,
    cache_dir: str,
    refresh: bool,
    log_fn: LogFn = log,
    offline: bool = False,
) -> List[str]:
    rows = find_servant_records(
        region, query, cache_dir, refresh, log_fn=log_fn, offline=offline
    )
    if not rows:
        return [f"No servants matched {query!r} in {region}.",
                "Try a shorter name, the collection number, or the servant ID."]
    header = "Servant ID\tNo.\tClass\tName" + ("\tEnglish name" if region != "NA" else "")
    out = [header]
    for r in rows:
        line = "\t".join([r["id"], r["collectionNo"], r["className"], r["name"]])
        if region != "NA":
            line += "\t" + r["name_en"]
        out.append(line)
    return out


# ---------------------------------------------------------------------------
# Servant records: figure IDs, names, linked scripts, lore
# ---------------------------------------------------------------------------

_RE_FIGURE_URL = re.compile(r"/CharaFigure/(\d+)/")


def load_servant_record(
    region: str,
    servant_id: str,
    cache_dir: str,
    refresh: bool,
    lore: bool = False,
    log_fn: LogFn = log,
    offline: bool = False,
) -> dict:
    suffix = "_lore" if lore else ""
    url = f"{API_BASE}/nice/{region}/servant/{servant_id}" + ("?lore=true" if lore else "")
    data = fetch_json_cached(
        url, cache_dir, region, f"servant_{servant_id}{suffix}.json", refresh,
        timeout=120, label="servant", log_fn=log_fn, offline=offline,
    )
    if not isinstance(data, dict) or "id" not in data:
        raise RuntimeError(f"Unexpected servant response from {url}")
    if str(data["id"]) != str(servant_id):
        raise RuntimeError(f"Atlas returned servant {data['id']} for requested ID {servant_id}.")
    return data


def servant_label(record: dict) -> str:
    return (f"{record.get('name', '(unnamed)')} | class={record.get('className', '?')} "
            f"| id={record.get('id')} | No. {record.get('collectionNo', '?')}")


def servant_figure_ids(record: dict) -> Dict[str, str]:
    found: Dict[str, str] = {}
    assets = record.get("extraAssets", {}) or {}
    for group_name in ("charaFigure", "charaFigureForm", "charaFigureMulti",
                       "charaFigureMultiCombine", "charaFigureMultiLimitUp"):
        group = assets.get(group_name) or {}

        def walk(node, path):
            if isinstance(node, str):
                match = _RE_FIGURE_URL.search(node)
                if match:
                    found.setdefault(match.group(1), f"{group_name}.{path}")
            elif isinstance(node, dict):
                for key, child in node.items():
                    walk(child, f"{path}.{key}" if path else str(key))
            elif isinstance(node, list):
                for child in node:
                    walk(child, path)

        walk(group, "")
    return found


def is_story_origin(origin: str) -> bool:
    return ".story" in origin


def servant_names(record: dict) -> Set[str]:
    names: Set[str] = set()
    for key in ("name", "originalName", "battleName", "originalBattleName"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            names.add(value.strip())
    for change in record.get("svtChange", []) or []:
        if isinstance(change, dict):
            for key in ("name", "battleName"):
                value = change.get(key)
                if isinstance(value, str) and value.strip():
                    names.add(value.strip())
    return names


def servant_linked_script_urls(
    region: str,
    record: dict,
    log_fn: LogFn = log,
    cancel_event: Optional[threading.Event] = None,
    cache_dir: str = ".fgo_cache",
    refresh: bool = False,
    offline: bool = False,
) -> Dict[str, str]:
    linked: Dict[str, str] = {}
    for url in collect_script_urls(record) | collect_all_txt_urls(record):
        linked[url] = "servant record (e.g. Valentine)"
    for quest_id in record.get("relateQuestIds", []) or []:
        if cancel_event and cancel_event.is_set():
            raise CancelledError("Extraction cancelled by user.")
        try:
            quest = fetch_json_cached(
                f"{API_BASE}/nice/{region}/quest/{quest_id}",
                cache_dir, region, f"quest_{quest_id}.json",
                refresh=refresh, timeout=60, label="quest",
                log_fn=lambda _m: None, offline=offline,
            )
            for url in collect_script_urls(quest):
                linked.setdefault(url, f"related quest {quest_id}")
        except (requests.RequestException, RuntimeError, ValueError) as error:
            log_fn(f"[servant] Could not read related quest {quest_id}: {error}")
    return linked


def validate_story_figures(
    allowed_ids: Dict[str, str],
    id_to_names: Dict[str, Counter],
    trusted_names: Set[str],
    selected_variant_tags: Set[str],
    case_sensitive: bool,
) -> Dict[str, str]:
    dropped: Dict[str, str] = {}
    for fid, origin in list(allowed_ids.items()):
        if not is_story_origin(origin):
            continue
        counts = id_to_names.get(fid) or Counter()
        total = 0
        compatible = 0
        for name, count in counts.items():
            key = normalize_name(name, case_sensitive)
            if is_masked_name(key):
                continue
            total += count
            name_tags = _variant_tags(key)
            # Reject story sprites explicitly tagged as a different variant/class (e.g. Alter/Caster)
            if name_tags and not (name_tags <= selected_variant_tags):
                continue
            if any(names_compatible(key, trusted) for trusted in trusted_names):
                compatible += count
        if total == 0:
            continue
        if compatible * 2 < total:
            top = ", ".join(f"{n} x{c}" for n, c in counts.most_common(4))
            dropped[fid] = f"story figure whose names don't match this variant ({top})"
    return dropped


# ---------------------------------------------------------------------------
# Script-source modes
# ---------------------------------------------------------------------------

def script_urls_for_search(
    region: str, query: str, log_fn: LogFn = log, offline: bool = False
) -> Set[str]:
    data = fetch_json(
        f"{API_BASE}/nice/{region}/script/search", params={"query": query}, timeout=30, offline=offline
    )
    urls = collect_script_urls(data)
    if isinstance(data, list) and len(data) == 50:
        log_fn("[warning] Atlas returned its 50-record search cap; use --all-scripts for completeness.")
    log_fn(f"[search] Found {len(urls)} unique script URLs.")
    return urls


def script_urls_for_script(region: str, script_id: str, offline: bool = False) -> Set[str]:
    try:
        data = fetch_json(
            f"{API_BASE}/nice/{region}/script/{script_id}", timeout=60, offline=offline
        )
        urls = collect_script_urls(data)
    except requests.RequestException:
        urls = set()
    if not urls:
        urls.add(f"{STATIC_BASE}/{region}/Script/{script_id[:2]}/{script_id[:4]}/{script_id}.txt")
    return urls


def script_urls_for_quest(region: str, quest_id: str, offline: bool = False) -> Set[str]:
    return collect_script_urls(
        fetch_json(f"{API_BASE}/nice/{region}/quest/{quest_id}", offline=offline)
    )


def script_urls_for_war(
    region: str, war_id: str, log_fn: LogFn = log, offline: bool = False
) -> Set[str]:
    data = fetch_json(f"{API_BASE}/nice/{region}/war/{war_id}", offline=offline)
    urls = collect_script_urls(data)
    if urls:
        return urls
    quest_ids: Set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            if "id" in node and node.get("type") in {"free", "main", "event"}:
                quest_ids.add(str(node["id"]))
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(data)
    for quest_id in sorted(quest_ids):
        try:
            urls.update(script_urls_for_quest(region, quest_id, offline=offline))
        except requests.RequestException as error:
            log_fn(f"[war] Could not read quest {quest_id}: {error}")
    return urls


def script_urls_for_all_wars(
    region: str,
    cache_dir: str,
    refresh: bool,
    log_fn: LogFn = log,
    offline: bool = False,
) -> Tuple[Set[str], list]:
    data, filename = load_war_export(region, cache_dir, refresh, log_fn=log_fn, offline=offline)
    urls = collect_script_urls(data) | collect_all_txt_urls(data)
    log_fn(f"[all-wars] {filename}: {len(urls)} unique script URLs.")
    return urls, data


def script_urls_for_all_scripts(
    region: str,
    cache_dir: str,
    refresh: bool,
    log_fn: LogFn = log,
    offline: bool = False,
) -> Tuple[Set[str], list, list]:
    war_urls, war_data = script_urls_for_all_wars(region, cache_dir, refresh, log_fn=log_fn, offline=offline)
    nice_servants = load_nice_servant_export(region, cache_dir, refresh, log_fn=log_fn, offline=offline)
    servant_urls = collect_all_txt_urls(nice_servants)
    urls = war_urls | servant_urls
    log_fn(f"[all-scripts] war {len(war_urls)} + servant-export {len(servant_urls)} = {len(urls)} scripts.")
    return urls, war_data, nice_servants


# ---------------------------------------------------------------------------
# Raw-script cache
# ---------------------------------------------------------------------------

def cache_path_for_url(cache_root: Path, url: str) -> Path:
    if not _is_allowed_static_url(url):
        raise ValueError("Blocked script URL: only https://static.atlasacademy.io scripts are allowed.")
    root = Path(cache_root).resolve()
    parsed_path = urlparse(url).path.lstrip("/")
    if not parsed_path or parsed_path.endswith("/"):
        candidate = root / (hashlib.sha1(url.encode("utf-8")).hexdigest() + ".txt")
    else:
        parts = [part for part in parsed_path.split("/") if part]
        if any(part in (".", "..") or "\\" in part or ":" in part for part in parts):
            raise ValueError("Unsafe script cache path.")
        candidate = (root.joinpath(*parts)).resolve()
    if candidate == root or not candidate.is_relative_to(root):
        raise ValueError("Script cache path escapes the cache directory.")
    return candidate


def load_one_script(item: Tuple[str, str, bool]) -> Tuple[str, Optional[str], Optional[str]]:
    url, cache_directory, offline = item
    try:
        destination = cache_path_for_url(Path(cache_directory), url)
    except ValueError as error:
        return url, None, str(error)
    try:
        if destination.exists():
            try:
                return url, destination.read_text(encoding="utf-8"), None
            except (OSError, UnicodeDecodeError) as read_error:
                if offline:
                    return url, None, f"offline (cached script unreadable: {read_error})"
                try:
                    destination.unlink()
                except OSError:
                    pass
        if offline:
            return url, None, "offline (not cached)"
        if not _is_allowed_static_url(url):
            return url, None, "blocked URL (only https://static.atlasacademy.io scripts are allowed)"
        response = _get_session().get(url, timeout=60, allow_redirects=False)
        if response.is_redirect or 300 <= response.status_code < 400:
            return url, None, "redirect blocked (script host must not redirect)"
        response.raise_for_status()
        response.encoding = "utf-8"
        text = response.text
        _atomic_write_text(destination, text)
        return url, text, None
    except Exception as error:
        return url, None, str(error)


def iter_loaded_scripts(
    urls: Iterable[str],
    cache_directory: str,
    workers: int,
    label: str = "scripts",
    failures: Optional[List[Tuple[str, str]]] = None,
    quiet_errors: bool = False,
    log_fn: LogFn = log,
    progress_fn: Optional[ProgressFn] = None,
    cancel_event: Optional[threading.Event] = None,
    offline: bool = False,
):
    ordered = sorted(set(urls))
    total = len(ordered)
    if total == 0:
        return
    if progress_fn:
        progress_fn(0, total, label)

    max_workers = max(1, workers)
    max_in_flight = max(max_workers * 4, 32)
    url_iter = iter(ordered)
    pool = ThreadPoolExecutor(max_workers=max_workers)
    pending = deque()
    offline_skipped = 0

    try:
        for _ in range(min(max_in_flight, total)):
            if cancel_event and cancel_event.is_set():
                raise CancelledError("Extraction cancelled by user.")
            pending.append(pool.submit(load_one_script, (next(url_iter), cache_directory, offline)))

        index = 0
        while pending:
            future = pending.popleft()
            while True:
                if cancel_event and cancel_event.is_set():
                    raise CancelledError("Extraction cancelled by user.")
                try:
                    url, text, error = future.result(timeout=0.2)
                    break
                except (FuturesTimeoutError, TimeoutError):
                    continue

            next_url = next(url_iter, None)
            if next_url is not None and not (cancel_event and cancel_event.is_set()):
                pending.append(pool.submit(load_one_script, (next_url, cache_directory, offline)))

            index += 1
            if index == 1 or index % 1000 == 0 or index == total:
                log_fn(f"[{label}] {index}/{total}")
            if progress_fn and (index == 1 or index % 25 == 0 or index == total):
                progress_fn(index, total, label)
            if error:
                if error == "offline (not cached)":
                    offline_skipped += 1
                elif not quiet_errors:
                    log_fn(f"[skip] {url}: {error}")
                if failures is not None:
                    failures.append((url, error))
                continue
            if text is not None:
                yield url, text
        if offline_skipped:
            log_fn(f"[offline] Skipped {offline_skipped} uncached script(s) in {label}.")
    finally:
        if cancel_event and cancel_event.is_set():
            for future in pending:
                future.cancel()
            pool.shutdown(wait=False)
        else:
            pool.shutdown(wait=True)


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _write_output(path: Path, text: str, evidence: Optional[dict]) -> None:
    _atomic_write_text(path, text)
    if evidence is not None and path.suffix.lower() == ".txt":
        evidence["manifest"]["txt_sha256"] = archive.fingerprint(text.encode("utf-8"))
        _atomic_write_json(archive.companion(path), evidence)


def write_lines(
    lines: List[str],
    filename: Optional[str],
    what: str = "lines",
    log_fn: LogFn = log,
    evidence: Optional[dict] = None,
) -> None:
    output = "\n".join(lines) if lines else "(no matching lines found)"
    if filename:
        _write_output(Path(filename), output + "\n", evidence)
        log_fn(f"Wrote {len(lines)} {what} to {filename}")
    elif sys.stdout is not None:
        print(output)


def sibling_file(out: Optional[str], suffix: str) -> Optional[str]:
    if not out:
        return None
    path = Path(out)
    return str(path.with_name(path.stem + suffix + path.suffix))


def script_id_from_url(url: str) -> str:
    return Path(urlparse(url).path).stem


# ---------------------------------------------------------------------------
# Voice lines (My Room, battle, etc.)
# ---------------------------------------------------------------------------

BATTLE_VOICE_TYPES = {"battle", "treasureDevice"}
MYROOM_VOICE_TYPES = {"home", "firstGet", "growth", "eventShop", "eventReward"}


def get_form_names_for_record(record: dict) -> Dict[int, dict]:
    asc_add = record.get("ascensionAdd", {}) or {}
    vp_map = asc_add.get("voicePrefix", {}).get("ascension", {}) or {}
    name_map = asc_add.get("overWriteServantName", {}).get("ascension", {}) or {}
    default_name = record.get("name", "(unnamed)")

    prefix_to_asc = defaultdict(list)
    for asc_str, vp in vp_map.items():
        name = name_map.get(asc_str) or default_name
        prefix_to_asc[vp].append((int(asc_str), name))

    form_info: Dict[int, dict] = {}
    for vp, asc_list in prefix_to_asc.items():
        names = list(dict.fromkeys(n for _, n in asc_list))
        stages = sorted(num + 1 for num, _ in asc_list)
        stage_desc = f"Stage {stages[0]}-{stages[-1]}" if len(stages) > 1 else f"Stage {stages[0]}"
        form_name = names[0] if names else default_name
        label = f"{form_name} ({stage_desc})"
        form_info[vp] = {
            "name": form_name,
            "all_names": names,
            "stage_desc": stage_desc,
            "label": label,
        }
    return form_info


def voice_lines_for_servant(
    region: str,
    servant_id: str,
    cache_dir: str,
    refresh: bool,
    voice_filter: Optional[str] = None,
    excluded_names: Optional[Set[str]] = None,
    include_myroom: bool = True,
    include_battle: bool = True,
    log_fn: LogFn = log,
    offline: bool = False,
    voice_records: Optional[List[dict]] = None,
    line_offset: int = 0,
) -> List[str]:
    record = load_servant_record(
        region, servant_id, cache_dir, refresh, lore=True, log_fn=log_fn, offline=offline
    )
    profile = record.get("profile", {}) or {}
    form_info = get_form_names_for_record(record)
    excluded = {n.casefold() for n in (excluded_names or set())}

    rows: List[str] = [f"# {servant_label(record)}"]
    count = 0
    seen_text: Dict[str, int] = {}
    performances = []

    for group in profile.get("voices", []) or []:
        if not isinstance(group, dict):
            continue
        group_type = group.get("type", "?")
        prefix = group.get("voicePrefix", 0)

        is_battle = group_type in BATTLE_VOICE_TYPES
        if is_battle and not include_battle:
            continue
        if not is_battle and not include_myroom:
            continue

        info = form_info.get(prefix)
        form_label = info["label"] if info else (f"form {prefix}" if prefix else "")
        form_names = info["all_names"] if info else [record.get("name", "")]

        if any(ex in n.casefold() or n.casefold() in ex for ex in excluded for n in form_names if ex):
            continue

        if voice_filter:
            vf = str(voice_filter).strip().casefold()
            if vf.isdigit():
                if len(form_info) > 1 and int(vf) != prefix:
                    continue
            else:
                if (not any(vf in n.casefold() for n in form_names)
                        and vf not in (info["stage_desc"].casefold() if info else "")):
                    continue

        section: List[str] = []
        for voice in group.get("voiceLines", []) or []:
            if not isinstance(voice, dict):
                continue
            title = voice.get("overwriteName") or voice.get("name") or ""
            subtitle = voice.get("subtitle") or ""
            text_parts = voice.get("text") or []
            text = clean_text(subtitle) if subtitle else clean_text(
                " ".join(p for p in text_parts if isinstance(p, str))
            )
            if voice_records is not None:
                # Preserve distinct performances even when they share one TXT row.
                assets = [url for url in (voice.get("audioAssets") or [])
                          if isinstance(url, str) and _is_allowed_static_url(url)
                          and not any(c in url for c in "?#@\\")]
                performances.append({
                    "region": region, "servant_id": str(servant_id), "servant_name": record.get("name"),
                    "voice_group": group_type, "voice_prefix": prefix, "form_label": form_label,
                    "category": clean_text(str(title)) or group_type, "subtitle": subtitle,
                    "original_text": clean_text(" ".join(p for p in text_parts if isinstance(p, str))) or text,
                    "text": text, "translation_origin": archive.origin(region),
                    "audio_assets": assets, "delay": voice.get("delay") or [],
                    "conds": voice.get("conds") or [], "play_conds": voice.get("playConds") or [],
                    "line_index": seen_text.get(text, line_offset + len(rows) + 2 + len(section)) if text else None,
                })
            if not text or text in seen_text:
                continue
            seen_text[text] = line_offset + len(rows) + 2 + len(section)
            section.append(f"[{clean_text(str(title)) or group_type}] {text}")

        if section:
            rows.append("")
            header = f"## {group_type}"
            if form_label:
                header += f" - {form_label}"
            rows.append(header)
            rows.extend(section)
            count += len(section)

    if voice_records is not None:
        voice_records.extend(performances)
    log_fn(f"[voices] {count} voice lines for servant {servant_id}.")
    return rows


# ---------------------------------------------------------------------------
# Built-in auto-translator (uses 3-Layer Dynamic Glossary — zero hardcoding)
# ---------------------------------------------------------------------------

_RE_QUOTE_LINE = re.compile(r"^\[([^\]]+)\](?:\s*\[(\d+|offscreen)\])?\s*(.*)$")
_RE_DEBUG_SUFFIX = re.compile(r"(\s+\[chara_id:[^\]]*\](?:\s+\[[^\]]*\])*)$")
_VOICE_HEADER_TYPES = "|".join(
    re.escape(t) for t in sorted(BATTLE_VOICE_TYPES | MYROOM_VOICE_TYPES, key=len, reverse=True)
)
_RE_VOICE_HEADER = re.compile(
    rf"^({_VOICE_HEADER_TYPES})\s+-\s+(.+?)(\s+\(Stage\s+\d+(?:-\d+)?\)|\s+\(form\s+\d+\))?$",
    re.IGNORECASE,
)
_MASTER_TOKEN = "XMASTERX"


def _lang_spec(target_lang: str) -> dict:
    if target_lang in TARGET_LANGUAGES:
        return TARGET_LANGUAGES[target_lang]
    low = (target_lang or "en").strip().lower()
    for key, spec in TARGET_LANGUAGES.items():
        if key.lower() == low:
            return spec
    return {"google": target_lang or "en", "deepl": (target_lang or "EN-US").upper(),
            "llm": target_lang or "English", "label": target_lang or "English"}


def _protect_placeholders(text: str) -> str:
    return text.replace("{Master}", _MASTER_TOKEN)


def _restore_placeholders(text: str) -> str:
    return re.sub(r"xmasterx", "{Master}", text, flags=re.IGNORECASE)


def _translate_google_free(texts: List[str], target_lang: str = "en") -> List[str]:
    session = _get_session()

    def call_one(payload: str) -> str:
        resp = session.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t", "q": payload},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        return "".join(part[0] for part in (data[0] or []) if part and part[0])

    if len(texts) == 1:
        return [call_one(texts[0])]

    joined = "\n".join(texts)
    translated = call_one(joined)
    lines = translated.splitlines()
    if len(lines) == len(texts):
        return lines
    results = []
    for item in texts:
        results.append(call_one(item))
        time.sleep(0.08)
    return results


def _translate_deepl(texts: List[str], api_key: str, target_lang: str = "EN-US") -> List[str]:
    key = api_key.strip()
    if not key:
        raise ValueError("Enter your DeepL API key first.")
    endpoint = "https://api-free.deepl.com/v2/translate" if key.endswith(":fx") else "https://api.deepl.com/v2/translate"
    resp = _get_session().post(
        endpoint,
        headers={"Authorization": f"DeepL-Auth-Key {key}", "Content-Type": "application/json"},
        json={"text": texts, "target_lang": target_lang.upper()},
        timeout=60,
    )
    if resp.status_code == 403:
        raise RuntimeError("DeepL rejected the API key (403 Forbidden).")
    if resp.status_code == 456:
        raise RuntimeError("DeepL character quota exceeded (456).")
    resp.raise_for_status()
    data = resp.json()
    return [item["text"] for item in data.get("translations", [])]


def _translate_openai_compat(
    texts: List[str],
    base_url: str,
    model: str,
    api_key: str = "",
    target_lang: str = "English",
    glossary_hints: Optional[Dict[str, str]] = None,
    offline: bool = False,
) -> List[str]:
    url = base_url.strip().rstrip("/")
    if not url:
        raise ValueError("Enter the Local AI / OpenAI-compatible base URL (e.g. http://localhost:11434/v1).")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"

    hint_lines = ""
    if glossary_hints:
        sample = list(glossary_hints.items())[:40]
        hint_lines = " Preferred glossary terms: " + ", ".join(f"{k}={v}" for k, v in sample) + "."

    numbered = "\n".join(f"{i + 1}|||{t}" for i, t in enumerate(texts))
    system_prompt = (
        f"You are translating Fate/Grand Order game dialogue into natural {target_lang}. "
        f"Keep character personality, tone, and standard FGO terms. Keep the token {_MASTER_TOKEN} unchanged.{hint_lines} "
        "Return ONLY the translated lines in the exact same 'N|||translation' format with one line per input."
    )
    resp = _get_session().post(
        url,
        headers=headers,
        json={
            "model": model.strip() or "llama3.1",
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": numbered},
            ],
        },
        timeout=180,
        allow_redirects=not offline,
    )
    if offline and (resp.is_redirect or 300 <= resp.status_code < 400):
        raise RuntimeError("Offline mode blocked a redirect from the local LLM endpoint.")
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"].strip()

    parsed: Dict[int, str] = {}
    for line in content.splitlines():
        m = re.match(r"^\s*(\d+)\s*\|\|\|\s*(.*)$", line)
        if m:
            parsed[int(m.group(1)) - 1] = m.group(2).strip()
    if len(parsed) == len(texts):
        return [parsed[i] for i in range(len(texts))]

    raw_lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    if len(raw_lines) == len(texts):
        return [re.sub(r"^\d+[\.\):]\s*", "", ln) for ln in raw_lines]
    raise RuntimeError(
        f"Model returned {len(raw_lines)} lines for a {len(texts)}-line batch. Try a different model."
    )


def _is_localhost_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        return host in ("localhost", "127.0.0.1", "::1")
    except Exception:  # noqa: BLE001
        return False


def translate_lines_list(
    raw_lines: List[str],
    engine: str = "google",
    cache_dir: str = ".fgo_cache",
    target_lang: str = "en",
    api_key: str = "",
    llm_url: str = "http://localhost:11434/v1",
    llm_model: str = "llama3.1",
    bilingual: bool = False,
    translate_speakers: bool = True,
    on_log: LogFn = log,
    on_progress: Optional[ProgressFn] = None,
    cancel_event: Optional[threading.Event] = None,
    offline: bool = False,
    translation_map: Optional[dict] = None,
) -> Tuple[List[str], int]:
    """Translate quote/voice/chapter-header lines using the dynamic 3-layer glossary + local cache."""
    spec = _lang_spec(target_lang)
    glossary_full = get_combined_glossary(cache_dir, target_lang)
    speaker_map = {k: v["target"] for k, v in glossary_full.items()}
    custom_terms = {k: v["target"] for k, v in glossary_full.items() if v.get("source") == "custom"}

    cache_file = Path(cache_dir) / "translations" / f"{slugify(engine)}_{slugify(spec['google'])}.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        trans_cache: Dict[str, str] = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    except Exception:  # noqa: BLE001
        trans_cache = {}

    _check_cancel(cancel_event)
    parsed_rows: List[Tuple[str, str, str, str, str]] = []
    unique_texts: List[str] = []
    seen_unique: Set[str] = set()
    unique_speakers: List[str] = []
    seen_speakers: Set[str] = set()

    def queue_text(val: str) -> None:
        if val and val not in seen_unique:
            seen_unique.add(val)
            unique_texts.append(val)

    def queue_speaker(spk: str) -> None:
        spk_norm = unicodedata.normalize("NFKC", spk).strip()
        if spk and spk not in seen_speakers:
            if spk_norm not in speaker_map and not is_masked_name(spk_norm) and spk_norm != "{Master}":
                seen_speakers.add(spk)
                unique_speakers.append(spk)

    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            parsed_rows.append(("raw", "", "", line, ""))
            continue
        if stripped.startswith("## "):
            header_body = stripped[3:].strip()
            if not header_body:
                parsed_rows.append(("raw", "", "", line, ""))
                continue
            vm = _RE_VOICE_HEADER.match(header_body)
            if vm:
                vtype, vname, vsuffix = vm.group(1), vm.group(2).strip(), vm.group(3) or ""
                parsed_rows.append(("voice_header", vtype, "", vname, vsuffix))
                queue_speaker(vname)
            elif " — " in header_body:
                war_part, quest_part = header_body.split(" — ", 1)
                war_part, quest_part = war_part.strip(), quest_part.strip()
                parsed_rows.append(("chapter_split", war_part, "", quest_part, header_body))
                queue_text(war_part)
                queue_text(quest_part)
            else:
                parsed_rows.append(("chapter_header", "", "", header_body, ""))
                queue_text(header_body)
            continue
        if stripped.startswith("#"):
            parsed_rows.append(("raw", "", "", line, ""))
            continue

        debug_suffix = ""
        work_line = line
        dm = _RE_DEBUG_SUFFIX.search(work_line)
        if dm:
            debug_suffix = dm.group(1)
            work_line = work_line[:dm.start()]

        m = _RE_QUOTE_LINE.match(work_line)
        if m:
            spk, spk_id, body = m.group(1), (m.group(2) or ""), m.group(3)
            parsed_rows.append(("quote", spk, spk_id, body, debug_suffix))
            if translate_speakers:
                queue_speaker(spk)
            if body:
                queue_text(body)
        else:
            parsed_rows.append(("text", "", "", work_line, debug_suffix))
            queue_text(stripped)

    to_translate: List[str] = []
    for spk in unique_speakers:
        if spk not in trans_cache:
            to_translate.append(spk)
    for body in unique_texts:
        if body not in trans_cache:
            to_translate.append(body)

    cached_count = (len(unique_texts) + len(unique_speakers)) - len(to_translate)
    on_log(
        f"[translate] {len(raw_lines)} lines ({len(unique_texts)} unique) -> {spec['label']} via {engine}: "
        f"{len(to_translate)} new, {cached_count} cached ({len(speaker_map)} glossary terms active)."
    )

    block_remote = offline and not (engine == "llm" and _is_localhost_url(llm_url))
    if block_remote and to_translate:
        on_log(
            f"[offline] Skipping {len(to_translate)} uncached string(s) for remote engine '{engine}' "
            f"(using {cached_count} cached translations + glossary)."
        )
        to_translate = []

    def run_batch(batch_src: List[str]) -> List[str]:
        protected = [_protect_placeholders(t) for t in batch_src]
        if engine == "google":
            out = _translate_google_free(protected, target_lang=spec["google"])
        elif engine == "deepl":
            out = _translate_deepl(protected, api_key=api_key, target_lang=spec["deepl"])
        elif engine == "llm":
            out = _translate_openai_compat(
                protected, base_url=llm_url, model=llm_model, api_key=api_key,
                target_lang=spec["llm"], glossary_hints=custom_terms or None,
                offline=offline,
            )
        else:
            raise ValueError(f"Unknown translation engine: {engine}")
        return [_restore_placeholders(t) for t in out]

    max_items = 15 if engine == "google" else (35 if engine == "deepl" else 12)
    max_chars = 1600 if engine == "google" else (6000 if engine == "deepl" else 2200)

    batches: List[List[str]] = []
    cur: List[str] = []
    cur_chars = 0
    for item in to_translate:
        if cur and (len(cur) >= max_items or cur_chars + len(item) > max_chars):
            batches.append(cur)
            cur, cur_chars = [], 0
        cur.append(item)
        cur_chars += len(item)
    if cur:
        batches.append(cur)

    total_new = len(to_translate)
    done_new = 0
    if on_progress:
        on_progress(0, max(total_new, 1), f"translate -> {spec['label']} ({engine})")

    cache_dirty = False
    last_cache_write = time.monotonic()
    try:
        for batch_idx, batch in enumerate(batches, 1):
            _check_cancel(cancel_event)
            translated = run_batch(batch)
            for src_item, dst_item in zip(batch, translated):
                trans_cache[src_item] = dst_item
                cache_dirty = True
            _check_cancel(cancel_event)
            done_new += len(batch)
            if on_progress:
                on_progress(done_new, total_new, f"translate -> {spec['label']} ({engine})")
            if batch_idx % 5 == 0 or done_new == total_new:
                on_log(f"[translate] {done_new}/{total_new} unique strings translated.")
            if cache_dirty and (time.monotonic() - last_cache_write >= 30.0 or done_new == total_new):
                _atomic_write_json(cache_file, trans_cache)
                cache_dirty = False
                last_cache_write = time.monotonic()
            if engine == "google" and done_new < total_new:
                time.sleep(0.25)
    finally:
        if cache_dirty:
            _atomic_write_json(cache_file, trans_cache)

    def resolve_speaker(spk: str) -> str:
        spk_norm = unicodedata.normalize("NFKC", spk).strip()
        if spk_norm in speaker_map:
            return speaker_map[spk_norm]
        if is_masked_name(spk_norm):
            return "???"
        if spk_norm == "{Master}":
            return "{Master}"
        return trans_cache.get(spk, spk)

    out_lines: List[str] = []
    for source_index, (kind, spk, spk_id, body, extra) in enumerate(parsed_rows):
        if kind == "raw":
            out_lines.append(body)
        elif kind == "voice_header":
            tr_name = resolve_speaker(body)
            out_lines.append(f"## {spk} - {tr_name}{extra}")
        elif kind == "chapter_split":
            tr_war = trans_cache.get(spk, spk)
            tr_quest = trans_cache.get(body, body)
            tr_full = f"{tr_war} — {tr_quest}" if tr_quest else tr_war
            if bilingual and tr_full != extra:
                out_lines.append(f"## {tr_full} ({extra})")
            else:
                out_lines.append(f"## {tr_full}")
        elif kind == "chapter_header":
            tr_hdr = trans_cache.get(body, body)
            if bilingual and tr_hdr != body:
                out_lines.append(f"## {tr_hdr} ({body})")
            else:
                out_lines.append(f"## {tr_hdr}")
        elif kind == "quote":
            tr_spk = resolve_speaker(spk) if translate_speakers else spk
            tr_body = trans_cache.get(body, body) if body else ""
            if translation_map is not None:
                # Cache misses retain source provenance, even in a bilingual file.
                translation_map[source_index] = (len(out_lines), len(out_lines) + int(bilingual),
                                                 tr_body, bool(body and body in trans_cache))
            id_tag = f" [{spk_id}]" if spk_id else ""
            if bilingual:
                out_lines.append(f"[{spk}]{id_tag} {body}{extra}")
                out_lines.append(f"[{tr_spk}]{id_tag} {tr_body}")
                out_lines.append("")
            else:
                out_lines.append(f"[{tr_spk}]{id_tag} {tr_body}{extra}")
        else:
            tr_body = trans_cache.get(body.strip(), body)
            if bilingual:
                out_lines.append(body + extra)
                out_lines.append(tr_body)
                out_lines.append("")
            else:
                out_lines.append(tr_body + extra)

    _check_cancel(cancel_event)
    return out_lines, done_new


def translate_quote_file(
    input_path: str,
    output_path: Optional[str] = None,
    engine: str = "google",
    cache_dir: str = ".fgo_cache",
    target_lang: str = "en",
    api_key: str = "",
    llm_url: str = "http://localhost:11434/v1",
    llm_model: str = "llama3.1",
    bilingual: bool = False,
    translate_speakers: bool = True,
    on_log: LogFn = log,
    on_progress: Optional[ProgressFn] = None,
    cancel_event: Optional[threading.Event] = None,
    offline: bool = False,
) -> dict:
    src_path = Path(input_path)
    if not src_path.exists():
        raise FileNotFoundError(f"File not found: {src_path}")

    lang_tag = slugify(_lang_spec(target_lang)["google"])
    out_path = Path(output_path) if output_path else Path(sibling_file(str(src_path), f"_{lang_tag}") or f"{src_path}_{lang_tag}.txt")
    source = src_path.read_bytes()
    raw_lines = source.decode("utf-8").splitlines()
    evidence = archive.verified(src_path, source) if src_path.suffix.lower() == ".txt" else None
    translation_map = {}

    out_lines, done_new = translate_lines_list(
        raw_lines=raw_lines,
        translation_map=translation_map if evidence else None,
        engine=engine,
        cache_dir=cache_dir,
        target_lang=target_lang,
        api_key=api_key,
        llm_url=llm_url,
        llm_model=llm_model,
        bilingual=bilingual,
        translate_speakers=translate_speakers,
        on_log=on_log,
        on_progress=on_progress,
        cancel_event=cancel_event,
        offline=offline,
    )

    _check_cancel(cancel_event)
    if evidence:
        key = "voices" if evidence["manifest"]["kind"] == "voices" else "story"
        evidence[key] = archive.translated(evidence[key], translation_map)
    _write_output(out_path, "\n".join(out_lines) + "\n", evidence)
    on_log(f"[translate] Saved translated file to {out_path}")
    return {"out": str(out_path), "translated_new": done_new, "total_lines": len(raw_lines)}


# ---------------------------------------------------------------------------
# Line classification
# ---------------------------------------------------------------------------

CONFIRMED, REVIEW, REJECTED, EXCLUDED, IGNORED = "confirmed", "review", "rejected", "excluded", "ignored"


def classify_line(entry, allowed_ids, excluded_ids, aliases, excluded_names, case_sensitive, include_offscreen=True):
    key = entry.speaker if case_sensitive else entry.speaker.casefold()
    binding_key = normalize_name(entry.binding_name, case_sensitive)
    name_ok = key in aliases
    masked = is_masked_name(key)

    if key in excluded_names:
        return EXCLUDED, f"name '{entry.speaker}' excluded"
    if entry.chara_id in excluded_ids and (entry.confidence == "slot" or names_compatible(binding_key, key)):
        return EXCLUDED, f"figure {entry.chara_id} excluded"

    id_ok = entry.chara_id in allowed_ids
    if id_ok and entry.confidence == "slot":
        if name_ok or masked:
            return CONFIRMED, "slot"
        return REVIEW, f"this character's figure {entry.chara_id} is talking but the name is '{entry.speaker}'"
    if id_ok and entry.confidence == "talk":
        if name_ok or masked or names_compatible(binding_key, key):
            return CONFIRMED, "talk"
        return REVIEW, f"this character's figure {entry.chara_id} is on screen but the name is '{entry.speaker}'"
    if name_ok:
        if entry.chara_id is None:
            if include_offscreen:
                return CONFIRMED, "offscreen (no figure)"
            return REVIEW, "no figure on this line"
        if entry.confidence == "talk" and not names_compatible(binding_key, key):
            if include_offscreen:
                return CONFIRMED, "offscreen"
            return REVIEW, f"on-screen figure {entry.chara_id} is '{entry.binding_name}', speaker is probably off screen"
        return REJECTED, f"figure {entry.chara_id} ('{entry.binding_name}')"
    return IGNORED, ""


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------

PROFILE_KEYS = (
    "servant_ids", "chara_ids", "exclude_chara_ids", "exclude_names", "aliases",
    "voice_myroom", "voice_battle", "voice_lines", "voice_form",
    "include_offscreen", "include_source", "include_chara_id", "promote_same_script",
    "include_jp_catchup", "group_by_chapter", "deduplicate",
    "story_figures", "label", "notes",
)


_PROFILE_NAME_RE = re.compile(r"^[a-z0-9_]+$")


def is_valid_profile_name(name: str) -> bool:
    return bool(_PROFILE_NAME_RE.fullmatch(str(name or "")))


def profile_path(name: str) -> Path:
    name = str(name or "")
    if not is_valid_profile_name(name):
        raise ValueError("Profile names may only contain lowercase letters, digits, and underscores.")
    path = (PROFILES_DIR / f"{name}.json").resolve()
    if path.parent != PROFILES_DIR.resolve():
        raise ValueError("Unsafe profile path.")
    return path


def list_profiles() -> List[str]:
    if not PROFILES_DIR.exists():
        return []
    return sorted(p.stem for p in PROFILES_DIR.glob("*.json"))


def load_profile(name: str, log_fn: LogFn = log) -> dict:
    path = profile_path(name)
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object.")
    log_fn(f"[profile] Loaded {path}")
    return data


def save_profile(name: str, data: dict, log_fn: LogFn = log) -> Path:
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    path = profile_path(name)
    clean = {
        k: data[k]
        for k in PROFILE_KEYS
        if k in data and data[k] is not None and data[k] != [] and data[k] != ""
    }
    _atomic_write_json(path, clean, indent=2)
    log_fn(f"[profile] Saved {path}")
    return path


def slugify(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    value = re.sub(r"[^a-z0-9]+", "_", value).strip("_")
    return value or "servant"


# ---------------------------------------------------------------------------
# Extraction config & core runner
# ---------------------------------------------------------------------------

@dataclass
class ExtractionConfig:
    region: str = "NA"
    cache_dir: str = ".fgo_cache"
    refresh_metadata: bool = False
    offline: bool = False
    workers: int = 6

    profile: Optional[str] = None
    save_profile: bool = False

    servant_ids: List[str] = field(default_factory=list)
    chara_ids: List[str] = field(default_factory=list)
    exclude_chara_ids: List[str] = field(default_factory=list)
    exclude_names: List[str] = field(default_factory=list)
    aliases: List[str] = field(default_factory=list)
    no_auto_alias: bool = False
    story_figures: str = "auto"

    voice_myroom: bool = False
    voice_battle: bool = False
    voice_form: str = ""

    include_offscreen: bool = True
    promote_same_script: bool = False
    write_rejected: bool = False
    case_sensitive: bool = False
    require_chara_ids: List[str] = field(default_factory=list)
    group_by_chapter: bool = False
    deduplicate: bool = False

    include_jp_catchup: bool = False
    translate_engine: str = "google"
    translate_api_key: str = ""
    translate_llm_url: str = "http://localhost:11434/v1"
    translate_llm_model: str = "llama3.1"
    translate_bilingual: bool = False

    all_scripts: bool = False
    all_wars: bool = False
    linked_only: bool = False
    search: Optional[str] = None
    script: Optional[str] = None
    quest: Optional[str] = None
    war: Optional[str] = None
    servant: Optional[str] = None
    all_wars_plus_servant: Optional[str] = None
    extra_scripts: List[str] = field(default_factory=list)
    url_contains: Optional[str] = None

    list_speakers: bool = False
    list_aliases_for_id: Optional[str] = None

    out: Optional[str] = None
    review_out: Optional[str] = None
    report: Optional[str] = None
    include_source: bool = False
    include_chara_id: bool = False


def profile_from_config(config: ExtractionConfig, records: List[dict]) -> dict:
    label = " + ".join(f"{r.get('name')} ({r.get('className')})" for r in records)
    if not label:
        label = ", ".join(config.aliases or config.chara_ids)
    return {
        "label": label,
        "servant_ids": list(config.servant_ids),
        "chara_ids": list(config.chara_ids),
        "exclude_chara_ids": list(config.exclude_chara_ids),
        "exclude_names": list(config.exclude_names),
        "aliases": list(config.aliases),
        "voice_myroom": bool(config.voice_myroom),
        "voice_battle": bool(config.voice_battle),
        "voice_form": str(config.voice_form or ""),
        "include_offscreen": bool(config.include_offscreen),
        "include_source": bool(config.include_source),
        "include_chara_id": bool(config.include_chara_id),
        "promote_same_script": bool(config.promote_same_script),
        "include_jp_catchup": bool(config.include_jp_catchup),
        "group_by_chapter": bool(config.group_by_chapter),
        "deduplicate": bool(config.deduplicate),
        "story_figures": config.story_figures if config.story_figures != "auto" else "",
    }


def apply_profile_to_args(args, profile: dict) -> None:
    if not args.servant_id and profile.get("servant_ids"):
        args.servant_id = [str(x) for x in profile["servant_ids"]]
    if not args.chara_id and profile.get("chara_ids"):
        args.chara_id = [str(x) for x in profile["chara_ids"]]
    if not args.exclude_chara_id and profile.get("exclude_chara_ids"):
        args.exclude_chara_id = [str(x) for x in profile["exclude_chara_ids"]]
    if not args.exclude_name and profile.get("exclude_names"):
        args.exclude_name = list(profile["exclude_names"])
    if not args.alias and profile.get("aliases"):
        args.alias = list(profile["aliases"])

    if not (args.voice_lines or args.voice_myroom or args.voice_battle):
        if "voice_myroom" in profile or "voice_battle" in profile:
            args.voice_myroom = bool(profile.get("voice_myroom", False))
            args.voice_battle = bool(profile.get("voice_battle", False))
        elif profile.get("voice_lines"):
            args.voice_myroom = True
            args.voice_battle = True

    if profile.get("promote_same_script"):
        args.promote_same_script = True
    if profile.get("include_jp_catchup"):
        args.jp_catchup = True
    if profile.get("group_by_chapter"):
        args.group_chapters = True
    if profile.get("deduplicate"):
        args.deduplicate = True
    if args.story_figures == "auto" and profile.get("story_figures") in ("all", "none"):
        args.story_figures = profile["story_figures"]
    if not args.voice_form and profile.get("voice_form"):
        args.voice_form = str(profile["voice_form"])
    if args.include_offscreen is None and "include_offscreen" in profile:
        args.include_offscreen = bool(profile["include_offscreen"])
    if not args.include_source and profile.get("include_source"):
        args.include_source = True
    if not args.include_chara_id and profile.get("include_chara_id"):
        args.include_chara_id = True


def _check_cancel(cancel_event: Optional[threading.Event]) -> None:
    if cancel_event and cancel_event.is_set():
        raise CancelledError("Extraction cancelled by user.")


def apply_figure_overrides(allowed_ids, dropped_figures, forced_ids, excluded_ids):
    """Explicit exclusion wins over force; force wins over story-mode defaults."""
    for cid in forced_ids:
        dropped_figures.pop(cid, None)
        allowed_ids[cid] = "--chara-id (forced)"
    for fid in excluded_ids:
        if fid in allowed_ids:
            dropped_figures[fid] = "--exclude-chara-id"
            del allowed_ids[fid]


def resolve_identity(
    allowed_ids, excluded_ids, dropped_figures, figure_owners, selected_ids,
    forced_set, id_to_names, name_to_ids, user_aliases, auto_alias_keys,
    excluded_names, selected_variant_tags, story_figures, case_sensitive=False,
):
    """Refine the three figure collections in place and return alias decisions."""
    learned: Set[str] = set()
    ambiguous_aliases: Dict[str, List[str]] = {}

    def owned_by_other(fid: str) -> Optional[str]:
        owners = figure_owners.get(str(fid))
        if owners:
            if owners & selected_ids:
                return None
            return sorted(owners)[0]
        return None

    # Drop any figure belonging exclusively to another (unselected) servant
    for fid, origin in list(allowed_ids.items()):
        other = owned_by_other(fid)
        if other and not origin.startswith("--chara-id"):
            dropped_figures[fid] = f"figure belongs to unselected servant {other}"
            del allowed_ids[fid]

    # Also proactively exclude figures of other variants that share our aliases (e.g. other Artorias)
    if selected_ids and figure_owners:
        for fid, owners in figure_owners.items():
            if fid in allowed_ids or fid in forced_set or (owners & selected_ids):
                continue
            for bname in id_to_names.get(fid, {}):
                bkey = normalize_name(bname, case_sensitive)
                if bkey in (user_aliases | auto_alias_keys):
                    excluded_ids.add(fid)
                    break

    trusted_names = set(user_aliases | auto_alias_keys)
    for fid, origin in allowed_ids.items():
        if is_story_origin(origin):
            continue
        for name in id_to_names.get(fid, {}):
            key = normalize_name(name, case_sensitive)
            if key and not is_masked_name(key) and key not in GENERIC_NAMES:
                trusted_names.add(key)

    if story_figures == "auto":
        for fid, reason in validate_story_figures(
            allowed_ids, id_to_names, trusted_names, selected_variant_tags, case_sensitive
        ).items():
            dropped_figures[fid] = reason
            del allowed_ids[fid]
    excluded_ids |= set(dropped_figures)

    for fid in allowed_ids:
        for name in id_to_names.get(fid, {}):
            key = normalize_name(name, case_sensitive)
            if not key or is_masked_name(key) or key in GENERIC_NAMES:
                continue
            if set(name_to_ids[key]) <= set(allowed_ids):
                learned.add(key)
    effective_aliases = (user_aliases | auto_alias_keys | learned) - excluded_names

    for key in effective_aliases:
        others = [fid for fid in name_to_ids.get(key, {}) if fid not in allowed_ids]
        if others:
            ambiguous_aliases[key] = sorted(others)

    return effective_aliases, learned, ambiguous_aliases


def _extract_single_region(
    config: ExtractionConfig,
    region: str,
    on_log: LogFn,
    on_progress: Optional[ProgressFn],
    cancel_event: Optional[threading.Event],
    skip_script_ids: Optional[Set[str]] = None,
    allow_jp_fallback_servants: bool = False,
    fetch_voices: bool = True,
    stage_prefix: str = "",
) -> dict:
    cache_dir = config.cache_dir
    offline = bool(config.offline)
    refresh = False if offline else bool(config.refresh_metadata)
    case_sensitive = config.case_sensitive
    excluded_ids: Set[str] = set(config.exclude_chara_ids)
    excluded_names: Set[str] = {normalize_name(n, case_sensitive) for n in config.exclude_names}
    figure_mode = bool(config.servant_ids or config.chara_ids)

    explicit_source = any([
        config.all_scripts, config.all_wars, config.search is not None,
        config.script is not None, config.quest is not None, config.war is not None,
        config.servant is not None, config.all_wars_plus_servant is not None,
    ])

    # ----------------------------------------------------- servant records
    records: List[dict] = []
    missing_servants: List[str] = []
    allowed_ids: Dict[str, str] = {}
    dropped_figures: Dict[str, str] = {}
    linked_scripts: Dict[str, str] = {}
    auto_aliases: Set[str] = set()
    selected_variant_tags: Set[str] = set()

    for servant_id in config.servant_ids:
        _check_cancel(cancel_event)
        try:
            record = load_servant_record(region, servant_id, cache_dir, refresh, log_fn=on_log, offline=offline)
            records.append(record)
            on_log(f"[{region} servant] {servant_label(record)}")
            selected_variant_tags |= _variant_tags(record.get("name", ""))
            selected_variant_tags |= _variant_tags(record.get("className", ""))
            figures = servant_figure_ids(record)
            for fid, origin in figures.items():
                if config.story_figures == "none" and is_story_origin(origin):
                    dropped_figures[fid] = f"{record.get('name')} {origin} (--story-figures none)"
                else:
                    allowed_ids.setdefault(fid, f"{record.get('name')} {origin}")
            on_log(f"[{region} servant] figure IDs from record: {sorted(figures)}")
            linked = servant_linked_script_urls(
                region, record, log_fn=on_log, cancel_event=cancel_event,
                cache_dir=cache_dir, refresh=refresh, offline=offline,
            )
            linked_scripts.update(linked)
            on_log(f"[{region} servant] linked scripts: {len(linked)}")
            if not config.no_auto_alias:
                auto_aliases |= servant_names(record)
        except (requests.HTTPError, RuntimeError) as err:
            if allow_jp_fallback_servants and region != "JP":
                missing_servants.append(servant_id)
                on_log(f"[{region} servant] {servant_id} not in {region} yet — queuing for JP catch-up.")
                try:
                    jp_rec = load_servant_record("JP", servant_id, cache_dir, refresh, log_fn=on_log, offline=offline)
                    selected_variant_tags |= _variant_tags(jp_rec.get("name", ""))
                    selected_variant_tags |= _variant_tags(jp_rec.get("className", ""))
                    for fid, origin in servant_figure_ids(jp_rec).items():
                        if not (config.story_figures == "none" and is_story_origin(origin)):
                            allowed_ids.setdefault(fid, f"JP servant {servant_id} {origin}")
                except Exception as jp_err:  # noqa: BLE001
                    on_log(f"[warning] Could not read JP record for {servant_id}: {jp_err}")
            else:
                raise err

    apply_figure_overrides(allowed_ids, dropped_figures, config.chara_ids, excluded_ids)

    if figure_mode and not allowed_ids:
        raise ValueError(f"No figure IDs could be determined for {region}; add a Force figure ID.")

    _check_cancel(cancel_event)

    # -------------------------------------------------------------- sources
    scanned_all = False
    war_data: list = []
    nice_servants: list = []

    if config.all_scripts or (not explicit_source and not config.linked_only):
        urls, war_data, nice_servants = script_urls_for_all_scripts(
            region, cache_dir, refresh, log_fn=on_log, offline=offline
        )
        scanned_all = True
    elif config.all_wars:
        urls, war_data = script_urls_for_all_wars(region, cache_dir, refresh, log_fn=on_log, offline=offline)
    elif config.search is not None:
        urls = script_urls_for_search(region, config.search, log_fn=on_log, offline=offline)
    elif config.script is not None:
        urls = script_urls_for_script(region, config.script, offline=offline)
    elif config.quest is not None:
        urls = script_urls_for_quest(region, config.quest, offline=offline)
    elif config.war is not None:
        urls = script_urls_for_war(region, config.war, log_fn=on_log, offline=offline)
    elif config.servant is not None:
        rec = load_servant_record(region, config.servant, cache_dir, refresh, log_fn=on_log, offline=offline)
        urls = set(servant_linked_script_urls(
            region, rec, log_fn=on_log, cancel_event=cancel_event,
            cache_dir=cache_dir, refresh=refresh, offline=offline,
        ))
    elif config.all_wars_plus_servant is not None:
        urls, war_data = script_urls_for_all_wars(region, cache_dir, refresh, log_fn=on_log, offline=offline)
        try:
            rec = load_servant_record(region, config.all_wars_plus_servant, cache_dir, refresh, log_fn=on_log, offline=offline)
            urls |= set(servant_linked_script_urls(
                region, rec, log_fn=on_log, cancel_event=cancel_event,
                cache_dir=cache_dir, refresh=refresh, offline=offline,
            ))
        except (requests.HTTPError, RuntimeError) as error:
            on_log(f"[warning] Could not load servant {config.all_wars_plus_servant}: {error}")
    else:
        urls = set()

    urls |= set(linked_scripts)
    for extra_id in config.extra_scripts:
        urls |= script_urls_for_script(region, extra_id, offline=offline)
    if config.url_contains:
        urls = {u for u in urls if config.url_contains in u}
    if not urls:
        raise RuntimeError(f"No script URLs were selected for {region}.")

    chapter_map = build_script_chapter_map(war_data) if war_data else {}
    all_script_ids = {script_id_from_url(u) for u in urls}
    on_log(f"[{region} selection] {len(urls)} scripts selected.")

    user_aliases = {normalize_name(a, case_sensitive) for a in config.aliases}
    auto_alias_keys = {normalize_name(a, case_sensitive) for a in auto_aliases}
    failures: List[Tuple[str, str]] = []

    # ----------------------------------------- pass 1: persistent script index
    name_to_ids: Dict[str, Counter] = defaultdict(Counter)
    id_to_names: Dict[str, Counter] = defaultdict(Counter)
    learned: Set[str] = set()
    ambiguous_aliases: Dict[str, List[str]] = {}
    script_chara_ids: Dict[str, Set[str]] = {}
    script_speakers: Dict[str, Set[str]] = {}
    loaded_urls: List[str] = []

    if figure_mode:
        # Exact servant figure ownership map (solves Artoria / variant bleed!)
        if not nice_servants and metadata_path(cache_dir, region, "nice_servant.json").exists():
            try:
                nice_servants = load_nice_servant_export(
                    region, cache_dir, False, log_fn=lambda _m: None, offline=offline
                )
            except Exception:  # noqa: BLE001
                nice_servants = []
        figure_owners = build_servant_figure_ownership(nice_servants) if nice_servants else {}
        selected_ids = {str(s) for s in config.servant_ids}

        # Use persistent script_index.json to avoid re-reading thousands of scripts from disk
        disk_index = {} if refresh else load_script_index(cache_dir, region)
        urls_to_scan = [u for u in sorted(urls) if script_id_from_url(u) not in disk_index]
        index_dirty = False

        if urls_to_scan:
            on_log(
                f"[{region} index] {len(urls) - len(urls_to_scan)} cached in script_index.json; "
                f"scanning {len(urls_to_scan)} new script(s)."
            )
            for url, text in iter_loaded_scripts(
                urls_to_scan, cache_dir, config.workers,
                label=f"{stage_prefix}pass 1/2 index", failures=failures,
                log_fn=on_log, progress_fn=on_progress, cancel_event=cancel_event,
                offline=offline,
            ):
                b_raw, s_raw = scan_script_raw_index(text)
                disk_index[script_id_from_url(url)] = {"c": b_raw, "s": s_raw}
                index_dirty = True
            if index_dirty:
                save_script_index(cache_dir, region, disk_index)
        else:
            on_log(f"[{region} index] Loaded all {len(urls)} scripts instantly from script_index.json.")

        for url in sorted(urls):
            sid_key = script_id_from_url(url)
            entry_idx = disk_index.get(sid_key)
            if entry_idx is None:
                continue
            loaded_urls.append(url)
            is_linked = url in linked_scripts
            c_pairs = entry_idx.get("c") or []
            s_raw = entry_idx.get("s") or []

            script_chara_ids[url] = {pair[0] for pair in c_pairs}
            script_speakers[url] = {
                (sp if case_sensitive else sp.casefold()) for sp in s_raw if sp
            }
            for cid, bname in c_pairs:
                key = normalize_name(bname, case_sensitive) if bname else ""
                name_to_ids[key][cid] += 1
                id_to_names[cid][bname] += 1
                if (is_linked and key and cid not in excluded_ids
                        and key in (user_aliases | auto_alias_keys)
                        and (cid in figure_owners and bool(figure_owners[cid] & selected_ids))):
                    allowed_ids.setdefault(cid, f"linked script {sid_key}")

        if scanned_all and id_to_names:
            save_figure_index(cache_dir, region, id_to_names)

        effective_aliases, learned, ambiguous_aliases = resolve_identity(
            allowed_ids, excluded_ids, dropped_figures, figure_owners, selected_ids,
            set(config.chara_ids), id_to_names, name_to_ids, user_aliases, auto_alias_keys,
            excluded_names, selected_variant_tags, config.story_figures, case_sensitive,
        )

        on_log(f"[{region} identity] figure IDs: {sorted(allowed_ids)}")
        if dropped_figures:
            on_log(f"[{region} identity] figures dropped: {sorted(dropped_figures)}")
        on_log(f"[{region} identity] aliases: {sorted(effective_aliases)}")
    else:
        effective_aliases = user_aliases - excluded_names

    required_ids = set(config.require_chara_ids)

    # ------------------------------------------------ pass 2: extraction
    confirmed: List[Tuple[str, DialogueLine, str]] = []
    review: List[Tuple[str, DialogueLine, str]] = []
    rejected: List[Tuple[str, DialogueLine, str]] = []
    per_id_counts: Counter = Counter()
    per_name_counts: Counter = Counter()
    rejected_by_id: Counter = Counter()
    excluded_counts: Counter = Counter()
    confidence_counts: Counter = Counter()

    if figure_mode:
        relevant_ids = set(allowed_ids) | excluded_ids
        relevant_names = effective_aliases | excluded_names
        pass2_urls = [
            u for u in loaded_urls
            if (not skip_script_ids or script_id_from_url(u) not in skip_script_ids)
            and (not required_ids or (script_chara_ids[u] & required_ids))
            and ((script_chara_ids[u] & relevant_ids) or (script_speakers[u] & relevant_names))
        ]
        scripts_processed = sum(
            1 for u in loaded_urls
            if (not skip_script_ids or script_id_from_url(u) not in skip_script_ids)
            and (not required_ids or (script_chara_ids[u] & required_ids))
        )
        extra_note = f" (excluding {len(skip_script_ids)} base-region scripts)" if skip_script_ids else ""
        on_log(f"[{region} pass 2/2] {len(pass2_urls)} candidate scripts to parse{extra_note}.")
    else:
        pass2_urls = [
            u for u in urls
            if not skip_script_ids or script_id_from_url(u) not in skip_script_ids
        ]
        scripts_processed = 0

    candidate_reads = 0
    for url, text in iter_loaded_scripts(
        pass2_urls, cache_dir, config.workers,
        label=f"{stage_prefix}pass 2/2 dialogue" if figure_mode else f"{stage_prefix}scripts",
        failures=failures,
        quiet_errors=figure_mode,
        log_fn=on_log, progress_fn=on_progress, cancel_event=cancel_event,
        offline=offline,
    ):
        candidate_reads += 1
        script_bindings = parse_chara_sets(text)
        if not figure_mode:
            if required_ids and not ({b.chara_id for b in script_bindings} & required_ids):
                continue
            scripts_processed += 1

        own_figure_in_script = any(b.chara_id in allowed_ids for b in script_bindings)
        other_names_in_script: Dict[str, str] = {}
        for b in script_bindings:
            if b.chara_id in allowed_ids or not b.name:
                continue
            bkey = normalize_name(b.name, case_sensitive)
            if bkey and not is_masked_name(bkey):
                other_names_in_script.setdefault(bkey, b.chara_id)

        for entry in parse_script(text):
            if not figure_mode:
                key = entry.speaker if case_sensitive else entry.speaker.casefold()
                if key in effective_aliases:
                    confirmed.append((url, entry, "name"))
                    per_name_counts[entry.speaker] += 1
                continue
            bucket, reason = classify_line(
                entry, allowed_ids, excluded_ids, effective_aliases,
                excluded_names, case_sensitive,
                include_offscreen=config.include_offscreen,
            )
            key = entry.speaker if case_sensitive else entry.speaker.casefold()
            if bucket == CONFIRMED and reason.startswith("offscreen") and key in ambiguous_aliases:
                # Check exact OR overlapping variant names on stage (stops Artoria bleed)
                clashing_fid = other_names_in_script.get(key)
                if not clashing_fid:
                    for okey, ofid in other_names_in_script.items():
                        if len(key) >= 3 and len(okey) >= 3 and (key in okey or okey in key):
                            clashing_fid = ofid
                            break
                if clashing_fid:
                    bucket = REVIEW
                    reason = f"ambiguous name, other variant/figure in script ({clashing_fid})"
                elif not own_figure_in_script:
                    bucket = REVIEW
                    reason = "ambiguous name, none of this character's figures in script"
            if bucket == CONFIRMED:
                confirmed.append((url, entry, reason))
                per_id_counts[entry.chara_id or "offscreen"] += 1
                per_name_counts[entry.speaker] += 1
                confidence_counts[reason] += 1
            elif bucket == REVIEW:
                review.append((url, entry, reason))
            elif bucket == REJECTED:
                rejected.append((url, entry, reason))
                rejected_by_id[entry.chara_id] += 1
            elif bucket == EXCLUDED:
                excluded_counts[reason] += 1

    _check_cancel(cancel_event)

    failures = list(dict(failures).items())
    if failures:
        on_log(f"[warning] {region} incomplete: {len(failures)} script(s) unreadable.")
        if not candidate_reads:
            raise RuntimeError(
                f"{region}: no candidate scripts could be read ({len(failures)} failed). "
                "Existing outputs preserved. Check the cache or retry online."
            )

    promoted = 0
    if figure_mode and config.promote_same_script and review:
        confirmed_scripts = {url for url, _, _ in confirmed}
        kept = []
        for url, entry, reason in review:
            key = entry.speaker if case_sensitive else entry.speaker.casefold()
            if reason.startswith("ambiguous") or (
                key in ambiguous_aliases and entry.chara_id not in allowed_ids
            ):
                kept.append((url, entry, reason))
                continue
            is_offscreen_speaker = "speaker is probably off screen" in reason
            same_script_no_figure = (url in confirmed_scripts and entry.chara_id is None)
            if same_script_no_figure or is_offscreen_speaker:
                confirmed.append((url, entry, "promoted"))
                per_name_counts[entry.speaker] += 1
                promoted += 1
            else:
                kept.append((url, entry, reason))
        review = kept
    confirmed.sort(key=lambda item: (item[0], item[1].index))

    def speaker_chara_id(entry: DialogueLine, reason: str = "") -> str:
        if not entry.chara_id:
            return "offscreen"
        if reason.startswith("offscreen") or "speaker is probably off screen" in reason:
            return "offscreen"
        if reason == "promoted" and entry.chara_id not in allowed_ids:
            return "offscreen"
        if not figure_mode and entry.confidence == "talk":
            bkey = normalize_name(entry.binding_name, case_sensitive)
            skey = normalize_name(entry.speaker, case_sensitive)
            if not names_compatible(bkey, skey):
                return "offscreen"
        return entry.chara_id

    def render(url: str, entry: DialogueLine, extra: str = "", reason: str = "") -> str:
        id_tag = f" [{speaker_chara_id(entry, reason)}]" if config.include_chara_id else ""
        line = f"[{entry.speaker}]{id_tag} {entry.text}"
        if config.include_source or extra:
            line += f" [chara_id: {entry.chara_id or 'none'}]"
        if extra:
            line += f" [{extra}]"
        return line

    # Render confirmed quotes (with optional chapter grouping and deduplication)
    owners = build_servant_figure_ownership(nice_servants + records, include_story=True)

    def evidence_row(url, entry, reason, status, line_index):
        sid = script_id_from_url(url)
        chapter = chapter_map.get(sid) or linked_scripts.get(url) or f"Script {sid}"
        return archive.story_record(region, sid, chapter, entry, reason, status,
                                    owners.get(entry.chara_id, ()), line_index)

    story_records = []
    confirmed_lines: List[str] = []
    seen_dedup: Set[Tuple[str, str]] = set()
    last_chapter: Optional[str] = None
    dedup_skipped = 0

    for u, e, r in confirmed:
        if config.deduplicate:
            sig = (e.speaker, e.text)
            if sig in seen_dedup:
                dedup_skipped += 1
                story_records.append(evidence_row(u, e, r, CONFIRMED, None))
                continue
            seen_dedup.add(sig)
        if config.group_by_chapter:
            sid_u = script_id_from_url(u)
            chap = chapter_map.get(sid_u) or linked_scripts.get(u) or f"Script {sid_u}"
            if chap != last_chapter:
                if confirmed_lines:
                    confirmed_lines.append("")
                confirmed_lines.append(f"## {chap}")
                last_chapter = chap
        story_records.append(evidence_row(u, e, r, CONFIRMED, len(confirmed_lines)))
        confirmed_lines.append(render(u, e, reason=r))

    confirmed_scripts = {url for url, _, _ in confirmed}
    if config.include_source:
        review_lines = [
            render(u, e, r + ("; same script has confirmed lines" if u in confirmed_scripts else ""), reason=r)
            for u, e, r in review
        ]
    else:
        review_lines = [render(u, e, reason=r) for u, e, r in review]
    rejected_lines = [render(u, e, "other figure: " + r, reason=r) for u, e, r in rejected]
    review_records = [evidence_row(u, e, r, REVIEW, i) for i, (u, e, r) in enumerate(review)]

    def names_for(fid: str, limit: int = 8) -> str:
        return ", ".join(
            f"{n} x{c}" for n, c in id_to_names.get(fid, Counter()).most_common(limit)
        ) or "(never bound in selected scripts)"

    report: List[str] = [f"FGO quote extraction report ({region})"]
    if config.profile:
        report.append(f"profile: {config.profile}")
    if skip_script_ids:
        report.append(f"mode: JP-only catch-up (skipped {len(skip_script_ids)} scripts already in base region)")
    report += ["", "Selected servants:"] + (
        [f"  - {servant_label(r)}" for r in records] if records else ["  - (none in this region)"]
    )
    if missing_servants:
        report.append(f"  - JP-only servants (deferred to JP catch-up): {', '.join(missing_servants)}")
    report += ["", "Figure IDs treated as this character (origin; names bound to them in scripts):"]
    report += [f"  - {fid}: {allowed_ids[fid]}; {names_for(fid)}" for fid in sorted(allowed_ids)]
    if dropped_figures:
        report += ["", "Figure IDs NOT treated as this character (force with chara_ids / --chara-id if wrong):"]
        report += [f"  - {fid}: {dropped_figures[fid]}; {names_for(fid)}" for fid in sorted(dropped_figures)]
    report += ["", "Aliases used:",
               f"  user: {sorted(user_aliases) or '-'}",
               f"  from Atlas record: {sorted(auto_alias_keys) or '-'}",
               f"  learned (bound only to this character): {sorted(learned) or '-'}"]
    if excluded_names:
        report.append(f"  excluded names: {sorted(excluded_names)}")
    report += ["", "Name ambiguity (alias -> every figure ID it is bound to, with counts):"]
    for key in sorted(effective_aliases):
        ids = name_to_ids.get(key)
        if not ids:
            continue
        parts = [
            f"{fid}({'SELECTED' if fid in allowed_ids else ('EXCLUDED' if fid in excluded_ids else 'other')}) x{c}"
            for fid, c in ids.most_common()
        ]
        report.append(f"  - {key}: " + ", ".join(parts))
    report += ["", "Results:",
               f"  scripts selected: {len(urls)}",
               f"  scripts processed: {scripts_processed}",
               f"  candidate scripts parsed (pass 2): {candidate_reads}/{len(pass2_urls)}",
               f"  scripts failed to download: {len(failures)}",
               f"  confirmed quotes: {len(confirmed)}" + (f" ({dedup_skipped} duplicates removed)" if dedup_skipped else ""),
               f"    by attribution: {dict(confidence_counts)}" + (f", promoted same-script: {promoted}" if promoted else ""),
               f"  review lines (identity uncertain): {len(review)}",
               f"  rejected lines (name matched, other figure): {len(rejected)}",
               f"  excluded lines: {sum(excluded_counts.values())}"]
    report += [f"    - {r}: {c}" for r, c in excluded_counts.most_common()]
    report += ["", "Confirmed quotes per figure ID:"] + [f"  - {f}: {c}" for f, c in per_id_counts.most_common()]
    report += ["", "Confirmed quotes per displayed name:"] + [f"  - {n}: {c}" for n, c in per_name_counts.most_common()]
    report += ["", "Review reasons:"]
    report += [f"  - {r}: {c}" for r, c in Counter(r.split(" (")[0] for _, _, r in review).most_common()]
    report += ["", "Name matched but attributed to another figure (force with --chara-id only if that",
               "figure really is this character):"]
    report += [f"  - {fid}: {c} lines; {names_for(fid, 5)}" for fid, c in rejected_by_id.most_common()]
    report += ["", "Linked scripts:"] + [f"  - {script_id_from_url(u)}: {d}" for u, d in sorted(linked_scripts.items())]
    if failures:
        report += ["", "Failed downloads:"] + [f"  - {u}: {e}" for u, e in failures]

    voice_rows: List[str] = []
    voice_records = []
    voice_failed = False
    if fetch_voices and records and (config.voice_myroom or config.voice_battle):
        for rec in records:
            _check_cancel(cancel_event)
            sid = str(rec["id"])
            try:
                voice_rows.extend(voice_lines_for_servant(
                    region, sid, cache_dir, refresh,
                    voice_records=voice_records, line_offset=len(voice_rows),
                    voice_filter=config.voice_form,
                    excluded_names=excluded_names,
                    include_myroom=config.voice_myroom,
                    include_battle=config.voice_battle,
                    log_fn=on_log,
                    offline=offline,
                ))
                voice_rows.append("")
            except Exception as error:
                voice_failed = True
                on_log(f"[voices] Could not read voice lines for {sid}: {error}")

    return {
        "figure_mode": figure_mode,
        "records": records,
        "missing_servants": missing_servants,
        "script_ids": all_script_ids,
        "candidate_reads": candidate_reads,
        "failed_scripts": len(failures),
        "confirmed_lines": confirmed_lines,
        "confirmed_count": len(confirmed),
        "review_lines": review_lines,
        "rejected_lines": rejected_lines,
        "report_lines": report,
        "voice_rows": voice_rows,
        "voice_failed": voice_failed,
        "story_records": story_records,
        "review_records": review_records,
        "voice_records": voice_records,
        "excluded_names": excluded_names,
    }


def run_extraction(
    config: ExtractionConfig,
    on_log: LogFn = log,
    on_progress: Optional[ProgressFn] = None,
    cancel_event: Optional[threading.Event] = None,
) -> dict:
    """Execute an extraction job. Supports single-region or Base Region + Auto-Translated JP Catch-Up."""
    for value in config.servant_ids + config.chara_ids + config.exclude_chara_ids:
        if not str(value).isdigit():
            raise ValueError(f"IDs must be digits only: {value}")

    has_target = bool(
        config.servant_ids or config.chara_ids or config.aliases
        or config.list_speakers or config.list_aliases_for_id
    )
    if not has_target:
        raise ValueError("Select at least one Servant, Force figure ID, or Extra alias.")

    profile = config.profile if is_valid_profile_name(config.profile) else None
    if config.list_aliases_for_id or config.list_speakers:
        urls, _w, _s = script_urls_for_all_scripts(
            config.region, config.cache_dir, False if config.offline else config.refresh_metadata,
            log_fn=on_log, offline=config.offline,
        )
        rows: Set[str] = set()
        failures = []
        for _url, text in iter_loaded_scripts(
            urls, config.cache_dir, config.workers, failures=failures,
            log_fn=on_log, progress_fn=on_progress, cancel_event=cancel_event,
            offline=config.offline,
        ):
            if config.list_aliases_for_id:
                for b in parse_chara_sets(text):
                    if b.chara_id == config.list_aliases_for_id:
                        rows.add(b.name)
            else:
                for entry in parse_script(text):
                    rows.add(f"- {entry.raw_speaker}")
        write_lines(sorted(rows), config.out, "rows", log_fn=on_log,
                    evidence=archive.build("list", profile, config.region, False, bool(failures)))
        return {"rows": len(rows)}

    do_jp_catchup = bool(config.include_jp_catchup and config.region != "JP")

    base = _extract_single_region(
        config,
        region=config.region,
        on_log=on_log,
        on_progress=on_progress,
        cancel_event=cancel_event,
        skip_script_ids=None,
        allow_jp_fallback_servants=do_jp_catchup,
        fetch_voices=True,
        stage_prefix=f"{config.region} " if do_jp_catchup else "",
    )

    _check_cancel(cancel_event)
    final_confirmed = list(base["confirmed_lines"])
    final_review = list(base["review_lines"])
    final_rejected = list(base["rejected_lines"])
    final_report = list(base["report_lines"])
    final_voices = list(base["voice_rows"])
    story_records = base["story_records"]
    review_records = base["review_records"]
    voice_records = base["voice_records"]
    voice_failed = base["voice_failed"]
    candidate_reads = base["candidate_reads"]
    failed_scripts = base["failed_scripts"]
    jp_extra_count = 0

    def read_lore(region):
        lore = []
        for sid in config.servant_ids:
            path = metadata_path(config.cache_dir, region, f"servant_{sid}_lore.json")
            item = archive.cached_lore(path, region, sid)
            if item:
                lore.append(item)
        return lore

    if do_jp_catchup:
        _check_cancel(cancel_event)
        lang_info = REGION_LANG.get(config.region, REGION_LANG["NA"])
        on_log(
            f"[jp-catchup] Scanning JP for scripts not yet in {config.region} "
            f"(will auto-translate to {lang_info['label']} via {config.translate_engine})..."
        )
        jp = _extract_single_region(
            config,
            region="JP",
            on_log=on_log,
            on_progress=on_progress,
            cancel_event=cancel_event,
            skip_script_ids=base["script_ids"],
            allow_jp_fallback_servants=False,
            fetch_voices=False,  # Avoid double-fetching voices; handled below for JP-only servants
            stage_prefix="JP catch-up ",
        )

        candidate_reads += jp["candidate_reads"]
        failed_scripts += jp["failed_scripts"]
        jp_raw_quotes = jp["confirmed_lines"]
        jp_extra_count = jp["confirmed_count"]
        if jp_raw_quotes:
            if config.out:
                raw_archive = archive.build("story", profile, "JP", True, bool(jp["failed_scripts"]),
                                            story=jp["story_records"], lore=read_lore("JP"))
                write_lines(jp_raw_quotes, sibling_file(config.out, "_jp_raw"), "raw JP-only quotes",
                            log_fn=on_log, evidence=raw_archive)
            translation_map = {}
            translated_quotes, _ = translate_lines_list(
                raw_lines=jp_raw_quotes,
                translation_map=translation_map,
                engine=config.translate_engine,
                cache_dir=config.cache_dir,
                target_lang=lang_info["code"],
                api_key=config.translate_api_key,
                llm_url=config.translate_llm_url,
                llm_model=config.translate_llm_model,
                bilingual=config.translate_bilingual,
                translate_speakers=True,
                on_log=on_log,
                on_progress=on_progress,
                cancel_event=cancel_event,
                offline=config.offline,
            )
            if final_confirmed:
                final_confirmed.append("")
            final_confirmed.append(
                f"# === JP-only quotes ({jp_extra_count} lines, auto-translated to {lang_info['label']} via {config.translate_engine}) ==="
            )
            story_records.extend(archive.translated(jp["story_records"], translation_map, len(final_confirmed)))
            final_confirmed.extend(translated_quotes)
        else:
            on_log(f"[jp-catchup] No additional JP-only quotes found beyond {config.region}.")

        if jp["review_lines"]:
            if final_review:
                final_review.append("")
            final_review.append(f"# === JP-only review lines ({len(jp['review_lines'])} lines, raw Japanese) ===")
            review_records.extend(dict(row, line_index=row["line_index"] + len(final_review))
                                  for row in jp["review_records"])
            final_review.extend(jp["review_lines"])

        if base["missing_servants"] and (config.voice_myroom or config.voice_battle):
            jp_voice_extra: List[str] = []
            jp_voice_records = []
            for sid in base["missing_servants"]:
                _check_cancel(cancel_event)
                try:
                    jp_voice_extra.extend(voice_lines_for_servant(
                        "JP", sid, config.cache_dir, False if config.offline else config.refresh_metadata,
                        voice_records=jp_voice_records, line_offset=len(jp_voice_extra),
                        voice_filter=config.voice_form,
                        excluded_names=base["excluded_names"],
                        include_myroom=config.voice_myroom,
                        include_battle=config.voice_battle,
                        log_fn=on_log,
                        offline=config.offline,
                    ))
                    jp_voice_extra.append("")
                except Exception as error:
                    voice_failed = True
                    on_log(f"[voices] Could not read JP voice lines for {sid}: {error}")
            if jp_voice_extra:
                translation_map = {}
                tr_voices, _ = translate_lines_list(
                    raw_lines=jp_voice_extra,
                    translation_map=translation_map,
                    engine=config.translate_engine,
                    cache_dir=config.cache_dir,
                    target_lang=lang_info["code"],
                    api_key=config.translate_api_key,
                    llm_url=config.translate_llm_url,
                    llm_model=config.translate_llm_model,
                    bilingual=config.translate_bilingual,
                    translate_speakers=True,
                    on_log=on_log,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                    offline=config.offline,
                )
                final_voices.append(f"# === JP-only servant voice lines (auto-translated to {lang_info['label']}) ===")
                voice_records.extend(archive.translated(jp_voice_records, translation_map, len(final_voices)))
                final_voices.extend(tr_voices)

        final_report += ["", "=" * 68, ""] + jp["report_lines"]

    if not candidate_reads:
        raise RuntimeError("No candidate scripts could be read. Existing outputs preserved. Check identity settings and cache.")
    _check_cancel(cancel_event)
    if config.profile and config.save_profile:
        save_profile(config.profile, profile_from_config(config, base["records"]), log_fn=on_log)
    elif config.save_profile and base["records"]:
        name = "_".join(slugify(f"{r.get('name')}_{r.get('className')}") for r in base["records"])
        save_profile(name, profile_from_config(config, base["records"]), log_fn=on_log)
        profile = name

    lore = read_lore(config.region)
    if do_jp_catchup:
        lore.extend(read_lore("JP"))

    def output(lines, filename, label, kind, story=(), voices=()):
        evidence = archive.build(kind, profile, config.region, do_jp_catchup,
                                 bool(failed_scripts or voice_failed), story, voices,
                                 lore if kind in ("story", "review", "voices") else ())
        write_lines(lines, filename, label, log_fn=on_log, evidence=evidence)

    # The primary archive contains the whole research set. Only confirmed rows
    # map to its TXT; review and voice indices belong to their own companions.
    all_story = story_records + [dict(row, line_index=None) for row in review_records]
    output(final_confirmed, config.out, "quotes", "story", all_story, voice_records)
    if not base["figure_mode"] and not do_jp_catchup:
        on_log(f"[done] {len(final_confirmed)} quotes (alias-only mode).")
        return {"confirmed": len(final_confirmed), "failed_scripts": failed_scripts, "review": 0, "rejected": 0, "out": config.out}

    review_file = config.review_out or sibling_file(config.out, "_review")
    report_file = config.report or sibling_file(config.out, "_report")
    if review_file:
        output(final_review, review_file, "review lines", "review", review_records)
    if config.write_rejected:
        output(final_rejected, sibling_file(config.out, "_rejected"), "rejected lines", "rejected")
    if report_file:
        output(final_report, report_file, "report lines", "report")
    else:
        on_log("\n".join(final_report))
    if (config.voice_myroom or config.voice_battle) and (config.servant_ids or final_voices):
        output(final_voices, sibling_file(config.out, "_voices"), "voice rows", "voices", voices=voice_records)

    jp_note = f" (+{jp_extra_count} translated JP-only)" if do_jp_catchup else ""
    on_log(f"[done] {base['confirmed_count']} {config.region} quotes{jp_note}, {len(final_review)} to review.")
    return {
        "confirmed": len(final_confirmed),
        "jp_extra": jp_extra_count,
        "failed_scripts": failed_scripts,
        "review": len(final_review),
        "rejected": len(final_rejected),
        "out": config.out,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract one FGO servant's or NPC's dialogue from Atlas Academy scripts.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--region", default="NA", choices=list(REGIONS))
    parser.add_argument("--profile", metavar="NAME")
    parser.add_argument("--save-profile", action="store_true")
    parser.add_argument("--list-profiles", action="store_true")

    src = parser.add_mutually_exclusive_group(required=False)
    src.add_argument("--find-servant", metavar="NAME_OR_ID")
    src.add_argument("--all-scripts", action="store_true")
    src.add_argument("--all-wars", action="store_true")
    src.add_argument("--search")
    src.add_argument("--script")
    src.add_argument("--quest")
    src.add_argument("--war")
    src.add_argument("--servant", metavar="SERVANT_ID")
    src.add_argument("--all-wars-plus-servant", metavar="SERVANT_ID")

    parser.add_argument("--servant-id", action="append", default=[], metavar="ID")
    parser.add_argument("--linked-only", action="store_true")
    parser.add_argument("--chara-id", action="append", default=[], metavar="FIGURE_ID")
    parser.add_argument("--exclude-chara-id", action="append", default=[], metavar="FIGURE_ID")
    parser.add_argument("--exclude-name", action="append", default=[], metavar="NAME")
    parser.add_argument("--story-figures", choices=["auto", "all", "none"], default="auto")
    parser.add_argument("--exclude-story-figures", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--alias", action="append", default=[])
    parser.add_argument("--no-auto-alias", action="store_true")
    parser.add_argument("--promote-same-script", action="store_true")
    parser.add_argument("--group-chapters", action="store_true")
    parser.add_argument("--deduplicate", action="store_true")
    parser.add_argument("--voice-lines", action="store_true")
    parser.add_argument("--voice-myroom", action="store_true")
    parser.add_argument("--voice-battle", action="store_true")
    parser.add_argument("--voice-form", metavar="FORM_OR_STAGE", default="")
    parser.add_argument("--no-offscreen", action="store_false", dest="include_offscreen", default=None)
    parser.add_argument("--write-rejected", action="store_true")
    parser.add_argument("--jp-catchup", action="store_true")
    parser.add_argument("--translate-engine", choices=["google", "deepl", "llm"], default="google")

    parser.add_argument("--require-chara-id", action="append", default=[], metavar="ID", help=argparse.SUPPRESS)
    parser.add_argument("--list-speakers", action="store_true")
    parser.add_argument("--list-aliases-for-id", metavar="ID")
    parser.add_argument("--case-sensitive", action="store_true")
    parser.add_argument("--url-contains")
    parser.add_argument("--extra-script", action="append", default=[], metavar="SCRIPT_ID")

    parser.add_argument("--out")
    parser.add_argument("--review-out")
    parser.add_argument("--report")
    parser.add_argument("--include-source", action="store_true")
    parser.add_argument("--include-chara-id", action="store_true", help="Include character/figure ID in brackets next to speaker name: [Name] [ID] quote")
    parser.add_argument("--no-source", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--refresh-metadata", action="store_true")
    parser.add_argument("--offline", action="store_true", help="Use local cache only (never contact Atlas Academy).")
    parser.add_argument("--cache-dir", default=".fgo_cache")
    parser.add_argument("--workers", type=int, default=6)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_profiles:
        names = list_profiles()
        print("\n".join(names) if names else f"(no profiles yet in {PROFILES_DIR})")
        return

    if args.exclude_story_figures:
        args.story_figures = "none"

    profile_existed = False
    if args.profile:
        try:
            requested_profile_path = profile_path(args.profile)
        except ValueError as err:
            parser.error(str(err))
        if requested_profile_path.exists():
            apply_profile_to_args(args, load_profile(args.profile))
            profile_existed = True
        elif not (args.servant_id or args.chara_id or args.alias):
            existing = ", ".join(list_profiles()) or "(none)"
            parser.error(
                f"Profile '{args.profile}' does not exist yet. Add --servant-id, --chara-id, or --alias.\n"
                f"Existing profiles: {existing}"
            )

    if args.find_servant is not None:
        write_lines(
            find_servants(
                args.region, args.find_servant, args.cache_dir, args.refresh_metadata,
                offline=args.offline,
            ),
            args.out, "rows",
        )
        return

    include_myroom = bool(args.voice_myroom or (args.voice_lines and not args.voice_battle))
    include_battle = bool(args.voice_battle or (args.voice_lines and not args.voice_myroom))
    if args.voice_lines and not (args.voice_myroom or args.voice_battle):
        include_myroom = True
        include_battle = True

    config = ExtractionConfig(
        region=args.region,
        cache_dir=args.cache_dir,
        refresh_metadata=False if args.offline else args.refresh_metadata,
        offline=args.offline,
        workers=args.workers,
        profile=args.profile,
        save_profile=bool(args.save_profile or (args.profile and not profile_existed)),
        servant_ids=list(args.servant_id),
        chara_ids=list(args.chara_id),
        exclude_chara_ids=list(args.exclude_chara_id),
        exclude_names=list(args.exclude_name),
        aliases=list(args.alias),
        no_auto_alias=args.no_auto_alias,
        story_figures=args.story_figures,
        voice_myroom=include_myroom,
        voice_battle=include_battle,
        voice_form=args.voice_form,
        include_offscreen=True if args.include_offscreen is None else bool(args.include_offscreen),
        promote_same_script=args.promote_same_script,
        group_by_chapter=args.group_chapters,
        deduplicate=args.deduplicate,
        include_jp_catchup=args.jp_catchup,
        translate_engine=args.translate_engine,
        write_rejected=args.write_rejected,
        case_sensitive=args.case_sensitive,
        require_chara_ids=list(args.require_chara_id),
        all_scripts=args.all_scripts,
        all_wars=args.all_wars,
        linked_only=args.linked_only,
        search=args.search,
        script=args.script,
        quest=args.quest,
        war=args.war,
        servant=args.servant,
        all_wars_plus_servant=args.all_wars_plus_servant,
        extra_scripts=list(args.extra_script),
        url_contains=args.url_contains,
        list_speakers=args.list_speakers,
        list_aliases_for_id=args.list_aliases_for_id,
        out=args.out,
        review_out=args.review_out,
        report=args.report,
        include_source=args.include_source,
        include_chara_id=args.include_chara_id,
    )

    try:
        run_extraction(config)
    except ValueError as err:
        parser.error(str(err))
    except RuntimeError as err:
        sys.exit(str(err))


if __name__ == "__main__":
    main()
