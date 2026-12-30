"""Offline regression tests. Use `python -m unittest discover -s tests`."""
import hashlib
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import requests

import fgo_quotes as core
import fgo_quotes_web as web
import quote_archive as archive
import research_export as research


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.root / 'cache'
        self.out = self.root / 'output' / 'demo.txt'
        self.out.parent.mkdir()
        self.out.write_text('old', encoding='utf8')
        for scope in (
            patch.multiple(web, STATE=web.JobState(), OUTPUT_DIR=self.out.parent,
                           SETTINGS_FILE=self.root / 'settings.json'),
            patch.multiple(core, PROFILES_DIR=self.root / 'profiles', GLOSSARY_FILE=self.root / 'glossary.json'),
        ):
            scope.start()
            self.addCleanup(scope.stop)
        web.save_settings(cache_dir=str(self.cache), offline=True)
        self.records = [
            {'id': 100100, 'name': 'Altria', 'className': 'saber', 'face': 'saber.png',
             'extraAssets': {'charaFigure': {'ascension': '/CharaFigure/1001000/a',
                                              'story': '/CharaFigure/98060000/b'}}},
            {'id': 1001000, 'name': 'Douman', 'face': 'douman.png'},
        ]
        self.exports = self.cache / 'NA' / 'Exports'
        for file in ('nice_servant.json', 'basic_servant.json'):
            core._atomic_write_json(self.exports / file, self.records)
        core._atomic_write_json(self.cache / 'JP' / 'Exports' / 'basic_servant.json', self.records)
        core._atomic_write_json(self.exports / 'servant_100100.json', self.records[0])
        self.scripts = {
            '1': '[charaSet A 1001000 1 Altria]\n[charaTalk A]\n@Altria\nHello!\n',
            '2': '[charaSet A 98060000 1 Intruder]\n[charaTalk A]\n@Intruder\nStory!\n',
        }
        self.urls = {sid: f'https://static.atlasacademy.io/NA/Script/{sid}.txt' for sid in self.scripts}
        self.index = {}
        for sid, text in self.scripts.items():
            bindings, speakers = core.scan_script_raw_index(text)
            self.index[sid] = {'c': bindings, 's': speakers}
            core._atomic_write_text(core.cache_path_for_url(self.cache, self.urls[sid]), text)
        core.save_script_index(str(self.cache), 'NA', self.index)
        core._atomic_write_json(self.exports / 'figure_index.json', {'1001000': [['Altria', 1]]})
        sources = patch.object(core, 'script_urls_for_all_scripts', return_value=(set(self.urls.values()), [], self.records))
        sources.start()
        self.addCleanup(sources.stop)

    def http(self):
        server = web.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}/api/'

    def test_profile_save_confirmation_and_mismatched_selection(self):
        base = self.http()
        for name in ('a', 'b'):
            core.save_profile(name, {'aliases': [name]}, log_fn=lambda _: None)

        def run(selected, force):
            response = requests.post(base + 'run', json={
                'profile_name': selected, 'loaded_profile': 'a', 'force_ids': force,
                'out_file': str(self.out), 'offline': True,
            }, timeout=3)
            response.raise_for_status()
            for _ in range(100):
                status = requests.get(base + 'status', timeout=3).json()
                if not status['running']:
                    self.assertEqual(status['job_id'], response.json()['job_id'])
                    return status
                time.sleep(0.01)
            self.fail('Worker timed out')

        self.assertFalse(run('b', '1001000')['saved_profile'])
        self.assertEqual(json.loads(core.profile_path('b').read_text())['aliases'], ['b'])
        success = run('a', '1001000')
        self.assertEqual(success['saved_profile'], 'a', success)
        self.assertEqual(json.loads(core.profile_path('a').read_text())['chara_ids'], ['1001000'])
        self.assertFalse(run('a', 'invalid')['saved_profile'])

    def test_pass2_partial_and_total_failure(self):
        config = core.ExtractionConfig(cache_dir=str(self.cache), out=str(self.out), offline=True,
                                       chara_ids=['1001000', '98060000'])
        core.cache_path_for_url(self.cache, self.urls['2']).unlink()
        result = core.run_extraction(config, on_log=lambda _: None)
        self.assertEqual(result['failed_scripts'], 1)
        self.assertTrue(archive.verified(self.out)['manifest']['incomplete'])
        report = self.out.with_name('demo_report.txt')
        self.assertEqual(report.read_text(encoding='utf8').count(self.urls['2']), 1)
        saved = {p: p.read_bytes() for p in self.out.parent.iterdir()}
        core.cache_path_for_url(self.cache, self.urls['1']).unlink()
        with self.assertRaisesRegex(RuntimeError, 'no candidate scripts'):
            core.run_extraction(config, on_log=lambda _: None)
        for path, content in saved.items():
            self.assertEqual(path.read_bytes(), content)

    def test_archive_preserves_txt_positions_performances_and_cached_lore(self):
        text = self.scripts['1'] + '@Altria\nHello!\n@A:Unknown\nWait.\n[charaTalk off]\n@Altria\nBye.\n'
        core._atomic_write_text(core.cache_path_for_url(self.cache, self.urls['1']), text)
        clips = [core.STATIC_BASE + '/NA/Audio/' + name for name in ('b.mp3', 'a.mp3')]
        voice = {'name': 'Greeting', 'subtitle': 'Hey!', 'audioAssets': clips,
                 'delay': [0, 0.3], 'conds': [{'value': 2}], 'playConds': [{'value': 3}]}
        profile = {'cv': 'Actor', 'illustrator': 'Artist', 'comments': [
            {'id': 1, 'comment': 'Lore', 'condType': 'bond', 'condValues': [2], 'condMessage': 'Bond 2'}],
            'voices': [{'type': 'home', 'voicePrefix': 0, 'voiceLines': [voice, dict(voice, audioAssets=clips[::-1])]}]}
        core._atomic_write_json(self.exports / 'servant_100100_lore.json', dict(self.records[0], profile=profile))
        cfg = core.ExtractionConfig(cache_dir=str(self.cache), out=str(self.out), offline=True, profile='demo',
                                    servant_ids=['100100'], group_by_chapter=True, deduplicate=True,
                                    voice_myroom=True, translate_api_key='do-not-export', write_rejected=True)
        with patch.object(core, 'servant_linked_script_urls', return_value={}):
            core.run_extraction(cfg, on_log=lambda _: None)
        self.assertEqual(self.out.read_bytes(), b'## Script 1\n[Altria] Hello!\n[Altria] Bye.\n')
        for path in self.out.parent.glob('*.txt'):
            data = archive.verified(path)
            self.assertIsNotNone(data, path)
            self.assertEqual(data['manifest']['txt_sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertNotIn(str(self.root), str(data))
            self.assertNotIn('do-not-export', str(data))
        self.assertTrue(all(f['name'].endswith('.txt') for f in web.list_output_files()))
        data = archive.verified(self.out)
        self.assertEqual(data['schema_version'], 1)
        self.assertEqual(data['manifest']['profile'], 'demo')
        self.assertFalse(data['manifest']['incomplete'])
        self.assertEqual([r['line_index'] for r in data['story']], [1, None, 2, None])
        first, _, last, review = data['story']
        self.assertEqual((first['record_id'], first['servant_id'], first['attribution']), ('NA:1:0', '100100', 'talk'))
        self.assertEqual((last['dialogue_index'], last['attribution'], last['servant_id']), (3, 'offscreen', None))
        self.assertEqual(review['status'], 'review')
        self.assertEqual(archive.verified(self.out.with_name('demo_review.txt'))['story'], [dict(review, line_index=0)])
        self.assertEqual(data['lore'][0]['comments'], profile['comments'])
        voices = self.out.with_name('demo_voices.txt')
        self.assertEqual(voices.read_bytes(), b'# Altria | class=saber | id=100100 | No. ?\n\n## home\n[Greeting] Hey!\n\n')
        self.assertEqual([v['audio_assets'] for v in data['voices']], [clips, clips[::-1]])
        self.assertEqual([v['line_index'] for v in archive.verified(voices)['voices']], [3, 3])
        self.assertEqual(data['voices'][0]['play_conds'], voice['playConds'])
        self.assertEqual(data['voices'][0]['delay'], voice['delay'])

    def test_bilingual_archive_and_jp_catchup(self):
        cache = str(self.cache)
        jp_url = core.STATIC_BASE + '/JP/Script/03/0300.txt'
        core._atomic_write_text(core.cache_path_for_url(self.cache, jp_url), '@Altria\n原文\n@Altria\n未訳\n')
        core._atomic_write_json(self.cache / 'translations' / 'google_en.json', {'原文': 'Translated'})
        cfg = core.ExtractionConfig(cache_dir=cache, out=str(self.out), offline=True, aliases=['Altria'],
                                    include_jp_catchup=True, translate_bilingual=True, group_by_chapter=True)
        with patch.object(core, 'script_urls_for_all_scripts', side_effect=[({self.urls['1']}, [], []), ({jp_url}, [], [])]):
            core.run_extraction(cfg, on_log=lambda _: None)
        data = archive.verified(self.out)
        self.assertTrue(data['manifest']['jp_catchup'])
        base, translated, missing = data['story']
        self.assertEqual(base['attribution'], 'name')
        self.assertEqual(translated['region'], 'JP')
        self.assertEqual(translated['translation_origin'], 'machine')
        self.assertEqual(missing['translation_origin'], 'none')
        raw = self.out.with_name('demo_jp_raw.txt')
        original = archive.verified(raw)['story'][0]
        self.assertEqual(original['record_id'], translated['record_id'])
        self.assertEqual(original['text'], translated['original_text'])
        out = core.translate_quote_file(str(raw), cache_dir=cache, offline=True, bilingual=True, on_log=lambda _: None)
        for txt in (self.out, Path(out['out'])):
            lines = txt.read_text(encoding='utf8').splitlines()
            row = archive.verified(txt)['story'][-2]
            self.assertEqual(row['translation_origin'], 'machine')
            self.assertEqual(lines[row['line_index']], '[Altria] Translated')
            self.assertEqual(lines[row['other_lines'][0]['line_index']], '[Altria] 原文')

    def test_archive_http_verification_and_legacy_fallback(self):
        url = self.http() + 'archive'

        def get(path):
            return requests.get(url, params={'path': str(path)}, timeout=3)

        self.assertEqual(get(self.out).json(), {'available': False})
        self.assertEqual(get(core.PROFILES_DIR / 'not_output.txt').status_code, 403)
        self.assertEqual(get(archive.companion(self.out)).status_code, 400)
        cfg = core.ExtractionConfig(cache_dir=str(self.cache), out=str(self.out), offline=True, aliases=['Altria'])
        core.run_extraction(cfg, on_log=lambda _: None)
        self.assertEqual(get(self.out).json(), dict(archive.verified(self.out), available=True))
        self.out.write_bytes(self.out.read_bytes().replace(b'\n', b'\r\n'))
        self.assertEqual(get(self.out).json(), {'available': False})
        out = core.translate_quote_file(str(self.out), cache_dir=str(self.cache), offline=True, on_log=lambda _: None)
        self.assertFalse(archive.companion(out['out']).exists())
        archive.companion(self.out).write_bytes(b'{')
        self.assertEqual(get(self.out).json(), {'available': False})

    def test_context_is_bounded_cache_only_and_preserves_choice_positions(self):
        url = self.http() + 'context'
        sid = '9403_test'
        path = self.cache / 'NA' / 'Script' / '94' / '9403' / (sid + '.txt')
        script = '@A\nOne\n？1：Yes\n？2：No\n？！\n[branch x]\n@B\nTwo\n[k]\n' + '@C\nNext\n' * 60
        core._atomic_write_text(path, script)

        def post(**fields):
            body = {'region': 'NA', 'script_id': sid, 'dialogue_index': 1}
            return requests.post(url, json={**body, **fields}, timeout=3)

        with patch.object(core, '_get_session') as network, patch.object(core, 'load_one_script') as loader, \
                patch.object(core, 'parse_script', wraps=core.parse_script) as parser:
            result = post().json()
            self.assertEqual(result['window'], 6)
            rows = result['entries']
            self.assertEqual([r['text'] for r in rows if r['kind'] == 'boundary'], ['？1：Yes', '？2：No', '？！', '[branch x]'])
            self.assertEqual([r['text'] for r in rows if r.get('active')], ['Two'])
            self.assertEqual(len(post(window=500, dialogue_index=30).json()['entries']), 51)
            self.assertEqual(parser.call_count, 1)
            core._atomic_write_text(path, '@A\nChanged\n')
            self.assertEqual(post(dialogue_index=0).json()['entries'][0]['text'], 'Changed')
            self.assertEqual(parser.call_count, 2)
            for value in ('../1', '1.txt', 'a/b', 'a\\b', '1\n', '', '漢字', 1, None):
                self.assertEqual(post(script_id=value).status_code, 400, value)
            self.assertEqual(post(region='../NA').status_code, 400)
            self.assertEqual(post(dialogue_index=-1).status_code, 400)
            self.assertEqual(post(window=True).status_code, 400)
            web.save_settings(offline=False)
            self.assertEqual(post(script_id='missing').status_code, 404)
            network.assert_not_called()
            loader.assert_not_called()

    def test_forced_story_and_explicit_exclusion(self):
        config = core.ExtractionConfig(cache_dir=str(self.cache), out=str(self.out), offline=True,
                                       servant_ids=['100100'], chara_ids=['98060000'], story_figures='none')
        with patch.object(core, 'servant_linked_script_urls', return_value={}):
            core.run_extraction(config, on_log=lambda _: None)
            self.assertIn('Story!', self.out.read_text(encoding='utf8'))
            config.exclude_chara_ids = ['98060000']
            core.run_extraction(config, on_log=lambda _: None)
            self.assertNotIn('Story!', self.out.read_text(encoding='utf8'))

    def test_face_id_namespaces_and_ambiguous_ownership(self):
        url = self.http() + 'face-lookup'
        payload = {'figure_ids': ['1001000', '98060000'], 'servant_ids': ['1001000']}
        data = requests.post(url, json=payload, timeout=3).json()
        self.assertEqual(data['figure_map'], {'1001000': '100100', '98060000': '100100'})
        self.assertEqual({r['id']: r['face'] for r in data['rows']},
                         {'100100': 'saber.png', '1001000': 'douman.png'})
        self.records[1]['extraAssets'] = self.records[0]['extraAssets']
        core._atomic_write_json(self.exports / 'nice_servant.json', self.records)
        self.assertEqual(requests.post(url, json=payload, timeout=3).json()['figure_map'], {})

    def test_preflight_matches_extraction_and_missing_cache(self):
        url = self.http() + 'preflight'
        self.index['1']['c'] += [['1001000', 'Secret'], ['1001000', 'Shared'], ['900000', 'Shared']]
        core.save_script_index(str(self.cache), 'NA', self.index)
        for mode, expected in [('auto', ['1001000']), ('none', ['1001000']), ('all', ['1001000', '98060000'])]:
            payload = {'servant_ids': ['100100'], 'story_figures': mode, 'exclude_names': ['Secret']}
            data = requests.post(url, json=payload, timeout=3).json()
            self.assertFalse(data['incomplete'])
            self.assertEqual(data['allowed_figure_ids'], expected)
            self.assertEqual(data['ambiguous_aliases'], [])
            logs = []
            config = core.ExtractionConfig(cache_dir=str(self.cache), out=str(self.out), offline=True,
                                           servant_ids=['100100'], story_figures=mode, exclude_names=['Secret'])
            with patch.object(core, 'servant_linked_script_urls', return_value={}):
                core.run_extraction(config, on_log=logs.append)
            self.assertIn(f'[NA identity] figure IDs: {expected}', logs)
            self.assertIn(f"[NA pass 2/2] {data['candidate_scripts']} candidate scripts to parse.", logs)
            self.assertNotIn('secret', next(line for line in logs if 'identity] aliases:' in line))
        (self.exports / 'basic_servant.json').unlink()
        (self.exports / 'script_index.json').unlink()
        data = requests.post(url, json=payload, timeout=3).json()
        self.assertTrue(data['incomplete'])
        self.assertEqual(data['jp_only_servants'], [])

    def test_cursor_rollover_and_last_job(self):
        state = web.STATE
        state.try_start('translation')
        for i in range(2001):
            state.append_log(str(i))
        state.finish('Cancelled.')
        data = requests.get(self.http() + 'status?since=2000', timeout=3).json()
        self.assertEqual(data['job_type'], 'translation')
        self.assertEqual(data['logs'], ['2000'])
        self.assertEqual(data['log_total'], 2001)
        self.assertFalse(data['log_reset'])
        self.assertTrue(state.snapshot(1)['log_reset'])
        self.assertEqual(len(state.snapshot(1)['logs']), 1500)

    def test_settings_failure_is_visible(self):
        with patch.object(core, '_atomic_write_json', side_effect=OSError('disk full')):
            response = requests.post(self.http() + 'settings', json={'offline': False}, timeout=3)
        self.assertEqual(response.status_code, 500)
        self.assertIn('disk full', response.json()['error'])
        self.assertTrue(web.load_settings()['offline'])

    def test_cancel_final_translation_batch_preserves_output(self):
        event = threading.Event()
        source = self.root / 'raw.txt'
        source.write_text('[Speaker] Hello\n', encoding='utf8')

        def translate(batch, target_lang):
            event.set()
            return ['translated'] * len(batch)

        with patch.object(core, '_translate_google_free', side_effect=translate):
            with self.assertRaises(core.CancelledError):
                core.translate_quote_file(str(source), str(self.out), cache_dir=str(self.cache),
                                          on_log=lambda _: None, cancel_event=event)
        self.assertEqual(self.out.read_text(), 'old')
        self.assertTrue(list((self.cache / 'translations').glob('*.json')))

    def test_voice_allowlist_offline_and_redirects(self):
        base = self.http() + 'voice'
        url = core.STATIC_BASE + '/NA/Audio/ChrVoice_100100/0_H080.mp3'

        def get(asset, **params):
            return requests.get(base, params={'url': asset, **params}, timeout=3)

        with patch.object(core, '_get_session') as session:
            for bad in (url.replace('https:', 'http:'), url.replace('.io/', '.io.invalid/'),
                        url.replace('.io/', '.io:443/'), url.replace('static.', 'user@static.'),
                        url.replace('NA/', 'XX/'), url.replace('/Audio/', '/Script/'),
                        url.replace('0_H', '../0_H'), url.replace('0_H', '%2e%2e/0_H'),
                        url.replace('0_H', 'path\\0_H'), url + '?a=1', url + '#', url + '#x',
                        url + '.txt', url + '\n', url + ';.mp3'):
                self.assertEqual(get(bad).status_code, 400, bad)
            for ext in ['mp3', 'ogg', 'wav']:
                self.assertEqual(get(url[:-3] + ext, offline=0).status_code, 404)
            self.assertEqual(get(url, check=1).json(), {'offline': True, 'cached': False})
            web.save_settings(offline=False)
            self.assertEqual(get(url, offline=1).status_code, 404)
            self.assertFalse(get(url, check=1).json()['cached'])
            session.assert_not_called()
            response = session.return_value.get.return_value.__enter__.return_value
            response.status_code = 302
            self.assertEqual(get(url).status_code, 404)
            self.assertFalse(session.return_value.get.call_args.kwargs['allow_redirects'])
            response.iter_content.assert_not_called()
            response.status_code = 200
            response.is_redirect = False
            response.iter_content.return_value = [b'1234', b'5678']
            with patch.object(web, '_VOICE_LIMIT', 6):
                self.assertEqual(get(url).status_code, 404)
            self.assertFalse(list((self.cache / 'NA' / 'Voices').iterdir()))

    def test_voice_ranges_cache_stats_and_selective_clear(self):
        base = self.http()
        url = core.STATIC_BASE + '/NA/Audio/ChrVoice_1/hello.ogg'
        assets = [url, url.replace('_1/', '_2/'), url.replace('/NA/', '/JP/').replace('.ogg', '.wav')]
        face = self.cache / 'NA' / 'Faces' / 'test.png'
        face.parent.mkdir(parents=True)
        face.write_bytes(b'face')
        before = requests.get(base + 'cache/stats', timeout=3).json()

        def get(asset, byte_range=None):
            headers = {'Range': byte_range} if byte_range else {}
            return requests.get(base + 'voice', params={'url': asset}, headers=headers, timeout=3)

        with patch.object(core, '_get_session') as session:
            web.save_settings(offline=False)
            response = session.return_value.get.return_value.__enter__.return_value
            response.status_code, response.is_redirect = 200, False
            response.iter_content.return_value = [b'01234', b'56789']
            for asset in assets:
                self.assertEqual(get(asset, 'bytes=0-1').content, b'01')
            self.assertEqual(session.return_value.get.call_count, 3)
            web.save_settings(offline=True)
            session.reset_mock()
            full = get(url)
            self.assertEqual(full.status_code, 200)
            self.assertEqual(full.content, b'0123456789')
            self.assertEqual(full.headers['Content-Type'], 'audio/ogg')
            self.assertEqual(full.headers['Accept-Ranges'], 'bytes')
            for header, bounds, payload in [('bytes=2-4', '2-4', b'234'), ('bytes=7-', '7-9', b'789'),
                                             ('bytes=-2', '8-9', b'89'), ('bytes=5-99', '5-9', b'56789')]:
                partial = get(url, header)
                self.assertEqual(partial.status_code, 206)
                self.assertEqual(partial.headers['Content-Range'], f'bytes {bounds}/10')
                self.assertEqual(int(partial.headers['Content-Length']), len(payload))
                self.assertEqual(partial.content, payload)
            for header in ('bytes=10-', 'bytes=-0', 'bytes=5-3', 'bytes=1-3,5-6', 'bytes=-'):
                failed = get(url, header)
                self.assertEqual(failed.status_code, 416)
                self.assertEqual(failed.headers['Content-Range'], 'bytes */10')
            stats = requests.get(base + 'cache/stats', timeout=3).json()
            self.assertEqual(stats['regions']['NA']['voices_count'], 2)
            self.assertEqual(stats['regions']['JP']['voices_bytes'], 10)
            self.assertEqual(stats['total_bytes'], before['total_bytes'] + 30)
            keep = self.cache / 'JP' / 'Voices' / 'keep.json'
            keep.write_bytes(b'{}')
            result = requests.post(base + 'cache/clear-voices', json={'cache_dir': str(self.root)}, timeout=3).json()
            self.assertEqual((result['cleared_files'], result['cleared_bytes']), (3, 30))
            self.assertEqual(result['stats']['regions'], before['regions'])
            self.assertTrue(keep.exists() and face.exists())
            self.assertEqual(get(url).status_code, 404)
            session.assert_not_called()

    def companion(self, kind='story', **kwargs):
        data = archive.build(kind, 'demo', 'NA', False, False, **kwargs)
        data['manifest']['txt_sha256'] = archive.fingerprint(self.out.read_bytes())
        core._atomic_write_json(archive.companion(self.out), data)
        return data

    def wait_for_job(self):
        deadline = time.monotonic() + 3
        while web.STATE.snapshot()['running'] and time.monotonic() < deadline:
            time.sleep(.01)
        state = web.STATE.snapshot()
        self.assertFalse(state['running'])
        return state

    def test_cache_all_offline_verified_voice_only_and_skips(self):
        base = self.http()
        url = base + 'voices/cache-all'
        body = {'path': str(self.out)}
        a, b, c = ['https://static.atlasacademy.io/NA/Audio/' + letter + '.mp3' for letter in 'abc']
        takes = [{'audio_assets': [a, b, a, 'http://bad/unsafe.mp3']}, {'audio_assets': [b, c, None]}]
        self.companion('voices', voices=takes)
        with patch.object(web, '_fetch_voice') as fetch:
            self.assertEqual(requests.post(url, json=body).status_code, 409)
            web.save_settings(offline=False)
            self.companion(voices=takes)
            self.assertEqual(requests.post(url, json=body).status_code, 400)
            fetch.assert_not_called()
            self.companion('voices', voices=takes)
            cached = web._resolve_voice_target(a, str(self.cache))
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(b'cached')
            fetch.side_effect = lambda link, dest, cancel: link == b
            self.assertTrue(requests.post(url, json=body).json()['started'])
            state = self.wait_for_job()
            self.assertEqual(state['job_type'], 'voice_cache')
            self.assertEqual(state['progress']['current'], 3)
            self.assertEqual(state['progress']['total'], 3)
            self.assertIn('1 cached, 1 skipped, 1 failed', state['logs'][-1])
            self.assertCountEqual([call.args[0] for call in fetch.call_args_list], [b, c])

    def test_cache_all_cancel_during_stream(self):
        base = self.http()
        web.save_settings(offline=False)
        urls = [f'https://static.atlasacademy.io/JP/Audio/{i}.wav' for i in range(10)]
        self.companion('voices', voices=[{'audio_assets': urls}])
        started = threading.Event()

        def chunks(size):
            yield b'partial'
            started.set()
            web.STATE.cancel_event.wait(3)
            yield b'end'

        with patch.object(core, '_get_session') as session:
            response = session.return_value.get.return_value.__enter__.return_value
            response.status_code, response.is_redirect = 200, False
            response.iter_content.side_effect = chunks
            url = base + 'voices/cache-all'
            body = {'path': str(self.out)}
            self.assertTrue(requests.post(url, json=body).ok)
            self.assertTrue(started.wait(2))
            self.assertEqual(requests.post(url, json=body).status_code, 409)
            self.assertEqual(requests.post(base + 'cache/clear-voices', json={}).status_code, 409)
            self.assertTrue(requests.post(base + 'cancel', json={}).ok)
            self.assertIn('Cancelled', self.wait_for_job()['progress']['stage'])
            self.assertLessEqual(session.return_value.get.call_count, 2)
            self.assertFalse(list(self.cache.rglob('*.tmp')) + list(self.cache.rglob('*.wav')))

    def test_representative_budget_balance_and_near_duplicates(self):
        line = 'A long journey begins here, right now!'
        def story(text, chapter='One', method='slot'):
            return dict(text=text, chapter=chapter, attribution=method, status='confirmed', region='NA')

        data = self.companion(story=[story('From the shadows!', method='offscreen'),
            story(line), story(line.upper()), story('A long journey begins here right now...'),
            story('A long journey begins here right now too!'), story('A short reply.', 'Two', 'talk')])
        opts = research.options(dict(budget=len(line), offscreen=True, format='jsonl'))
        result = research.build(data, opts)
        self.assertEqual(result['characters'], len(line))
        self.assertEqual(json.loads(result['preview'])['text'], line)
        self.assertEqual(research.build(data, dict(opts, budget=3))['counts']['dialogue'], 0)
        opts['budget'] = 5000
        result = research.build(data, opts)
        self.assertEqual(result, research.build(data, opts))
        self.assertEqual(result['counts']['dialogue'], 3)
        self.assertEqual(result['characters'], len('\n'.join(json.loads(s)['text'] for s in result['preview'].splitlines())))
        self.assertEqual(research.build(data, dict(opts, mode='all'))['counts']['dialogue'], 6)
        data['voices'] = [dict(text=f'Attack {i}!', voice_group='battle', region='NA') for i in range(20)]
        result = research.build(data, dict(opts, battle=True))
        self.assertLess(result['counts']['battle'], result['counts']['story'])
        self.assertEqual(research.build(data, dict(opts, battle=True, story=False, offscreen=False))['counts']['battle'], 20)

    def test_digest_filters_origins_and_attribution(self):
        rows = [dict(text='Not a quote', attribution=m, status=s, region='NA')
                for m, s in [('talk', 'review'), ('promoted', 'confirmed'), ('name', 'confirmed'), ('offscreen', 'confirmed')]]
        rows.extend(dict(text=t, region='NA', status='confirmed', attribution='talk')
                    for t in ('Dear {Master}, will you wait?', 'Will you wait... Yes!'))
        rows.extend(dict(text=mt, region='JP', status='confirmed', attribution='slot', translation_origin='machine',
                         original_text=jp, other_lines=[{'text': jp, 'translation_origin': 'none'}])
                    for jp, mt in [('おはようございます！', 'Good morning!'), ('おはよう？', 'Good day?')])
        del rows[-1]['other_lines']  # translated-only TXT still has the original JP evidence
        data = self.companion(story=rows)
        opts = research.options(dict(format='txt'))
        result = research.build(data, opts)
        self.assertNotIn('Not a quote', result['preview'])
        self.assertIn('{Master}', result['preview'])
        self.assertNotIn('Good', result['preview'])
        self.assertNotIn('machine', result['digest']['groups'])
        groups = research.build(data, dict(opts, machine=True))['digest']['groups']
        self.assertEqual(groups['machine']['count'], 2)
        self.assertEqual(groups['none']['count'], 2)
        self.assertIn(('おはよう', 2), groups['none']['cjk'])
        self.assertIn(('will you wait', 2), groups['official']['phrases'])
        self.assertTrue(groups['official']['small_sample'])
        self.assertEqual(groups['official']['master'], [('Dear {Master}', 1)])
        self.assertEqual(set(groups['official']['rates'].values()), {50.0})

    def test_research_path_and_fingerprint_guards(self):
        base = self.http()
        self.companion('voices', voices=[{'text': 'Hello'}])
        web.save_settings(offline=False)
        for route in ('research/preview', 'research/export', 'voices/cache-all'):
            for path in (core.PROFILES_DIR / 'test.txt', self.out.parent / '..' / 'test.txt',
                         self.root / 'outside.txt', archive.companion(self.out)):
                self.assertIn(requests.post(base + route, json={'path': str(path)}).status_code, (400, 403))
            self.assertEqual(requests.post(base + route, json={'path': str(self.out), 'txt_sha256': 'old'}).status_code, 400)
            self.out.write_bytes(b'edited')
            self.assertEqual(requests.post(base + route, json={'path': str(self.out)}).status_code, 400)
            self.out.write_bytes(b'old')
        for bad in ({'format': '../secret'}, {'budget': True}, {'budget': -1}, {'spoilers': 'false'}):
            self.assertEqual(requests.post(base + 'research/export', json=dict(bad, path=str(self.out))).status_code, 400)

    def test_research_exports_spoilers_glossary_zip_and_preview(self):
        self.out = self.out.rename(self.out.with_name('test #名前.txt'))
        base = self.http() + 'research/'
        lore = [{'name': 'Altria', 'region': 'NA', 'servant_id': '100100', 'comments': [
            {'id': 1, 'condType': 'none', 'comment': 'Encyclopedia only.'},
            {'condType': 'none', 'condMessage': 'quest', 'comment': 'Hidden quest'},
            {'condType': 'bond', 'comment': 'Hidden bond'}]},
            {'region': 'JP', 'name': 'Other', 'comments': [{'condType': 'none', 'comment': 'Hidden JP'}]}]
        data = self.companion(lore=lore, story=[dict(status='confirmed', attribution='slot', region='NA',
            text='Hello, {Master}! How is Mash?', speaker='Altria', api_key='private-value')])
        data['manifest'].update(path=str(self.root), key='private-value')
        core._atomic_write_json(archive.companion(self.out), data)
        core.save_user_glossary({'*': {'セイバー': 'Altria', '無関係': 'Unrelated'}})
        body = dict(path=str(self.out), lore=True, master=True, api_key='private-value')
        files = {}
        with patch.object(core, '_get_session', side_effect=AssertionError('unexpected network')):
            for fmt in research.FORMATS:
                req = dict(body, format=fmt)
                preview = requests.post(base + 'preview', json=req).json()
                result = requests.post(base + 'export', json=req)
                self.assertEqual(result.status_code, 200, result.content[:200])
                self.assertEqual(result.headers['Content-Disposition'], f'attachment; filename="test_research.{fmt}"')
                files[fmt] = result.content
                self.assertEqual(preview['preview'].encode(), files['md' if fmt == 'zip' else fmt])
                self.assertEqual(preview['preview_characters'], len(preview['preview']))
            revealed = requests.post(base + 'preview', json=dict(body, spoilers=True)).json()
            self.assertEqual(revealed['counts']['lore'], 4)
        self.assertIn(b'<START>\n{{char}}: Hello, {{user}}! How is Mash?', files['txt'])
        self.assertNotIn(b'{{user}}:', files['txt'])
        self.assertNotIn(b'Encyclopedia', files['txt'])
        entries = json.loads(files['json'])['entries']
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries['0']['key'], ['Altria'])
        self.assertIn('Official profile', entries['0']['comment'])
        self.assertEqual(entries['1']['uid'], 1)
        self.assertIn('glossary', entries['1']['comment'])
        self.assertEqual([json.loads(s)['source'] for s in files['jsonl'].splitlines()], ['story', 'lore'])
        with zipfile.ZipFile(io.BytesIO(files['zip'])) as pack:
            self.assertEqual(len(pack.namelist()), 6)
            self.assertIn('README.md', pack.namelist())
            self.assertEqual(json.loads(pack.read('source_manifest.json'))['txt_sha256'], data['manifest']['txt_sha256'])
            for name in pack.namelist():
                self.assertEqual(name, Path(name).name)
                text = pack.read(name).decode()
                for forbidden in ('private-value', 'Hidden', 'Unrelated', self.root.name, 'api_key'):
                    self.assertNotIn(forbidden, text)
                if name not in ('README.md', 'source_manifest.json'):
                    self.assertEqual(pack.read(name), files[Path(name).suffix[1:]])

    def test_tab_shutdown_waits_for_last_tab_reload_and_active_job(self):
        with web.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler) as server:
            tabs = server.tabs = web.BrowserTabs(server, grace=0.05)
            thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            try:
                tabs.connect()
                tabs.connect()
                tabs.disconnect()
                self.assertFalse(tabs.stopped.wait(0.1))
                tabs.disconnect()
                tabs.connect()  # Page reload before the grace period expires.
                self.assertFalse(tabs.stopped.wait(0.1))
                web.STATE.try_start('extract')
                tabs.disconnect()
                self.assertFalse(tabs.stopped.wait(0.15))
                web.STATE.finish('Done')
                thread.join(2)
                self.assertFalse(thread.is_alive())
            finally:
                tabs.stopped.set()
                server.shutdown()

    def test_windowless_main(self):
        with patch.object(sys, 'stdout', None), patch.object(sys, 'stderr', None), \
                patch.object(web, 'ThreadingHTTPServer') as server, patch.object(threading, 'Timer'):
            web.main()
            server.return_value.serve_forever.assert_called_once()

    def test_quit_stops_serving(self):
        with web.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            url = f'http://127.0.0.1:{server.server_port}/api/shutdown'
            self.assertEqual(requests.post(url, json={}, timeout=3).json(), {'bye': True})
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())

    def test_jp_name_not_jp_only(self):
        with patch.object(core, 'load_basic_servants', side_effect=[self.records, [{'id': 100100, 'name': 'アルトリア'}]]):
            result = core.find_servant_records('NA', 'アルトリア', str(self.cache), False, include_jp=True)
        self.assertFalse(result[0]['jp_only'])