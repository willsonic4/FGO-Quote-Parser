"""Deterministic, in-memory exports from a verified schema 1 archive. No I/O."""

import io
import json
import re
import statistics
import unicodedata
import zipfile
from collections import Counter, defaultdict, deque


FORMATS = {'md': 'text/markdown', 'txt': 'text/plain', 'json': 'application/json',
           'jsonl': 'application/x-ndjson', 'zip': 'application/zip'}
DEFAULTS = dict(story=True, offscreen=False, myroom=True, battle=False, lore=False,
                spoilers=False, machine=False, master=False)
ORIGINS = {'official': 'Official localization', 'none': 'Original JP', 'machine': 'Machine-translated'}
SOURCES = {'story': 'Story', 'offscreen': 'Offscreen', 'myroom': 'My Room', 'battle': 'Battle'}
CJK = re.compile(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+')
WORD = re.compile(r"[a-zÀ-ÖØ-öø-ÿĀ-ɏḀ-ỿ]+(?:['’][a-zÀ-ÖØ-öø-ÿĀ-ɏḀ-ỿ]+)*", re.I)
ADDRESS = re.compile(r'(?:(?:my|dear|hey|oh|our)\s+)?\{Master\}(?:[- ]?(?:san|sama|kun|chan)\b|様|さん|君|ちゃん)?', re.I)


def options(body):
    opts = {key: body.get(key, default) for key, default in DEFAULTS.items()}
    if any(type(value) is not bool for value in opts.values()):
        raise ValueError('Source and spoiler options must be booleans.')
    opts.update(budget=body.get('budget', 24000), mode=body.get('mode', 'representative'),
                format=body.get('format', 'md'))
    if type(opts['budget']) is not int or not 1 <= opts['budget'] <= 10000000:
        raise ValueError('Enter a whole character budget from 1 to 10,000,000.')
    if opts['mode'] not in ('representative', 'all') or opts['format'] not in tuple(FORMATS):
        raise ValueError('Unknown selection mode or export format.')
    return opts


def _field(value):
    # Do not stringify nested metadata, settings or paths from a sidecar.
    if type(value) not in (str, int):
        return ''
    text = ' '.join(str(value).split())
    if re.search(r'(?:^|[\s"(])(?:[a-z]:[\\/]|\\\\|/[^\s/]+/)|(?:api[_-]?key|authorization)\s*[:=]|\bsk-[\w-]{16,}', text, re.I):
        return ''
    return text


def _versions(row, machine):
    region = row.get('region')
    native = 'none' if region == 'JP' else 'official'
    versions = row.get('other_lines')
    versions = versions if isinstance(versions, list) else []
    # Translated-only TXT files keep their source body in original_text. Prefer
    # explicit bilingual versions, particularly for formatted voice subtitles.
    if row.get('translation_origin') == 'machine' and not any(
            isinstance(v, dict) and v.get('translation_origin') == native for v in versions):
        versions = [{'translation_origin': native, 'text': row.get('original_text')}, *versions]
    seen = set()
    for version in [*versions, row]:
        if not isinstance(version, dict):
            continue
        origin = version.get('translation_origin', native)
        if origin != native and not (machine and origin == 'machine'):
            continue
        text = _field(version.get('text'))
        if text and (origin, text) not in seen:
            seen.add((origin, text))
            yield origin, text


def _dialogue(data, opts):
    for kind in ('story', 'voices'):
        for i, row in enumerate(data[kind]):
            if kind == 'story':
                method = row.get('attribution')
                if row.get('status') != 'confirmed' or method not in ('slot', 'talk', 'offscreen'):
                    continue
                source = 'offscreen' if method == 'offscreen' else 'story'
                fields = ('speaker', 'chapter', 'script_id', 'dialogue_index', 'attribution')
            else:
                source = 'battle' if row.get('voice_group') in ('battle', 'treasureDevice') else 'myroom'
                fields = ('servant_name', 'category', 'voice_group', 'form_label', 'voice_prefix')
            if not opts[source]:
                continue
            meta = {k: _field(row.get(k)) for k in ('region', 'servant_id', *fields)}
            for origin, text in _versions(row, opts['machine']):
                yield dict(meta, source=source, record_id=_field(row.get('record_id')) or f'{kind}:{i}',
                           translation_origin=origin, text=text)


def _lore(data, opts):
    if not opts['lore']:
        return
    for profile in data['lore']:
        comments = profile.get('comments')
        if not isinstance(comments, list):
            continue
        for i, item in enumerate(comments):
            if not isinstance(item, dict):
                continue
            region = _field(profile.get('region'))
            if not opts['spoilers'] and (region == 'JP' or item.get('condType') != 'none' or item.get('condMessage')):
                continue
            comment = _field(item.get('comment'))
            if comment:
                yield dict(source='lore', region=region, servant_id=_field(profile.get('servant_id')),
                           name=_field(profile.get('name')), section=_field(item.get('id')) or str(i + 1),
                           condition=_field(item.get('condMessage') or item.get('condType')),
                           translation_origin='none' if region == 'JP' else 'official', text=comment)


def _patterns(parts, separator):
    for size in range(2, 6):
        for i in range(len(parts) - size + 1):
            yield separator.join(parts[i:i + size])


def _frequent(counts, minimum=2):
    # A phrase repeated twice in one line is only one observation.
    return sorted(((p, n) for p, n in counts.items() if n >= minimum), key=lambda v: (-v[1], -len(v[0]), v[0]))[:8]


def style_digest(rows):
    counts = Counter(r['source'] for r in rows)
    result = {'breakdown': {k: counts[k] for k in SOURCES}, 'groups': {}}
    for origin in ORIGINS:
        lines = [r['text'] for r in rows if r['translation_origin'] == origin]
        n = len(lines)
        if origin == 'machine':
            result['breakdown']['machine'] = n
        if not n:
            continue
        words, cjk, addresses = Counter(), Counter(), Counter()
        for line in lines:
            normalized = unicodedata.normalize('NFKC', line).casefold()
            words.update({phrase for part in re.split(r'[.!?。！？、]', CJK.sub('.', normalized))
                          for phrase in _patterns(WORD.findall(part), ' ')})
            cjk.update({p for run in CJK.findall(normalized) for p in _patterns(run, '')})
            addresses.update(set(ADDRESS.findall(line)))
        lengths = sorted(map(len, lines))
        rates = {key: round(100 * sum(bool(re.search(pattern, line)) for line in lines) / n, 1)
                 for key, pattern in [('question', r'[?？]'), ('exclamation', r'[!！]'), ('ellipsis', r'…|\.{3}|。{3}')]}
        result['groups'][origin] = dict(count=n, small_sample=n < 20, rates=rates,
            lengths=dict(min=lengths[0], median=statistics.median(lengths), p90=lengths[(9*n-1)//10], max=lengths[-1]),
            phrases=_frequent(words), cjk=_frequent(cjk), master=_frequent(addresses, 1))
    return result


def digest_text(digest):
    b = digest['breakdown']
    lines = [' · '.join(f'{name}: {b[k]}' for k, name in SOURCES.items()) + f" · Machine-translated subset: {b['machine']}"]
    for origin, group in digest['groups'].items():
        warning = ' (small sample)' if group['small_sample'] else ''
        lines.append(f"{ORIGINS[origin]} — {group['count']} lines{warning}")
        lines.append('Characters: ' + ' / '.join(f'{k} {v}' for k, v in group['lengths'].items()))
        lines.append(' · '.join(f'{k} {v}%' for k, v in group['rates'].items()))
        for key, label in [('phrases', 'Recurring phrases'), ('cjk', 'CJK character patterns (not morphology)'),
                           ('master', '{Master} address patterns')]:
            if group[key] or key == 'master':
                lines.append(label + ': ' + (', '.join(f'{p} ({n})' for p, n in group[key]) or 'none observed'))
    return '\n'.join(lines)


def _round_robin(streams):
    queue = deque(map(iter, streams))
    while queue:
        stream = queue.popleft()
        row = next(stream, None)
        if row is not None:
            yield row
            queue.append(stream)


def _signal(row):
    text = row['text']
    return (not any(c.isalnum() for c in text), len(text) < 15, abs(len(text) - 85))


def _representative(rows):
    # Rotate events then chapters, or forms then categories, before repeating.
    groups = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for row in sorted(rows, key=_signal):
        source = row['source']
        if 'chapter' in row:
            sub = row['chapter'] or row['script_id']
            major = sub.split(' — ', 1)[0]
        else:
            major = row['form_label'] or row['voice_prefix']
            sub = re.sub(r'\s*\d+$', '', row['category']) or row['voice_group']
        groups[row['translation_origin'] == 'machine', source][major][sub].append(row)

    streams = {key: _round_robin(_round_robin(parts.values()) for parts in majors.values())
               for key, majors in groups.items()}
    # Give strict story evidence several turns before offscreen or MT evidence.
    order = [(False, k) for k in ('story', 'myroom', 'story', 'myroom', 'story', 'battle', 'offscreen')]
    order += [(True, k) for k in ('story', 'myroom', 'battle', 'offscreen')]
    return _round_robin(streams[key] for key in order if key in streams)


def _duplicate(text, seen, index):
    key = ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())
    if not key or key in seen:
        return True
    seen.add(key)
    if len(key) >= 12:
        # Inverted trigram index avoids pairwise edit distances across the corpus.
        grams = {key[i:i+3] for i in range(len(key) - 2)}
        overlap = Counter(other for gram in grams for other in index[gram])
        if any(2 * n >= .85 * (len(grams) + size) for (_, size), n in overlap.items()):
            return True
        for gram in grams:
            index[gram].append((len(seen), len(grams)))
    return False


def select(rows, opts):
    sample = opts['mode'] == 'representative'
    remaining = opts['budget']
    selected, seen, index = [], set(), defaultdict(list)
    if sample:
        rows = [r for r in rows if len(r['text']) <= remaining]
    balance_battle = sample and any(r['source'] != 'battle' for r in rows)
    battle = 0
    for row in _representative(rows) if sample else rows:
        text = row['text']
        if balance_battle and row['source'] == 'battle' and (battle + 1) * 3 > len(selected) + 1:
            continue
        cost = len(text) + bool(selected)  # LF between complete quote bodies
        if cost > remaining or (sample and _duplicate(text, seen, index)):
            continue
        selected.append(row)
        battle += row['source'] == 'battle'
        remaining -= cost
        if remaining < 2:
            break
    return selected


def _lore_title(row):
    return (f"{row['name']} · {row['region']} #{row['servant_id']} · Official profile "
            f"{row['section']} · {row['condition']}")


def _lorebook(lore, selected, glossary):
    entries = {}

    def add(keys, title, content):
        uid = len(entries)
        entries[str(uid)] = dict(uid=uid, key=keys, keysecondary=[], comment=title, content=content,
                                 constant=False, selective=False, order=100, position=0, disable=False,
                                 useProbability=True, probability=100, extensions={})

    for row in lore:
        add([row['name'] or row['servant_id']], _lore_title(row), row['text'])
    # Match whole Latin terms, or contiguous CJK names, only in selected evidence.
    corpus = '\n'.join(' '.join(row.get(k, '') for k in ('name', 'speaker', 'servant_name', 'text'))
                       for row in [*lore, *selected]).casefold()
    words = set(re.findall(r"[\w'’-]+", corpus))

    def relevant(term):
        term = term.casefold()
        if len(term) < 2:
            return False
        if CJK.search(term):
            return term in corpus
        if ' ' not in term:
            return term in words
        return term in corpus and re.search(r'(?<!\w)' + re.escape(term) + r'(?!\w)', corpus)

    for key, value in sorted(glossary.items()):
        src, dst = _field(key), _field(value.get('target'))
        if src and dst and src != dst and (relevant(src) or relevant(dst)):
            add([src, dst], 'Local glossary · ' + _field(value.get('source')), f'{src} → {dst}')
    return {'entries': entries}


def _markdown(manifest, digest, selected, lore):
    lines = ['# Character research: ' + (manifest['profile'] or 'FGO'), '', '## Overview / Provenance',
             f"Verified {manifest['region']} {manifest['kind']} archive · TXT SHA-256 `{manifest['txt_sha256']}`",
             f"{len(selected)} dialogue samples · {len(lore)} profile sections"]
    if manifest['incomplete']:
        lines.append('Source extraction marked incomplete.')
    if lore:
        lines += ['', '## Official Profile Lore']
        for row in lore:
            lines += ['', '### ' + _lore_title(row), '', row['text']]
    lines += ['', '## Speaking Patterns Digest', '', 'Matching dialogue before sampling; rates are per line.',
              '', digest_text(digest).replace('\n', '  \n')]
    for sources, heading in [(('story', 'offscreen'), 'Story Dialogue Samples'),
                             (('myroom',), 'My Room / Bond Samples'), (('battle',), 'Battle Samples')]:
        group = [row for row in selected if row['source'] in sources]
        if not group:
            continue
        lines += ['', '## ' + heading]
        for origin, label in ORIGINS.items():
            matches = [r for r in group if r['translation_origin'] == origin]
            if matches:
                lines += ['', '### ' + label, '']
            for row in matches:
                detail = ' · '.join(row[k] for k in ('chapter', 'speaker', 'attribution', 'servant_name',
                                                     'category', 'form_label') if row.get(k))
                lines.append(f"- [{row['region']} · {row['record_id']} · {detail}] {row['text']}")
    return '\n'.join(lines) + '\n'


def _examples(selected, master):
    blocks = []
    for row in selected:
        text = row['text']
        if master:
            text = re.sub(r'(?<!\{)\{Master\}(?!\})', '{{user}}', text)
        # SillyTavern comment macros keep provenance out of the character's speech.
        label = ORIGINS[row['translation_origin']] + ' · ' + SOURCES[row['source']]
        blocks.append('<START>\n{{char}}: ' + text + '\n{{// ' + label + '}}\n')
    return ''.join(blocks)


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + '\n'


def _tokens(text):
    cjk = sum(len(s) for s in CJK.findall(text))
    return cjk + (len(text) - cjk + 3) // 4


def build(data, opts, glossary=None, *, download=False):
    """Same selection and rendering for previews and downloads; ZIP previews the MD."""
    manifest = {k: _field(data['manifest'].get(k)) for k in ('profile', 'kind', 'region', 'txt_sha256')}
    manifest['incomplete'] = bool(data['manifest'].get('incomplete'))
    rows = list(_dialogue(data, opts))
    digest = style_digest(rows)
    selected = select(rows, opts)
    lore = list(_lore(data, opts))
    fmt = opts['format']
    book = _lorebook(lore, selected, glossary or {}) if fmt == 'json' or (fmt == 'zip' and download) else None
    render = {
        'md': lambda: _markdown(manifest, digest, selected, lore),
        'txt': lambda: _examples(selected, opts['master']),
        'json': lambda: _json(book),
        'jsonl': lambda: ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in [*selected, *lore]),
    }
    dialogue = '\n'.join(row['text'] for row in selected)
    counts = Counter(r['source'] for r in selected)
    counts.update(dialogue=len(selected), lore=len(lore), matching=len(rows))
    if book is not None:
        counts['entries'] = len(book['entries'])
    if not download:
        text = render['md' if fmt == 'zip' else fmt]()
        return dict(preview=text, digest=digest, highlights=digest_text(digest), counts=counts,
                    characters=len(dialogue), estimated_tokens=_tokens(dialogue),
                    preview_characters=len(text), preview_estimated_tokens=_tokens(text))
    if fmt != 'zip':
        return render[fmt]().encode('utf-8')

    manifest.update(options=opts, counts=counts, dialogue_characters=len(dialogue), schema_version=1)
    readme = ('# FGO evidence pack\n\nreference.md: sources, digest and samples.\n\n'
              'examples.txt: SillyTavern example dialogue, not a conversation.\n\n'
              'lorebook.json: starter World Info; review profile and local glossary entries before import.\n\n'
              'records.jsonl: one record per line. Filter source=lore OUT of dialogue. Translation origins: '
              'official = regional localization, none = original JP, machine = machine translation.\n\n'
              'source_manifest.json: verified TXT fingerprint, selection options and counts. '
              'Budget counts quote bodies joined by LF, not markup or lore.\n')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as bundle:
        for name, content in [('README.md', readme), ('source_manifest.json', _json(manifest)),
                              ('reference.md', render['md']()), ('examples.txt', render['txt']()),
                              ('lorebook.json', render['json']()), ('records.jsonl', render['jsonl']())]:
            bundle.writestr(zipfile.ZipInfo(name), content, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()