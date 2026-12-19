"""The running helper compares official Releases, independently of main."""
from dataclasses import replace
import secrets
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx

from helper import __version__
from helper.app import BASELINE, create_app
from helper.config import Config
from helper.store import Store
try:
    from tests.test_app import FakeMailer, FakeUpstream
except ModuleNotFoundError:
    from test_app import FakeMailer, FakeUpstream

HTTPClient = httpx.AsyncClient


class RuntimeReleaseTests(unittest.TestCase):
    def query(self, tag, sha, prerelease=False):
        upstream = FakeUpstream()

        async def read(method, path, **kwargs):
            if path.endswith("/settings"):
                return {"custom_menu_items": [], "session_binding_enabled": False}
            if path.endswith("/version"):
                return {"version": __version__}
            return {"items": []}

        upstream.request = AsyncMock(side_effect=read)
        requests = []

        def handle(request):
            requests.append(request)
            if request.url.path.endswith("/releases/latest"):
                return httpx.Response(200, json={"tag_name": tag, "draft": False, "prerelease": prerelease})
            return httpx.Response(200, json={"sha": sha})

        def client(**kwargs):
            return HTTPClient(transport=httpx.MockTransport(handle), **kwargs)

        config = Config(sub2api_url="https://sub2api.example.test", sub2api_admin_key="private-fixture-key",
                        admin_token="private-fixture-helper-token", db_path=":memory:")
        app = create_app(config, upstream=upstream, store=Store(":memory:"), mailer=FakeMailer(), background=False)
        with patch("helper.app.httpx.AsyncClient", client), TestClient(app) as browser:
            response = browser.post("/_helper/api/admin/compatibility/check", headers={"Authorization": "Bearer " + config.admin_token})
        self.assertEqual(response.status_code, 200)
        for request in requests:
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("x-api-key", request.headers)
        return response.json(), requests

    def test_automatic_update_switch_is_site_scoped_and_manual_check_still_works(self):
        root = '/_helper/api/admin/compatibility'
        policy = root + '/update-policy'
        ingress = '/_helper/internal/auto-update-policy'
        with tempfile.TemporaryDirectory() as temp:
            cfg = Config(sub2api_url='https://s.example.test', sub2api_admin_key='mock-upstream',
                         admin_token=secrets.token_urlsafe(32), db_path=temp + '/state.db')
            auth = {'Authorization': 'Bearer ' + cfg.admin_token}
            upstream = FakeUpstream()
            upstream.request = AsyncMock(return_value={'items': [], 'session_binding_enabled': False,
                                                       'custom_menu_items': [], 'version': __version__})
            with TestClient(create_app(cfg, upstream=upstream, mailer=FakeMailer(), background=False)) as browser:
                self.assertFalse(browser.get(root, headers=auth).json()['skip_automatic'])
                self.assertEqual(browser.get(ingress).status_code, 404)
                self.assertEqual(browser.put(policy, json={'skip_automatic': True}).status_code, 401)
                for body in ({}, {'skip_automatic': 1}, {'skip_automatic': True, 'extra': True}):
                    self.assertEqual(browser.put(policy, headers=auth, json=body).status_code, 422)
                self.assertEqual(browser.put(policy, headers=auth, json={'skip_automatic': True}).status_code, 200)
                result = browser.get(ingress)
                self.assertEqual((result.status_code, result.content), (204, b''))
                self.assertEqual(result.headers['x-helper-skip-auto-update'], '1')
                self.assertEqual(result.headers['cache-control'], 'no-store')
                for header in (auth, {'cookie': 'anything=1'}, {'x-api-key': 'anything'}):
                    self.assertEqual(browser.get(ingress, headers=header).status_code, 404)
                self.assertEqual(browser.get(ingress + '?force=true').status_code, 404)
                upstream.request.assert_not_awaited()

            # Startup runs one real compatibility tick. No real network, including on regression.
            network = []
            def offline(request):
                network.append(request.url.path)
                raise httpx.ConnectTimeout('offline')

            app = create_app(cfg, upstream=upstream, mailer=FakeMailer())
            with patch('helper.app.httpx.AsyncClient', lambda **kw: HTTPClient(transport=httpx.MockTransport(offline), **kw)), TestClient(app) as browser:
                report = browser.get(root, headers=auth).json()
                self.assertTrue(report['skip_automatic'])
                self.assertTrue(report['update_skipped'])
                self.assertIsNone(report['update_available'])
                self.assertEqual([c.args[1] for c in upstream.request.await_args_list],
                                 ['/api/v1/admin/accounts', '/api/v1/admin/users', '/api/v1/admin/settings'])
                self.assertEqual(network, [])
                manual = browser.post(root + '/check', headers=auth).json()
                self.assertFalse(manual['update_skipped'])
                self.assertEqual(upstream.request.await_args.args[1], '/api/v1/admin/system/version')
                self.assertEqual(network, ['/repos/Wei-Shaw/sub2api/releases/latest'])
                self.assertTrue(browser.get(root, headers=auth).json()['skip_automatic'])
            other = replace(cfg, sub2api_url='https://other.example.test')
            with TestClient(create_app(other, upstream=FakeUpstream(), mailer=FakeMailer(), background=False)) as browser:
                self.assertEqual(browser.get(ingress).status_code, 404)
            with TestClient(create_app(cfg, upstream=FakeUpstream(), mailer=FakeMailer(), background=False)) as browser:
                self.assertEqual(browser.get(ingress).status_code, 204)
                self.assertEqual(browser.put(policy, headers=auth, json={'skip_automatic': False}).status_code, 200)
                self.assertEqual(browser.get(ingress).status_code, 404)

    def test_same_official_version_and_tag_commit_is_current(self):
        report, requests = self.query("v" + __version__, BASELINE)
        self.assertFalse(report["update_available"])
        self.assertEqual(report["latest_version"], __version__)
        self.assertEqual([r.url.path for r in requests], ["/repos/Wei-Shaw/sub2api/releases/latest", "/repos/Wei-Shaw/sub2api/commits/v" + __version__])

    def test_new_official_version_is_an_update(self):
        report, _ = self.query("v99.0.0", "f" * 40)
        self.assertTrue(report["update_available"])
        self.assertEqual(report["latest_tag"], "v99.0.0")

    def test_prerelease_is_not_claimed_as_verified_current(self):
        report, requests = self.query("v99.0.0", "f" * 40, prerelease=True)
        self.assertIsNone(report["update_available"])
        self.assertEqual(len(requests), 1)
        self.assertTrue(any(check["name"] == "上游更新查询" and not check["ok"] for check in report["checks"]))
