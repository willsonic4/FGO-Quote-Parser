"""Schema 1 evidence sidecars. Source and rendered TXT indices are zero based."""

import hashlib
import json
from pathlib import Path


def companion(txt):
    return Path(txt).with_suffix('.archive.json')


def fingerprint(content):
    return hashlib.sha256(content).hexdigest()


def verified(txt, content=None):
    """Fail closed for legacy, stale, redirected or unreadable sidecars."""
    path = companion(txt)
    try:
        if path.is_symlink() or not path.is_file():
            return None
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('schema_version') != 1:
            return None
        manifest = data.get('manifest')
        if not isinstance(manifest, dict) or manifest.get('kind') not in ('story', 'review', 'voices', 'report', 'rejected', 'list'):
            return None
        for key in ('story', 'voices', 'lore'):
            if not isinstance(data.get(key), list) or not all(isinstance(row, dict) for row in data[key]):
                return None
        if manifest.get('txt_sha256') == fingerprint(content if content is not None else Path(txt).read_bytes()):
            return data
    except (OSError, ValueError, RecursionError):
        pass
    return None


def build(kind, profile, region, jp_catchup, incomplete, story=(), voices=(), lore=()):
    # Never serialize ExtractionConfig, request settings, logs, URLs or local paths.
    return {
        'schema_version': 1,
        'manifest': {'kind': kind, 'profile': profile, 'region': region,
                     'jp_catchup': jp_catchup, 'incomplete': incomplete},
        'story': list(story), 'voices': list(voices), 'lore': list(lore),
    }


def origin(region):
    return 'none' if region == 'JP' else 'official'


def story_record(region, script_id, chapter, entry, reason, status, owners, line_index):
    if reason in ('name', 'promoted'):
        method = reason
    elif (reason.startswith(('offscreen', 'ambiguous')) or 'probably off screen' in reason
          or entry.confidence not in ('slot', 'talk')):
        method = 'offscreen'
    else:
        method = entry.confidence
    # A visible figure may be someone other than the offscreen speaker.
    servant_id = next(iter(owners)) if len(owners) == 1 and method in ('slot', 'talk') else None
    return {
        'record_id': f'{region}:{script_id}:{entry.index}', 'region': region,
        'script_id': script_id, 'dialogue_index': entry.index, 'line_index': line_index,
        'chapter': chapter, 'speaker': entry.speaker, 'raw_speaker': entry.raw_speaker,
        'chara_id': entry.chara_id, 'servant_id': servant_id, 'slot': entry.slot,
        'binding_name': entry.binding_name, 'attribution': method, 'reason': reason,
        'text': entry.text, 'original_text': entry.text if region == 'JP' else None,
        'translation_origin': origin(region), 'status': status,
    }


def cached_lore(path, region, servant_id):
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(record, dict) or str(record.get('id')) != str(servant_id):
        return None
    profile = record.get('profile')
    if not isinstance(profile, dict):
        return None
    fields = ('id', 'comment', 'condType', 'condValues', 'condMessage')
    comments = profile.get('comments')
    return {
        'region': region, 'servant_id': str(servant_id), 'name': record.get('name'),
        'cv': profile.get('cv'), 'illustrator': profile.get('illustrator'),
        'comments': [{key: row.get(key) for key in fields}
                     for row in (comments if isinstance(comments, list) else []) if isinstance(row, dict)],
    }


def translated(records, translations, offset=0):
    """Follow the renderer's explicit source → output map, never match by text.

    One source record can have multiple displayed lines in a bilingual file.
    The primary line is the last translation; keep earlier versions for inspection.
    """
    result = []
    for record in records:
        row = dict(record)
        versions = []
        for version in [*row.pop('other_lines', []), row]:
            index = version.get('line_index')
            if type(index) is not int or index not in translations:
                continue
            start, target, body, machine = translations[index]
            previous = version.get('translation_origin')
            if start != target:
                versions.append(dict(line_index=offset + start, text=version.get('text'),
                                     translation_origin=previous))
            versions.append(dict(line_index=offset + target, text=body,
                                 translation_origin='machine' if machine else previous))
        if versions:
            row['original_text'] = row.get('original_text') or row.get('text')
            row.update(versions.pop())
            if versions:
                row['other_lines'] = versions
        else:
            row['line_index'] = None
        result.append(row)
    return result