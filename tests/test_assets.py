import tempfile
import unittest

from fastapi.testclient import TestClient

from helper import assets
from helper.app import create_app
from helper.config import Config
from helper.store import Store
from test_app import FakeMailer, FakeUpstream


class AssetDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        config = Config(sub2api_url="https://sub2api.example.test", sub2api_admin_key="upstream-admin-key-never-expose",
                        admin_token="helper-admin-token-never-expose", public_url="https://helper.example.test",
                        db_path=self.temp.name + "/state.db")
        app = create_app(config, upstream=FakeUpstream(), store=Store(config.db_path), mailer=FakeMailer(), background=False)
        self.client = TestClient(app, raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.addCleanup(self.temp.cleanup)
        self.v = assets.version()

    def test_versioned_static_is_immutable_and_gzipped(self):
        response = self.client.get(f"/_helper/static/feature.js?v={self.v}", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], assets.IMMUTABLE)
        self.assertEqual(response.headers["content-encoding"], "gzip")
        self.assertIn("accept-encoding", response.headers["vary"].lower())
        plain = self.client.get(f"/_helper/static/feature.js?v={self.v}", headers={"Accept-Encoding": "identity"})
        self.assertNotIn("content-encoding", plain.headers)
        # httpx has already decoded the body; the transferred size shows the compression.
        self.assertEqual(response.content, plain.content)
        self.assertLess(response.num_bytes_downloaded, len(plain.content) / 2)
        self.assertNotEqual(response.headers["etag"], plain.headers["etag"])

    def test_unversioned_or_stale_version_revalidates_with_304(self):
        for url in ("/_helper/static/style.css", "/_helper/static/style.css?v=old"):
            first = self.client.get(url)
            self.assertEqual(first.headers["cache-control"], "no-cache")
            again = self.client.get(url, headers={"If-None-Match": first.headers["etag"]})
            self.assertEqual(again.status_code, 304)
            self.assertEqual(again.content, b"")

    def test_native_bundle_follows_the_same_policy(self):
        script = self.client.get(f"/_helper/native.js?v={self.v}", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(script.headers["cache-control"], assets.IMMUTABLE)
        self.assertIn(b"__sub2apiHelperNative", script.content)
        sheet = self.client.get("/_helper/native.css")
        self.assertEqual(sheet.headers["cache-control"], "no-cache")

    def test_images_are_cached_but_missing_files_and_api_stay_uncached(self):
        image = next(path for path in assets.STATIC.rglob("*.webp"))
        url = "/_helper/static/" + image.relative_to(assets.STATIC).as_posix()
        self.assertEqual(self.client.get(f"{url}?v={self.v}").headers["cache-control"], assets.IMMUTABLE)
        self.assertEqual(self.client.get("/_helper/static/nope.js").headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/_helper/healthz").headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/_helper/setup").headers["cache-control"], "no-store")

    def test_pages_reference_versioned_assets(self):
        page = self.client.get("/_helper/setup").text
        self.assertIn(f"/_helper/static/app.js?v={self.v}", page)
        self.assertNotIn('.js"', page.replace('.js?v=', ''))

    def test_only_preset_accents_can_reach_html_and_the_asset_version_is_unchanged(self):
        template = '<html lang="zh-CN"><script src="/_helper/static/app.js"></script></html>'
        default = assets.rewrite(template)
        self.assertIn('data-accent="teal"', default)
        for invalid in (None, {'accent': 'blue'}, ['rose'], 'blue" style="invalid'):
            self.assertEqual(assets.rewrite(template, invalid), default)
        self.assertEqual(assets.rewrite(template, 'indigo'), default.replace('"teal"', '"indigo"'))

    def test_feature_page_lists_only_the_modules_assets(self):
        html = (assets.STATIC / "feature.html").read_text()
        every = {name for name in assets._STATIC_LINE.findall(html)}
        listed = assets.FEATURE_CORE.union(*assets.FEATURE_ASSETS.values())
        self.assertEqual(every, listed, "feature.html and the per-module manifest disagree")
        catalog = assets.feature_page(html, "catalog")
        self.assertIn("feature.js?v=", catalog)
        self.assertNotIn('latency-trend.js', catalog, 'even the small renderer must not block the catalog')
        self.assertNotIn("chart.umd.js", catalog, "only request the library for a visible model with latency data")
        self.assertNotIn("latency-trend.js", assets.feature_page(html, "pricing"))
        setup = self.client.get("/_helper/setup").text
        self.assertLess(setup.index(f"latency-trend.js?v={self.v}"), setup.index("model-latency.js?v="))
        self.assertIn(f"chart.umd.js?v={self.v}", setup)
        self.assertNotIn("operations-view", catalog)
        self.assertNotIn("polls.js", catalog)
        self.assertNotIn("group-costs.js", catalog)
        self.assertIn("polls.js?v=", assets.feature_page(html, "polls"))
        self.assertIn("group-costs.js?v=", assets.feature_page(html, "pricing"))
        self.assertNotIn("gallery-view.js", catalog)
        self.assertIn("gallery-view.css?v=", catalog)
        self.assertIn("gallery-view.js?v=", assets.feature_page(html, "benchmark"))
        self.assertNotIn("<script src=\"/_helper/static/gallery-view.js\"", assets.feature_page(html, "guide"))

    def test_portal_responses_report_server_time_only_as_a_number(self):
        response = self.client.get("/_helper/api/portal/catalog")
        self.assertRegex(response.headers["server-timing"], r"^app;dur=\d+$")

    def test_every_page_shell_shows_a_spinner_before_scripts_run(self):
        for name in ("static/feature.html", "static/index.html", "public-guide.html"):
            html = (assets.STATIC.parent / name).read_text()
            self.assertIn('class="spinner"', html, name)
            self.assertIn('role="status"', html, name)

    def test_built_in_pictures_follow_the_same_versioned_policy(self):
        url = "/_helper/static/guides/keys.webp"
        self.assertEqual(self.client.get(f"{url}?v={self.v}").headers["cache-control"], assets.IMMUTABLE)
        self.assertEqual(self.client.get(url).headers["cache-control"], "no-cache")
        self.assertTrue(assets.GUIDE_CACHE_PATH.fullmatch("/_helper/api/portal/guide/images/" + "a" * 32))
        self.assertFalse(assets.GUIDE_CACHE_PATH.fullmatch("/_helper/api/portal/guide/images/../x"))
        self.assertFalse(assets.GUIDE_CACHE_PATH.fullmatch("/_helper/api/admin/guide"))

    def test_kubernetes_document_allowlist_is_kept_in_sync(self):
        deploy = assets.STATIC.parent.parent / 'deploy'
        source = (deploy / 'nginx/sub2api-behind-ingress.conf').read_text()
        manifest = (deploy / 'k8s/sub2api-web.example.yaml').read_text()
        self.assertIn('accounts|users|groups|announcements', source)
        configmap = manifest.split('  default.conf: |\n', 1)[1].split('\n---', 1)[0]
        self.assertEqual('\n'.join(line[4:] for line in configmap.splitlines()).strip(), source.strip())

    def test_gzip_negotiation(self):
        self.assertTrue(assets.wants_gzip({"accept-encoding": "br, gzip;q=0.8"}))
        self.assertFalse(assets.wants_gzip({"accept-encoding": "gzip;q=0"}))
        self.assertFalse(assets.wants_gzip({}))


if __name__ == "__main__":
    unittest.main()
