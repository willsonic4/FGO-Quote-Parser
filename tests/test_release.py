"""Offline regression tests. Use `python -m unittest discover -s tests`."""
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

import fgo_quotes as core
import fgo_quotes_web as web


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
        report = self.out.with_name('demo_report.txt')
        self.assertEqual(report.read_text(encoding='utf8').count(self.urls['2']), 1)
        saved = {p: p.read_bytes() for p in self.out.parent.iterdir()}
        core.cache_path_for_url(self.cache, self.urls['1']).unlink()
        with self.assertRaisesRegex(RuntimeError, 'no candidate scripts'):
            core.run_extraction(config, on_log=lambda _: None)
        for path, content in saved.items():
            self.assertEqual(path.read_bytes(), content)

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