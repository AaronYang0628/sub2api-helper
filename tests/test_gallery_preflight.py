"""An explicit private test qualifies only the settings that actually ran."""

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from helper.app import create_app
from helper.config import Config
from helper.gallery import DEFAULT_PROMPT, Gallery, GalleryError
from helper.gallery_generation import GenerationFailure
from helper.store import Store


ARTWORK = {"kind": "html", "content": '<svg viewBox="0 0 20 20"><circle cx="10" cy="10" r="6"/></svg>'}
SETUP = {"model": "minimax-m4", "key_id": 23, "api_format": "responses", "reasoning_effort": "low", "timeout_seconds": 300}


class GalleryPreflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_draft_preflight_qualifies_exact_setup_without_publishing_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'gallery.db'
            clock = datetime(2026, 12, 1, tzinfo=timezone.utc)
            generate = AsyncMock(return_value=ARTWORK)
            site = 'first.example.test'
            store = Store(path)
            gallery = Gallery(store, generate, clock=lambda: clock, site=lambda: site)
            with self.assertRaisesRegex(GalleryError, '测试生成'):
                gallery.create(2, SETUP | {'enabled': True})
            attempt = await gallery.start_test(2, SETUP)
            await asyncio.gather(*gallery._tasks.values())
            preview = gallery.test_result(attempt['id'])
            self.assertEqual((preview['status'], preview['qualified'], preview['content'], preview['prompt']),
                             ('success', True, ARTWORK['content'], DEFAULT_PROMPT))
            self.assertEqual(gallery.groups(), [])
            self.assertEqual(gallery.log(failures=False)['items'], [])
            self.assertEqual(gallery.feed()['items'], [])
            self.assertEqual(gallery.comparison(), {'config': None, 'round': None})
            self.assertEqual(generate.await_count, 1)
            self.assertEqual(generate.call_args.args[0]['reasoning_effort'], 'low')
            with self.assertRaisesRegex(GalleryError, '测试生成'):
                gallery.create(3, SETUP | {'enabled': True})
            with self.assertRaisesRegex(GalleryError, '测试生成'):
                gallery.create(2, SETUP | {'enabled': True, 'api_format': 'chat'})
            first = gallery.create(2, SETUP | {'enabled': True})['group']
            second = gallery.create(3, SETUP)['group']
            ids = [first['config_id'], second['config_id']]
            self.assertFalse(first['test_required'])
            self.assertTrue(second['test_required'])
            with self.assertRaisesRegex(GalleryError, '测试生成'):
                gallery.configure_comparison({'config_ids': ids})
            await gallery.close()
            store.close()

            store = Store(path)
            gallery = Gallery(store, generate, clock=lambda: clock, site=lambda: site)
            try:
                with self.assertRaises(GalleryError):
                    gallery.test_result(attempt['id'])
                self.assertFalse(gallery.view(ids[0])['group']['test_required'])
                site = 'second.example.test'
                self.assertTrue(gallery.view(ids[0])['group']['test_required'])
                site = 'first.example.test'
                await gallery.start_test(3, SETUP, '同题测试')
                await asyncio.gather(*gallery._tasks.values())
                gallery.configure_comparison({'config_ids': ids, 'enabled': True, 'interval_minutes': 5})
                gallery.configure(ids[1], {'reasoning_effort': 'max'})
                self.assertEqual(gallery.comparison()['config']['untested'], [ids[1]])
                self.assertIsNone(gallery.view(ids[0])['group']['comparison_next_at'])
                with self.assertRaisesRegex(GalleryError, '测试生成'):
                    await gallery.start_comparison()
                store.set_setting('modules', {'benchmark': True})
                clock += timedelta(minutes=5)
                await gallery.tick()
                self.assertEqual(generate.await_count, 2, 'blocked timer makes no model call')
                # An existing member can test alone with its current settings and shared prompt.
                await gallery.start_test(3, SETUP | {'reasoning_effort': 'max'})
                await asyncio.gather(*gallery._tasks.values())
                self.assertEqual(gallery.comparison()['config']['untested'], [])
                await gallery.start_comparison()
                await asyncio.gather(*gallery._tasks.values())
                self.assertEqual(gallery.comparison()['round']['status'], 'success')
                self.assertEqual(generate.await_count, 5)
            finally:
                await gallery.close()
                store.close()

    async def test_upgrade_retains_the_old_budget_and_proof_but_a_budget_change_needs_a_test(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'gallery.db'
            now = datetime(2026, 12, 1, tzinfo=timezone.utc)
            generate = AsyncMock(return_value=ARTWORK)
            store = Store(path)
            gallery = Gallery(store, generate, clock=lambda: now)
            cid = gallery.create(2, SETUP)['group']['config_id']
            row = gallery._job(cid)
            deadline = row['next_at']
            saved = json.loads(row['config'])
            del saved['max_output_tokens']
            saved['enabled'] = True
            # Compute the previous version's fingerprint independently.
            fields = ['', 2, SETUP['model'], SETUP['key_id'], SETUP['api_format'], SETUP['reasoning_effort'], SETUP['timeout_seconds']]
            proof = hashlib.sha256(json.dumps(fields, separators=(',', ':')).encode()).hexdigest()
            with store._db:
                store._db.execute('UPDATE gallery_jobs SET config=? WHERE config_id=?', (json.dumps(saved), cid))
                store._db.execute('INSERT INTO gallery_test_passes VALUES (?,?)', (proof, now.isoformat()))
            await gallery.close()
            store.close()

            store = Store(path)
            gallery = Gallery(store, generate, clock=lambda: now)
            try:
                self.assertEqual(gallery._job(cid)['next_at'], deadline)
                self.assertEqual(generate.await_count, 0)
                group = gallery.view(cid)['group']
                self.assertEqual((group['max_output_tokens'], group['enabled'], group['test_required']), (8192, True, False))
                for budget in (None, 16384):
                    group = gallery.configure(cid, {'max_output_tokens': budget})['group']
                    self.assertTrue(group['test_required'])
                    self.assertIsNone(group['next_at'])
                    with self.assertRaisesRegex(GalleryError, '测试生成'):
                        await gallery.start(cid, scheduled=True)
                    await gallery.start_test(2, SETUP | {'max_output_tokens': budget})
                    await asyncio.gather(*gallery._tasks.values())
                    self.assertFalse(gallery.view(cid)['group']['test_required'])
                    self.assertEqual(generate.call_args.args[0]['max_output_tokens'], budget)
            finally:
                await gallery.close()
                store.close()

    async def test_content_failures_and_single_slot(self):
        store = Store(':memory:')
        entered, release = asyncio.Event(), asyncio.Event()
        async def generate(_):
            entered.set()
            await release.wait()
            return {'kind': 'text', 'content': 'This is not artwork.'}
        gallery = Gallery(store, generate)
        try:
            group = gallery.create(2, SETUP)['group']
            test = await gallery.start_test(2, SETUP)
            await entered.wait()
            self.assertTrue(gallery.testing)
            for start in (lambda: gallery.start_test(2, SETUP), lambda: gallery.start(group['config_id'])):
                with self.assertRaises(GalleryError) as blocked:
                    await start()
                self.assertEqual(blocked.exception.status, 409)
            release.set()
            await asyncio.gather(*gallery._tasks.values())
            self.assertFalse(gallery.testing)
            self.assertFalse(gallery.test_result(test['id'])['qualified'])
            self.assertTrue(gallery.view(group['config_id'])['group']['test_required'])
            self.assertEqual(gallery.view(group['config_id'])['stats']['total'], 0)
        finally:
            await gallery.close()
            store.close()


class GalleryPreflightApiTests(unittest.TestCase):
    def test_admin_only_exact_key_lookup_and_no_public_work(self):
        config = Config(db_path=':memory:', sub2api_url='https://gateway.example.test', sub2api_admin_key='', admin_token='fixture-preflight-admin-token')
        fixture = 'fixture-server-only-model-credential'
        model_key = AsyncMock(return_value=fixture)
        generate = AsyncMock(return_value=ARTWORK)
        app = create_app(config, background=False)
        with patch('helper.upstream.Upstream.benchmark_key', model_key), patch('helper.app.generate_artwork', generate):
            with TestClient(app) as client:
                auth = {'Authorization': 'Bearer ' + config.admin_token}
                path = '/_helper/api/admin/gallery/test'
                body = {'group_id': 2, **SETUP}
                self.assertEqual(client.post(path, json=body).status_code, 401)
                self.assertEqual(client.post(path, headers=auth, json=body | {'api_key': 'invalid'}).status_code, 422)
                self.assertEqual(client.post(path, headers=auth, json=body | {'max_output_tokens': True}).status_code, 422)
                single = client.post(path, headers=auth, json=body | {'max_output_tokens': 32768})
                self.assertEqual(single.status_code, 202, single.text)
                url = path + '/' + single.json()['id']
                self.assertEqual(client.get(url).status_code, 401)
                until = time.monotonic() + 3
                while time.monotonic() < until:
                    response = client.get(url, headers=auth)
                    if response.json()['status'] != 'running':
                        break
                    time.sleep(.01)
                self.assertTrue(response.json()['qualified'])
                self.assertNotIn(fixture, response.text)
                model_key.assert_awaited_once_with(23, 2)
                self.assertEqual(generate.await_count, 1)
                self.assertEqual(generate.call_args.args[1].api_key, fixture)
                self.assertEqual(generate.call_args.args[1].max_output_tokens, 32768)
                self.assertEqual(client.get('/_helper/api/admin/gallery/logs', headers=auth).json()['items'], [])
                self.assertEqual(client.post('/_helper/api/portal/gallery/test', json=body).status_code, 404)
                generate.side_effect = GenerationFailure('timeout')
                second = client.post(path, headers=auth, json=body | {'reasoning_effort': 'high'})
                self.assertEqual(second.status_code, 202)
                self.assertEqual(client.get(url, headers=auth).status_code, 404)
