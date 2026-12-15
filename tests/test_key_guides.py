"""Real Helper guide routes and SQLite; only sub2api is simulated."""
import base64
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import unittest

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helper.key_guides import install_key_guide_api
from helper.store import Store
from PIL import Image

from helper.app import create_app
from helper.config import Config
from helper.key_guides import (BLOCK_LENGTH, MAX_BLOCKS, MAX_CLIENTS, MAX_DOCUMENT_BYTES, MAX_DOCUMENT_BYTES_V2,
                               MAX_MIXED_BLOCKS, MAX_SYSTEMS, NAME_LENGTH, TITLE_LENGTH, KeyGuide, KeyGuides)
from helper.upstream import Upstream
try:
    from tests.test_native_integration import FakeNativeProxy, JWT
except ModuleNotFoundError:
    from test_native_integration import FakeNativeProxy, JWT


def block(title='Terminal', content='export GEMINI_MODEL="{{model}}"\n'):
    return {'title': title, 'content': content}


def step(title='打开控制台', text='按图操作', image='', caption=''):
    return {'kind': 'step', 'title': title, 'text': text, 'image': image, 'caption': caption}


def png_bytes(width=4, height=3, color=(200, 30, 30)):
    buffer = io.BytesIO()
    Image.new('RGB', (width, height), color).save(buffer, format='PNG')
    return buffer.getvalue()


def system(name='macOS / Linux', *blocks):
    return {'name': name, 'blocks': list(blocks) or [block()]}


def client(name='Gemini CLI', *systems):
    return {'name': name, 'systems': list(systems) or [system()]}


def document(**changes):
    """A guide as the current editor saves it, around the notes it keeps."""
    return {
        'text': '    第一行\n\t<code>示例</code>\n',
        'mode': 'append',
        'base_url': 'http://localhost:31453',
        'model': 'gemini-2.0-flash',
        'clients': [
            client('Gemini CLI',
                   system('macOS / Linux', block('Terminal', 'export GOOGLE_GEMINI_BASE_URL="{{base_url}}"\nexport GEMINI_MODEL="{{model}}"  # 有权限可换\n')),
                   system('Windows PowerShell', block('Terminal', '$env:GEMINI_MODEL = "{{model}}"'),
                          block('settings.json', '{\n  "model": "{{model}}"\n}'))),
            client('OpenCode', system('macOS / Linux', block('opencode.json', '{\n    "provider": {\n        "baseURL": "{{base_url}}/v1"\n    }\n}\n'))),
        ],
    } | changes


def document_bytes(doc):
    """A document's size as the editor sends and receives it: compact JSON in UTF-8."""
    return len(json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))


def filled(size, **changes):
    """A valid document whose compact JSON takes exactly ``size`` bytes: one character in every
    block, the rest spread over them from the first."""
    doc = document(text='', base_url='', model='', clients=[client('c', *(
        system('s%d' % n, *(block('b%d' % i, 'a') for i in range(MAX_BLOCKS))) for n in range(MAX_SYSTEMS)))], **changes)
    left = size - document_bytes(doc)
    for item in [b for c in doc['clients'] for s in c['systems'] for b in s['blocks']]:
        take = min(max(left, 0), BLOCK_LENGTH - 1)
        item['content'] += 'a' * take
        left -= take
    assert left == 0 and document_bytes(doc) == size
    return doc


class KeyGuideTests(unittest.TestCase):
    group = '/_helper/api/native/groups/3/key-guide'
    key = '/_helper/api/native/keys/51/key-guide'
    member = 'ordinary-jwt'
    upstream_paths = {'/api/v1/admin/settings', '/api/v1/admin/groups/3', '/api/v1/keys/51'}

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

    def stored(self, c):
        """What the row of group 3 holds, bypassing the guide's own reading."""
        return c.app.state.store.get_setting(KeyGuides(c.app.state.store, lambda: self.config.sub2api_url)._key(3))

    def test_rebinding_during_authorization_rejects_the_old_result(self):
        # A rebind of the same URL must also discard an outstanding group/key lookup.
        class Rebinding:
            generation = 0

            async def get_group(self, group_id):
                self.generation += 1
                return {'id': group_id}

            async def user_key_group(self, token, key_id, owner_id):
                self.generation += 1
                return 3

        upstream, app, store = Rebinding(), FastAPI(), Store(':memory:')
        self.addCleanup(store.close)
        site = lambda: self.config.sub2api_url
        install_key_guide_api(app, store, upstream, site, lambda: {'id': 1},
                              lambda: {'profile': {'id': 7}, 'token': self.member}, lambda *_: None,
                              generation=lambda: upstream.generation)
        with TestClient(app) as c:
            self.assertEqual(c.put(self.group, json={'text': 'not published'}).status_code, 409)
            self.assertIsNone(KeyGuides(store, site).raw(3))
            self.assertEqual(c.get(self.group).status_code, 409)
            self.assertEqual(c.get(self.key).status_code, 409)
            self.assertEqual(c.get(self.key + '/images/' + 'a' * 32).status_code, 409)
            self.assertEqual(c.post(self.group + '/images', content=png_bytes()).status_code, 409)
            self.assertEqual(store.audits(), [])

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

    def test_structured_guide_round_trips_and_keeps_the_notes_it_started_from(self):
        notes = '    第一行\n\t<code>示例</code>\n'
        saved = document(text=notes, mode='replace')  # what the editor shows again
        typed = document(text=notes, mode='replace', base_url='http://localhost:31453/')
        typed['clients'][0]['name'] = ' Gemini CLI '
        first = typed['clients'][0]['systems'][0]['blocks'][0]
        first['content'] = first['content'].replace('\n', '\r\n')
        private = ('第一行', 'localhost:31453', 'gemini-2.0-flash', 'Gemini CLI', 'GOOGLE_GEMINI_BASE_URL',
                   'settings.json', 'opencode.json', 'macOS / Linux')
        with self.app() as c:
            admin = lambda: c.get(self.group, headers=self.auth()).json()
            member = lambda: c.get(self.key, headers=self.auth(self.member))
            self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': notes}).json(), {'text': notes})
            self.assertEqual(admin(), {'text': notes})  # an older guide is what the editor finds as its notes
            response = c.put(self.group, headers=self.auth(), json=typed)
            self.assertEqual((response.status_code, response.json()), (200, saved))
            self.assertEqual(admin(), saved)
            result = member()  # order, indentation and the final newline come back as typed
            self.assertEqual((result.status_code, result.json(), result.headers['Cache-Control']), (200, saved, 'no-store'))
            for group_id in (4, None):  # a key that moved to another group reads that group's guide
                self.row['group_id'] = group_id
                self.assertEqual(member().json(), {'text': ''})
            self.row['group_id'] = 3
            self.assertEqual(member().json(), saved)
            self.assertEqual(self.stored(c), saved)
            rows = [row for row in c.app.state.store.audits() if row['action'] == 'native.key_guide']
            self.assertEqual([row['detail'] for row in rows], [
                'actor=99 length=%d clients=2 blocks=4 bytes=%d' % (len(notes), document_bytes(saved)),
                'actor=99 length=%d' % len(notes)])
            self.assertEqual([word for word in private if word in json.dumps(rows, ensure_ascii=False)], [])
            # Nothing in a guide is fetched: upstream saw only the reads that verify the caller, the key and the group.
            self.assertEqual(set(self.calls), self.upstream_paths)
        with self.app(sub2api_url='https://other.test') as c:
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), {'text': ''})
        with self.app() as c:
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), saved)

    def test_notes_alone_keep_their_shape_and_an_empty_document_removes_the_guide(self):
        notes = '只有说明\n'
        with self.app() as c:
            for body in (document(text=notes, base_url='', model='', clients=[]), {'text': notes}):
                self.assertEqual(c.put(self.group, headers=self.auth(), json=body).json(), {'text': notes})
                self.assertEqual(c.get(self.group, headers=self.auth()).json(), {'text': notes})
                self.assertEqual(c.get(self.key, headers=self.auth(self.member)).json(), {'text': notes})
                self.assertEqual(self.stored(c), notes)  # kept the way the first version kept it
            # An address or a model with nowhere to put them is not a guide on its own.
            for mode in ('append', 'replace'):
                body = document(text=' \t\n ', mode=mode, base_url='http://localhost:31453', model='gpt-4o', clients=[])
                self.assertEqual(c.put(self.group, headers=self.auth(), json=body).json(), {'text': ''})
                self.assertEqual(self.stored(c), None)
                self.assertEqual(c.get(self.key, headers=self.auth(self.member)).json(), {'text': ''})
            rows = [row['detail'] for row in c.app.state.store.audits() if row['action'] == 'native.key_guide']
            self.assertEqual(sorted(rows), ['actor=99 cleared'] * 2 + ['actor=99 length=%d' % len(notes)] * 2)
            # Notes set to replace, or carrying an address, are a document: an editor that only knows the
            # notes must not drop that.
            replaced = document(text=notes, mode='replace', base_url='', model='', clients=[])
            self.assertEqual(c.put(self.group, headers=self.auth(), json=replaced).json(), replaced)
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), replaced)
            self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': 'x'}).status_code, 409)
            addressed = document(text=notes, base_url='https://api.example.com/v1', model='', clients=[])
            self.assertEqual(c.put(self.group, headers=self.auth(), json=addressed).json(), addressed)
            self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': 'x'}).status_code, 409)

    def test_notes_only_editor_cannot_replace_a_structured_guide(self):
        doc = document()
        conflict = {'detail': '该分组的接入指南包含客户端配置，请刷新页面后用新版编辑器修改'}
        with self.app() as c:
            self.assertEqual(c.put(self.group, headers=self.auth(), json=doc).status_code, 200)
            for text in ('改不掉', ''):
                r = c.put(self.group, headers=self.auth(), json={'text': text})
                self.assertEqual((r.status_code, r.json()), (409, conflict))
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), doc)
            self.assertEqual(c.get(self.key, headers=self.auth(self.member)).json(), doc)  # an older reader still gets the notes
            self.assertEqual(self.stored(c), doc)
            # A document this version cannot read is neither shown nor left to the notes-only editor.
            c.app.state.store.set_setting(KeyGuides(c.app.state.store, lambda: self.config.sub2api_url)._key(3), doc | {'clients': 'unknown'})
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), {'text': ''})
            self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': 'x'}).status_code, 409)
            again = document(text='重新填写', base_url='', model='', clients=[])
            self.assertEqual(c.put(self.group, headers=self.auth(), json=again).json(), {'text': '重新填写'})

    def test_addresses_and_models_that_are_safe_to_substitute_are_accepted(self):
        # The longest address and model are still inside their limits; one slash at the end is dropped.
        for base_url in ('http://localhost:31453', 'https://api.example.com', 'http://127.0.0.1:8080/v1',
                         'http://[::1]:8080/v1', 'http://[::ffff:127.0.0.1]:65535', 'http://[2001:db8::1]/',
                         'http://host:00080', 'https://user.example.com/~api/openai_v1.2/', 'http://host/',
                         'https://' + 'a' * 192, ''):
            for model in ('gemini-2.0-flash', 'anthropic/claude-sonnet-4-5', 'anthropic/claude-3.7-sonnet/latest',
                          'meta-llama/llama-3.1-8b-instruct:free', 'bedrock/us.anthropic.claude-3-5-sonnet-20241022-v2:1',
                          'gpt-4o', 'x' * 150, ''):
                guide = KeyGuide.model_validate(document(base_url=base_url, model=model))
                self.assertEqual((guide.base_url, guide.model), (base_url.rstrip('/'), model))

    def test_unsafe_addresses_are_refused_one_by_one_and_the_guide_stays(self):
        doc, marker = document(), 'private-marker'
        refused = [
            # Not an address, although blanks or slashes alone would otherwise pass for "left out".
            ' ', '   ', '\t', '/', '///', '/ ', ' http://host', 'http://host ', 'http://host/ ', 'http://ho st',
            'http://host/\tv1', 'http://host/a\nb', 'http://host/a\x00b',
            # Not this shape: another scheme, no host, a host that is not one, a port that is not one.
            'host:31453', '//host/v1', 'http:/host', 'ftp://host', 'HTTP://host', 'http://', 'http://host:', 'http://-host',
            'http://host-', 'http://hos_t', 'http://host:0', 'http://host:65536', 'http://host:99999', 'http://host:abc',
            'http://host:8080:1', 'https://' + marker + 'a' * 200, 'https://' + 'a' * 193,
            # A bracketed host that is no IPv6 address.
            'http://[::1', 'http://[]', 'http://[zz::1]', 'http://[1:2:3]', 'http://[:::]', 'http://[1::2::3]',
            'http://[::ffff:300.0.0.1]', 'http://[fe80::1%eth0]',
            # A user, a query or a fragment.
            'http://user:' + marker + '@host', 'http://user@host', 'http://@host', 'http://host/v1?key=' + marker,
            'http://host/v1#' + marker, 'http://host/?',
            # A path that climbs, is empty inside, is not plain text, or carries what a shell or a
            # configuration format reads.
            'http://host/../v1', 'http://host/./v1', 'http://host/v1/..', 'http://host//v1', 'http://host/v1//',
            'http://host/' + marker + '.测试', 'http://host/模型',
            *['http://host/a%sb' % char for char in '$`;\\"|^<>,=!*?@#%\'&{}()[]'],
            # Not a string.
            7, ['http://host'], None,
        ]
        with self.app() as c:
            c.put(self.group, headers=self.auth(), json=doc)
            for url in refused:
                r = c.put(self.group, headers=self.auth(), json=doc | {'base_url': url})
                self.assertEqual(r.status_code, 422, repr(url))
                self.assertNotIn(marker, r.text)
            for path, token in ((self.group, JWT), (self.key, self.member)):
                self.assertEqual(c.get(path, headers=self.auth(token)).json(), doc)  # the guide never changed
            self.assertEqual(self.stored(c), doc)
            self.assertEqual(len([row for row in c.app.state.store.audits() if row['action'] == 'native.key_guide']), 1)

    def test_malformed_documents_are_refused_without_echo(self):
        marker, snippet = 'private-marker', block('Terminal', 'echo hi\n')
        def clients(*items):
            return dict(document(), clients=list(items))
        def bad_names(limit):
            return ('', '   ', 'x' * (limit + 1), (marker * limit)[:limit + 1], 'a\nb', 'a\tb', 'a\x00b', 'a\x7fb',
                    'a' + chr(0x200B) + 'b', 'a' + chr(0x202E) + 'b', 5)  # a zero-width space, a right-to-left override
        bad = [
            # Neither shape: no notes, or part of a document.
            {}, [], 'text', {'text': 5}, {'text': 'x', 'mode': 'append'},
            {'mode': 'append', 'base_url': '', 'model': '', 'clients': []},
            dict(document(text=marker), other=1), dict(document(text=marker), mode='prepend'),
            dict(document(text=marker), mode=None), dict(document(text=marker), mode=''),
            dict(document(text=marker), base_url=None), dict(document(text=marker), model=None),
            dict(document(text=marker), clients={}), dict(document(text=marker), clients=[None]),
            # A model ID that would not stay inside a quoted value, or that only looks left out.
            *[dict(document(text=marker), model=name) for name in (
                ' ', '   ', ' gpt-4o', 'gpt-4o ', 'gemini 2.0', 'gemini\n2.0', '$(id)', '`id`', 'a"b', 'a\\b', 'a;b',
                'a&b', 'a|b', 'a>b', '%PATH%', 'a=b', 'a,b', marker + ';rm -rf /', '模型', '-x', '_x', '.x', '/x',
                'x' * 151, 5)],
            # Too many of any level.
            clients(*[client('c%d' % n) for n in range(MAX_CLIENTS + 1)]),
            clients(client('c', *[system('s%d' % n) for n in range(MAX_SYSTEMS + 1)])),
            clients(client('c', system('s', *[block('b%d' % n) for n in range(MAX_BLOCKS + 1)]))),
            # A client needs a name and systems; a system needs a name and blocks.
            clients({'name': 'A'}, {'systems': [system('S', snippet)]}, {'name': 'A', 'systems': []},
                    {'name': 'A', 'systems': 'none'}, {'name': 'A', 'systems': [system('S', snippet)], 'extra': marker}),
            clients(client('A', {'name': 'S'}, {'blocks': [snippet]}, {'name': 'S', 'blocks': []},
                           {'name': 'S', 'blocks': [snippet], 'extra': marker})),
            clients(client('A', system('S', {'title': 'T'}, {'content': snippet['content']},
                           {'title': 'T', 'content': snippet['content'], 'extra': marker}))),
            # Names and titles: empty, too long, on more than one line, invisible characters.
            clients(*[client(name, system('S', snippet)) for name in bad_names(NAME_LENGTH)]),
            clients(*[client('c%d' % n, system(name, snippet)) for n, name in enumerate(bad_names(NAME_LENGTH))]),
            clients(*[client('c%d' % n, system('S', block(title, snippet['content']))) for n, title in enumerate(bad_names(TITLE_LENGTH))]),
            # The same name twice, telling only by case or blanks, under one parent.
            clients(client('A', system('S', snippet)), client('A', system('S', snippet))),
            clients(client('A', system('S', snippet)), client(' a ', system('S', snippet))),
            clients(client('A', system('S', snippet), system(' s ', snippet))),
            clients(client('A', system('S', block('T', snippet['content']), block(' t ', snippet['content'])))),
            # Blocks: empty, too long, or control characters.
            clients(*[client('c%d' % n, system('S', block('b', content))) for n, content in enumerate(
                ['', ' \n\t ', marker * 200, 'a' * (BLOCK_LENGTH + 1), 'a\rb', 'a\x00b', 'a\x7fb', 'a\bb', 'a\x1bb'])]),
        ]
        doc = document()
        with self.app() as c:
            c.put(self.group, headers=self.auth(), json=doc)
            for body in bad:
                r = c.put(self.group, headers=self.auth(), json=body)
                self.assertEqual(r.status_code, 422, body)
                self.assertNotIn(marker, r.text)
                self.assertIsInstance(r.json()['detail'], list)
            for content in (b'{"text":"a\\ud800b"}', b'{"text":"' + marker.encode() + b'", "clients": [}'):
                r = c.put(self.group, headers=self.auth() | {'Content-Type': 'application/json'}, content=content)
                self.assertEqual(r.status_code, 422)
                self.assertNotIn(marker, r.text)
            for path, token in ((self.group, JWT), (self.key, self.member)):  # none of it reached the guide
                self.assertEqual(c.get(path, headers=self.auth(token)).json(), doc)
            self.assertEqual(self.stored(c), doc)
            self.assertEqual([row['detail'] for row in c.app.state.store.audits()],
                             ['actor=99 length=%d clients=2 blocks=4 bytes=%d' % (len(doc['text']), document_bytes(doc))])

    def test_oversized_documents_are_refused_within_the_body_limit(self):
        exact, over = filled(MAX_DOCUMENT_BYTES), filled(MAX_DOCUMENT_BYTES + 1)
        edge = [client('c%d' % n) for n in range(MAX_CLIENTS)]
        one = lambda content: document(text='', base_url='', model='', clients=[client('c', system('s', block('b', content)))])
        with self.app() as c:
            for body in (exact, document(clients=edge), one('a' * BLOCK_LENGTH)):
                self.assertEqual(c.put(self.group, headers=self.auth(), json=body).status_code, 200)
            r = c.put(self.group, headers=self.auth(), json=over)
            self.assertEqual((r.status_code, r.json()), (422, {'detail': [
                {'loc': ['body'], 'msg': 'Value error, 接入指南整体过大，最多 32 KiB', 'type': 'value_error'}]}))
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), one('a' * BLOCK_LENGTH))  # the refusal changed nothing
            self.assertEqual(c.put(self.group, headers=self.auth(), json=one('字' * BLOCK_LENGTH)).status_code, 200)
            wide = document(text='', base_url='', model='', clients=[client('c', *(
                system('s%d' % n, block('b', '字' * BLOCK_LENGTH)) for n in range(MAX_SYSTEMS)))])
            self.assertEqual(c.put(self.group, headers=self.auth(), json=wide).status_code, 422)  # bytes are counted, not characters
            quotes = lambda n: document(text='', base_url='', model='', clients=[client('c%d' % i, system('s', block('b', '"' * BLOCK_LENGTH))) for i in range(n)])
            self.assertEqual(c.put(self.group, headers=self.auth(), json=quotes(7)).status_code, 200)
            self.assertEqual(c.put(self.group, headers=self.auth(), json=quotes(9)).status_code, 422)  # as sent: two bytes per quote
            # The body middleware stops what it will not read before the guide sees it.
            r = c.put(self.group, headers=self.auth(), json=one('a' * 70000))
            self.assertEqual((r.status_code, r.json()), (413, {'detail': '请求过大'}))
            self.assertEqual(c.get(self.key, headers=self.auth(self.member)).json(), quotes(7))

    def test_admin_writes_and_member_reads_have_separate_gates(self):
        with self.app() as c:
            for body in ({'text': 'not saved'}, document(text='not saved')):
                self.assertEqual(c.put(self.group, headers=self.auth(self.member), json=body).status_code, 403)
            self.assertEqual(c.get(self.group, headers=self.auth(self.member)).status_code, 403)
            for token, status in [('disabled-jwt', 403), (self.config.admin_token, 401), ('revoked-jwt', 401)]:
                self.assertEqual(c.get(self.key, headers=self.auth(token)).status_code, status)
                self.assertEqual(c.put(self.group, headers=self.auth(token), json=document()).status_code, status)
            self.assertEqual(c.get(self.key).status_code, 401)
            self.assertEqual(c.put(self.group, json=document()).status_code, 401)
            self.assertEqual(c.get('/_helper/api/status', headers=self.auth(self.member)).status_code, 403)
            self.assertEqual(c.post('/_helper/api/session', headers=self.auth(self.member)).status_code, 403)
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), {'text': ''})  # none of it was saved
            self.proxy.profile_calls.clear()
            for self.settings in ({}, {'session_binding_enabled': True}, {'session_binding_enabled': 0}):
                self.assertEqual(c.get(self.key, headers=self.auth(self.member)).status_code, 409)
                for body in ({'text': 'x'}, document()):
                    self.assertEqual(c.put(self.group, headers=self.auth(), json=body).status_code, 409)
            self.assertEqual(self.proxy.profile_calls, [])
            self.settings = {'session_binding_enabled': False}
            for i in range(30):  # every save counts the same, whichever shape it has
                self.assertEqual(c.put(self.group, headers=self.auth(), json=document(model='m%d' % i)).status_code, 200)
            self.assertEqual(c.put(self.group, headers=self.auth(), json={'text': ''}).status_code, 429)
            self.assertEqual(c.get(self.key, headers=self.auth(self.member)).json(), document(model='m29'))
            # Only GET exists for a member's key and only GET and PUT for an administrator's group.
            for path, token in ((self.key, self.member), (self.key, JWT), (self.group, JWT)):
                for method in ('POST', 'DELETE', 'PATCH'):
                    self.assertEqual(c.request(method, path, headers=self.auth(token)).status_code, 404)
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
            self.assertEqual(c.put(self.group, headers=self.auth(), json=document()).status_code, 502)
            self.assertEqual(c.get(self.group.replace('/3/', '/4/'), headers=self.auth()).status_code, 404)
            self.assertEqual(c.get(self.key.replace('/51/', '/0/'), headers=self.auth(self.member)).status_code, 422)
            good = self.row.copy()
            for self.row in ({'id': 51, 'user_id': 7}, good | {'group_id': True}, good | {'user_id': '7'},
                             good | {'group': {'id': 4}}, good | {'id': 52}):
                self.assertEqual(c.get(self.key, headers=self.auth(self.member)).status_code, 502)
            self.group_row, self.row = {'id': 3}, good
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), {'text': ''})  # nothing was saved
            self.assertEqual(c.get(self.key, headers=self.auth(self.member)).json(), {'text': ''})

    def test_errors_name_no_upstream_detail_and_never_the_key(self):
        group, key = '/api/v1/admin/groups/3', '/api/v1/keys/51'
        private = {'message': 'secret upstream words ' + self.row['key']}
        with self.app() as c:
            self.replies[group] = httpx.Response(403, json=private)  # a management key without groups.read
            for body in ({'text': 'x'}, document()):
                r = c.put(self.group, headers=self.auth(), json=body)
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

    def test_only_valid_stored_documents_are_served(self):
        doc = document()
        marker = 'private-marker'
        with self.app() as c:
            key = KeyGuides(c.app.state.store, lambda: self.config.sub2api_url)._key(3)
            for value in (
                    doc | {'future': 1},  # a field this version does not know
                    doc | {'base_url': 'http://user:' + marker + '@host'},  # no longer an address to substitute
                    doc | {'mode': 'prepend'}, doc | {'clients': 'none'}, doc | {'text': 5}, doc | {'text': 'a\ud800b'},
                    doc | {'clients': [client('A'), client('a')]},
                    doc | {'clients': [client('A', system('S', block('T', 'x\x00y')))]},
                    filled(MAX_DOCUMENT_BYTES + 1),
                    [doc], 7, '', None, ''):
                c.app.state.store.set_setting(key, value)
                for path, token in ((self.group, JWT), (self.key, self.member)):
                    r = c.get(path, headers=self.auth(token))
                    self.assertEqual((r.status_code, r.json()), (200, {'text': ''}), repr(value))
                self.assertNotIn(marker, r.text)
                # Notes that stand alone may be replaced by an editor that only knows them; a document may not.
                r = c.put(self.group, headers=self.auth(), json={'text': 'x'})
                self.assertEqual(r.status_code, 409 if isinstance(value, dict) else 200, repr(value))
            self.assertEqual(self.stored(c), 'x')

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
            self.assertEqual(c.put(self.group, headers=self.auth(), json=document()).status_code, 503)
            self.assertEqual((self.proxy.profile_calls, self.calls), ([], []))

    def test_steps_round_trip_in_a_version_two_document(self):
        with self.app() as c:
            image_id = self.upload(c).json()['id']
            blocks = [step('打开控制台', '第一步\n\t缩进保留', 'builtin:claude', '示意图'),
                      block('Terminal', 'echo hi\n'),
                      step('看到输出即成功', '', image_id, '')]
            doc = document(version=2, clients=[client('Claude Code', system('macOS', *blocks))])
            private = ('第一步', '打开控制台', 'echo hi')
            response = c.put(self.group, headers=self.auth(), json=doc)
            self.assertEqual((response.status_code, response.json()), (200, doc))  # as typed, defaults filled
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), doc)
            self.assertEqual(c.get(self.key, headers=self.auth(self.member)).json(), doc)
            self.assertEqual(self.stored(c), doc)
            rows = [row['detail'] for row in c.app.state.store.audits() if row['action'] == 'native.key_guide']
            self.assertEqual(rows, ['actor=99 length=%d clients=1 blocks=3 bytes=%d' % (len(doc['text']), document_bytes(doc))])
            self.assertEqual([word for word in private if word in json.dumps(rows, ensure_ascii=False)], [])
            # Order is kept and blocks keep their own shape: steps are not code and code is not a step.
            shapes = [sorted(b) for b in c.get(self.group, headers=self.auth()).json()['clients'][0]['systems'][0]['blocks']]
            self.assertEqual(shapes, [['caption', 'image', 'kind', 'text', 'title'], ['content', 'title'],
                                      ['caption', 'image', 'kind', 'text', 'title']])
            # The save committed the reference: dropping the step removes the upload.
            c.put(self.group, headers=self.auth(), json=document(version=2))
            self.assertIsNone(c.app.state.store._db.execute(
                'SELECT 1 FROM guide_images WHERE id=?', (image_id,)).fetchone())

    def test_steps_require_version_two_and_unknown_versions_are_refused(self):
        doc = document(version=2, clients=[client('c', system('s', step()))])
        marker = 'private-marker'
        with self.app() as c:
            self.assertEqual(c.put(self.group, headers=self.auth(), json=doc).status_code, 200)
            for body in (dict(doc, version=None), {key: value for key, value in doc.items() if key != 'version'},
                         dict(doc, version=1), dict(doc, version=3), dict(doc, version='2')):
                r = c.put(self.group, headers=self.auth(), json=body)
                self.assertEqual(r.status_code, 422, body.get('version'))
                self.assertIsInstance(r.json()['detail'], list)
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), doc)  # none of it landed
            self.assertNotIn(marker, r.text)

    def test_version_two_without_steps_round_trips_and_needs_no_conflict(self):
        doc = document(version=2)  # the steps were removed on purpose; the version proves it
        with self.app() as c:
            self.assertEqual(c.put(self.group, headers=self.auth(), json=doc).json(), doc)
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), doc)
            self.assertEqual(self.stored(c), doc)  # the explicit version keeps the document shape
            # A document without steps holds nothing the older structured editor cannot show.
            self.assertEqual(c.put(self.group, headers=self.auth(), json=document()).status_code, 200)
            self.assertEqual(self.stored(c), document())

    def test_malformed_steps_are_refused_without_echo(self):
        marker = 'private-marker'
        good = step()
        def with_step(item):
            return document(version=2, clients=[client('c', system('s', item))])
        bad = [
            # Missing its kind, or one that is not a step; extra fields; missing content.
            {k: v for k, v in good.items() if k != 'kind'}, good | {'kind': 'block'}, good | {'kind': None},
            good | {'extra': 1}, {k: v for k, v in good.items() if k != 'title'}, {'kind': 'step'},
            # Titles: empty, too long, more than one line, invisible or format characters.
            *[good | {'title': t} for t in ('', '   ', 'x' * 61, 'a\nb', 'a\tb', 'a\x00b', 'a' + chr(0x200B) + 'b', 5)],
            # Text and captions: too long, or control characters.
            good | {'text': 'x' * 2001}, good | {'text': 'a\x00b'}, good | {'text': 5},
            good | {'caption': 'x' * 201}, good | {'caption': 'a\x1bb'}, good | {'caption': 5},
            # Images: only a known builtin slug or an uploaded id; never a path, URL or other bytes.
            *[good | {'image': ref} for ref in (
                'builtin:unknown', 'builtin:', 'builtin:keys/x', 'builtin:KEYS', '../static/guides/keys.webp',
                '/_helper/static/guides/keys.webp', 'https://evil.test/x.png', 'data:image/png;base64,x',
                'g' * 32, 'A' * 32, 'a' * 31, 'a' * 33, marker * 4, 5, None)],
            # Neither text nor image: a step of nothing.
            {'kind': 'step', 'title': 'T', 'text': '', 'image': '', 'caption': ''},
            {'kind': 'step', 'title': 'T', 'text': ' \n\t ', 'image': '', 'caption': 'x'},
        ]
        doc = document(version=2, clients=[client('c', system('s', step('好', 'content here', 'builtin:keys')))])
        with self.app() as c:
            self.assertEqual(c.put(self.group, headers=self.auth(), json=doc).status_code, 200)
            for item in bad:
                body = with_step(item)
                r = c.put(self.group, headers=self.auth(), json=body)
                self.assertEqual(r.status_code, 422, json.dumps(body, ensure_ascii=False)[:200])
                self.assertNotIn(marker, r.text)
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), doc)

    def test_steps_normalize_and_validate_like_text(self):
        typed = step('  标题两侧空白  ', '第一行\r\n\t第二行\r\n', '', '图注\r\n换行')
        doc = document(version=2, clients=[client('c', system('s', typed))])
        with self.app() as c:
            response = c.put(self.group, headers=self.auth(), json=doc)
            saved = response.json()['clients'][0]['systems'][0]['blocks'][0]
            self.assertEqual((response.status_code, saved['title']), (200, '标题两侧空白'))
            self.assertEqual(saved['text'], '第一行\n\t第二行\n')
            self.assertEqual(saved['caption'], '图注\n换行')

    def test_builtin_slugs_round_trip(self):
        slugs = ('keys', 'topup', 'redeem', 'status', 'models', 'errors', 'error-detail', 'claude', 'codex', 'gemini', 'opencode')
        blocks = [step('第%d步' % n, '', 'builtin:' + slug) for n, slug in enumerate(slugs[:2])]
        doc = document(version=2, clients=[client('c', system('s', *blocks))])
        for slug in slugs:
            guide = KeyGuide.model_validate(document(
                version=2, clients=[client('c', system('s', step('t', '', 'builtin:' + slug)))]))
            self.assertEqual(guide.clients[0].systems[0].blocks[0].image, 'builtin:' + slug)
        with self.app() as c:
            self.assertEqual(c.put(self.group, headers=self.auth(), json=doc).status_code, 200)

    def test_mixed_block_limits_per_system(self):
        def mixed_doc(code, steps):
            items = [block('b%d' % n, 'x') for n in range(code)] + [step('s%d' % n, 'x') for n in range(steps)]
            return document(version=2, clients=[client('c', system('s', *(items or [block('pad', 'x')])))])
        with self.app() as c:
            for code, steps in ((8, 8), (0, 16), (8, 1), (1, 15), (0, 1)):
                self.assertEqual(c.put(self.group, headers=self.auth(), json=mixed_doc(code, steps)).status_code, 200, (code, steps))
            for code, steps in ((9, 7), (9, 0), (8, 9), (0, 17), (16, 1)):
                self.assertEqual(c.put(self.group, headers=self.auth(), json=mixed_doc(code, steps)).status_code, 422, (code, steps))
            # Steps carry no code-block title rule: two steps may share a title, code blocks may not.
            repeated = document(version=2, clients=[client('c', system('s', step('同', 'x'), step('同', 'y')))])
            self.assertEqual(c.put(self.group, headers=self.auth(), json=repeated).status_code, 200)

    def test_version_two_documents_may_grow_beyond_the_legacy_limit(self):
        exact = filled(MAX_DOCUMENT_BYTES_V2, version=2)
        over = filled(MAX_DOCUMENT_BYTES_V2 + 1, version=2)
        # Sized to fit version 2 but not the legacy limit once the version key itself is gone.
        roomy = filled(MAX_DOCUMENT_BYTES + 13, version=2)  # nothing but code, still v2-sized
        with self.app() as c:
            legacy = {key: value for key, value in roomy.items() if key != 'version'}
            self.assertGreater(document_bytes(legacy), MAX_DOCUMENT_BYTES)
            r = c.put(self.group, headers=self.auth(), json=legacy)  # too big for a legacy document
            self.assertEqual(r.status_code, 422)
            self.assertIn('32 KiB', json.dumps(r.json(), ensure_ascii=False))
            self.assertEqual(c.put(self.group, headers=self.auth(), json=roomy).status_code, 200)
            self.assertEqual(c.put(self.group, headers=self.auth(), json=exact).status_code, 200)
            r = c.put(self.group, headers=self.auth(), json=over)
            self.assertEqual(r.status_code, 422)
            self.assertIn('60 KiB', json.dumps(r.json(), ensure_ascii=False))
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), exact)

    def test_older_editor_cannot_overwrite_steps_but_version_two_may_remove_them(self):
        steps_doc = document(version=2, clients=[client('c', system('s', step()))])
        conflict = {'detail': '该分组的接入指南包含图文步骤，请刷新页面后用新版编辑器修改'}
        with self.app() as c:
            self.assertEqual(c.put(self.group, headers=self.auth(), json=steps_doc).status_code, 200)
            for body in (document(), document(version=None), document(mode='replace')):
                r = c.put(self.group, headers=self.auth(), json=body)
                self.assertEqual((r.status_code, r.json()), (409, conflict))
            # The notes-only editor trips on the clients first, as it always did.
            r = c.put(self.group, headers=self.auth(), json={'text': '改不掉'})
            self.assertEqual((r.status_code, r.json()), (409, {'detail': '该分组的接入指南包含客户端配置，请刷新页面后用新版编辑器修改'}))
            self.assertEqual(self.stored(c), steps_doc)  # nothing was overwritten
            # Explicit version 2 is how the current editor says the removal is intended.
            removed = document(version=2)
            self.assertEqual(c.put(self.group, headers=self.auth(), json=removed).json(), removed)
            self.assertEqual(self.stored(c), removed)
            # Once no document carries steps, older editors save again without a conflict.
            self.assertEqual(c.put(self.group, headers=self.auth(), json=document()).status_code, 200)

    def test_steps_are_protected_even_inside_a_document_this_version_cannot_read(self):
        doc = document(version=2, clients=[client('c', system('s', step()))])
        with self.app() as c:
            key = KeyGuides(c.app.state.store, lambda: self.config.sub2api_url)._key(3)
            corrupt = doc | {'mode': 'unknown'}  # neither served nor editable, but fail closed
            c.app.state.store.set_setting(key, corrupt)
            self.assertEqual(c.get(self.group, headers=self.auth()).json(), {'text': ''})
            for body in (document(), {'text': 'x'}):
                self.assertEqual(c.put(self.group, headers=self.auth(), json=body).status_code, 409)
            self.assertEqual(c.put(self.group, headers=self.auth(), json=doc).status_code, 200)  # v2 editors recover

    def test_member_read_carries_verified_user_and_group_headers(self):
        doc = document()
        with self.app() as c:
            c.put(self.group, headers=self.auth(), json=doc)
            result = c.get(self.key, headers=self.auth(self.member))
            self.assertEqual((result.headers['X-Guide-User-Id'], result.headers['X-Guide-Group-Id']), ('7', '3'))
            self.assertNotIn(self.row['key'], result.text)
            self.assertNotIn(self.row['key'], str(result.headers))
            self.row['group_id'] = None  # an unbound key names no group
            result = c.get(self.key, headers=self.auth(self.member))
            self.assertEqual(result.headers['X-Guide-User-Id'], '7')
            self.assertNotIn('X-Guide-Group-Id', result.headers)
            self.assertEqual(result.json(), {'text': ''})

    def upload(self, c, body=None, token=JWT, group_id=3):
        return c.post('/_helper/api/native/groups/%d/key-guide/images' % group_id,
                      content=png_bytes() if body is None else body,
                      headers=self.auth(token) | {'Content-Type': 'application/octet-stream'})

    def member_image(self, c, image_id, key_id=51):
        return c.get('/_helper/api/native/keys/%d/key-guide/images/%s' % (key_id, image_id), headers=self.auth(self.member))

    def test_admin_uploads_and_reads_images_but_the_image_never_leaves_its_scope(self):
        doc = document(version=2, clients=[client('c', system('s', step()))])
        with self.app() as c:
            c.put(self.group, headers=self.auth(), json=doc)
            response = self.upload(c)
            self.assertEqual(response.status_code, 200, response.text)
            image_id = response.json()['id']
            self.assertEqual(len(image_id), 32)
            self.assertEqual(set(response.json()), {'id'})
            admin = c.get(self.group + '/images/' + image_id, headers=self.auth())
            self.assertEqual(admin.status_code, 200)
            src = admin.json()['src']
            self.assertTrue(src.startswith('data:image/png;base64,'))
            self.assertEqual(admin.headers['Cache-Control'], 'no-store')
            # What comes back is a re-encoded PNG of the same picture.
            probe = Image.open(io.BytesIO(base64.b64decode(src.split('base64,')[1])))
            probe.load()
            self.assertEqual((probe.format, probe.size, probe.convert('RGB').getpixel((0, 0))), ('PNG', (4, 3), (200, 30, 30)))
            stored_bytes = c.app.state.store._db.execute(
                'SELECT LENGTH(data) FROM guide_images WHERE id=?', (image_id,)).fetchone()[0]
            # Only the operation and its dimensions are audited.
            rows = [row for row in c.app.state.store.audits() if row['action'] == 'native.key_guide_image']
            self.assertEqual([row['detail'] for row in rows], ['actor=99 4x3 bytes=%d' % stored_bytes])
            self.assertNotIn('PNG', json.dumps(rows))
            # Another group of the same site cannot read it; neither can a forged id.
            other = self.group.replace('/3/', '/4/')
            self.replies['/api/v1/admin/groups/4'] = httpx.Response(200, json={'code': 0, 'data': {'id': 4}})
            self.assertEqual(c.get(other + '/images/' + image_id, headers=self.auth()).status_code, 404)
            del self.replies['/api/v1/admin/groups/4']
            for bad in ('0' * 32, 'not-hex', 'A' * 32, '../..', image_id.upper()):
                self.assertEqual(c.get(self.group + '/images/' + bad, headers=self.auth()).status_code, 404)
            self.assertEqual(self.upload(c, token=self.member).status_code, 403)  # a member never uploads
            self.assertEqual(c.get(self.group + '/images/' + image_id).status_code, 401)

    def test_member_reads_only_images_the_saved_guide_of_their_keys_group_references(self):
        with self.app() as c:
            image_id = self.upload(c).json()['id']
            self.assertEqual(self.member_image(c, image_id).status_code, 404)  # nothing references it yet
            doc = document(version=2, clients=[client('c', system('s', step('看图', '', image_id)))])
            c.put(self.group, headers=self.auth(), json=doc)
            result = self.member_image(c, image_id)
            self.assertEqual(result.status_code, 200)
            self.assertTrue(result.json()['src'].startswith('data:image/png;base64,'))
            # Unbound keys and other people's keys read no image, whichever the id.
            self.row['group_id'] = None
            self.assertEqual(self.member_image(c, image_id).status_code, 404)
            self.row['group_id'] = 3
            self.row['user_id'] = 8
            self.assertEqual(self.member_image(c, image_id).status_code, 404)
            self.row['user_id'] = 7
            self.assertEqual(self.member_image(c, image_id).status_code, 200)  # the rightful member again
            # A reference inside a code block is not one, and neither is one in a step's caption.
            tricky = document(version=2, clients=[client('c', system(
                's', block('x', 'see ' + image_id), step('y', 'text', '', image_id)))])
            c.put(self.group, headers=self.auth(), json=tricky)
            self.assertEqual(self.member_image(c, image_id).status_code, 404)
            # Removed from the document, the upload itself is gone: even the administrator cannot read it.
            c.put(self.group, headers=self.auth(), json=document(version=2))
            self.assertEqual(self.member_image(c, image_id).status_code, 404)
            self.assertEqual(c.get(self.group + '/images/' + image_id, headers=self.auth()).status_code, 404)
            for token, status in [(self.config.admin_token, 401), ('revoked-jwt', 401), ('disabled-jwt', 403)]:
                self.assertEqual(c.get(self.key + '/images/' + image_id, headers=self.auth(token)).status_code, status)
            self.assertEqual(self.upload(c, token='revoked-jwt').status_code, 401)

    def test_saving_a_document_with_a_missing_image_is_refused_atomically(self):
        with self.app() as c:
            image_id = self.upload(c).json()['id']
            doc = document(version=2, clients=[client('c', system('s', step('看图', '', image_id)))])
            self.assertEqual(c.put(self.group, headers=self.auth(), json=doc).status_code, 200)
            # Wipe the upload behind the guide's back: the next save quoting it must fail whole.
            c.app.state.store._db.execute('DELETE FROM guide_images WHERE id=?', (image_id,))
            c.app.state.store._db.commit()
            before = self.stored(c)
            r = c.put(self.group, headers=self.auth(), json=document(version=2, clients=[
                client('c', system('s', step('看图', '', image_id), step('另一张', '', 'f' * 32)))]))
            self.assertEqual((r.status_code, r.json()), (409, {'detail': '图片已失效，请重新上传后再保存'}))
            self.assertEqual(self.stored(c), before)
            self.assertEqual(c.get(self.key, headers=self.auth(self.member)).json(), before)
            # An image id from another group never satisfies this group's save either.
            self.replies['/api/v1/admin/groups/4'] = httpx.Response(200, json={'code': 0, 'data': {'id': 4}})
            foreign = c.post('/_helper/api/native/groups/4/key-guide/images', content=png_bytes(),
                             headers=self.auth() | {'Content-Type': 'application/octet-stream'}).json()['id']
            del self.replies['/api/v1/admin/groups/4']
            r = c.put(self.group, headers=self.auth(), json=document(version=2, clients=[
                client('c', system('s', step('看图', '', foreign)))]))
            self.assertEqual(r.status_code, 409)

    def test_uploads_are_limited_and_junk_is_refused_without_storage(self):
        with self.app() as c:
            for body in (b'', b'not an image at all', b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'):
                self.assertEqual(self.upload(c, body=body).status_code, 422, body[:12])
            self.assertEqual(self.upload(c).status_code, 200)
            count = lambda: c.app.state.store._db.execute('SELECT COUNT(*) FROM guide_images').fetchone()[0]
            self.assertEqual(count(), 1)  # only the real image was stored
            # Every post reaching the route consumes the same frequency window, junk included:
            # four were already spent above, twenty-six remain.
            for i in range(26):
                self.assertEqual(self.upload(c).status_code, 200, i)
            self.assertEqual(self.upload(c).status_code, 429)  # the write frequency limit applies
            self.assertEqual(count(), 27)
