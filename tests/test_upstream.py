import asyncio
import json
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfoNotFoundError

import httpx

from helper.upstream import Upstream, UpstreamError, UserKeyNotFound, canonical_locale, localized_group_name, safe_locale


def success(data):
    return httpx.Response(200, json={"code": 0, "message": "success", "data": data})


class UpstreamTests(unittest.IsolatedAsyncioTestCase):
    async def use_adapter(self, handler, **client_options):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), **client_options)
        self.addAsyncCleanup(client.aclose)
        return Upstream(SimpleNamespace(upstream_url="https://upstream.test", admin_key="admin-secret", timezone="Asia/Shanghai"), client)

    async def test_all_pages_are_loaded_even_when_upstream_clamps_page_size(self):
        pages = []

        def handler(request):
            page = int(request.url.params["page"])
            pages.append(page)
            self.assertEqual(request.headers["x-api-key"], "admin-secret")
            self.assertEqual(request.url.params["lite"], "true")
            return success({"items": [{"id": page}], "total": 3, "page": page, "page_size": 1, "pages": 3})

        adapter = await self.use_adapter(handler)
        self.assertEqual([item["id"] for item in await adapter.list_accounts()], [1, 2, 3])
        self.assertEqual(pages, [1, 2, 3])

    async def test_model_picker_reads_only_the_selected_account_request_ids(self):
        def handler(request):
            self.assertEqual((request.method, request.url.path), ('GET', '/api/v1/admin/accounts/23/models'))
            self.assertEqual(request.headers['x-api-key'], adapter.admin_key)
            self.assertNotIn('authorization', request.headers)
            return success(rows)

        adapter = await self.use_adapter(handler)
        rows = [{'id': 'model-a', 'display_name': 'Model A', 'metadata': 'private'}, {'id': 'model-a'}, {'id': 'b'}]
        self.assertEqual(await adapter.account_model_ids(23), ['model-a', 'b'])
        for rows in (None, {'items': []}, [{'display_name': 'not an id'}], [{'id': 42}]):
            with self.assertRaises(UpstreamError):
                await adapter.account_model_ids(23)

    async def test_empty_list(self):
        adapter = await self.use_adapter(lambda request: success({"items": [], "total": 0}))
        self.assertEqual(await adapter.list_users(), [])

    async def test_pagination_repetition_is_failure_instead_of_silent_truncation(self):
        adapter = await self.use_adapter(lambda request: success({"items": [{"id": 1}], "total": 2}))
        with self.assertRaisesRegex(UpstreamError, "重复"):
            await adapter.list_users()

    async def test_pagination_early_empty_is_failure(self):
        adapter = await self.use_adapter(lambda request: success({"items": [], "total": 2}))
        with self.assertRaisesRegex(UpstreamError, "提前结束"):
            await adapter.list_users()

    async def test_changed_total_is_failure(self):
        adapter = await self.use_adapter(lambda request: success({"items": [{"id": int(request.url.params["page"])}], "total": int(request.url.params["page"]) + 1}))
        with self.assertRaisesRegex(UpstreamError, "读取期间发生变化"):
            await adapter.list_users()

    async def test_invalid_pagination_rejected(self):
        for payload in ({"items": [], "total": "2"}, {"items": [], "total": -1}, {"items": None, "total": 0}):
            adapter = await self.use_adapter(lambda request: success(payload))
            with self.assertRaises(UpstreamError):
                await adapter.list_accounts()

    async def test_guide_shortcuts_require_confirmed_standard_mode_of_this_member(self):
        data = {'id': 7, 'run_mode': 'standard'}

        def handler(request):
            self.assertEqual(request.url.path, '/api/v1/auth/me')
            self.assertEqual(request.headers['authorization'], 'Bearer member')
            self.assertNotIn('x-api-key', request.headers)
            return success(data)

        adapter = await self.use_adapter(handler, headers={'x-api-key': 'fixture-management-key'})
        self.assertTrue(await adapter.standard_user_mode('member', 7))
        for data in ({'id': 8, 'run_mode': 'standard'}, {'id': 7}, {'id': 7, 'run_mode': 'simple'}, None):
            self.assertFalse(await adapter.standard_user_mode('member', 7))

    async def test_user_profile_removes_default_admin_headers_and_cookies(self):
        def handler(request):
            self.assertEqual(request.url.path, "/api/v1/user/profile")
            self.assertEqual(request.headers["authorization"], "Bearer user-jwt")
            self.assertNotIn("x-api-key", request.headers)
            self.assertNotIn("x-goog-api-key", request.headers)
            self.assertNotIn("cookie", request.headers)
            return success({"id": 7, "role": "user"})

        adapter = await self.use_adapter(handler, headers={"x-api-key": "default-admin-secret", "Authorization": "Bearer default-jwt", "x-goog-api-key": "default-google-secret"}, cookies={"session": "admin-cookie"})
        self.assertEqual((await adapter.profile("user-jwt"))["id"], 7)

    async def test_gateway_uses_ordinary_key_without_admin_header(self):
        def handler(request):
            self.assertNotIn("x-api-key", request.headers)
            self.assertEqual(request.headers["authorization"], "Bearer ordinary-api-key")
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(json.loads(request.content)["model"], "model-1")
            return httpx.Response(200, json={"choices": [{"message": {"content": "42"}}]})

        adapter = await self.use_adapter(handler)
        self.assertIn("choices", await adapter.benchmark_completion("ordinary-api-key", "model-1", "question"))

    async def test_price_comparison_filters_by_recorded_billing_type_before_grouping_models(self):
        requests = []
        adapter = await self.use_adapter(lambda req: requests.append(req) or success({"models": []}))
        for token in (None, "user-jwt"):
            await adapter.models("2026-11-01", "2026-11-17", token=token, group_id=3, balance_only=True)
        await adapter.models("2026-11-01", "2026-11-17")
        self.assertEqual([r.url.params.get("billing_type") for r in requests], ["0", "0", None])
        self.assertEqual([r.url.params.get("group_id") for r in requests], ["3", "3", None])
        self.assertNotIn("x-api-key", requests[1].headers)
        self.assertEqual(requests[0].url.path, "/api/v1/admin/dashboard/models")
        self.assertNotIn("authorization", requests[0].headers)
        self.assertIn("x-api-key", requests[0].headers)
        self.assertEqual(requests[0].url.params.get("model_source", "requested"), "requested")
        for invalid in (None, 0, 2**63):
            with self.assertRaises(ValueError):
                await adapter.models("2026-11-01", "2026-11-17", group_id=invalid, balance_only=True)
        self.assertEqual(len(requests), 3)

    async def test_key_groups_are_bindings_not_key_ids_names_or_status(self):
        rows = [{'id': 90 + i, 'user_id': 7, 'name': 'private Key label', 'key': 'fixture-only',
                 'group_id': gid, 'status': 'inactive'} for i, gid in enumerate((8, 8, None, 15))]
        pages = []
        def handler(request):
            self.assertEqual(request.url.path, '/api/v1/keys')
            self.assertEqual(request.headers['authorization'], 'Bearer user-jwt')
            self.assertNotIn('x-api-key', request.headers)
            page = int(request.url.params['page']); pages.append(page)
            return success({'items': rows[(page-1)*2:page*2], 'page': page, 'total': len(rows)})
        adapter = await self.use_adapter(handler)
        self.assertEqual(await adapter.user_key_group_ids('user-jwt', 7), {8, 15})
        self.assertEqual(pages, [1, 2])
        rows[0]['user_id'] = 8
        with self.assertRaises(UpstreamError):
            await adapter.user_key_group_ids('user-jwt', 7)

    async def test_only_reason_coded_personal_detail_404_is_missing_key_evidence(self):
        adapter = await self.use_adapter(lambda _: httpx.Response(404, json=body))
        valid = {'code': 404, 'reason': 'API_KEY_NOT_FOUND', 'message': 'do-not-echo'}
        for body, path, method, missing in [
            (valid, '/api/v1/keys/5', 'GET', True), (valid, '/api/v1/keys/5', 'PUT', False),
            (valid, '/api/v1/keys', 'GET', False), ({'code': 404}, '/api/v1/keys/5', 'GET', False),
            (valid | {'reason': 'NOT_FOUND'}, '/api/v1/keys/5', 'GET', False),
            (valid | {'code': 0}, '/api/v1/keys/5', 'GET', False),
        ]:
            with self.assertRaises(UpstreamError) as error:
                await adapter.request(method, path, token='ordinary')
            self.assertEqual(isinstance(error.exception, UserKeyNotFound), missing)
            self.assertEqual(error.exception.status, 404)
            self.assertNotIn('do-not-echo', str(error.exception))

    async def test_user_key_group_reads_the_key_detail_with_the_callers_jwt_only(self):
        detail = {"id": 51, "user_id": 7, "key": "ordinary-key-secret", "name": "private Key label", "group_id": 3,
                  "status": "active", "ip_whitelist": ["10.0.0.1"], "quota_used": 1.5,
                  "group": {"id": 3, "name": "G", "status": "active", "rate_multiplier": 0.5}}
        paths = []
        def handler(request):
            self.assertEqual(request.method, "GET")
            paths.append(request.url.path)
            self.assertEqual(request.headers["authorization"], "Bearer user-jwt")
            self.assertNotIn("x-api-key", request.headers)
            return success(detail)

        adapter = await self.use_adapter(handler, headers={"x-api-key": "admin-secret"})
        self.assertEqual(await adapter.user_key_group("user-jwt", 51, 7), 3)
        self.assertEqual(paths, ["/api/v1/keys/51"])  # one detail read, never a list or an admin API
        # Upstream's DTO sends group_id as an explicit null for an unbound key and omits a
        # missing group object: both are complete answers.
        for complete in ({"id": 51, "user_id": 7, "group_id": None}, {"id": 51, "user_id": 7, "group_id": 3}):
            adapter = await self.use_adapter(lambda request: success(complete))
            group_id = await adapter.user_key_group("user-jwt", 51, 7)
            self.assertEqual(group_id, complete["group_id"])

    async def test_user_key_group_is_nobody_elses_and_stops_at_an_unreadable_detail(self):
        adapter = await self.use_adapter(lambda request: httpx.Response(404, json={"code": 404, "message": "API key not found"}))
        with self.assertRaises(UpstreamError) as caught:
            await adapter.user_key_group("user-jwt", 51, 7)
        self.assertEqual(caught.exception.status, 404)
        adapter = await self.use_adapter(lambda request: success({"id": 51, "user_id": 8, "group_id": 3}))
        # Upstream checks ownership itself; a response that names somebody else is not found either.
        with self.assertRaises(UpstreamError) as caught:
            await adapter.user_key_group("user-jwt", 51, 7)
        self.assertEqual(caught.exception.status, 404)
        own = {"id": 51, "user_id": 7, "group_id": 3}
        for unreadable in (None, [], {"id": 50, "user_id": 7, "group_id": 3}, {"id": True, "user_id": 7, "group_id": 3},
                          {"id": 51, "user_id": 7}, {"id": 51, "user_id": "7", "group_id": 3}, {**own, "user_id": True},
                          {**own, "group_id": "3"}, {**own, "group_id": True}, {**own, "group_id": 0},
                          {**own, "group": {"id": 4}}, {**own, "group": {"id": True}}, {**own, "group": "3"},
                          {"id": 51, "user_id": 7, "group_id": None, "group": {"id": 3}}):
            with self.subTest(payload=unreadable):
                adapter = await self.use_adapter(lambda request: success(unreadable))
                with self.assertRaises(UpstreamError) as caught:
                    await adapter.user_key_group("user-jwt", 51, 7)
                self.assertEqual(caught.exception.status, 502)
        for key_id, owner_id in ((0, 7), (51, 0), ("51", 7), (True, 7), (51, None)):
            with self.subTest(key_id=key_id, owner_id=owner_id), self.assertRaises(ValueError):
                await adapter.user_key_group("user-jwt", key_id, owner_id)

    async def test_user_models_use_user_endpoint_and_timezone(self):
        def handler(request):
            self.assertEqual(request.url.path, "/api/v1/usage/dashboard/models")
            self.assertEqual(request.url.params["start_date"], "2026-11-01")
            self.assertEqual(request.url.params["end_date"], "2026-11-17")
            self.assertEqual(request.url.params["timezone"], "Asia/Shanghai")
            self.assertNotIn("x-api-key", request.headers)
            return success({"models": []})

        adapter = await self.use_adapter(handler)
        self.assertEqual(await adapter.models("2026-11-01", "2026-11-17", token="jwt"), {"models": []})

    async def test_mutations_use_exact_paths_and_narrow_payloads(self):
        requests = []

        def handler(request):
            requests.append((request.method, request.url.path, json.loads(request.content)))
            return success({})

        adapter = await self.use_adapter(handler)
        await adapter.set_schedulable(3, False)
        await adapter.set_user_status(4, "disabled")
        await adapter.update_menus([{"id": "helper-ranking"}])
        self.assertEqual(requests, [
            ("POST", "/api/v1/admin/accounts/3/schedulable", {"schedulable": False}),
            ("PUT", "/api/v1/admin/users/4", {"status": "disabled"}),
            ("PUT", "/api/v1/admin/settings", {"custom_menu_items": [{"id": "helper-ranking"}]}),
        ])

    async def test_group_operations_only_write_the_requested_fields(self):
        requests = []

        def handler(request):
            self.assertEqual(request.headers['x-api-key'], 'admin-secret')
            self.assertNotIn('authorization', request.headers)
            self.assertEqual((request.method, request.url.path), ('PUT', '/api/v1/admin/groups/42'))
            requests.append(json.loads(request.content))
            return success({'id': 42})

        adapter = await self.use_adapter(handler)
        cards = [{'models': ['sample'], 'input_price': 1.5e-7, 'cache_read_price': 0, 'output_price': None}]
        await adapter.set_group_rate(42, '1.0123')
        await adapter.set_group_pricing(42, cards)
        await adapter.set_group_pricing(42, cards, '')
        await adapter.set_group_pricing(42, None, '同步说明')
        with self.assertRaises(ValueError):
            await adapter.set_group_pricing(42, [])
        self.assertEqual(requests, [{'rate_multiplier': 1.0123}, {'model_pricing': cards},
                                    {'model_pricing': cards, 'description': ''}, {'description': '同步说明'}])

    async def test_users_usage_server_timezone_is_public_and_never_guessed(self):
        def handler(request):
            self.assertEqual((request.method, request.url.path), ("GET", "/api/v1/settings/public"))
            self.assertTrue({"x-api-key", "authorization", "cookie"}.isdisjoint(request.headers))
            return success(data)

        adapter = await self.use_adapter(handler, headers={"x-api-key": "fake", "authorization": "Bearer fake"},
                                         cookies={"session": "test"})
        data = {"server_timezone": "America/New_York", "timezone": "Asia/Shanghai"}
        self.assertEqual(await adapter.server_timezone(), "America/New_York")
        for data in [None, {}, {"timezone": "Asia/Shanghai"}, {"server_timezone": True}, {"server_timezone": ""},
                     {"server_timezone": "untrusted/zone"}, {"server_timezone": "../untrusted"}]:
            with self.assertRaises(UpstreamError) as caught:
                await adapter.server_timezone()
            self.assertNotIn("untrusted", str(caught.exception))

    async def test_users_today_usage_reads_all_batches_with_only_admin_auth(self):
        seen, active, peak = [], 0, 0

        async def handler(request):
            nonlocal active, peak
            self.assertEqual((request.method, request.url.path), ("POST", "/api/v1/admin/dashboard/users-usage"))
            self.assertEqual(request.headers["x-api-key"], "admin-secret")
            self.assertTrue({"authorization", "cookie"}.isdisjoint(request.headers))
            self.assertFalse(request.url.query)
            body = json.loads(request.content)
            self.assertEqual(set(body), {"user_ids"})
            ids = body["user_ids"]
            self.assertTrue(0 < len(ids) <= 100)
            seen.extend(ids)
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            # Neither a platform subtotal nor the 30-day column is today's total.
            return success({"stats": {str(uid): {"user_id": uid, "today_actual_cost": 253.466 if uid == 201 else 0,
                                                  "total_actual_cost": 2899.31, "by_platform": [{"today_actual_cost": 100}]}
                                      for uid in reversed(ids)}})

        adapter = await self.use_adapter(handler, headers={"authorization": "Bearer fake"}, cookies={"session": "test"})
        self.assertEqual(await adapter.users_today_usage([]), {})
        for ids in ([0], [-1], [True], [1, 1], [2**63], ["1"]):
            with self.assertRaises(ValueError):
                await adapter.users_today_usage(ids)
        self.assertEqual(seen, [])
        ids = list(range(1, 502))
        totals = await adapter.users_today_usage(ids)
        self.assertCountEqual(seen, ids)
        self.assertEqual(peak, 4)
        self.assertEqual(totals, dict.fromkeys(ids, Decimal(0)) | {201: Decimal('253.466')})
        precise = await self.use_adapter(lambda req: httpx.Response(200, text=
            '{"code":0,"data":{"stats":{"1":{"user_id":1,"today_actual_cost":178.2800000000000001}}}}'))
        self.assertEqual((await precise.users_today_usage([1]))[1], Decimal('178.2800000000000001'))

    async def test_users_today_usage_large_directory_leaves_room_in_default_post_budget(self):
        batches = []

        def handler(request):
            ids = json.loads(request.content)['user_ids']
            batches.append(ids)
            return success({'stats': {str(uid): {'user_id': uid, 'today_actual_cost': 1} for uid in ids}})

        adapter = await self.use_adapter(handler)
        ids = list(range(1, 6002))
        self.assertEqual(await adapter.users_today_usage(ids), dict.fromkeys(ids, Decimal(1)))
        self.assertEqual([uid for batch in batches for uid in batch], ids)
        self.assertLessEqual(len(batches) * 3, 60, 'preview, execution and one automatic scan')

    async def test_users_today_usage_rejects_missing_aliased_or_invalid_stats(self):
        row = {"user_id": 1, "today_actual_cost": 1.5}
        adapter = await self.use_adapter(lambda req: success({"stats": stats}))
        for stats in (None, {}, [], {"2": row}, {"1": row, "2": row}, {"1": None}, {"1": {"user_id": 1}},
                      {"1": row | {"user_id": 2}}, {"1": row | {"user_id": True}},
                      *({"1": row | {"today_actual_cost": v}} for v in (-1, False, "1.5", None, "private"))):
            with self.subTest(stats=stats), self.assertRaises(UpstreamError) as caught:
                await adapter.users_today_usage([1])
            self.assertNotIn("private", str(caught.exception))
        for value in ('NaN', 'Infinity', '1e999', '1e-9999999'):
            invalid = await self.use_adapter(lambda req: httpx.Response(200, text=
                '{"code":0,"data":{"stats":{"1":{"user_id":1,"today_actual_cost":' + value + '}}}}'))
            with self.assertRaises(UpstreamError):
                await invalid.users_today_usage([1])

    async def test_users_today_usage_failed_batch_drains_pending_reads_and_stops(self):
        completed = []

        async def handler(request):
            ids = json.loads(request.content)["user_ids"]
            if ids[0] == 101:
                return httpx.Response(403)
            await asyncio.sleep(0.01)
            completed.append(ids[0])
            return success({"stats": {str(uid): {"user_id": uid, "today_actual_cost": 0} for uid in ids}})

        adapter = await self.use_adapter(handler)
        with self.assertRaises(UpstreamError):
            await adapter.users_today_usage(list(range(1, 502)))
        self.assertCountEqual(completed, [1, 201, 301])

    async def test_user_breakdown_requests_cost_order_at_the_cap_and_projects_whitelisted_fields(self):
        seen = []

        def handler(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.path, "/api/v1/admin/dashboard/user-breakdown")
            self.assertEqual(request.headers["x-api-key"], "admin-secret")
            seen.append(dict(request.url.params))
            return success({"users": [
                {"user_id": 7, "email": "alice@example.test", "requests": 10, "input_tokens": 100, "output_tokens": 20, "cache_tokens": 30,
                 "total_tokens": 120, "cost": 99.0, "actual_cost": 1.5, "account_cost": 40.0, "future_field": "never expose"},
                {"user_id": 8, "email": None, "requests": 0, "input_tokens": 0, "output_tokens": 0, "cache_tokens": 0, "total_tokens": 0,
                 "cost": 0, "actual_cost": 0, "account_cost": 0},
            ], "start_date": "2026-11-01", "end_date": "2026-11-26"})

        adapter = await self.use_adapter(handler)
        rows = await adapter.user_breakdown("2026-11-01", "2026-11-26", timezone="Asia/Tokyo")
        self.assertEqual(seen, [{"start_date": "2026-11-01", "end_date": "2026-11-26", "timezone": "Asia/Tokyo", "sort_by": "actual_cost", "limit": "200"}])
        self.assertEqual(rows, [
            {"user_id": 7, "email": "alice@example.test", "requests": 10, "input_tokens": 100, "output_tokens": 20, "cache_tokens": 30,
             "total_tokens": 120, "actual_cost": 1.5},
            {"user_id": 8, "email": "", "requests": 0, "input_tokens": 0, "output_tokens": 0, "cache_tokens": 0, "total_tokens": 0, "actual_cost": 0.0},
        ])
        # Exact key set and order: cost, account_cost and unknown fields never leave the adapter.
        self.assertEqual([list(row) for row in rows], [["user_id", "email", "requests", "input_tokens", "output_tokens", "cache_tokens", "total_tokens", "actual_cost"]] * 2)
        self.assertNotIn("never expose", json.dumps(rows))
        self.assertNotIn("99.0", json.dumps(rows))
        await adapter.user_breakdown("2026-11-01", "2026-11-26")
        self.assertEqual(seen[-1]["timezone"], "Asia/Shanghai")

    async def test_user_breakdown_only_accepts_known_sort_fields(self):
        calls = []

        def handler(request):
            calls.append(dict(request.url.params))
            return success({"users": []})

        adapter = await self.use_adapter(handler)
        await adapter.user_breakdown("2026-11-01", "2026-11-26", "UTC", sort_by="total_tokens")
        for invalid in ("cost", "tokens", "", None, []):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                await adapter.user_breakdown("2026-11-01", "2026-11-26", sort_by=invalid)
        self.assertEqual(calls, [{"start_date": "2026-11-01", "end_date": "2026-11-26", "timezone": "UTC",
                                  "sort_by": "total_tokens", "limit": "200"}])

    async def test_user_breakdown_accepts_an_empty_list_and_non_string_email_as_blank(self):
        adapter = await self.use_adapter(lambda request: success({"users": [{"user_id": 7, "email": 5, "requests": 0, "input_tokens": 0,
                                                                            "output_tokens": 0, "cache_tokens": 0, "total_tokens": 0, "actual_cost": 3}]}))
        self.assertEqual(await adapter.user_breakdown("2026-11-01", "2026-11-26"),
                         [{"user_id": 7, "email": "", "requests": 0, "input_tokens": 0, "output_tokens": 0, "cache_tokens": 0, "total_tokens": 0, "actual_cost": 3.0}])
        adapter = await self.use_adapter(lambda request: success({"users": []}))
        self.assertEqual(await adapter.user_breakdown("2026-11-01", "2026-11-26"), [])

    async def test_user_breakdown_keeps_the_userless_row_upstream_reports_as_zero(self):
        # COALESCE(ul.user_id, 0) in upstream's query: usage without a user must not fail the whole list.
        adapter = await self.use_adapter(lambda request: success({"users": [
            {"user_id": 0, "email": "", "requests": 3, "input_tokens": 30, "output_tokens": 4, "cache_tokens": 5, "total_tokens": 39,
             "cost": 9, "actual_cost": 5.0, "account_cost": 1},
            {"user_id": 7, "email": "alice@example.test", "requests": 1, "input_tokens": 10, "output_tokens": 2, "cache_tokens": 0, "total_tokens": 12,
             "cost": 1, "actual_cost": 1.5, "account_cost": 1},
        ]}))
        self.assertEqual(await adapter.user_breakdown("2026-11-01", "2026-11-26"), [
            {"user_id": 0, "email": "", "requests": 3, "input_tokens": 30, "output_tokens": 4, "cache_tokens": 5, "total_tokens": 39, "actual_cost": 5.0},
            {"user_id": 7, "email": "alice@example.test", "requests": 1, "input_tokens": 10, "output_tokens": 2, "cache_tokens": 0, "total_tokens": 12, "actual_cost": 1.5},
        ])

    async def test_user_breakdown_rejects_malformed_payloads_without_echoing_them(self):
        marker = "private-marker-7f3a@example.test"

        def item(**changes):
            return {"user_id": 7, "email": marker, "requests": 1, "input_tokens": 2, "output_tokens": 3, "cache_tokens": 4, "total_tokens": 5,
                    "cost": 1.0, "actual_cost": 0.5, "account_cost": 0.2, "note": marker} | changes

        def without(key):
            row = item()
            row.pop(key)
            return row

        # An empty dict or string is not an empty list: it must fail instead of showing an empty ranking.
        payloads = [[], None, {}, {"users": None}, {"users": {}}, {"users": ""}, {"users": {"user_id": 7}}]
        payloads += [{"users": [row]} for row in [
            marker, 7, None, {"requests": 1}, without("user_id"), without("requests"), without("actual_cost"),
            item(user_id=True), item(user_id=-7), item(user_id="7"), item(user_id=7.0),
            item(requests=True), item(input_tokens=-1), item(output_tokens=1.0), item(cache_tokens="4"), item(total_tokens=None),
            item(actual_cost=True), item(actual_cost=None), item(actual_cost=-0.5), item(actual_cost="0.5"), item(actual_cost=marker),
            item(actual_cost=10 ** 400), item(actual_cost=-(10 ** 400)),
        ]]
        for payload in payloads:
            with self.subTest(payload=payload):
                adapter = await self.use_adapter(lambda request: success(payload))
                with self.assertRaises(UpstreamError) as caught:
                    await adapter.user_breakdown("2026-11-01", "2026-11-26")
                self.assertEqual(caught.exception.status, 502)
                self.assertNotIn(marker, caught.exception.detail)
                self.assertNotIn(marker, str(caught.exception))
        # NaN and infinities are valid JSON for Python's decoder but are never a cost.
        for value in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(value=value):
                text = '{"code": 0, "data": {"users": [{"user_id": 7, "requests": 1, "input_tokens": 2, "output_tokens": 3, "cache_tokens": 4, "total_tokens": 5, "actual_cost": %s}]}}' % value
                adapter = await self.use_adapter(lambda request: httpx.Response(200, text=text, headers={"Content-Type": "application/json"}))
                with self.assertRaises(UpstreamError) as caught:
                    await adapter.user_breakdown("2026-11-01", "2026-11-26")
                self.assertNotIn(value, caught.exception.detail)

    async def test_user_breakdown_validates_dates_and_zone_before_any_request(self):
        adapter = await self.use_adapter(lambda request: self.fail("must not request"))
        with self.assertRaisesRegex(ValueError, "开始日期不得晚于结束日期"):
            await adapter.user_breakdown("2026-11-02", "2026-11-01")
        with self.assertRaises(ZoneInfoNotFoundError):
            await adapter.user_breakdown("2026-11-01", "2026-11-02", timezone="Mars/Olympus_Mons")

    async def test_finite_number_rejects_values_a_float_cannot_hold(self):
        # isfinite() raises OverflowError for such integers; every caller needs a plain refusal instead.
        self.assertTrue(Upstream._finite_number(10 ** 300))
        self.assertTrue(Upstream._finite_number(7))
        for value in (10 ** 400, -(10 ** 400), float("inf"), float("-inf"), float("nan"), Decimal("1e400"), True, "1", None):
            with self.subTest(value=type(value).__name__):
                self.assertFalse(Upstream._finite_number(value))

    async def test_monthly_spending_refuses_a_cost_too_large_for_a_float(self):
        def handler(request):
            if request.url.path.endswith("/users"):
                return success({"total": 1, "items": [{"id": 1, "role": "user", "status": "active"}]})
            if request.url.path.endswith("/users-trend"):
                return success({"start_date": "2026-10-01", "end_date": "2026-10-31", "granularity": "month",
                                "trend": [{"user_id": 1, "date": "2026-10", "requests": 5, "tokens": 9, "actual_cost": 1}]})
            return success({"total_actual_cost": 10 ** 400, "total_requests": 5, "total_tokens": 9})

        adapter = await self.use_adapter(handler)
        with self.assertRaisesRegex(UpstreamError, "有效金额"):
            await adapter.monthly_spending("2026-10-01", "2026-10-31", "Asia/Shanghai")

    async def test_upstream_error_body_never_exposes_secrets(self):
        adapter = await self.use_adapter(lambda request: httpx.Response(403, json={"message": "credential admin-secret leaked"}))
        with self.assertRaises(UpstreamError) as caught:
            await adapter.settings()
        self.assertEqual(caught.exception.status, 403)
        self.assertNotIn("admin-secret", caught.exception.detail)

    @patch('helper.upstream._next_admin_429_log', 0)
    async def test_admin_429_logs_only_fixed_categories_and_actual_admin_sends(self):
        calls = []

        def handler(request):
            calls.append(request.url.path)
            if request.url.path == '/api/v1/admin/accounts':
                page = int(request.url.params['page'])
                return success({'items': [{'id': page}], 'total': 2})
            if request.url.path.endswith('/private-path') or 'x-api-key' not in request.headers:
                return httpx.Response(429, headers={'Retry-After': 'private-header'}, text='private-body')
            if request.url.path.endswith('/usage'):
                raise httpx.ConnectError('private-error', request=request)
            return success({})

        adapter = await self.use_adapter(handler)
        with self.assertLogs('helper.upstream', 'WARNING') as logs:
            with self.assertRaises(ValueError):
                await adapter.request('GET', '/api/v1/admin/settings', token='private-jwt')
            with self.assertRaises(UpstreamError):
                await adapter.profile('private-jwt')
            with self.assertRaises(UpstreamError):
                await adapter.request('GET', '/api/v1/settings/public')
            await adapter.settings()
            await adapter.list_accounts()
            for path in ('groups/123/api-keys', 'users/456/api-keys', 'api-keys/789', 'dashboard/users-usage'):
                await adapter.request('GET', '/api/v1/admin/' + path)
            with self.assertRaises(UpstreamError):
                await adapter.request('GET', '/api/v1/admin/usage')
            with self.assertRaises(UpstreamError) as caught:
                await adapter.request('POST', '/api/v1/admin/private-path', params={'user': 'private-query'},
                                      json={'note': 'private-note'})
        self.assertEqual(len(calls), 11)
        self.assertEqual((caught.exception.status, caught.exception.retry_after), (429, 60))
        self.assertEqual([record.getMessage() for record in logs.records], [
            'sub2api admin 429 category=other retry_after=60s last_60s settings=1 accounts=2 groups_keys=3 usage=2 other=1'])

    @patch('helper.upstream._next_admin_429_log', 0)
    async def test_admin_429_log_cooldown_does_not_limit_requests_or_reset_counts(self):
        def handler(request):
            return httpx.Response(429, headers={'Retry-After': '13'})

        adapter = await self.use_adapter(handler)
        candidate = await self.use_adapter(handler)
        with patch('helper.upstream.monotonic', return_value=10.25) as clock, self.assertLogs('helper.upstream') as logs:
            for now, api, path in ((10.25, adapter, 'settings'), (11.25, adapter, 'groups'),
                                   (65, candidate, 'users'), (70.24, adapter, 'accounts'), (70.25, adapter, 'usage')):
                clock.return_value = now
                with self.assertRaises(UpstreamError) as caught:
                    await api.request('GET', '/api/v1/admin/' + path)
                self.assertEqual((caught.exception.status, caught.exception.retry_after), (429, 13))
            with self.assertRaises(UpstreamError) as deferred:
                adapter._check_usage_limit()
            self.assertEqual(deferred.exception.retry_after, 13)
        self.assertEqual([record.getMessage() for record in logs.records], [
            'sub2api admin 429 category=settings retry_after=13s last_60s settings=1 accounts=0 groups_keys=0 usage=0 other=0',
            'sub2api admin 429 category=usage retry_after=13s last_60s settings=0 accounts=1 groups_keys=1 usage=1 other=0'])

    async def test_admin_429_rebind_discards_counts_and_ignores_late_response(self):
        for field, value in (('base_url', 'https://changed.test'), ('binding_generation', 1)):
            with self.subTest(field=field), patch('helper.upstream._next_admin_429_log', 0):
                async def handler(request):
                    if request.url.path.endswith('/usage'):
                        # A send on the new binding completes before the old 429 arrives.
                        setattr(adapter, field, value)
                        await adapter.settings()
                    if request.url.path.endswith('/settings'):
                        return success({})
                    return httpx.Response(429, headers={'Retry-After': '17'})

                adapter = await self.use_adapter(handler)
                with self.assertLogs('helper.upstream') as logs:
                    with self.assertRaises(UpstreamError) as stale:
                        await adapter.request('GET', '/api/v1/admin/usage')
                    self.assertEqual(stale.exception.retry_after, 17)
                    adapter._check_usage_limit()
                    with self.assertRaises(UpstreamError):
                        await adapter.request('GET', '/api/v1/admin/accounts/123/models')
                self.assertEqual([record.getMessage() for record in logs.records], [
                    'sub2api admin 429 category=accounts retry_after=17s last_60s settings=1 accounts=1 groups_keys=0 usage=0 other=0'])

    async def test_network_error_is_sanitized(self):
        def handler(request):
            raise httpx.ConnectError("admin-secret", request=request)

        adapter = await self.use_adapter(handler)
        with self.assertRaises(UpstreamError) as caught:
            await adapter.settings()
        self.assertNotIn("admin-secret", str(caught.exception))

    async def test_envelope_failures_and_html_are_not_success(self):
        responses = [httpx.Response(200, text="<html>login</html>"), httpx.Response(200, json={"code": 1, "message": "failed", "data": {}}), httpx.Response(200, json={"code": False, "data": {}}), httpx.Response(200, json={"data": {}}), httpx.Response(200, json={"code": 0})]
        for response in responses:
            adapter = await self.use_adapter(lambda request: response)
            with self.assertRaises(UpstreamError):
                await adapter.settings()

    async def test_redirect_is_not_followed_with_credential(self):
        seen = []

        def handler(request):
            seen.append(request.url.host)
            return httpx.Response(307, headers={"location": "https://attacker.test/collect"})

        adapter = await self.use_adapter(handler, follow_redirects=True)
        with self.assertRaises(UpstreamError):
            await adapter.settings()
        self.assertEqual(seen, ["upstream.test"])

    async def test_external_and_ambiguous_paths_rejected_before_request(self):
        adapter = await self.use_adapter(lambda request: self.fail("must not request"))
        for path in ("https://attacker.test", "//attacker.test", "/api/v1/admin/../../v1", "/api/v1/admin/a?token=x", "/api/v1/admin/%2e%2e/a"):
            with self.assertRaises(ValueError):
                await adapter.request("GET", path)

    async def test_admin_request_cannot_use_user_token(self):
        adapter = await self.use_adapter(lambda request: self.fail("must not request"))
        with self.assertRaises(ValueError):
            await adapter.request("GET", "/api/v1/admin/users", token="user-jwt")

    async def test_invalid_id_and_mutation_values_rejected(self):
        adapter = await self.use_adapter(lambda request: self.fail("must not request"))
        with self.assertRaises(ValueError):
            await adapter.set_schedulable(-1, True)
        with self.assertRaises(ValueError):
            await adapter.set_schedulable(1, "false")
        with self.assertRaises(ValueError):
            await adapter.set_user_status(1, "deleted")

    async def test_benchmark_key_uses_authenticated_admin_and_does_not_expose_secrets(self):
        def handler(request):
            if request.url.path == "/api/v1/admin/compliance":
                return success({"required": False, "acknowledgement": {"admin_user_id": 9}})
            if request.url.path == "/api/v1/admin/users/9":
                return success({"id": 9, "role": "admin", "status": "active"})
            self.assertEqual(request.url.path, "/api/v1/admin/users/9/api-keys")
            return success({"total": 2, "items": [
                {"id": 41, "user_id": 9, "key": "ordinary-key-secret", "name": "my model key", "status": "active", "group_id": 7, "group": {"id": 7, "name": "XX组", "status": "active"}},
                {"id": 42, "user_id": 10, "key": "other-user-secret", "status": "active", "group_id": 7},
            ]})

        adapter = await self.use_adapter(handler)
        options = await adapter.benchmark_keys()
        self.assertEqual(options, [{"id": 41, "name": "my model key", "group_id": 7, "group_name": "XX组"}])
        self.assertNotIn("secret", json.dumps(options))
        self.assertEqual(await adapter.benchmark_key(41, 7), "ordinary-key-secret")
        with self.assertRaises(UpstreamError):
            await adapter.benchmark_key(41, 8)
        with self.assertRaises(UpstreamError):
            await adapter.benchmark_keys(admin_user_id=10)

    async def test_benchmark_rejects_unusable_keys(self):
        keys = [
            {"id": 1, "user_id": 9, "key": "k", "status": "disabled", "group_id": 7},
            {"id": 2, "user_id": 9, "key": "k", "status": "active", "group_id": None},
            {"id": 3, "user_id": 9, "key": "k", "status": "active", "group_id": 7, "expires_at": "2020-01-01T00:00:00Z"},
            {"id": 4, "user_id": 9, "key": "k", "status": "active", "group_id": 7, "quota": 3, "quota_used": 3},
            {"id": 5, "user_id": 9, "key": "k", "status": "active", "group_id": 7, "group": {"id": 7, "status": "disabled"}},
        ]

        def handler(request):
            if request.url.path.endswith("/compliance"):
                return success({"required": False, "acknowledgement": {"admin_user_id": 9}})
            if request.url.path.endswith("/api-keys"):
                return success({"total": len(keys), "items": keys})
            return success({"id": 9, "role": "admin", "status": "active"})

        adapter = await self.use_adapter(handler)
        self.assertEqual(await adapter.benchmark_keys(), [])

    async def test_benchmark_requires_verified_admin_identity(self):
        adapter = await self.use_adapter(lambda request: success({"required": True}))
        with self.assertRaises(UpstreamError) as caught:
            await adapter.benchmark_keys()
        self.assertEqual(caught.exception.status, 423)

    async def test_embedded_user_key_lookup_is_scoped_and_sanitized_on_every_page(self):
        requested = []

        def handler(request):
            requested.append(request.url.path)
            self.assertNotIn("x-api-key", request.headers)
            self.assertEqual(request.headers["authorization"], "Bearer user-jwt")
            if request.url.path == "/api/v1/user/profile":
                return success({"id": 23, "role": "user", "status": "active"})
            self.assertEqual(request.url.path, "/api/v1/keys")
            page = int(request.url.params["page"])
            self.assertNotIn("token", request.url.params)
            key = {"id": page, "user_id": 23 if page == 2 else 24, "key": f"user-key-secret-{page}", "name": "my key", "status": "active", "group_id": 7, "group": {"id": 7, "name": "XX组", "status": "active"}}
            return success({"total": 2, "items": [key], "page": page})

        adapter = await self.use_adapter(handler, headers={"x-api-key": "admin-secret"})
        options = await adapter.user_benchmark_keys("user-jwt")
        self.assertEqual(options, [{"id": 2, "name": "my key", "group_id": 7, "group_name": "XX组"}])
        self.assertNotIn("secret", json.dumps(options))
        self.assertEqual(requested, ["/api/v1/user/profile", "/api/v1/keys", "/api/v1/keys"])
        self.assertEqual(await adapter.user_benchmark_key("user-jwt", 2, 7), "user-key-secret-2")
        with self.assertRaises(UpstreamError):
            await adapter.user_benchmark_key("user-jwt", 1, 7)
        with self.assertRaises(UpstreamError):
            await adapter.user_benchmark_key("user-jwt", 2, 8)

    async def test_embedded_key_lookup_requires_active_profile_before_listing_keys(self):
        paths = []

        def handler(request):
            paths.append(request.url.path)
            return success({"id": 23, "role": "user", "status": "disabled"})

        adapter = await self.use_adapter(handler)
        with self.assertRaises(UpstreamError):
            await adapter.user_benchmark_keys("jwt")
        self.assertEqual(paths, ["/api/v1/user/profile"])

    async def test_embedded_lookup_shares_key_expiry_and_quota_filters(self):
        def handler(request):
            if request.url.path == "/api/v1/user/profile":
                return success({"id": 23, "role": "user", "status": "active"})
            return success({"total": 3, "items": [
                {"id": 1, "user_id": 23, "key": "expired", "status": "active", "group_id": 7, "expires_at": "2020-01-01T00:00:00Z"},
                {"id": 2, "user_id": 23, "key": "disabled", "status": "disabled", "group_id": 7},
                {"id": 3, "user_id": 23, "key": "empty", "status": "active", "group_id": 7, "quota": 2, "quota_used": 2},
            ]})

        adapter = await self.use_adapter(handler)
        self.assertEqual(await adapter.user_benchmark_keys("jwt"), [])

    async def test_group_lists_are_paginated(self):
        def handler(request):
            self.assertEqual(request.url.path, "/api/v1/admin/groups")
            return success({"total": 1, "items": [{"id": 7}]})

        adapter = await self.use_adapter(handler)
        self.assertEqual(await adapter.list_groups(), [{"id": 7}])

    async def test_monthly_spending_is_complete_beyond_dashboard_top50(self):
        paths = []

        def handler(request):
            paths.append(request.url.path)
            if request.url.path == "/api/v1/admin/users":
                return success({"total": 53, "items": [{"id": user_id, "role": "admin" if user_id == 1 else "user", "status": "disabled" if user_id == 2 else "active"} for user_id in range(1, 54)]})
            self.assertEqual(request.url.params["timezone"], "Asia/Shanghai")
            self.assertEqual(request.url.params["start_date"], "2026-10-01")
            self.assertEqual(request.url.params["end_date"], "2026-10-31")
            self.assertNotIn("user_id", request.url.params)
            if request.url.path == "/api/v1/admin/dashboard/users-trend":
                self.assertEqual(request.url.params["granularity"], "month")
                self.assertGreater(int(request.url.params["limit"]), 53)
                return success({"start_date": "2026-10-01", "end_date": "2026-10-31", "granularity": "month",
                                "trend": [{"date": "2026-10", "user_id": uid, "requests": 5, "tokens": 9,
                                           "actual_cost": uid} for uid in range(1, 54)]})
            self.assertEqual(request.url.path, "/api/v1/admin/usage/stats")
            self.assertEqual(request.url.params["nocache"], "true")
            return success({"total_actual_cost": sum(range(1, 54)), "total_requests": 5 * 53, "total_tokens": 9 * 53})

        adapter = await self.use_adapter(handler)
        rows = await adapter.monthly_spending("2026-10-01", "2026-10-31", "Asia/Shanghai")
        self.assertEqual(len(rows), 51)
        self.assertEqual({row["user_id"] for row in rows}, set(range(3, 54)))
        rows = await adapter.monthly_spending("2026-10-01", "2026-10-31", "Asia/Shanghai", include_admins=True)
        self.assertEqual({row["user_id"] for row in rows}, {1, *range(3, 54)})
        self.assertNotIn("/api/v1/admin/dashboard/users-ranking", paths)

    async def test_monthly_spending_refuses_partial_aggregate_or_unknown_eligibility(self):
        def handler(request):
            if request.url.path.endswith("/users"):
                return success({"total": 1, "items": [{"id": 1, "role": "user", "status": "active"}]})
            return success({"total_actual_cost": 5})

        adapter = await self.use_adapter(handler)
        with self.assertRaises(UpstreamError):
            await adapter.monthly_spending("2026-10-01", "2026-10-31", "Asia/Shanghai")
        adapter = await self.use_adapter(lambda request: success({"total": 1, "items": [{"id": 1}]}))
        with self.assertRaises(UpstreamError):
            await adapter.monthly_spending("2026-10-01", "2026-10-31", "Asia/Shanghai")

        adapter = await self.use_adapter(lambda _: success({"total": 1, "items": [{"id": 1, "role": "unknown", "status": "active"}]}))
        with self.assertRaises(UpstreamError):
            await adapter.monthly_spending("2026-10-01", "2026-10-31", "Asia/Shanghai", include_admins=True)

    async def test_balance_credit_has_stable_payload_and_idempotency_key(self):
        captured = []

        def handler(request):
            captured.append(request)
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.path, "/api/v1/admin/users/9/balance")
            self.assertEqual(request.headers["Idempotency-Key"], "helper-2026-10-user9")
            self.assertEqual(json.loads(request.content), {"balance": 5.25, "operation": "add", "notes": "Helper monthly reward helper-2026-10-user9"})
            return success({"id": 9, "balance": 105.25})

        adapter = await self.use_adapter(handler)
        await adapter.add_balance(9, 5.25, "helper-2026-10-user9")
        self.assertEqual(len(captured), 1)

    async def test_balance_credit_sends_custom_note_and_rejects_invalid_notes_before_request(self):
        payloads = []

        def handler(request):
            payloads.append(json.loads(request.content))
            return success({"id": 9})

        adapter = await self.use_adapter(handler)
        note = "2026年11月 月度消耗第 1 名，奖励 $30.00"
        await adapter.add_balance(9, 30, "award", note=note)
        for invalid in ("", "first\nsecond", "a\x7fb", "a\x85b", "a" * 201, 123):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                await adapter.add_balance(9, 30, "award", note=invalid)
        self.assertEqual(payloads, [{"balance": 30, "operation": "add", "notes": note}])

    async def test_subscription_exchange_uses_admin_routes_and_narrow_payloads(self):
        calls = []
        row = {"id": 17, "user_id": 9, "group_id": 4, "status": "active", "starts_at": "2026-11-01T00:00:00Z",
               "expires_at": "2026-12-01T00:00:00Z", "group": {"id": 4}}

        def handler(request):
            self.assertEqual(request.headers["x-api-key"], "admin-secret")
            self.assertTrue({"authorization", "cookie"}.isdisjoint(request.headers))
            calls.append((request.method, request.url.path, request.headers.get("Idempotency-Key"),
                          json.loads(request.content) if request.content else None))
            if request.method == "GET":
                return success([row | {"notes": "private", "user": {"email": "private"}}])
            return success({"ok": True})

        adapter = await self.use_adapter(handler, headers={"Authorization": "Bearer fake", "Idempotency-Key": "stale"})
        self.assertEqual(await adapter.list_user_subscriptions(9), [row])
        self.assertEqual(await adapter.subtract_balance(9, 10.25, "deduct", "订阅扣款"), {"ok": True})
        self.assertEqual(await adapter.revoke_subscription(17), {"ok": True})
        self.assertEqual(await adapter.restore_subscription(17), {"ok": True})
        granted = await adapter.create_and_redeem_subscription(user_id=9, group_id=4, validity_days=30,
                                                               code="HSUB-A1B2", idempotency_key="grant", note="月卡")
        self.assertEqual(granted, {"ok": True})
        self.assertEqual(calls, [
            ("GET", "/api/v1/admin/users/9/subscriptions", None, None),
            ("POST", "/api/v1/admin/users/9/balance", "deduct", {"balance": 10.25, "operation": "subtract", "notes": "订阅扣款"}),
            ("POST", "/api/v1/admin/subscriptions/17/revoke", None, None),
            ("POST", "/api/v1/admin/subscriptions/17/restore", None, None),
            ("POST", "/api/v1/admin/redeem-codes/create-and-redeem", "grant",
             {"code": "HSUB-A1B2", "type": "subscription", "value": 30, "validity_days": 30,
              "user_id": 9, "group_id": 4, "notes": "月卡"}),
        ])

    async def test_subscription_list_rejects_malformed_responses(self):
        adapter = await self.use_adapter(lambda request: success(payload))
        for payload in (None, {"items": []}, [None], [{}, "private"], "private"):
            with self.subTest(payload=payload), self.assertRaises(UpstreamError) as caught:
                await adapter.list_user_subscriptions(9)
            self.assertNotIn("private", str(caught.exception))
        payload = []
        self.assertEqual(await adapter.list_user_subscriptions(9), [])

    async def test_invalid_exchange_requests_never_reach_the_upstream(self):
        adapter = await self.use_adapter(lambda request: self.fail("Invalid exchange request reached upstream"))
        debit = dict(user_id=9, amount=1, idempotency_key="deduct", note="月卡")
        grant = dict(user_id=9, group_id=3, validity_days=30, code="abc", idempotency_key="grant")
        for action in (adapter.list_user_subscriptions, adapter.revoke_subscription, adapter.restore_subscription):
            for invalid in (0, -1, "9", True):
                with self.subTest(action=action.__name__, invalid=invalid), self.assertRaises(ValueError):
                    await action(invalid)
        for change in ({"user_id": True}, {"amount": True}, {"amount": 0}, {"amount": -1}, {"amount": float("nan")},
                       {"amount": float("inf")}, {"idempotency_key": "bad key"}, {"note": ""}, {"note": None},
                       {"note": "a\x85b"}, {"note": "x" * 201}):
            with self.subTest(debit=change), self.assertRaises(ValueError):
                await adapter.subtract_balance(**(debit | change))
        for field, invalids in {
            "user_id": (True, 0), "group_id": ("3", -1), "validity_days": (True, 30.0, 0, 36501),
            "code": ("ab", "a b", "a\nb", "aaa\x7f", "中文码", "x" * 129, None),
            "idempotency_key": ("", "invalid key"), "note": (None, "a\nb", "x" * 201),
        }.items():
            for invalid in invalids:
                with self.subTest(field=field, invalid=invalid), self.assertRaises(ValueError):
                    await adapter.create_and_redeem_subscription(**(grant | {field: invalid}))

    async def test_exchange_writes_do_not_retry_on_ambiguous_failure(self):
        calls = []

        def handler(request):
            calls.append(request.url.path)
            raise httpx.ReadTimeout("unknown outcome", request=request)

        adapter = await self.use_adapter(handler)
        with self.assertRaises(UpstreamError):
            await adapter.subtract_balance(9, 10, "deduct", "月卡")
        with self.assertRaises(UpstreamError):
            await adapter.create_and_redeem_subscription(user_id=9, group_id=3, validity_days=36500,
                                                         code="x" * 128, idempotency_key="grant")
        self.assertEqual(calls, ["/api/v1/admin/users/9/balance", "/api/v1/admin/redeem-codes/create-and-redeem"])

    async def test_balance_credit_never_retries_after_ambiguous_network_failure(self):
        calls = []

        def handler(request):
            calls.append(request)
            raise httpx.ReadTimeout("unknown whether credited", request=request)

        adapter = await self.use_adapter(handler)
        with self.assertRaises(UpstreamError):
            await adapter.add_balance(9, 5, "helper-2026-10-user9")
        self.assertEqual(len(calls), 1)

    async def test_group_names_are_asked_for_in_one_interface_language(self):
        seen = []

        def handler(request):
            seen.append(request)
            return success([{"id": 3, "name": "Public", "is_exclusive": False}, {"id": 4, "is_exclusive": True}, {"id": 5}])

        # A client may carry its own default language: it must never leak into the helper's requests.
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), headers={"Accept-Language": "fr-CH, fr;q=0.9"})
        self.addAsyncCleanup(client.aclose)
        adapter = Upstream(SimpleNamespace(upstream_url="https://upstream.test", admin_key="admin-secret", timezone="Asia/Shanghai"), client)
        rows = await adapter.available_group_rows("user-jwt")
        self.assertEqual([row.get("is_exclusive") for row in rows], [False, True, None])
        await adapter.available_group_rows("user-jwt", accept_language="zh-CN")
        self.assertEqual([request.headers.get("accept-language") for request in seen], [None, "zh-CN"])
        self.assertEqual(seen[1].headers["authorization"], "Bearer user-jwt")
        self.assertNotIn("x-api-key", seen[1].headers)
        for value in ("", "zh-CN,zh;q=0.9", "zh CN", "a\r\nb", "<script>", 7, "a" * 40):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    await adapter.available_group_rows("user-jwt", accept_language=value)
        self.assertEqual(len(seen), 2)

    async def test_only_idempotency_extra_header_is_allowed(self):
        adapter = await self.use_adapter(lambda request: self.fail("must not request"))
        with self.assertRaises(ValueError):
            await adapter.request("POST", "/api/v1/admin/users/9/balance", headers={"x-api-key": "override"})
        with self.assertRaises(ValueError):
            await adapter.request("POST", "/v1/chat/completions", token="userkey", headers={"Idempotency-Key": "key"})
        with self.assertRaises(ValueError):
            await adapter.add_balance(9, 5, "invalid key with spaces")


class GroupNameTests(unittest.TestCase):
    def test_canonical_locale_writes_the_tag_exactly_like_upstream(self):
        for tag, expected in (("zh-hant-tw", "zh-Hant-TW"), ("zh-cn", "zh-CN"), ("EN-us", "en-US"), ("zh-Hant", "zh-Hant"),
                              ("zh-x-abc-DEF", "zh-x-abc-def"), ("en", "en")):
            with self.subTest(tag=tag):
                self.assertEqual(canonical_locale(tag), expected)

    def test_a_request_supplies_one_plain_language_tag_or_none(self):
        self.assertEqual(safe_locale("zh-CN"), "zh-CN")
        for value in ("", "zh-CN,zh;q=0.9", "zh CN", "a\r\nb", "<script>", 7, "a" * 40):
            with self.subTest(value=value):
                self.assertIsNone(safe_locale(value))

    def test_group_names_follow_the_interface_language_exactly_like_upstream(self):
        row = {"name": "base-name", "i18n": {"zh": {"name": "简体"}, "zh-TW": {"name": "繁體"}, "en-US": {"name": "American"},
                                             "FR": {"name": "Français"}, "ja": {"name": ""}, "de": {"description": "nur Beschreibung"}}}
        self.assertEqual(localized_group_name(row, "zh-CN"), "简体", "the whole language first, then the primary one")
        self.assertEqual(localized_group_name(row, "zh-TW"), "繁體")
        self.assertEqual(localized_group_name(row, "zh-tw"), "繁體", "matching ignores case")
        self.assertEqual(localized_group_name(row, "en-US"), "American")
        self.assertEqual(localized_group_name(row, "en"), "base-name", "upstream never widens a plain language to a regional translation")
        self.assertEqual(localized_group_name(row, "fr-CA"), "Français", "a translation stored with another casing is still found")
        self.assertEqual(localized_group_name(row, "ja-JP"), "base-name", "a translation without a name keeps the group's own name")
        self.assertEqual(localized_group_name(row, "de-DE"), "base-name")
        self.assertEqual(localized_group_name(row, "ko"), "base-name", "no translation at all: the group's own name")
        self.assertEqual(localized_group_name(row, None), "base-name")
        self.assertEqual(localized_group_name({"name": "plain", "i18n": {}}, "zh-CN"), "plain")
        self.assertEqual(localized_group_name({"name": "plain", "i18n": None}, "zh-CN"), "plain")
        self.assertEqual(localized_group_name({"name": "plain", "i18n": {"zh-CN": "not a translation", 3: {"name": "x"}}}, "zh-CN"), "plain")
        self.assertIsNone(localized_group_name({}, "zh-CN"))


if __name__ == "__main__":
    unittest.main()
