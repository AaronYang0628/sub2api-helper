"""Real Helper guide routes and SQLite; only sub2api is simulated."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

import httpx
from fastapi.testclient import TestClient

from helper.app import create_app
from helper.config import Config
from helper.key_guides import KeyGuides
from helper.upstream import Upstream
try:
    from tests.test_native_integration import FakeNativeProxy, JWT
except ModuleNotFoundError:
    from test_native_integration import FakeNativeProxy, JWT


class KeyGuideTests(unittest.TestCase):
    group = '/_helper/api/native/groups/3/key-guide'
    key = '/_helper/api/native/keys/51/key-guide'
    member = 'ordinary-jwt'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Config('https://upstream.test', 'fixture-management-key', 'fixture-setup-token',
                             native_ui=True, db_path=str(Path(temp.name) / 'helper.db'))
        self.proxy = FakeNativeProxy()
        self.calls = []
        self.settings = {'session_binding_enabled': False}
        self.row = {'id': 51, 'user_id': 7, 'group_id': 3, 'key': 'not-for-the-UI'}
        self.group_row = {'id': 3}
        self.replies = {}  # an upstream path's answer: a response, or a transport failure's own words

    def app(self, **changes):
        config = replace(self.config, **changes)
        def api(request):
            self.assertEqual(request.method, 'GET', 'nothing is written upstream')
            path = request.url.path
            self.calls.append(path)
            reply = self.replies.get(path)
            if path.startswith('/api/v1/admin/'):
                self.assertEqual(request.headers['x-api-key'], config.sub2api_admin_key)
                self.assertNotIn('authorization', request.headers)
                if path.endswith('/settings'):
                    data = self.settings
                elif path == '/api/v1/admin/groups/3':
                    data = self.group_row
                elif reply is None:
                    return httpx.Response(404)
            else:
                self.assertEqual(path, '/api/v1/keys/51')
                self.assertEqual(request.headers['authorization'], 'Bearer ' + self.member)
                self.assertNotIn('x-api-key', request.headers)
                data = self.row
            if isinstance(reply, str):
                raise httpx.ConnectError(reply, request=request)
            return reply or httpx.Response(200, json={'code': 0, 'data': data})
        http = httpx.AsyncClient(transport=httpx.MockTransport(api))
        upstream = Upstream(config, http)
        upstream.close = http.aclose
        return TestClient(create_app(config, upstream=upstream, background=False, native_proxy=self.proxy))

    @staticmethod
    def auth(token=JWT):
        return {'Authorization': 'Bearer ' + token}

    def test_publish_read_rebind_and_clear(self):
        text = '    第一行\n\t<code>示例</code>\n'
        with self.app() as c:
            def read():
                return c.get(self.key + '?group_id=3', headers=self.auth(self.member))
            self.assertEqual(read().json(), {'text': ''})
            self.assertEqual(c.put(self.group, json={'text': text}, headers=self.auth()).json(), {'text': text})
            result = read()
            self.assertEqual(result.json(), {'text': text})
            self.assertEqual(result.headers['Cache-Control'], 'no-store')
            self.assertNotIn(text, str(c.app.state.store.audits()))
            for group_id in (4, None):
                self.row['group_id'] = group_id
                self.assertEqual(read().json(), {'text': ''})
            self.row['group_id'] = 3
            self.assertEqual(read().json(), {'text': text})
            self.row['user_id'] = 8
            self.assertEqual(read().status_code, 404)
        with self.app(sub2api_url='https://other.test') as c:
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), {'text': ''})
        with self.app() as c:
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), {'text': text})
            self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': ' \t\n '}).json(), {'text': ''})
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), {'text': ''})

    def test_admin_writes_and_member_reads_have_separate_gates(self):
        with self.app() as c:
            for method in ('GET', 'PUT'):
                body = {'text': 'not saved'} if method == 'PUT' else None
                self.assertEqual(c.request(method, self.group, headers=self.auth(self.member), json=body).status_code, 403)
            for token, status in [('disabled-jwt', 403), (self.config.admin_token, 401), ('revoked-jwt', 401)]:
                self.assertEqual(c.get(self.key, headers=self.auth(token)).status_code, status)
            self.assertEqual(c.get(self.key).status_code, 401)
            self.assertEqual(c.get('/_helper/api/status', headers=self.auth(self.member)).status_code, 403)
            self.assertEqual(c.post('/_helper/api/session', headers=self.auth(self.member)).status_code, 403)
            self.proxy.profile_calls.clear()
            for self.settings in ({}, {'session_binding_enabled': True}, {'session_binding_enabled': 0}):
                self.assertEqual(c.get(self.key, headers=self.auth(self.member)).status_code, 409)
                self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': 'x'}).status_code, 409)
            self.assertEqual(self.proxy.profile_calls, [])
        with self.app(native_ui=False) as c:
            self.assertEqual(c.get(self.key, headers=self.auth(self.member)).status_code, 404)
            self.assertEqual(c.get(self.group, headers=self.auth()).status_code, 404)

    def test_limited_writes_do_not_change_the_published_text(self):
        with self.app() as c:
            for i in range(30):
                self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': str(i)}).status_code, 200)
            self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': ''}).status_code, 429)
            self.assertEqual(c.get(self.key, headers=self.auth(self.member)).json(), {'text': '29'})

    def test_invalid_input_and_wrong_upstream_records_never_publish_a_guide(self):
        with self.app() as c:
            for body in ({}, {'text': 5}, {'text': 'x\x00y'}, {'text': '字' * 2001}, {'text': 'private-marker', 'other': 1}):
                r = c.put(self.group, headers=self.auth(), json=body)
                self.assertEqual(r.status_code, 422)
                self.assertNotIn('private-marker', r.text)
            self.group_row = {'id': True}
            self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': 'x'}).status_code, 502)
            self.assertEqual(c.get(self.group.replace('/3/', '/4/'), headers=self.auth()).status_code, 404)
            self.assertEqual(c.get(self.key.replace('/51/', '/0/'), headers=self.auth(self.member)).status_code, 422)
            good = self.row.copy()
            for self.row in ({'id': 51, 'user_id': 7}, good | {'group_id': True}, good | {'user_id': '7'},
                             good | {'group': {'id': 4}}, good | {'id': 52}):
                self.assertEqual(c.get(self.key, headers=self.auth(self.member)).status_code, 502)

    def test_errors_name_no_upstream_detail_and_never_the_key(self):
        group, key = '/api/v1/admin/groups/3', '/api/v1/keys/51'
        private = {'message': 'secret upstream words ' + self.row['key']}
        with self.app() as c:
            self.replies[group] = httpx.Response(403, json=private)  # a management key without groups.read
            r = c.put(self.group, headers=self.auth(), json={'text': 'x'})
            self.assertEqual((r.status_code, r.json()), (403, {'detail': '管理员 Key 无权读取分组'}))
            for status in (401, 403):  # the member's session ended between its check and the key read
                self.replies[key] = httpx.Response(status, json=private)
                r = c.get(self.key, headers=self.auth(self.member))
                self.assertEqual((r.status_code, r.json()), (401, {'detail': 'sub2api 登录已失效'}))
            self.replies[key] = 'connection to https://secret.test lost'
            r = c.get(self.key, headers=self.auth(self.member))
            self.assertEqual((r.status_code, r.json()), (502, {'detail': '无法读取密钥信息，请稍后重试'}))
            self.replies[group] = httpx.Response(500, json=private)
            r = c.get(self.group, headers=self.auth())
            self.assertEqual((r.status_code, r.json()), (502, {'detail': '无法确认分组状态，请稍后重试'}))
            del self.replies[group]
            # get_group() compares loosely, so True would pass for group 1 unless the ID is a real integer.
            one = self.group.replace('/3/', '/1/')
            self.replies['/api/v1/admin/groups/1'] = httpx.Response(200, json={'code': 0, 'data': {'id': True}})
            self.assertEqual(c.put(one, headers=self.auth(), json={'text': 'x'}).status_code, 502)
            self.replies['/api/v1/admin/groups/1'] = httpx.Response(200, json={'code': 0, 'data': {'id': 1}})
            self.assertEqual(c.put(one, headers=self.auth(), json={'text': '第一分组'}).json(), {'text': '第一分组'})
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), {'text': ''})  # group 1's stays with group 1
            # Only GET exists for a member's key and only GET and PUT for an administrator's group.
            for path, token in ((self.key, self.member), (self.key, JWT), (self.group, JWT)):
                for method in ('POST', 'DELETE'):
                    self.assertEqual(c.request(method, path, headers=self.auth(token)).status_code, 404)
            self.assertEqual(c.get(self.group.replace('/3/', '/0/'), headers=self.auth()).status_code, 422)

    def test_saves_are_audited_by_size_and_only_valid_stored_text_is_served(self):
        text = 'private guide words\nsecond line'
        with self.app() as c:
            store = c.app.state.store
            c.put(self.group, headers=self.auth(), json={'text': text})
            c.put(self.group, headers=self.auth(), json={'text': ' \t\n '})
            rows = [row for row in store.audits() if row['action'] == 'native.key_guide']
            self.assertEqual([(row['status'], row['target'], row['detail']) for row in rows],
                             [('ok', '3', 'actor=99 cleared'), ('ok', '3', 'actor=99 length=%d' % len(text))])
            self.assertNotIn('private guide words', json.dumps(rows, ensure_ascii=False))
            key = KeyGuides(store, lambda: self.config.sub2api_url)._key(3)
            for value in ('x\x00y', '字' * 2001, 7, ['not', 'text']):  # a document that is no longer a guide
                store.set_setting(key, value)
                self.assertEqual(c.get(self.group, headers=self.auth()).json(), {'text': ''})
                self.assertEqual(c.get(self.key, headers=self.auth(self.member)).json(), {'text': ''})
            self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': '重新填写'}).json(), {'text': '重新填写'})

    def test_control_characters_and_an_unbound_helper(self):
        with self.app() as c:
            for body in ('a\rb', 'a\x1bb', 'a\x7fb', 'a\bb'):
                self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': body}).status_code, 422)
            self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': 'a\r\nb\tc'}).json(), {'text': 'a\nb\tc'})
        self.calls.clear()
        with self.app(sub2api_admin_key='') as c:  # native actions need a bound helper, members included
            self.proxy.profile_calls.clear()
            for path, token in ((self.key, self.member), (self.group, JWT)):
                self.assertEqual(c.get(path, headers=self.auth(token)).status_code, 503)
            self.assertEqual((self.proxy.profile_calls, self.calls), ([], []))
