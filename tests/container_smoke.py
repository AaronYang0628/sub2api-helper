"""Build first, then run: python tests/container_smoke.py [image-tag].

Creates and removes only its own Docker network/containers and anonymous volume.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid


def main():
    image = sys.argv[1] if len(sys.argv) > 1 else "sub2api-helper:" + (Path(__file__).resolve().parents[1] / "helper/VERSION").read_text(encoding="ascii").strip()
    suffix = uuid.uuid4().hex[:10]
    network, mock, app, native = [f"helper-smoke-{kind}-{suffix}" for kind in ("net", "upstream", "app", "native")]
    token = ""
    fixture = str(Path(__file__).with_name("mock_upstream.py").resolve())

    def docker(*args):
        return subprocess.check_output(["docker", *args], text=True).strip()

    try:
        # A fresh production image must answer with trusted prices even with an empty /data
        # and zero network access. Never rely on the developer's working-tree catalog here.
        docker('run', '--rm', '--network', 'none', image, 'python', '-c', '''
import asyncio
from pathlib import Path
from PIL import Image
from helper.guide_images import BUILTIN_SLUGS
from helper.pricing_catalog import PriceCatalog
for slug in BUILTIN_SLUGS:
    with Image.open(Path('helper/static/guides') / (slug + '.webp')) as picture:
        picture.load()
        assert picture.format == 'WEBP' and min(picture.size) > 0
async def test():
    catalog = PriceCatalog(cache_dir='/data')
    assert await catalog.ensure() and catalog.bundled and catalog.lookup('glm-5.3')['input'] > 0
    assert catalog.lookup('fixture-not-in-the-catalog') is None
    await catalog.close()
asyncio.run(test())
''')
        docker("network", "create", network)
        docker("run", "-d", "--name", mock, "--user", "0", "--network", network, "--network-alias", "upstream",
               "-v", fixture + ":/fixtures/mock_upstream.py:ro", image, "python", "/fixtures/mock_upstream.py")
        docker("run", "-d", "--name", app, "--network", network, "-p", "127.0.0.1::8080",
               "-e", "NO_PROXY=" + os.environ.get("NO_PROXY", "") + ",upstream",
               "-e", "no_proxy=" + os.environ.get("no_proxy", "") + ",upstream",
               "-e", "SUB2API_URL=http://upstream:8000", "-e", "SUB2API_PUBLIC_URL=https://sub2api.example.invalid",
               "-e", "HELPER_NATIVE_UI=false", "-e", "HELPER_PRICE_CATALOG_URL=http://upstream:8000/fixture-prices.json",
               "-e", "HELPER_PUBLIC_URL=https://helper.example.invalid", image)
        port = json.loads(docker("inspect", app))[0]["NetworkSettings"]["Ports"]["8080/tcp"][0]["HostPort"]
        base = "http://127.0.0.1:" + port

        def request(path, method="GET", body=None, headers=None):
            head = {"Authorization": "Bearer " + token, **(headers or {})}
            if body is not None:
                head["Content-Type"] = "application/json"
            req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                         headers=head, method=method)
            with urllib.request.urlopen(req, timeout=15) as response:
                data = response.read()
                return json.loads(data) if "json" in response.headers.get("Content-Type", "") else data

        def ready():
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    request("/_helper/healthz")
                    return
                except (OSError, urllib.error.URLError):
                    time.sleep(0.2)
            raise RuntimeError("Container not ready: " + docker("logs", app))

        ready()
        expected_version = (Path(__file__).resolve().parents[1] / "helper/VERSION").read_text(encoding="ascii").strip()
        assert request("/_helper/healthz")["version"] == expected_version, "Image runtime version differs from the canonical release version"
        assert b"sub2api" in request("/_helper/setup")
        assert b"<header" not in request("/_helper/setup") and b"<aside" not in request("/_helper/setup")
        assert request("/_helper/api/admin/connection")["configured"] is False
        try:
            request("/_helper/api/admin/status")
            raise AssertionError("Features open before connection")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        token = request("/_helper/api/admin/connection", "POST", {"url": "http://upstream:8000", "admin_key": "fixture-admin-key"})["session"]
        assert "fixture-admin-key" not in json.dumps(request("/_helper/api/admin/status"))
        assert "https://sub2api.example.invalid" in urllib.request.urlopen(base + "/_helper/setup").headers["Content-Security-Policy"]
        try:
            request("/_helper/api/admin/accounts", headers={"Authorization": "Bearer invalid"})
            raise AssertionError("Management auth bypass")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        now = datetime.now(timezone.utc)
        schedule = request("/_helper/api/admin/schedules", "POST", {"name": "restart smoke", "account_ids": [1],
                           "start": (now - timedelta(hours=1)).strftime("%H:%M"),
                           "end": (now + timedelta(hours=1)).strftime("%H:%M"),
                           "timezone": "UTC", "weekdays": list(range(7)), "enabled": True})
        docker("restart", app)
        port = json.loads(docker("inspect", app))[0]["NetworkSettings"]["Ports"]["8080/tcp"][0]["HostPort"]
        base = "http://127.0.0.1:" + port
        ready()
        assert request("/_helper/api/admin/connection")["configured"] is True, "Credential binding did not survive restart"
        token = request("/_helper/api/admin/connection", "POST", {"url": "http://upstream:8000", "admin_key": "fixture-admin-key"})["session"]
        assert request("/_helper/api/admin/schedules")[0]["id"] == schedule["id"], "SQLite did not survive restart"
        assert request("/_helper/api/admin/accounts")[0]["schedulable"] is True, "Schedule did not reconcile on restart"
        flags = {"benchmark": True, "pricing": True, "ranking": True, "catalog": True, "guide": True, "polls": True}
        saved = request("/_helper/api/admin/modules", "PUT", flags)
        assert saved == {**flags, "guide_public": False, "operations": False, "catalog_prices": True, "ranking_admins": True,
                         "visibility": {**{key: "user" for key in flags}, "operations": "admin"}}
        assert b"feature.js" in request("/_helper/features/catalog")
        assert b"onboarding.js" in request("/_helper/features/guide")
        assert b'polls.js?v=' in request('/_helper/features/polls')
        assert request('/_helper/api/admin/polls') == {'items': []}
        assert b'group-costs.js?v=' in request('/_helper/features/pricing')
        editor = urllib.request.Request(base + '/_helper/api/admin/guide', headers={'Authorization': 'Bearer ' + token})
        with urllib.request.urlopen(editor, timeout=15) as draft:
            publish_headers = {'If-Match': draft.headers['ETag']}
        assert request("/_helper/api/admin/modules", "PUT", {"guide_public": True}, headers=publish_headers) == {**saved, "guide_public": True}
        with urllib.request.urlopen(base + '/_helper/guide') as page:
            assert b'public-guide.js' in page.read() and page.headers['Cache-Control'] == 'no-store'
        with urllib.request.urlopen(base + '/_helper/api/public/guide') as response:
            public = json.load(response)
            assert public['login_url'] == 'https://sub2api.example.invalid/login'
        assert request("/_helper/api/admin/modules", "PUT", {"guide_public": False}) == saved
        for route in ('/_helper/guide', '/_helper/api/public/guide'):
            try:
                urllib.request.urlopen(base + route)
                raise AssertionError('Guest access survived revocation')
            except urllib.error.HTTPError as exc:
                assert exc.code == 404
        assert request("/_helper/static/guides/keys.webp")[8:12] == b"WEBP"
        assert b"feature.js" in request("/_helper/features/ranking?token=fixture-user-jwt")
        assert b"gallery-view.js" in request("/_helper/features/benchmark")
        opts = request("/_helper/api/admin/benchmark/options")
        assert opts["keys"][0]["group_id"] == 3 and "fixture-model-key" not in json.dumps(opts)
        result = request("/_helper/api/admin/benchmark", "POST", {"model": "fixture-model", "key_id": 1, "group_id": 3})
        assert result["score"] == 5 and result["completed"] == 5
        session = request("/_helper/api/portal/session", "POST", {"token": "fixture-user-jwt"})["session"]
        headers = {"Authorization": "", "X-Portal-Session": session}
        handbook = request("/_helper/api/portal/guide", headers=headers)
        assert [chapter['id'] for chapter in handbook['document']['chapters']] == ['keys', 'topup', 'status', 'models', 'errors']
        assert 'defaults' not in handbook
        assert public['document'] == handbook['document']
        ranking = request("/_helper/api/portal/ranking", headers=headers)
        # A linked cost's name is its public note, not its category. Unused categories,
        # payer fields, vouchers and notes from other periods stay out of this view.
        categories = '/_helper/api/admin/operations/categories'
        request(categories, 'POST', {'name': 'Model hosting'})
        request(categories, 'POST', {'name': 'Unused category'})
        chosen = next(c['id'] for c in request(categories)['items'] if c['name'] == 'Model hosting')
        request('/_helper/api/admin/price-comparison', 'PUT', {'credits_per_cny': '10', 'cny_per_usd': '7.20'})
        booking = request('/_helper/api/admin/pricing-settings', 'PUT', {'cost_items': [{'name': 'November hosting', 'period': 'month',
                'category': chosen, 'currency': 'USD', 'original_amount': '10', 'paid_at': '2026-11-02'}]})
        booked_minute = booking['cost_items'][0]['paid_time']
        assert datetime.strptime(booked_minute, '%H:%M').strftime('%H:%M') == booked_minute
        request('/_helper/api/admin/modules', 'PUT', {**saved, 'operations': True, 'visibility': {**saved['visibility'], 'operations': 'user'}})
        public_book = request('/_helper/api/portal/operations?period=2026-11', headers=headers)
        assert public_book['category_labels'][chosen] == 'Model hosting'
        assert public_book['summary']['expense'] == '72.00'
        assert public_book['items'][0]['category'] == chosen and 'original_usd_amount' not in public_book['items'][0]
        assert (public_book['items'][0]['note'], public_book['items'][0]['paid_time']) == ('November hosting', booked_minute)
        assert 'Unused category' not in json.dumps(public_book)
        request('/_helper/api/admin/operations/entries', 'POST', {
            'date': '2026-12-04', 'direction': 'expense', 'category': 'subscription', 'currency': 'USD', 'amount': '20.00',
            'subscription_platform': 'openai', 'note': 'December subscription', 'paid_time': '00:07',
            'person': 'private-payer', 'reference': 'private-voucher',
        }, headers={'Idempotency-Key': 'smoke-subscription-platform'})
        december = request('/_helper/api/portal/operations?period=2026-12', headers=headers)
        empty_month = request('/_helper/api/portal/operations?period=2026-01', headers=headers)
        assert not empty_month['items'] and empty_month['annual_summary'] == december['annual_summary']
        assert december['summary']['expense'] == '144.00' and december['annual_summary']['expense'] == '216.00'
        subscription, = december['items']
        assert (subscription['amount'], subscription['original_usd_amount']) == ('144.00', '20.00')
        assert (subscription['note'], subscription['paid_time']) == ('December subscription', '00:07')
        assert not ({'currency', 'original_amount', 'cny_per_usd', 'reference', 'order_id', 'person', 'public_person'} & subscription.keys())
        assert subscription['subscription_platform'] == 'openai' and subscription['subscription_platform_label'] == 'OpenAI'
        assert not any(s in json.dumps(december) for s in ('private-payer', 'private-voucher', 'November hosting'))
        request('/_helper/api/admin/modules', 'PUT', saved)
        # The catalog lists the pay-as-you-go groups this user may use, read through the
        # administrator's ordinary keys. The subscription group is never published, not even
        # when the visitor may use it.
        catalog = request("/_helper/api/portal/catalog", headers=headers)
        assert [group["id"] for group in catalog["groups"]] == [4] and all(group["status"] == "ok" for group in catalog["groups"])
        assert "订阅分组" not in json.dumps(catalog) and 3 not in [group["id"] for group in catalog["groups"]], "no subscription lineup is published"
        assert [model["name"] for model in catalog["groups"][0]["models"]] == ["fixture-other-model"]
        assert catalog['groups'][0]['models'][0]['price_source'] == 'catalog', 'catalog view should use the verified fixture price'
        assert catalog["groups"][0]["models"][0]["reasoning"] == {"supported": True, "efforts": ["low", "high"], "default": "high"}
        assert "fixture-model-key" not in json.dumps(catalog) and "fixture-other-model-key" not in json.dumps(catalog)
        assert "note" not in json.dumps(catalog), "why a listing is missing is administrator detail"
        # Group titles are the group's own name in the viewer's interface language, as in sub2api itself.
        english = request("/_helper/api/portal/catalog", headers={**headers, "X-Locale": "en"})
        assert [group["name"] for group in english["groups"]] == ["Second group"], "a user's names are localised by sub2api"
        assert "fixture-model-key" not in json.dumps(english)
        administrator = {"Authorization": "", "X-Portal-Session": request("/_helper/api/portal/session", "POST", {"token": "fixture-admin-jwt"})["session"], "X-Locale": "zh-CN"}
        localized = request("/_helper/api/portal/catalog", headers=administrator)["groups"]
        assert [group["name"] for group in localized] == ["第二分组（中文）"] and "i18n" not in json.dumps(localized), "an administrator's names come from the translation table"
        assert request("/_helper/api/portal/catalog", headers={**administrator, "X-Locale": "zh-CN,zh;q=0.9"})["groups"][0]["name"] == "第二分组", "only one plain language tag is honoured"
        request("/_helper/api/admin/modules", "PUT", {**saved, "catalog_prices": False, "visibility": {"ranking": "admin"}})
        assert '"price"' not in json.dumps(request("/_helper/api/portal/catalog", headers=headers)), "hidden reference prices leave the response"
        try:
            request("/_helper/api/portal/ranking", headers=headers)
            raise AssertionError("An admin-side page answered an ordinary user")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        request("/_helper/api/admin/modules", "PUT", saved)
        assert "private-user" not in json.dumps(ranking) and "private@example" not in json.dumps(ranking)
        opts = request("/_helper/api/portal/benchmark/options", headers=headers)
        assert opts["keys"][0]["id"] == 2
        result = request("/_helper/api/portal/benchmark", "POST", {"model": "fixture-model", "key_id": 2, "group_id": 3,
                         "api_format": "responses"}, headers=headers)
        assert result["score"] == 5
        first = result["results"][0]
        assert first["answer"] == "391" and first["scored"] is True
        assert first["media"][0]["src"].startswith("data:image/gif;base64,")
        gallery_job = {"name": "湖畔作品", "model": "fixture-model", "key_id": 1, "api_format": "chat"}
        first_config = request("/_helper/api/admin/gallery/configs", "POST", {**gallery_job, "group_id": 3})["group"]
        assert first_config["enabled"] is False and first_config["group_id"] == 3
        first_id = first_config["config_id"]
        gallery_run = request(f"/_helper/api/admin/gallery/configs/{first_id}/run", "POST", {})
        work_path = f"/_helper/api/portal/gallery/configs/{first_id}/works/{gallery_run['id']}"
        for _ in range(30):
            artwork = request(work_path, headers=headers)
            if artwork["status"] != "running":
                break
            time.sleep(.1)
        assert artwork["status"] == "success" and artwork["kind"] == "html" and "<svg" in artwork["content"] and "<script" not in artwork["content"]
        assert artwork["prompt"] == "请生成一个精美、有创意、可交互的独立 HTML 或 SVG 作品。只输出完整代码，不使用外部资源。" and "fixture-model-key" not in json.dumps(artwork)
        gallery = request(f"/_helper/api/portal/gallery/configs/{first_id}", headers=headers)
        assert gallery["stats"]["total"] == 1 and "key_id" not in gallery["group"]
        second_job = {**gallery_job, "name": "第二分组作品", "model": "fixture-other-model", "key_id": 9, "group_id": 4}
        second_id = request("/_helper/api/admin/gallery/configs", "POST", second_job)["group"]["config_id"]
        shared_prompt = "画廊验证：同一份提示词，用 SVG 画湖畔。"
        comparison_path = "/_helper/api/admin/gallery/comparison"
        comparison_job = {"config_ids": [first_id, second_id], "prompt": shared_prompt}
        try:
            request(comparison_path, "PUT", comparison_job)
            raise AssertionError("An untested configuration joined a comparison")
        except urllib.error.HTTPError as exc:
            with exc:
                assert exc.code == 409 and "测试生成" in json.load(exc)["detail"]

        # Qualify the exact settings via the same private preview API as the console;
        # both calls go to the local mock upstream, not a real model.
        test_path = "/_helper/api/admin/gallery/test"
        for gid, config_id, job, previous_total in ((3, first_id, gallery_job, 1), (4, second_id, second_job, 0)):
            selection = {field: job[field] for field in ("model", "key_id", "api_format")}
            trial = request(test_path, "POST", {**selection, "group_id": gid, "prompt": shared_prompt})
            assert trial["status"] == "running"
            for _ in range(50):
                preview = request(f"{test_path}/{trial['id']}")
                if preview["status"] != "running":
                    break
                time.sleep(.1)
            assert preview["status"] == "success" and preview["qualified"] is True, preview["status"]
            assert preview["kind"] == "html" and "<svg" in preview["content"] and "<script" not in preview["content"]
            assert preview["prompt"] == shared_prompt and "fixture-model-key" not in json.dumps(preview)
            assert request(f"/_helper/api/portal/gallery/configs/{config_id}", headers=headers)["stats"]["total"] == previous_total

        comparison = request(comparison_path, "PUT", comparison_job)
        assert comparison["config"]["enabled"] is False
        round_id = request("/_helper/api/admin/gallery/comparison/run", "POST", {})["round"]["id"]
        for _ in range(50):
            result = request("/_helper/api/portal/gallery/comparison", headers=headers)["round"]
            if result["status"] != "running":
                break
            time.sleep(.1)
        assert result["id"] == round_id and result["status"] == "success"
        assert {item["model"] for item in result["items"]} == {"fixture-model", "fixture-other-model"}
        for item in result["items"]:
            detail = request(f"/_helper/api/portal/gallery/configs/{item['config_id']}/works/{item['work']['id']}", headers=headers)
            assert detail["prompt"] == shared_prompt and detail["round_id"] == round_id
        # User can access the subscription group (3) for catalog/benchmark, but not for price comparisons.
        pricing = request('/_helper/api/portal/models?group_id=4', headers=headers)
        assert [(g['id'], g['name']) for g in pricing['groups']] == [(4, '第二分组')]
        assert 'private-key-label-not-a-group' not in json.dumps(pricing)
        row, = pricing['models']
        assert row['requests'] == 10 and row['comparison']['status'] == 'ok'
        assert row['calculation']['reference_model'] == 'fixture-model' and row['calculation']['paid'] == '0.01'
        assert [p['subtotal_usd'] for p in row['calculation']['parts']] == ['0.0001', '0.00004', '0', '0']
        assert pricing['comparison']['break_even_credits_per_usd'] == '72'
        for page in ('/_helper/features/pricing', '/_helper/setup'):
            html = request(page)
            assert b'/_helper/static/price-detail.js' in html and b'/_helper/static/price-detail.css' in html
        try:
            request('/_helper/api/portal/models?group_id=3', headers=headers)
            raise AssertionError('Subscription group was accepted for pricing')
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        # The near-expiry multiplier type was retired: creating one must fail.
        try:
            request("/_helper/api/admin/automations", "POST", {"name": "到期倍率测试", "type": "subscription_multiplier",
                        "enabled": True, "group_id": 3, "expires_within_days": 2,
                        "remaining_fraction_gt": .5, "multiplier": .5, "quota_period": "month"})
            raise AssertionError("The retired multiplier rule type was accepted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 422

        def raw_get(path):
            code = "import json,urllib.request; r=urllib.request.Request('http://upstream:8000' + " + repr(path) + ",headers={'x-api-key':'fixture-admin-key'}); print(urllib.request.urlopen(r).read().decode())"
            return json.loads(docker("exec", app, "python", "-c", code))["data"]

        rewards = {"name": "月度奖励测试", "type": "monthly_rewards", "enabled": True, "mode": "approval",
                   "rewards": [{"rank": 1, "amount": 30}, {"rank": 2, "amount": 20}, {"rank": 3, "amount": 10}]}
        reward_rule = request("/_helper/api/admin/automations", "POST", rewards)
        plan = request(f"/_helper/api/admin/automations/{reward_rule['id']}/preview", "POST")
        assert [item["user_id"] for item in plan["actions"]] == [1, 2, 4]
        assert raw_get("/api/v1/admin/users/2")["balance"] == 0, "Preview changed a balance"
        result = request(f"/_helper/api/admin/automations/{reward_rule['id']}/run", "POST")
        assert result["executed"] == 3 and not result["errors"]
        assert all(item["status"] == "unclaimed" for item in result["actions"])
        assert all(raw_get(f"/api/v1/admin/users/{uid}")["balance"] == 0 for uid in (1, 2, 4, 5))
        pending, = request("/_helper/api/portal/ranking", headers=headers)["my_claims"]
        assert pending["award_id"] == "rank-2" and pending["amount"] == "20.00"
        claim = {"month": result["month"], "award_id": pending["award_id"]}
        claim_path = "/_helper/api/portal/ranking/claim"
        assert request(claim_path, "POST", claim, headers=headers)["ok"]
        try:
            request(claim_path, "POST", claim, headers=headers)
            raise AssertionError("A reward was claimed twice")
        except urllib.error.HTTPError as exc:
            assert exc.code == 409
        assert raw_get("/api/v1/admin/users/2")["balance"] == 20
        assert all(raw_get(f"/api/v1/admin/users/{uid}")["balance"] == 0 for uid in (1, 4, 5))
        assert request(f"/_helper/api/admin/automations/{reward_rule['id']}/run", "POST")["executed"] == 0
        request(f"/_helper/api/admin/automations/{reward_rule['id']}", "DELETE")
        cloned = request("/_helper/api/admin/automations", "POST", rewards)
        assert request(f"/_helper/api/admin/automations/{cloned['id']}/run", "POST")["executed"] == 0
        assert "fixture-user-jwt" not in docker("logs", app), "JWT leaked to access log"
        docker("stop", app)
        docker("run", "-d", "--name", native, "--network", network, "-p", "127.0.0.1::8080",
               "-e", "NO_PROXY=" + os.environ.get("NO_PROXY", "") + ",upstream",
               "-e", "no_proxy=" + os.environ.get("no_proxy", os.environ.get("NO_PROXY", "")) + ",upstream",
               "-e", "SUB2API_URL=http://upstream:8000", "-e", "SUB2API_ADMIN_KEY=fixture-admin-key",
               "-e", "HELPER_NATIVE_UI=true",
               "-e", "SUB2API_PUBLIC_URL=https://sub2api.example.invalid", image)
        port = json.loads(docker("inspect", native))[0]["NetworkSettings"]["Ports"]["8080/tcp"][0]["HostPort"]
        base = "http://127.0.0.1:" + port
        token = "fixture-admin-jwt"
        ready()
        page = request("/", headers={"Accept": "text/html"})
        assert b"Original upstream page" in page and b"/_helper/native.js" in page
        native_document = urllib.request.Request(base, headers={"Accept": "text/html"})
        assert urllib.request.urlopen(native_document).headers["Content-Security-Policy"] == "default-src 'self'; script-src 'self'; style-src 'self'"
        script = request("/_helper/native.js")
        assert b"__sub2apiHelperNative" in script and b"helperKeyGuideUI" in script, "Native script is missing its guide UI"
        assert request("/_helper/api/accounts/1/schedule")["managed"] is False
        payload = {"mode": "window", "start": (now + timedelta(hours=2)).strftime("%H:%M"),
                   "end": (now + timedelta(hours=3)).strftime("%H:%M"), "timezone": "UTC", "weekdays": list(range(7))}
        saved = request("/_helper/api/accounts/1/schedule", "PUT", payload)
        assert saved["managed"] is True and saved["schedulable"] is False
        saved = request("/_helper/api/accounts/1/schedule", "PUT", {"mode": "all_day"})
        assert saved["managed"] is False and saved["schedulable"] is True
        try:
            request("/_helper/api/status", headers={"Authorization": "Bearer fixture-user-jwt"})
            raise AssertionError("Ordinary user accessed native admin actions")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        opaque = request("/_helper/api/session", "POST", {})["session"]
        assert request("/_helper/api/admin/status", headers={"Authorization": "Bearer " + opaque})["version"] == expected_version
        assert "fixture-admin-jwt" not in docker("logs", native), "Native JWT leaked to access log"
        print("Container smoke passed: auth, restart schedule, menu sync, private stats, model keys, chat/responses, monthly top3 awards and duplicate prevention across rule recreation.")
    except Exception:
        for name in (app, mock, native):
            logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
            if logs.returncode == 0:
                print(name, logs.stdout, logs.stderr)
        raise
    finally:
        for container in (app, mock, native):
            subprocess.run(["docker", "rm", "-fv", container], capture_output=True)
        subprocess.run(["docker", "network", "rm", network], capture_output=True)


if __name__ == "__main__":
    main()
