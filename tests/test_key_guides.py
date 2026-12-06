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
from helper.key_guides import (BLOCK_LENGTH, MAX_BLOCKS, MAX_CLIENTS, MAX_DOCUMENT_BYTES, MAX_SYSTEMS, NAME_LENGTH,
                               TITLE_LENGTH, KeyGuide, KeyGuides)
from helper.upstream import Upstream
try:
    from tests.test_native_integration import FakeNativeProxy, JWT
except ModuleNotFoundError:
    from test_native_integration import FakeNativeProxy, JWT


def block(title='Terminal', content='export GEMINI_MODEL="{{model}}"\n'):
    return {'title': title, 'content': content}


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


def filled(size):
    """A valid document whose compact JSON takes exactly ``size`` bytes: one character in every
    block, the rest spread over them from the first."""
    doc = document(text='', base_url='', model='', clients=[client('c', *(
        system('s%d' % n, *(block('b%d' % i, 'a') for i in range(MAX_BLOCKS))) for n in range(MAX_SYSTEMS)))])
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
