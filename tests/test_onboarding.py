"""Site-local first-use handbook, independently editable before menu publication."""

import io
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from PIL import Image

from helper.app import create_app
from helper.config import Config
from helper.upstream import UpstreamError
try:
    from tests.test_app import FakeUpstream
except ModuleNotFoundError:
    from test_app import FakeUpstream


ADMIN = '/_helper/api/admin/guide'
PORTAL = '/_helper/api/portal/guide'
MODULES = '/_helper/api/admin/modules'
PAGE = '/_helper/guide'
PUBLIC = '/_helper/api/public/guide'
AUTH = {'Authorization': 'Bearer setup-fixture'}


class Upstream(FakeUpstream):
    mode = True

    async def standard_user_mode(self, token, owner_id):
        if self.mode is None:
            raise UpstreamError('sensitive details should not appear')
        return self.mode


def png():
    data = io.BytesIO()
    Image.new('RGB', (12, 12), '#00aa8a').save(data, 'PNG')
    return data.getvalue()


class HandbookTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Config('https://origin.example.test', 'fixture-only', 'setup-fixture',
                             db_path=temp.name + '/site.db', public_url='https://public.example.test',
                             sub2api_public_url='https://public.example.test')
        self.upstream = Upstream()
        self.upstream.settings_data.update(payment_enabled=True, payment_balance_disabled=False,
                                           channel_monitor_enabled=True, allow_user_view_error_requests=True,
                                           private_marker='private-data')
        self.client = self.enterContext(TestClient(create_app(self.config, upstream=self.upstream, background=False)))
        self.store = self.client.app.state.store
        self.reader = self.session('user-jwt')

    def session(self, token):
        response = self.client.post('/_helper/api/portal/session', json={'token': token})
        return {'X-Portal-Session': response.json()['session']}

    def edit(self):
        response = self.client.get(ADMIN, headers=AUTH)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['document'], {**AUTH, 'If-Match': response.headers['etag']}

    def enable(self, **changes):
        result = self.client.put('/_helper/api/admin/modules', json={'guide': True, **changes}, headers=AUTH)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def test_default_chapters_disabled_read_only_and_menu_compatibility(self):
        self.assertEqual(self.client.get(ADMIN).status_code, 401)
        self.assertEqual(self.client.get(ADMIN, headers=self.reader).status_code, 401)
        self.assertEqual(self.client.get(PORTAL, headers=self.reader).status_code, 404)
        self.assertEqual(self.client.get('/_helper/features/guide').status_code, 404)
        doc, _ = self.edit()
        self.assertEqual([c['id'] for c in doc['chapters']], ['keys', 'topup', 'status', 'models', 'errors'])
        for c in doc['chapters']:
            self.assertTrue(any(s['image'].startswith('builtin:') for s in c['steps']))
        for phrase in ('错误请求', '400', '429', '503', '脱敏'):
            self.assertIn(phrase, str(doc['chapters'][-1]))
        flags = self.enable(catalog=True)
        self.assertEqual(flags['visibility']['guide'], 'user')
        menu = self.upstream.settings_data['custom_menu_items'][-1]
        self.assertEqual(menu['id'], 'sub2api-helper-guide')
        self.assertTrue(menu['hide_open_button'])
        self.assertEqual(self.client.get('/_helper/features/guide').status_code, 200)
        self.assertIn(self.client.put(PORTAL, headers=self.reader, json=doc).status_code, (404, 405))
        self.assertEqual(self.client.get(PORTAL, headers=AUTH).status_code, 401)
        response = self.client.get(PORTAL, headers=self.reader)
        self.assertEqual(response.json()['document'], doc)
        self.assertEqual(set(response.json()), {'document', 'links'})
        self.assertEqual(response.headers['cache-control'], 'private, no-cache')
        self.assertNotIn('private-data', response.text)
        self.assertNotIn('user-jwt', response.text)
        self.assertEqual(response.json()['links'], {
            key: 'https://public.example.test' + path for key, path in {
                'keys': '/keys', 'redeem': '/redeem', 'status': '/monitor', 'topup': '/purchase',
                'models': '/custom/sub2api-helper-catalog', 'errors': '/usage'}.items()})
        self.enable(visibility={'guide': 'admin'})
        legacy = self.client.put('/_helper/api/admin/modules', json={}, headers=AUTH).json()
        self.assertTrue(legacy['guide'])
        self.assertEqual(legacy['visibility']['guide'], 'admin')
        self.assertEqual(self.client.get(PORTAL, headers=self.reader).status_code, 403)
        self.assertEqual(self.client.get(PORTAL, headers=self.session('admin-jwt')).status_code, 200)

    def publish(self, value, expected=200):
        headers = self.edit()[1] if value is True else AUTH
        response = self.client.put(MODULES, headers=headers, json={'guide_public': value})
        self.assertEqual(response.status_code, expected, response.text)
        if expected == 200:
            self.assertIs(response.json()['guide_public'], value)
        return response.json()

    def assert_private(self, *extra):
        for path in (PAGE, PUBLIC, *extra):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 404, path)
            self.assertEqual(response.headers['cache-control'], 'no-store')

    def test_guest_access_is_explicit_local_read_only_and_not_a_portal_session(self):
        self.assert_private()
        self.publish(True, 409)
        for value in (1, 'true', 'false', None):
            self.publish(value, 422)
        flags = self.enable(benchmark=True, pricing=True, ranking=True, catalog=True, ranking_admins=False)
        self.assertFalse(flags['guide_public'])
        self.assert_private()
        for headers in ({}, self.reader):
            self.assertEqual(self.client.put(MODULES, headers=headers, json={'guide_public': True}).status_code, 401)
        self.assertNotIn('guide_public', self.client.get('/_helper/api/portal/modules', headers=self.reader).json())
        doc, _ = self.edit()
        self.upstream.writes.clear()
        for method in ('settings', 'update_menus', 'profile', 'standard_user_mode', 'list_users', 'models'):
            setattr(self.upstream, method, AsyncMock(side_effect=AssertionError('unexpected upstream call: ' + method)))
        self.assertEqual(self.client.put('/_helper/api/admin/appearance', headers=AUTH,
                                         json={'accent': 'amber'}).status_code, 200)
        self.assert_private()
        public = self.publish(True)
        self.assertEqual(public, {**flags, 'guide_public': True})
        self.assertEqual(self.publish(True), public)  # Idempotent even with a drifted or offline upstream.
        page = self.client.get(PAGE)
        self.assertEqual(page.status_code, 200)
        self.assertIn('public-guide.js', page.text)
        self.assertRegex(page.text, r'<html\b[^>]*\bdata-accent="amber"')
        self.assertNotIn('feature.js', page.text)
        self.assertEqual(self.client.get('/_helper/static/public-guide.html').status_code, 404)
        guest = self.client.get(PUBLIC + '?token=untrusted', headers={**self.reader, **AUTH,
            'Host': 'elsewhere.invalid', 'Origin': 'https://elsewhere.invalid'})
        self.assertEqual(guest.json(), {'document': doc, 'login_url': 'https://public.example.test/login'})
        self.assertEqual(guest.headers['cache-control'], 'private, no-cache')
        self.assertEqual(page.headers['cache-control'], 'no-store')
        for response in (guest, page):
            self.assertEqual(response.headers['referrer-policy'], 'no-referrer')
            self.assertNotIn('set-cookie', response.headers)
            self.assertNotIn('private-data', response.text)
            self.assertNotIn('untrusted', response.text)
            self.assertNotIn('origin.example.test', response.text)
        for method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            self.assertIn(self.client.request(method, PUBLIC, json=doc).status_code, (404, 405))
        for path in (PORTAL, ADMIN, '/_helper/api/portal/catalog', '/_helper/api/portal/modules'):
            self.assertEqual(self.client.get(path).status_code, 401)
        for path in ('/_helper/api/public/catalog', '/_helper/api/public/guide/images', '/_helper/features/guide_public'):
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.publish(False), flags)
        self.assert_private()
        self.assertEqual(self.upstream.writes, [])

    def test_publication_does_not_follow_a_site_change_or_an_incompatible_menu_change(self):
        self.enable()
        published = self.publish(True)
        legacy = self.client.put(MODULES, headers=AUTH, json={'pricing': True}).json()
        self.assertTrue(legacy['guide_public'])
        self.assertEqual(self.client.get(PAGE).status_code, 200)
        guide, = (row for row in self.upstream.settings_data['custom_menu_items'] if row['id'] == 'sub2api-helper-guide')
        self.assertEqual(guide['url'], 'https://public.example.test/_helper/features/guide')
        with TestClient(create_app(replace(self.config, sub2api_url='https://other.example.test'),
                                   upstream=Upstream(), background=False)) as other:
            self.assertFalse(other.get(MODULES, headers=AUTH).json()['guide_public'])
            self.assertEqual(other.get(PUBLIC).status_code, 404)
            self.assertEqual(other.get(PAGE).status_code, 404)
        with TestClient(create_app(self.config, upstream=Upstream(), background=False)) as restarted:
            self.assertEqual(restarted.get(PUBLIC).status_code, 200)
        for changes in ({'visibility': {'guide': 'admin'}}, {'guide': False}):
            self.assertFalse(self.enable(**changes)['guide_public'])
            self.assert_private()
            self.publish(True, 409)
            self.assertFalse(self.enable(visibility={'guide': 'user'})['guide_public'])
            self.assert_private()
            # A tab left open while public cannot accidentally grant access on another edit.
            self.assertEqual(self.client.put(MODULES, headers=AUTH, json=published).status_code, 409)
            self.assert_private()
            self.publish(True)

    def test_publication_needs_the_same_document_the_admin_confirmed(self):
        self.enable()
        doc, old = self.edit()
        doc['chapters'][0]['steps'][0]['text'] = 'Another admin saved this during confirmation'
        self.assertEqual(self.client.put(ADMIN, headers=old, json=doc).status_code, 200)
        for headers in (AUTH, old):
            stale = self.client.put(MODULES, headers=headers, json={'guide_public': True})
            self.assertEqual(stale.status_code, 409)
            self.assert_private()
        self.publish(True)
        self.assertEqual(self.client.get(PUBLIC).json()['document'], doc)
        self.publish(False)
        self.assert_private()

    def test_text_revalidates_by_etag_and_pictures_are_kept_by_id(self):
        self.enable()
        doc, current = self.edit()
        image_id = self.client.post(ADMIN + '/images', headers=AUTH, content=png()).json()['id']
        doc['chapters'][0]['steps'][0]['image'] = image_id
        self.assertEqual(self.client.put(ADMIN, headers=current, json=doc).status_code, 200)
        first = self.client.get(PORTAL, headers=self.reader)
        tag = first.headers['etag']
        again = self.client.get(PORTAL, headers={**self.reader, 'If-None-Match': tag})
        self.assertEqual((again.status_code, again.content), (304, b''))
        self.assertEqual(again.headers['cache-control'], 'private, no-cache')
        # Every request is still authorized: no session, no 304.
        self.assertEqual(self.client.get(PORTAL, headers={'If-None-Match': tag}).status_code, 401)
        # An edit changes the tag, so the stale one gets the new text.
        doc['chapters'][0]['title'] = '改过的标题'
        _, fresh = self.edit()
        self.assertEqual(self.client.put(ADMIN, headers=fresh, json=doc).status_code, 200)
        changed = self.client.get(PORTAL, headers={**self.reader, 'If-None-Match': tag})
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed.headers['etag'], tag)
        path = PORTAL + '/images/' + image_id
        picture = self.client.get(path, headers=self.reader)
        self.assertEqual(picture.headers['etag'], '"' + image_id + '"')
        cached = self.client.get(path, headers={**self.reader, 'If-None-Match': picture.headers['etag']})
        self.assertEqual((cached.status_code, cached.content), (304, b''))
        self.assertEqual(self.client.get(path, headers={'If-None-Match': picture.headers['etag']}).status_code, 401)
        # A matching tag never reveals a picture the document does not use, and misses stay uncached.
        other = '0' * 32
        miss = self.client.get(PORTAL + '/images/' + other, headers={**self.reader, 'If-None-Match': '"' + other + '"'})
        self.assertEqual(miss.status_code, 404)
        self.assertEqual(miss.headers['cache-control'], 'no-store')

    def test_publication_invalidates_open_editor_and_uses_only_current_handbook_images(self):
        self.enable()
        doc, old = self.edit()
        image_id = self.client.post(ADMIN + '/images', headers=AUTH, content=png()).json()['id']
        path = '/images/' + image_id
        self.publish(True)
        self.assertEqual(self.client.get(PUBLIC + path).status_code, 404)
        self.assertEqual(self.client.put(ADMIN, headers=old, json=doc).status_code, 409)
        self.assertTrue(self.client.get(ADMIN, headers=AUTH).json()['guide_public'])
        doc, current = self.edit()
        doc['chapters'][0]['steps'][0]['image'] = image_id
        doc['status_url'] = 'https://status.example.test/site'
        self.assertEqual(self.client.put(ADMIN, headers=current, json=doc).status_code, 200)
        self.assertEqual(self.client.get(PUBLIC).json()['document'], doc)
        guest = self.client.get(PUBLIC + path)
        self.assertEqual(guest.status_code, 200)
        self.assertEqual(guest.json(), self.client.get(PORTAL + path, headers=self.reader).json())
        self.assertEqual(guest.headers['cache-control'], 'private, max-age=31536000, immutable')
        self.assertEqual(self.client.get(PORTAL + path).status_code, 401)
        self.assertEqual(self.client.get(ADMIN + path).status_code, 401)
        self.assertEqual(self.client.get(PUBLIC + '/images/builtin:keys').status_code, 404)
        self.publish(False)
        self.assert_private(PUBLIC + path)
        self.assertEqual(self.client.get(PORTAL + path, headers=self.reader).status_code, 200)
        self.publish(True)
        doc, current = self.edit()
        doc['chapters'][0]['steps'][0]['image'] = ''
        self.assertEqual(self.client.put(ADMIN, headers=current, json=doc).status_code, 200)
        self.assertEqual(self.client.get(PUBLIC + path).status_code, 404)
        self.assertNotIn(image_id, self.client.get(PUBLIC).text)
        self.assertNotIn(image_id, str(self.store.audits()))

    def test_publication_never_borrows_other_scopes_or_internal_origins(self):
        self.enable()
        self.publish(True)
        other_config = replace(self.config, sub2api_url='http://upstream:8000', sub2api_public_url='', legacy_routes=True)
        with TestClient(create_app(other_config, upstream=Upstream(), background=False)) as other:
            image_id = other.post(ADMIN + '/images', headers=AUTH, content=png()).json()['id']
            editor = other.get(ADMIN, headers=AUTH)
            doc = editor.json()['document']
            doc['chapters'][0]['steps'][0]['image'] = image_id
            saved = other.put(ADMIN, headers={**AUTH, 'If-Match': editor.headers['etag']}, json=doc)
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(other.get(PUBLIC).status_code, 404)
            path = '/images/' + image_id
            self.assertEqual(self.client.get(PUBLIC + path).status_code, 404)
            grant = other.put(MODULES, headers={**AUTH, 'If-Match': saved.headers['etag']}, json={'guide_public': True})
            self.assertEqual(grant.status_code, 200)
            self.assertEqual(other.get(PUBLIC).json(), {'document': doc, 'login_url': ''})
            self.assertEqual(other.get(PUBLIC + path).status_code, 200)
            self.assertEqual(other.get('/api/public/guide').status_code, 404)
            self.assertEqual(other.get('/api/portal/guide').status_code, 401)
            self.assertEqual(other.get('/api/guide').status_code, 401)
            self.assert_private(PUBLIC + path)

    def test_conditional_shortcuts_fail_closed(self):
        self.enable(catalog=True, visibility={'catalog': 'admin'})
        self.upstream.settings_data.update(channel_monitor_enabled=False, payment_balance_disabled=True,
                                           allow_user_view_error_requests=False)
        self.assertEqual(set(self.client.get(PORTAL, headers=self.reader).json()['links']), {'keys', 'redeem'})
        for mode in (None, False):
            self.upstream.mode = mode
            self.assertEqual(set(self.client.get(PORTAL, headers=self.reader).json()['links']), {'keys'})

    def test_update_preview_reset_revision_and_site_scope(self):
        doc, headers = self.edit()
        defaults = self.client.get(ADMIN, headers=AUTH).json()['defaults']
        doc['chapters'].reverse()
        doc['chapters'][0]['steps'][0]['text'] = 'private guide edit <script>inert</script>'
        doc['status_url'] = 'https://status.example.test/health'
        self.assertEqual(self.client.put(ADMIN, headers=headers, json=doc).status_code, 200)
        self.assertEqual(self.edit()[0], doc)
        self.assertEqual(self.client.put(ADMIN, headers=headers, json=defaults).status_code, 409)
        self.assertEqual(self.client.put(ADMIN, headers=AUTH, json=defaults).status_code, 409)
        self.assertEqual(self.upstream.writes, [])
        self.assertNotIn('private guide edit', str(self.store.audits()))
        _, current = self.edit()
        with TestClient(create_app(replace(self.config, sub2api_url='https://another.example.test'),
                                   upstream=Upstream(), background=False)) as other:
            self.assertEqual(other.get(ADMIN, headers=AUTH).json()['document'], defaults)
            self.assertEqual(other.put(ADMIN, headers=current, json=doc).status_code, 409)
        self.assertEqual(self.client.put(ADMIN, headers=current, json=defaults).status_code, 200)
        self.assertEqual(self.edit()[0], defaults)

    def test_refuses_unknown_locations_html_in_addresses_and_partial_documents(self):
        doc, headers = self.edit()
        for url in ['http://other.test', 'javascript:bad()', 'https://a.test/?token=private-marker',
                    'https://a.test/#section', 'https://someone@other.test/', 'https://a.test/../go']:
            response = self.client.put(ADMIN, headers=headers, json={**doc, 'status_url': url})
            self.assertEqual(response.status_code, 422)
            self.assertNotIn('private-marker', response.text)
        for value in ({'chapters': []}, {**doc, 'chapters': doc['chapters'][:1] * 5}, {**doc, 'other': 'private-marker'}):
            self.assertEqual(self.client.put(ADMIN, headers=headers, json=value).status_code, 422)
        self.assertEqual(self.edit()[0], doc)

    def test_custom_chapter_ids_and_builtin_chapter_removal(self):
        self.enable()
        doc, headers = self.edit()
        step = dict(doc['chapters'][0]['steps'][0])
        custom = {'id': 'c1a2b3c4d', 'title': '自定义章节', 'steps': [dict(step)]}
        doc['chapters'].append(custom)
        self.assertEqual(self.client.put(ADMIN, headers=headers, json=doc).status_code, 200)
        self.assertEqual(self.edit()[0], doc)
        self.assertEqual(self.client.get(PORTAL, headers=self.reader).json()['document'], doc)
        # A built-in chapter can be deleted; the reader endpoint still returns the rest.
        doc, headers = self.edit()
        doc['chapters'] = [c for c in doc['chapters'] if c['id'] != 'topup']
        self.assertEqual(self.client.put(ADMIN, headers=headers, json=doc).status_code, 200)
        self.assertEqual(self.edit()[0], doc)
        reader = self.client.get(PORTAL, headers=self.reader)
        self.assertEqual(reader.status_code, 200)
        self.assertEqual(reader.json()['document'], doc)
        self.assertNotIn('topup', [c['id'] for c in reader.json()['document']['chapters']])

    def test_chapter_count_and_id_rules(self):
        doc, headers = self.edit()
        single = {'chapters': doc['chapters'][:1], 'status_url': ''}
        self.assertEqual(self.client.put(ADMIN, headers=headers, json=single).status_code, 200)
        self.assertEqual(self.edit()[0], single)

        def rejected(value):
            _, fresh = self.edit()
            response = self.client.put(ADMIN, headers=fresh, json=value)
            self.assertEqual(response.status_code, 422, response.text[:200])
            self.assertEqual(self.edit()[0], single)

        rejected({**single, 'chapters': []})
        step = dict(single['chapters'][0]['steps'][0])
        rejected({'chapters': [{'id': f'c{i:08x}', 'title': f'第{i}章', 'steps': [dict(step)]}
                               for i in range(13)], 'status_url': ''})
        rejected({**single, 'chapters': single['chapters'] * 2})
        for bad in ('x1', 'C1234567', 'c123', 'c1234567890'):
            rejected({**single, 'chapters': [dict(single['chapters'][0], id=bad)]})

    def test_custom_chapter_images_are_validated_like_other_chapters(self):
        self.enable()
        doc, headers = self.edit()
        step = dict(doc['chapters'][0]['steps'][0])
        chapter = {'id': 'c1a2b3c4d', 'title': '自定义章节', 'steps': [dict(step)]}

        def save(steps):
            _, fresh = self.edit()
            value = {'chapters': [dict(chapter, steps=steps)], 'status_url': ''}
            return self.client.put(ADMIN, headers=fresh, json=value)

        self.assertEqual(save([dict(step, image='builtin:bogus')]).status_code, 422)
        self.assertEqual(save([dict(step, image='a' * 32)]).status_code, 409)  # shaped like an upload, never uploaded
        self.assertEqual(self.edit()[0], doc)  # the rejections never committed the custom chapter
        image_id = self.client.post(ADMIN + '/images', headers=AUTH, content=png()).json()['id']
        saved = save([dict(step, image=image_id)])
        self.assertEqual(saved.status_code, 200, saved.text[:200])
        document = self.edit()[0]
        self.assertEqual(document['chapters'][0]['id'], 'c1a2b3c4d')
        self.assertEqual(document['chapters'][0]['steps'][0]['image'], image_id)
        preview = self.client.get(PORTAL + '/images/' + image_id, headers=self.reader)
        self.assertEqual(preview.status_code, 200)

    def test_staged_image_is_not_published_until_save_and_revoked_with_module(self):
        self.enable()
        doc, headers = self.edit()
        self.assertEqual(self.client.post(ADMIN + '/images', headers=self.reader, content=png()).status_code, 401)
        uploaded = self.client.post(ADMIN + '/images', headers=AUTH, content=png())
        self.assertEqual(uploaded.status_code, 200, uploaded.text[:100])
        image_id = uploaded.json()['id']
        audit = str(self.store.audits())
        self.assertIn('guide.upload', audit)
        self.assertIn('width=12', audit)
        self.assertNotIn(image_id, audit)
        path = '/images/' + image_id
        self.assertEqual(self.client.get(PORTAL + path, headers=self.reader).status_code, 404)
        self.assertEqual(self.client.get(ADMIN + path, headers=AUTH).status_code, 200)
        doc['chapters'][0]['steps'][0]['image'] = image_id
        self.assertEqual(self.client.put(ADMIN, headers=headers, json=doc).status_code, 200)
        preview = self.client.get(PORTAL + path, headers=self.reader)
        self.assertEqual(preview.status_code, 200)
        self.assertTrue(preview.json()['src'].startswith('data:image/'))
        self.assertEqual(preview.headers['cache-control'], 'private, max-age=31536000, immutable')
        self.enable(visibility={'guide': 'admin'})
        self.assertEqual(self.client.get(PORTAL + path, headers=self.reader).status_code, 403)
        self.enable(guide=False)
        self.assertEqual(self.client.get(PORTAL + path, headers=self.reader).status_code, 404)
        doc, headers = self.edit()
        doc['chapters'][0]['steps'][0]['image'] = ''
        self.assertEqual(self.client.put(ADMIN, headers=headers, json=doc).status_code, 200)
        self.assertEqual(self.client.get(ADMIN + path, headers=AUTH).status_code, 404)
