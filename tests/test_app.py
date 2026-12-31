"""HTTP behavior tests using a fake upstream; no live accounts are changed."""

from copy import deepcopy
import asyncio
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import logging
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import httpx

from helper.app import create_app, mask_identity
from helper.config import Config
from helper.credentials import SMTP_SETTING
from helper.engine import reminder_mail
from helper.mailer import MailDeliveryError, MailNotSent, PROBLEM_TEXT, SEND_FAILED
from helper.pricing_catalog import PriceCatalog
from helper.store import Store
from helper.upstream import Upstream, UpstreamError


def json_text(value):
    import json
    return json.dumps(value, ensure_ascii=False)


class FakeUpstream:
    def __init__(self):
        self.accounts = [
            {"id": 1, "name": "Night account", "schedulable": False, "status": "active", "credentials": {"secret": "never-expose"}},
            {"id": 2, "name": "Other account", "schedulable": True, "status": "active"},
        ]
        self.users = [
            {"id": 7, "username": "Alice", "email": "alice@example.test", "role": "user", "status": "active", "last_used_at": "2026-10-01T00:00:00Z", "password_hash": "hidden-hash"},
            {"id": 8, "username": "Bob", "email": "bob@example.test", "role": "user", "status": "active"},
            {"id": 99, "username": "Administrator", "email": "admin@example.test", "role": "admin", "status": "active"},
        ]
        self.settings_data = {"custom_menu_items": [{"id": "existing-docs", "label": "Docs", "url": "https://docs.example.test", "visibility": "user", "extra": "preserve"}], "session_binding_enabled": False}
        self.profile_tokens = []
        self.model_tokens = []
        self.model_groups = []
        self.group_language = None
        self.breakdown_calls = []
        self.ranking_calls = []
        self.writes = []
        self.menu_write_applies = True
        self.menu_error = None
        self.closed = False
        # user-breakdown rows as the adapter returns them, plus fields the portal API must never pass on.
        # An administrator and a removed user id both out-spend the ordinary users.
        self.usage = [
            {"user_id": 8, "email": "bob@example.test", "requests": 200, "input_tokens": 5000, "output_tokens": 1000, "cache_tokens": 800,
             "total_tokens": 6000, "actual_cost": 2.5, "cost": 3.0, "account_cost": 99.0, "private_future_field": "secret"},
            {"user_id": 7, "email": "alice@example.test", "requests": 100, "input_tokens": 4000, "output_tokens": 500, "cache_tokens": 300,
             "total_tokens": 4500, "actual_cost": 1.5, "cost": 2.0, "account_cost": 77.0, "private_future_field": "secret"},
            {"user_id": 99, "email": "admin@example.test", "requests": 900, "input_tokens": 90000, "output_tokens": 9000, "cache_tokens": 900,
             "total_tokens": 99000, "actual_cost": 90.0, "cost": 90.0, "account_cost": 9.0, "private_future_field": "secret"},
            {"user_id": 6, "email": "removed@example.test", "requests": 50, "input_tokens": 600, "output_tokens": 60, "cache_tokens": 60,
             "total_tokens": 660, "actual_cost": 6.0, "cost": 6.0, "account_cost": 0.6, "private_future_field": "secret"},
        ]

    async def close(self):
        self.closed = True

    async def list_accounts(self):
        return deepcopy(self.accounts)

    async def set_schedulable(self, account_id, value):
        if account_id <= 0:
            raise ValueError("invalid id")
        self.writes.append(("account", account_id, value))

    async def list_users(self):
        return deepcopy(self.users)

    async def get_user(self, user_id):
        if user_id <= 0:
            raise ValueError("invalid id")
        for user in self.users:
            if user["id"] == user_id:
                return deepcopy(user)
        raise UpstreamError("User does not exist", 404)

    async def set_user_status(self, user_id, value):
        self.writes.append(("user", user_id, value))

    async def settings(self):
        return deepcopy(self.settings_data)

    async def update_menus(self, menus):
        if self.menu_error:
            raise self.menu_error
        self.writes.append(("menus", deepcopy(menus)))
        if self.menu_write_applies:
            self.settings_data["custom_menu_items"] = deepcopy(menus)

    async def profile(self, token):
        self.profile_tokens.append(token)
        identities = {"user-jwt": 7, "other-user-jwt": 8, "admin-jwt": 99}
        if token not in identities:
            raise UpstreamError("Invalid user token", 401)
        return await self.get_user(identities[token])

    async def models(self, start_date, end_date, token=None, group_id=None, *, balance_only=False):
        self.model_tokens.append(token)
        self.model_groups.append(group_id)
        return {"models": [{"model": "gpt-sample", "requests": 5 if token else 500, "input_tokens": 1000, "output_tokens": 500,
                            "cache_creation_tokens": 200, "cache_read_tokens": 4000, "total_tokens": 5700,
                            "cost": 2.0, "actual_cost": 1.0, "account_cost": 99.0}], "scope": "user" if token else "admin"}

    async def list_groups(self):
        return [{"id": 3, "name": "OpenAI 主力", "platform": "openai", "status": "active", "subscription_type": "standard", "is_exclusive": False, "secret": "x"}]

    async def user_key_group_ids(self, token, owner_id):
        return {3}

    async def available_group_rows(self, token, accept_language=None):
        self.group_language = accept_language
        return [{"id": 3, "name": "OpenAI 主力", "platform": "openai", "status": "active", "subscription_type": "standard", "is_exclusive": False}]

    async def user_breakdown(self, start_date, end_date, timezone=None):
        self.breakdown_calls.append((start_date, end_date, timezone))
        return deepcopy(self.usage)

    async def ranking(self, start_date, end_date, limit=50):
        self.ranking_calls.append((start_date, end_date, limit))
        return {"ranking": [{"user_id": 8, "email": "bob@example.test", "actual_cost": 2.5}]}


class FakeMailer:
    configured = True

    def __init__(self):
        self.sent = []
        self.error = None

    async def status(self):
        problem = None if self.configured else "not_configured"
        return {"configured": self.configured, "source": "legacy" if self.configured else None,
                "problem": problem, "problem_text": PROBLEM_TEXT.get(problem)}

    async def send(self, to, subject, body):
        if self.error:
            raise self.error
        self.sent.append((to, subject, body))


class AppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Config(
            sub2api_url="https://sub2api.example.test",
            sub2api_admin_key="upstream-admin-key-never-expose",
            admin_token="helper-admin-token-never-expose",
            public_url="https://helper.example.test",
            db_path=self.temp.name + "/state.db",
        )
        self.store = Store(self.config.db_path)
        self.upstream = FakeUpstream()
        self.mailer = FakeMailer()
        # Loaded and fresh, so ensure() answers True without any request; an empty URL would mean no catalog at all.
        self.catalog = PriceCatalog("https://prices.example.test/models.json")
        self.catalog.models = {"gpt-sample": {"input_cost_per_token": 1e-06, "output_cost_per_token": 4e-06,
                                              "cache_read_input_token_cost": 1e-07, "cache_creation_input_token_cost": 2e-06}}
        self.catalog.loaded_at = 0.0
        self.catalog.ttl = float("inf")
        self.app = create_app(self.config, upstream=self.upstream, store=self.store, mailer=self.mailer, background=False, price_catalog=self.catalog)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.client.__enter__()
        self.auth = {"Authorization": "Bearer " + self.config.admin_token}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def schedule(self, **changes):
        return {"name": "Night schedule", "account_ids": [1], "start": "23:00", "end": "09:00", "timezone": "Asia/Shanghai", "weekdays": list(range(7)), "enabled": True} | changes

    def portal(self, token="user-jwt"):
        response = self.client.post("/_helper/api/portal/session", json={"token": token})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(token, response.text)
        return {"X-Portal-Session": response.json()["session"]}

    def enable_modules(self, **values):
        self.store.set_setting("modules", {"benchmark": False, "pricing": False, "ranking": False} | values)

    def test_management_requires_helper_token_and_never_exposes_upstream_secrets(self):
        for path in ("/_helper/api/admin/status", "/_helper/api/admin/accounts", "/_helper/api/admin/users", "/_helper/api/admin/audit", "/_helper/api/admin/schedules", "/_helper/api/admin/modules"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)
                self.assertEqual(self.client.get(path, headers={"X-Api-Key": self.config.sub2api_admin_key}).status_code, 401)
                self.assertEqual(self.client.get(path, headers={"Authorization": "Bearer " + self.config.sub2api_admin_key}).status_code, 401)
                response = self.client.get(path, headers=self.auth)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(self.config.sub2api_admin_key, response.text)
                self.assertNotIn(self.config.admin_token, response.text)
                self.assertNotIn("never-expose", response.text)
                self.assertNotIn("password_hash", response.text)

    def test_appearance_requires_admin_and_accepts_only_presets(self):
        path = '/_helper/api/admin/appearance'
        for headers in ({}, self.portal(), self.portal('admin-jwt')):
            self.assertEqual(self.client.get(path, headers=headers).status_code, 401)
            self.assertEqual(self.client.put(path, headers=headers, json={'accent': 'blue'}).status_code, 401)
        for value in ({}, {'accent': 'blue', 'extra': True}, {'accent': None}, {'accent': ['blue']},
                      {'accent': True}, {'accent': 'violet'}, {'accent': ' blue '}, {'accent': 'bad" style="invalid'}):
            response = self.client.put(path, headers=self.auth, json=value)
            self.assertEqual(response.status_code, 422, value)
            self.assertNotIn('invalid', response.text)
        self.assertEqual(self.client.get(path, headers=self.auth).json(), {'accent': 'teal'})
        self.assertFalse(self.store.audits())
        for scope in ('portal', 'public'):
            self.assertEqual(self.client.get(f'/_helper/api/{scope}/appearance').status_code, 404)
        # A stale or malformed stored value must not be echoed by either the API or the HTML.
        with patch.object(self.store, 'get_setting', return_value='bad" style="invalid'):
            self.assertEqual(self.client.get(path, headers=self.auth).json(), {'accent': 'teal'})
            html = self.client.get('/_helper/setup').text
            self.assertIn('data-accent="teal"', html)
            self.assertNotIn('style="invalid', html)

    def test_appearance_is_local_and_only_personalizes_uncached_html(self):
        path = '/_helper/api/admin/appearance'
        methods = ('settings', 'update_menus', 'request', 'list_groups', 'models')
        for method in methods:
            setattr(self.upstream, method, AsyncMock(side_effect=AssertionError('unexpected upstream call: ' + method)))
        before = self.client.get('/_helper/setup')
        self.assertIn('data-accent="teal"', before.text)
        self.assertEqual(self.client.get('/_helper/features/catalog').status_code, 404)
        modules = ('benchmark', 'pricing', 'ranking', 'catalog', 'operations', 'guide', 'polls')
        self.enable_modules(**dict.fromkeys(modules, True))
        for accent in ('blue', 'indigo', 'amber', 'teal', 'rose', 'rose'):
            value = {'accent': accent}
            self.assertEqual(self.client.put(path, headers=self.auth, json=value).json(), value)
            self.assertEqual(self.client.get(path, headers=self.auth).json(), value)
        self.assertEqual([(r['action'], r['detail']) for r in self.store.audits()],
                         [('appearance.save', color) for color in ('rose', 'teal', 'amber', 'indigo', 'blue')])
        for page in ['setup', 'console', *('features/' + name for name in modules)]:
            response = self.client.get('/_helper/' + page + '?accent=blue')
            self.assertEqual(response.status_code, 200, page)
            self.assertEqual(response.headers['cache-control'], 'no-store')
            self.assertRegex(response.text, r'<html\b[^>]*\bdata-accent="rose"')
            self.assertNotIn(self.config.sub2api_url, response.text)
        self.assertEqual(self.client.get('/_helper/setup').headers['content-security-policy'],
                         before.headers['content-security-policy'])
        static = self.client.get('/_helper/static/index.html')
        self.assertNotIn('data-accent="rose"', static.text)
        self.assertEqual(static.headers['cache-control'], 'no-cache')
        status = self.client.get('/_helper/api/admin/status', headers=self.auth).json()
        self.assertNotIn('appearance', status)
        self.assertNotIn('accent', status)
        for method in methods:
            getattr(self.upstream, method).assert_not_called()
        self.assertEqual(self.upstream.writes, [])

    def test_appearance_survives_restart_without_crossing_upstream_bindings(self):
        path = '/_helper/api/admin/appearance'
        self.assertEqual(self.client.put(path, headers=self.auth, json={'accent': 'indigo'}).status_code, 200)
        for url, expected in (('', 'teal'), ('https://other.example.test', 'teal'), (self.config.sub2api_url + '/', 'indigo')):
            cfg = replace(self.config, sub2api_url=url, sub2api_admin_key=self.config.sub2api_admin_key if url else '',
                          legacy_routes=True)
            with TestClient(create_app(cfg, upstream=FakeUpstream(), mailer=FakeMailer(), background=False)) as client:
                self.assertEqual(client.get(path, headers=self.auth).json(), {'accent': expected})
                for page in ('/_helper/setup', '/'):
                    self.assertIn(f'data-accent="{expected}"', client.get(page).text)
                response = client.put('/api/appearance', headers=self.auth, json={'accent': 'blue'})
                self.assertEqual(response.status_code, 200 if url else 409)
                self.assertEqual(client.get(path, headers=self.auth).json(), {'accent': 'blue' if url else 'teal'})

    def test_operations_portal_is_read_only_and_placement_applies_to_existing_sessions(self):
        root = '/_helper/api/admin/operations'
        portal = '/_helper/api/portal/operations?period=2026-11'
        user, embedded_admin = self.portal(), self.portal('admin-jwt')
        entry = {'date': '2026-11-30', 'direction': 'income', 'category': 'recharge', 'amount': '300.00',
                 'person': 'Alice', 'reference': 'private-slip', 'note': '公开备注 <b>八月</b>', 'paid_time': '19:45'}
        self.assertEqual(self.client.get(portal, headers=user).status_code, 404)
        for identity in (user, embedded_admin):
            self.assertEqual(self.client.post(root + '/entries', headers={**identity, 'Idempotency-Key': 'receipt'}, json=entry).status_code, 401)
            self.assertEqual(self.client.post(root + '/sync', headers=identity).status_code, 401)
        # The console works without publishing the module; the user-facing page is never a second admin API.
        for key, fields in [('receipt', entry), ('payment', entry | {'direction': 'expense', 'category': 'subscription', 'subscription_platform': 'zhipu', 'amount': '500.00'})]:
            response = self.client.post(root + '/entries', headers={**self.auth, 'Idempotency-Key': key}, json=fields)
            self.assertEqual(response.status_code, 200, response.text)
        self.enable_modules(operations=True)
        self.assertEqual(self.client.get(portal, headers=user).status_code, 403)
        masked = self.client.get(portal, headers=embedded_admin).json()
        self.enable_modules(operations=True, visibility={'operations': 'user'})
        body = self.client.get(portal, headers=user).json()
        self.assertEqual(masked, body)
        self.assertEqual(body['summary'], {'income': '300.00', 'expense': '500.00', 'net': '-200.00'})
        base_fields = {'date', 'direction', 'category', 'amount', 'note', 'paid_time'}
        for row in body['items']:
            self.assertEqual((row['note'], row['paid_time']), (entry['note'], '19:45'))
            self.assertEqual(set(row), base_fields | ({'subscription_platform', 'subscription_platform_label'} if row['category'] == 'subscription' else set()))
        self.assertEqual(body['annual_summary'], {'year': 2026, **body['summary'], 'count': 2})
        for private in ('Alice', 'A***', 'person', 'reference', 'private-slip', 'unresolved'):
            self.assertNotIn(private, str(body))
        self.assertEqual({row['reference'] for row in self.client.get(root + '?period=2026-11', headers=self.auth).json()['items']}, {'private-slip'})
        self.enable_modules()
        self.assertEqual(self.client.get(portal, headers=user).status_code, 404)

    def test_blank_payment_times_reach_the_portal_without_changing_selected_dates(self):
        self.enable_modules(operations=True, visibility={'operations': 'user'})
        self.set_basis()
        member = self.portal()
        root = '/_helper/api/admin/'
        day = '2025-05-09'
        entry = {'date': day, 'paid_time': None, 'direction': 'income', 'category': 'recharge', 'amount': '32'}
        cost = {'name': '网络', 'paid_at': day, 'category': 'network', 'currency': 'CNY', 'period': 'day',
                'original_amount': '12'}
        zone = ZoneInfo(self.config.timezone)
        start = datetime.now(zone)
        headers = {**self.auth, 'Idempotency-Key': 'blank-time-portal'}
        created = self.client.post(root + 'operations/entries', headers=headers, json=entry)
        self.assertEqual(created.status_code, 200, created.text)
        saved = self.client.put(root + 'pricing-settings', headers=self.auth, json={'cost_items': [cost]})
        self.assertEqual(saved.status_code, 200, saved.text)
        minutes = {start.strftime('%H:%M'), datetime.now(zone).strftime('%H:%M')}
        items = self.client.get('/_helper/api/portal/operations?period=2025-05', headers=member).json()['items']
        self.assertEqual(len(items), 2)
        self.assertEqual({row['date'] for row in items}, {day})
        times = {item['category']: item['paid_time'] for item in items}
        self.assertEqual(times, {'recharge': created.json()['paid_time'], 'network': saved.json()['cost_items'][0]['paid_time']})
        self.assertTrue(set(times.values()) <= minutes, times)

    def test_audit_without_query_params_is_still_a_bare_list_of_the_newest_200(self):
        self.store._db.execute("DELETE FROM audit")
        self.store._db.commit()
        for index in range(203):
            self.store.audit("fixture.action", f"target-{index}")
        response = self.client.get("/_helper/api/admin/audit", headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIsInstance(body, list)
        self.assertEqual(len(body), 200)
        ids = [row["id"] for row in body]
        self.assertEqual(ids, sorted(ids, reverse=True))
        self.assertEqual(ids[0], max(ids))  # the newest entries; the oldest three are not in the list
        self.assertEqual(body[0]["target"], "target-202")
        self.assertNotIn("target-0", str([row["target"] for row in body]))

    def test_audit_pagination_covers_every_row_once_in_order(self):
        self.store._db.execute("DELETE FROM audit")
        self.store._db.commit()
        for index in range(203):
            self.store.audit("fixture.action", f"target-{index}")
        first = self.client.get("/_helper/api/admin/audit?page=1&page_size=10", headers=self.auth)
        self.assertEqual(first.status_code, 200, first.text)
        body = first.json()
        self.assertEqual((body["page"], body["page_size"], body["total"], len(body["items"])), (1, 10, 203, 10))
        self.assertEqual([row["id"] for row in body["items"]], sorted((row["id"] for row in body["items"]), reverse=True))
        seen, sizes = [], []
        for page in range(1, 22):
            chunk = self.client.get(f"/_helper/api/admin/audit?page={page}&page_size=10", headers=self.auth).json()
            self.assertEqual((chunk["page"], chunk["page_size"], chunk["total"]), (page, 10, 203))
            seen.extend(row["id"] for row in chunk["items"])
            sizes.append(len(chunk["items"]))
        self.assertEqual((len(seen), len(set(seen)), sizes), (203, 203, [10] * 20 + [3]))
        self.assertEqual(seen, sorted(seen, reverse=True))  # no overlap and no gap across the whole range
        beyond = self.client.get("/_helper/api/admin/audit?page=99&page_size=10", headers=self.auth).json()
        self.assertEqual((beyond["items"], beyond["total"]), ([], 203))
        # one parameter alone takes the default for the other
        sized = self.client.get("/_helper/api/admin/audit?page_size=10", headers=self.auth).json()
        self.assertEqual((sized["page"], sized["page_size"]), (1, 10))
        paged = self.client.get("/_helper/api/admin/audit?page=2", headers=self.auth).json()
        self.assertEqual((paged["page"], paged["page_size"], len(paged["items"])), (2, 20, 20))
        # anchoring subsequent pages with max_id avoids duplicating rows when new entries arrive mid-traversal
        head_id = body["max_id"]
        self.assertEqual(head_id, body["items"][0]["id"])
        self.store.audit("fixture.concurrent", "new-1")
        self.store.audit("fixture.concurrent", "new-2")
        page2 = self.client.get(f"/_helper/api/admin/audit?page=2&page_size=10&max_id={head_id}", headers=self.auth).json()
        self.assertEqual((page2["total"], page2["max_id"]), (203, head_id))
        page1_ids = [row["id"] for row in body["items"]]
        page2_ids = [row["id"] for row in page2["items"]]
        self.assertFalse(set(page1_ids) & set(page2_ids))
        self.assertEqual(page2_ids[0], page1_ids[-1] - 1)
        # empty audit table reports total=0 and max_id=None
        self.store._db.execute("DELETE FROM audit")
        self.store._db.commit()
        empty_page = self.client.get("/_helper/api/admin/audit?page=1&page_size=10", headers=self.auth).json()
        self.assertEqual(empty_page, {"items": [], "page": 1, "page_size": 10, "total": 0, "max_id": None})

    def test_audit_pagination_rejects_invalid_params_without_echoing_input(self):
        self.store.audit("fixture.action", "target-0")
        # Pydantic errors carry an `input` member echoing the raw value; the sanitized response must not.
        for query, raw in (("page=0", "0"), ("page=-98765", "-98765"), ("page_size=0", "0"), ("page_size=101", "101"), ("max_id=0", "0"), ("max_id=-42", "-42")):
            with self.subTest(query=query):
                response = self.client.get(f"/_helper/api/admin/audit?{query}", headers=self.auth)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertNotIn('"input"', response.text)
                self.assertNotIn(raw, response.text)

    def test_health_is_public_and_has_no_configuration(self):
        response = self.client.get("/_helper/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertNotIn("upstream_url", response.json())

    def test_benchmark_document_allows_https_image_previews_without_expanding_other_policies(self):
        self.enable_modules(benchmark=True, ranking=True)
        for path in ("/_helper/features/benchmark", "/_helper/console"):
            response = self.client.get(path)
            self.assertIn("img-src 'self' data: https:;", response.headers["Content-Security-Policy"])
            self.assertIn("script-src 'self';", response.headers["Content-Security-Policy"])
            self.assertIn("connect-src 'self';", response.headers["Content-Security-Policy"])
            self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertIn("img-src 'self' data:;", self.client.get("/_helper/features/ranking").headers["Content-Security-Policy"])

    def test_enabled_schedule_ownership_conflicts_but_disabled_schedule_allowed(self):
        first = self.client.post("/_helper/api/admin/schedules", json=self.schedule(), headers=self.auth)
        self.assertEqual(first.status_code, 200, first.text)
        conflict = self.client.post("/_helper/api/admin/schedules", json=self.schedule(name="Overlap"), headers=self.auth)
        self.assertEqual(conflict.status_code, 409)
        inactive = self.client.post("/_helper/api/admin/schedules", json=self.schedule(name="Disabled", enabled=False), headers=self.auth)
        self.assertEqual(inactive.status_code, 200)
        response = self.client.put("/_helper/api/admin/schedules/" + str(inactive.json()["id"]), json=self.schedule(name="Disabled", enabled=True), headers=self.auth)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(len(self.store.list("schedules")), 2)

    def test_unknown_accounts_rejected_without_persisting_schedule(self):
        response = self.client.post("/_helper/api/admin/schedules", json=self.schedule(account_ids=[1, 12345]), headers=self.auth)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.store.list("schedules"), [])

    def test_invalid_windows_and_duplicate_ids_rejected(self):
        for changes in ({"end": "23:00"}, {"start": "25:00"}, {"weekdays": [7]}, {"account_ids": [1, 1]}, {"timezone": "unknown/place"}):
            with self.subTest(changes=changes):
                response = self.client.post("/_helper/api/admin/schedules", json=self.schedule(**changes), headers=self.auth)
                self.assertEqual(response.status_code, 422)

    def test_manual_toggle_requires_schedule_to_be_disabled(self):
        response = self.client.post("/_helper/api/admin/schedules", json=self.schedule(), headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.post("/_helper/api/admin/accounts/1/schedulable", json={"schedulable": True}, headers=self.auth).status_code, 409)
        self.assertEqual(self.upstream.writes, [])
        response = self.client.put("/_helper/api/admin/schedules/" + str(response.json()["id"]), json=self.schedule(enabled=False), headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.post("/_helper/api/admin/accounts/1/schedulable", json={"schedulable": True}, headers=self.auth).status_code, 200)
        self.assertEqual(self.upstream.writes, [("account", 1, True)])

    def test_enabled_rule_requires_smtp_and_only_one_enabled_rule(self):
        self.mailer.configured = False
        rule = {"name": "Inactive users", "enabled": True, "days": 30, "disable_after_email": True}
        rejected = self.client.post("/_helper/api/admin/rules", json=rule, headers=self.auth)
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json(), {"detail": "启用自动提醒规则前必须先就绪邮件服务：" + PROBLEM_TEXT["not_configured"]})
        self.assertEqual(self.store.list("rules"), [])
        self.assertEqual(self.client.post("/_helper/api/admin/rules", json=rule | {"enabled": False}, headers=self.auth).status_code, 200)
        self.mailer.configured = True
        self.assertEqual(self.client.post("/_helper/api/admin/rules", json=rule, headers=self.auth).status_code, 200)
        self.assertEqual(self.client.post("/_helper/api/admin/rules", json=rule | {"name": "Duplicate"}, headers=self.auth).status_code, 409)

    def test_administrator_status_change_is_blocked(self):
        response = self.client.post("/_helper/api/admin/users/99/status", json={"status": "disabled"}, headers=self.auth)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.upstream.writes, [])

    def test_unknown_user_role_cannot_be_disabled(self):
        self.upstream.users[0].pop("role")
        response = self.client.post("/_helper/api/admin/users/7/status", json={"status": "disabled"}, headers=self.auth)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.upstream.writes, [])

    def test_negative_ids_are_validation_errors(self):
        for path, body in (("/_helper/api/admin/accounts/-1/schedulable", {"schedulable": False}), ("/_helper/api/admin/users/-1/status", {"status": "disabled"}), ("/_helper/api/admin/users/-1/email", {"subject": "Hello", "body": "Message"})):
            with self.subTest(path=path):
                self.assertEqual(self.client.post(path, json=body, headers=self.auth).status_code, 422)
        self.assertEqual(self.upstream.writes, [])

    def test_manual_email_does_not_change_user_status_or_expose_mail_errors(self):
        response = self.client.post("/_helper/api/admin/users/7/email", json={"subject": "Hello", "body": "Your account"}, headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.mailer.sent, [("alice@example.test", "Hello", "Your account")])
        self.assertEqual(self.upstream.writes, [])
        self.mailer.error = RuntimeError("sensitive-smtp-password")
        response = self.client.post("/_helper/api/admin/users/7/email", json={"subject": "Hello", "body": "Your account"}, headers=self.auth)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("sensitive-smtp-password", response.text)
        self.assertNotIn("sensitive-smtp-password", str(self.store.audits()))

    def reminder_rule(self, **changes):
        return self.store.create("rules", {"name": "闲置通知", "subject": "{username} 的提醒", "body": "{email} 的余额 {balance}，已闲置 {days} 天",
                                           "days": 3, "enabled": False, "disable_after_email": True} | changes)

    def preview_reminder(self, rule, uid=7):
        return self.client.get(f"/_helper/api/admin/users/{uid}/reminder-preview", params={"rule_id": rule["id"]}, headers=self.auth)

    def send_reminder(self, preview, uid=7):
        return self.client.post(f"/_helper/api/admin/users/{uid}/reminder-test", headers=self.auth,
                                json={k: preview[k] for k in ("rule_id", "token")})

    def test_reminder_preview_is_render_only_and_tolerates_unusable_activity(self):
        rule = self.reminder_rule()
        self.upstream.users[0].update(balance=1.25, last_used_at="2000-01-01T00:00:00Z")
        with patch.object(self.mailer, "status", new_callable=AsyncMock) as mail_status:
            preview = self.preview_reminder(rule).json()
            token = preview.pop("token")
            self.assertRegex(token, "^[0-9a-f]{64}$")
            subject, body = reminder_mail(rule, self.upstream.users[0])
            self.assertEqual(preview, {"rule_id": rule["id"], "rule_name": rule["name"], "rule_enabled": False,
                                       "disable_after_email": True, "recipient": "alice@example.test", "subject": subject, "body": body,
                                       "idle": True, "last_used_at": "2000-01-01T00:00:00Z"})
            self.assertEqual(self.preview_reminder(rule).json()["token"], token)
            self.upstream.users[0]["last_used_at"] = "invalid timestamp"
            self.assertFalse(self.preview_reminder(rule).json()["idle"])
            self.upstream.users[0]["last_used_at"] = float('nan')
            malformed = self.preview_reminder(rule).json()
            self.assertEqual((malformed['idle'], malformed['last_used_at']), (False, None))
            with patch.object(self.upstream, "get_user", new_callable=AsyncMock, return_value=None):
                self.assertFalse(self.preview_reminder(rule).json()["idle"])
            mail_status.assert_not_awaited()
        self.assertEqual((self.mailer.sent, self.store.ledger_list(""), self.store.audits()), ([], {}, []))

    def test_reminder_test_checks_rule_mail_recipient_then_preview_and_redacts_failures(self):
        rule = self.reminder_rule()
        preview = self.preview_reminder(rule).json()
        self.mailer.configured = False
        response = self.send_reminder(preview)
        self.assertEqual((response.status_code, response.json()), (409, {"detail": PROBLEM_TEXT["not_configured"]}))
        self.mailer.configured = True
        for invalid in (None, "", "not-an-address", "a@test.invalid,b@test.invalid"):
            with self.subTest(invalid=invalid):
                self.upstream.users[0]["email"] = invalid
                response = self.send_reminder(self.preview_reminder(rule).json())
                self.assertEqual(response.status_code, 409, response.text)
        self.upstream.users[0].update(email=preview["recipient"], balance=2.50)
        response = self.send_reminder(preview)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "规则或用户资料在预览后发生了变化，请重新预览后再发送")
        self.mailer.error = RuntimeError("unredacted diagnostic")
        response = self.send_reminder(self.preview_reminder(rule).json())
        self.assertEqual((response.status_code, response.json()), (502, {"detail": SEND_FAILED}))
        audit = self.store.audits()
        self.assertEqual((len(audit), audit[0]["status"], audit[0]["detail"]), (1, "error", SEND_FAILED))
        self.assertNotIn("unredacted diagnostic", str(audit))
        self.store.delete("rules", rule["id"])
        self.mailer.configured = False
        self.assertEqual(self.preview_reminder(rule).status_code, 404)
        self.assertEqual(self.send_reminder(preview).status_code, 404)
        self.assertEqual((self.mailer.sent, self.store.ledger_list(""), self.upstream.writes), ([], {}, []))

    def test_reminder_rejects_header_addresses_with_invalid_smtp_domains_before_send(self):
        rule = self.reminder_rule()
        for address in ('user@#', 'user@-invalid.test', 'user@bad_.test', 'user@[not-an-ip]'):
            with self.subTest(address=address):
                self.upstream.users[0]['email'] = address
                self.assertEqual(self.send_reminder(self.preview_reminder(rule).json()).status_code, 409)
        self.assertEqual((self.mailer.sent, self.store.ledger_list(''), self.store.audits()), ([], {}, []))

    def test_reminder_does_not_use_a_mismatched_user_detail(self):
        rule = self.reminder_rule()
        preview = self.preview_reminder(rule).json()
        with patch.object(self.upstream, 'get_user', return_value=self.upstream.users[1]):
            wrong = self.preview_reminder(rule).json()
            self.assertEqual((wrong['recipient'], wrong['idle']), ('', False))
            self.assertEqual(self.send_reminder(preview).status_code, 409)
        self.assertEqual((self.mailer.sent, self.store.ledger_list(''), self.upstream.writes), ([], {}, []))

    def test_reminder_for_paused_rule_and_nonidle_admin_only_writes_a_last_success_marker(self):
        path = "/_helper/api/admin/reminder-marks"
        self.assertEqual(self.client.get(path, headers=self.auth).json(), {"marks": {}})
        for name in ("第一次", "第二次"):
            rule = self.reminder_rule(name=name)
            preview = self.preview_reminder(rule, 99).json()
            self.assertFalse(preview["idle"])
            self.assertFalse(preview["rule_enabled"])
            # Test sends record scoped mail rows only; they never touch the ledger at all
            # (legacy reminder-test:user:* rows are pre-upgrade leftovers merged read-side).
            with (patch.object(self.store, 'ledger_get', wraps=self.store.ledger_get) as get,
                  patch.object(self.store, 'ledger_list', wraps=self.store.ledger_list) as scan,
                  patch.object(self.store, 'ledger_set', wraps=self.store.ledger_set) as put):
                sent = self.send_reminder(preview, 99)
                get.assert_not_called()
                scan.assert_not_called()
                put.assert_not_called()
            self.assertEqual(sent.status_code, 200, sent.text)
            at = sent.json()["at"]
            self.assertEqual(sent.json(), {"ok": True, "at": at})
            self.assertIsNotNone(datetime.fromisoformat(at).tzinfo)
            self.assertEqual(self.mailer.sent[-1], (preview["recipient"], preview["subject"], preview["body"]))
            self.assertEqual(self.store.audits()[0]["action"], "rule.test_email")
            self.assertEqual(self.store.get("rules", rule["id"]), rule)
            self.mailer.error = RuntimeError("failed resend")
            self.assertEqual(self.send_reminder(preview, 99).status_code, 502)
            self.mailer.error = None
            self.assertEqual(self.client.delete(f"/_helper/api/admin/rules/{rule['id']}", headers=self.auth).status_code, 200)
            self.assertEqual(self.client.get(path, headers=self.auth).json(), {
                "marks": {"99": {"rule_id": rule["id"], "rule_name": name, "at": at}}})
        self.assertEqual((self.store.ledger_list("rule:"), self.upstream.writes), ({}, []))
        self.assertEqual(len(self.mailer.sent), 2)

    def test_completed_test_and_tick_never_suppress_each_other(self):
        rule = self.reminder_rule(enabled=True)
        now = datetime.now(timezone.utc)
        self.upstream.users[0]["last_used_at"] = (now - timedelta(days=4)).isoformat()
        self.upstream.users[1]["last_used_at"] = now.isoformat()
        # The scheduled tick must still act on the idle user after a completed test.
        self.assertEqual(self.send_reminder(self.preview_reminder(rule).json()).status_code, 200)
        self.client.portal.call(self.app.state.engine.tick, now)
        self.assertEqual(self.upstream.writes, [("user", 7, "disabled")])
        self.assertEqual(len(self.mailer.sent), 2)
        scheduled = self.store.ledger_list("rule:")
        self.assertEqual([v["status"] for v in scheduled.values()], ["done"])
        # A finished scheduled send does not suppress a test, nor does the other user's recent activity.
        for uid in (7, 8):
            preview = self.preview_reminder(rule, uid).json()
            if uid == 8:
                self.assertFalse(preview["idle"])
            self.assertEqual(self.send_reminder(preview, uid).status_code, 200)
        self.assertEqual(len(self.mailer.sent), 4)
        self.assertEqual(self.upstream.writes, [("user", 7, "disabled")])
        self.assertEqual(self.store.ledger_list("rule:"), scheduled)

    def test_reminder_routes_require_admin_and_validate_ids_fields_and_rate_limit(self):
        rule = self.reminder_rule()
        body = {"rule_id": rule["id"], "token": "old"}
        portal = self.portal()
        base = "/_helper/api/admin/users"
        for method, url, kwargs in (("GET", f"{base}/7/reminder-preview?rule_id=1", {}),
                                    ("POST", f"{base}/7/reminder-test", {"json": body}),
                                    ("GET", "/_helper/api/admin/reminder-marks", {})):
            self.assertEqual(self.client.request(method, url, headers=portal, **kwargs).status_code, 401)
        for uid, rid in ((0, 1), (7, -1)):
            self.assertEqual(self.client.get(f"{base}/{uid}/reminder-preview?rule_id={rid}", headers=self.auth).status_code, 422)
            self.assertEqual(self.client.post(f"{base}/{uid}/reminder-test", json=body | {"rule_id": rid}, headers=self.auth).status_code, 422)
        for invalid in ({"extra": 1}, {"token": ""}, {"token": "x" * 65}):
            self.assertEqual(self.client.post(f"{base}/7/reminder-test", json=body | invalid, headers=self.auth).status_code, 422)
        for _ in range(10):
            self.assertEqual(self.send_reminder(body).status_code, 409)
        self.assertEqual(self.send_reminder(body).status_code, 429)

    def smtp_client(self, *, host="smtp.example.test", sender="sender@example.test", username="smtp-account", **legacy):
        self.upstream.settings_data.update(smtp_host=host, smtp_from_email=sender, smtp_username=username,
                                           smtp_from_name="", smtp_use_tls=True, smtp_port=587)
        app = create_app(replace(self.config, **legacy), upstream=self.upstream, store=Store(":memory:"), background=False)
        return TestClient(app, headers=self.auth)

    def test_status_reports_mail_source_and_problem_without_exposing_settings(self):
        keys = ("mail_configured", "mail_source", "mail_problem", "mail_problem_text")
        legacy = {"smtp_host": "legacy.example.test", "smtp_from_addr": "legacy@example.test",
                  "smtp_user": "legacy-login", "smtp_password": "unit-test-only-value"}
        for config, source, problem in [
            ({"host": "", "sender": ""}, None, "not_configured"),
            ({"host": "", "sender": "", "smtp_from_addr": "legacy@example.test"}, None, "not_configured"),
            ({"host": "", "sender": "", **legacy}, "legacy", None),
            ({"username": ""}, "upstream", None),
        ]:
            with self.subTest(source=source, problem=problem), self.smtp_client(**config) as client:
                response = client.get("/_helper/api/admin/status")
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertEqual(tuple(data[k] for k in keys), (problem is None, source, problem, PROBLEM_TEXT.get(problem)))
                self.assertNotIn("smtp_host_set", data)
                self.assertNotIn("smtp_from_set", data)
                for value in (*legacy.values(), "smtp.example.test", "sender@example.test", "smtp-account"):
                    self.assertNotIn(value, response.text)

    def test_status_survives_settings_or_vault_failure(self):
        path = "/_helper/api/admin/status"
        with self.smtp_client() as client:
            client.app.state.store.set_setting(SMTP_SETTING, "unreadable")
            response = client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["mail_configured"])
            self.assertEqual(response.json()["mail_problem"], "vault_unavailable")
            self.assertTrue(client.get("/_helper/api/admin/smtp-settings").json()["password_saved"])
        with self.smtp_client() as client:
            self.upstream.settings = AsyncMock(side_effect=RuntimeError("private configuration"))
            response = client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["mail_problem"], "settings_unavailable")
            self.assertNotIn("private configuration", response.text)
        self.mailer.status = AsyncMock(side_effect=RuntimeError("unexpected private detail"))
        response = self.client.get(path, headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["mail_problem_text"], PROBLEM_TEXT["settings_unavailable"])
        self.assertNotIn("unexpected private detail", response.text)

    def test_smtp_status_never_forwards_extra_or_malformed_adapter_fields(self):
        leak = 'private-adapter-diagnostic'
        for status, problem in (({'configured': False, 'source': 'upstream', 'problem': 'secret_mismatch',
                                  'problem_text': leak, 'account': leak}, 'secret_mismatch'),
                                ({'configured': False, 'source': leak, 'problem': leak}, 'settings_unavailable'),
                                (None, 'settings_unavailable')):
            with self.subTest(problem=problem):
                self.mailer.status = AsyncMock(return_value=status)
                for route, prefix in [('smtp-settings', ''), ('status', 'mail_')]:
                    response = self.client.get('/_helper/api/admin/' + route, headers=self.auth)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()[prefix + 'problem_text'], PROBLEM_TEXT[problem])
                    self.assertNotIn(leak, response.text)

    def test_smtp_routes_require_admin_and_redact_invalid_input(self):
        path = "/_helper/api/admin/smtp-settings"
        body = {"password": "invalid-private\nvalue"}
        for method, url in [("GET", path), ("PUT", path), ("DELETE", path), ("POST", path + "/test")]:
            with self.subTest(method=method):
                response = self.client.request(method, url, json=body if method == "PUT" else None)
                self.assertEqual(response.status_code, 401)
        response = self.client.put(path, headers=self.auth, json=body)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("invalid-private", response.text)
        response = self.client.put(path, headers=self.auth, json={"invalid-private-field-name": "bad"})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("invalid-private", response.text)
        self.assertNotIn("invalid-private", str(self.store.audits()))
        self.assertIsNone(self.store.get_setting(SMTP_SETTING))

    def test_smtp_settings_save_test_and_delete(self):
        path = "/_helper/api/admin/smtp-settings"
        missing = {"configured": False, "source": "upstream", "problem": "password_missing",
                   "problem_text": PROBLEM_TEXT["password_missing"], "password_saved": False}
        ready = {"configured": True, "source": "upstream", "problem": None, "problem_text": None, "password_saved": True}
        with self.smtp_client() as client, patch("helper.mailer.smtplib.SMTP") as smtp, \
                patch("helper.mailer.smtplib.SMTP_SSL") as implicit, self.assertLogs(level=logging.DEBUG) as logs:
            self.assertEqual(client.get(path).json(), missing)
            rejected = client.post(path + "/test")
            self.assertEqual(rejected.status_code, 409)
            self.assertEqual(rejected.json(), {"detail": missing["problem_text"]})
            smtp.assert_not_called()
            saved = client.put(path, json={"password": "private-test-value"})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json(), ready)
            self.assertEqual(client.get(path).json(), ready)
            tested = client.post(path + "/test")
            self.assertEqual(tested.status_code, 200)
            self.assertEqual(tested.json(), {"ok": True, "problem": None, "problem_text": None})
            implicit.assert_not_called()
            connection = smtp.return_value.__enter__.return_value
            connection.login.assert_called_once_with("smtp-account", "private-test-value")
            connection.send_message.assert_not_called()
            smtp.side_effect = OSError("private-test-value")
            tested = client.post(path + "/test")
            self.assertEqual(tested.status_code, 200)
            self.assertEqual(tested.json(), {"ok": False, "problem": "connection_failed",
                                             "problem_text": PROBLEM_TEXT["connection_failed"]})
            self.upstream.settings_data["smtp_username"] = "different-account"
            # Observe the next status refresh without actually waiting for the Mailer's 30s TTL.
            with patch("helper.mailer.monotonic", return_value=float("inf")):
                changed = client.get(path).json()
            self.assertTrue(changed["password_saved"])
            self.assertEqual(changed["problem"], "secret_mismatch")
            # The test must resolve once, afresh, even if the status cache is stale.
            with patch.object(self.upstream, 'settings', wraps=self.upstream.settings) as read:
                refused = client.post(path + '/test')
                self.assertEqual(refused.status_code, 409)
                self.assertEqual(refused.json(), {'detail': PROBLEM_TEXT['secret_mismatch']})
                read.assert_awaited_once()
            deleted = client.delete(path)
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(deleted.json(), {"ok": True})
            self.assertEqual(client.get(path).json(), missing)
            history = client.app.state.store.audits()
            self.assertEqual([a["detail"] for a in history], ["", ""])
            for private in ("smtp.example.test", "smtp-account", "private-test-value", "different-account"):
                self.assertNotIn(private, str(history))
                self.assertNotIn(private, str(changed))
                self.assertNotIn(private, '\n'.join(logs.output))

    def test_smtp_save_refuses_unsigned_or_unavailable_configuration(self):
        path = "/_helper/api/admin/smtp-settings"
        with self.smtp_client(username="") as client:
            response = client.put(path, json={"password": "unused-value"})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json(), {"detail": "sub2api 的 SMTP 未启用账号登录，无需填写密码"})
            self.upstream.settings = AsyncMock(side_effect=RuntimeError("private upstream error"))
            response = client.put(path, json={"password": "unused-value"})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json(), {"detail": PROBLEM_TEXT["settings_unavailable"]})
            self.assertIsNone(client.app.state.store.get_setting(SMTP_SETTING))
            self.assertEqual(client.app.state.store.audits(), [])

    def test_manual_mail_failure_distinguishes_preflight_from_delivery(self):
        path = "/_helper/api/admin/users/7/email"
        message = {"subject": "Hi", "body": "Hello"}
        self.mailer.configured = False
        response = self.client.post(path, json=message, headers=self.auth)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"detail": PROBLEM_TEXT["not_configured"]})
        self.mailer.configured = True
        for failure in (MailNotSent("settings_unavailable"), MailDeliveryError(retryable=True), MailDeliveryError()):
            self.mailer.error = failure
            response = self.client.post(path, json=message, headers=self.auth)
            self.assertEqual(response.status_code, 502)
            self.assertEqual(response.json(), {"detail": "SMTP 发送失败，请检查配置；未更改用户状态"})
        self.assertEqual(self.mailer.sent, [])
        self.assertEqual(self.upstream.writes, [])

    def test_portal_token_does_not_authorize_admin_endpoints(self):
        portal = self.portal()
        self.assertEqual(self.client.get("/_helper/api/admin/status", headers=portal).status_code, 401)
        self.assertEqual(self.client.get("/_helper/api/portal/modules", headers=self.auth).status_code, 401)
        self.assertEqual(self.client.get("/_helper/api/portal/modules", headers=portal).status_code, 200)
        self.assertTrue(all(token == "user-jwt" for token in self.upstream.profile_tokens))
        self.assertNotIn("user-jwt", str(self.store.audits()))

    def test_disabled_user_and_bound_upstream_sessions_rejected(self):
        self.upstream.users[0]["status"] = "disabled"
        self.assertEqual(self.client.post("/_helper/api/portal/session", json={"token": "user-jwt"}).status_code, 403)
        self.upstream.settings_data["session_binding_enabled"] = True
        count = len(self.upstream.profile_tokens)
        self.assertEqual(self.client.post("/_helper/api/portal/session", json={"token": "other-user-jwt"}).status_code, 409)
        self.assertEqual(len(self.upstream.profile_tokens), count)

    def test_malformed_profile_cannot_create_a_portal_session(self):
        for profile in ({"username": "unconfirmed"}, {"id": 7, "role": "user"}, {"id": -1, "role": "user", "status": "active"}, None):
            with self.subTest(profile=profile):
                self.upstream.profile = AsyncMock(return_value=profile)
                response = self.client.post("/_helper/api/portal/session", json={"token": "user-jwt"})
                self.assertEqual(response.status_code, 502)
                self.assertNotIn("session", response.json())

    @staticmethod
    def usage(model, paid, input_tokens=0, output_tokens=0, cache_read=0, cache_write=0, **changes):
        return {"model": model, "requests": 3, "input_tokens": input_tokens, "output_tokens": output_tokens,
                "cache_read_tokens": cache_read, "cache_creation_tokens": cache_write,
                "total_tokens": input_tokens + output_tokens + cache_read + cache_write,
                "cost": paid * 2, "actual_cost": paid, "account_cost": 99.0} | changes

    def set_basis(self, credits="10", rate="7.2"):
        response = self.client.put("/_helper/api/admin/price-comparison", headers=self.auth,
                                   json={"credits_per_cny": credits, "cny_per_usd": rate})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_user_models_use_group_stats_and_expose_official_vs_effective_prices(self):
        self.enable_modules(pricing=True)
        self.store.set_setting("pricing_settings", {"model_prices": {"gpt-sample": {"input": "9"}}})
        response = self.client.get("/_helper/api/portal/models?start_date=2026-11-01&end_date=2026-11-17&group_id=3", headers=self.portal())
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(self.upstream.model_tokens, [None])
        self.assertEqual(self.upstream.model_groups, [3])
        self.assertEqual(body["groups"], [{"id": 3, "name": "OpenAI 主力", "platform": "openai", "subscription_type": "standard"}])
        row, = body["models"]
        self.assertEqual(row["model"], "gpt-sample")
        self.assertEqual((row["cost"], row["actual_cost"], row["multiplier"]), (2.0, 1.0, 0.5))
        self.assertEqual(row["official"], {"input": 1.0, "output": 4.0, "cache_read": 0.1, "cache_write": 2.0}, "the entered price yields to the public one")
        self.assertEqual(row["actual"], {"input": 0.5, "output": 2.0, "cache_read": 0.05, "cache_write": 1.0})
        raw = {"rows": 1, "actual_cost": "1.00", "reference_usd": "0.0038", "site_cny": None, "reference_cny": None,
               "difference_cny": None, "percent": None}
        self.assertEqual((row["price_source"], row["comparison"]), ("catalog", {
            "source": "catalog", "status": "no_basis", "site_cny": None, "reference_usd": "0.0038", "reference_cny": None,
            "difference_cny": None, "percent": None, "missing": {"site_cny": "未设额度兑换率", "reference_cny": "未设美元汇率"}}), "without a basis the raw deduction and the USD estimate remain")
        self.assertEqual(body["comparison"], {"basis": None, "reference_at": None, "official": raw, "custom": None, "excluded": 0, "scope": "standard"})
        self.assertEqual(body['summary'], {'rows': 1, 'actual_cost': '1.00', 'net': None, 'coverage': 'ok',
                                           'unpriced': 0, 'estimated': 0})
        self.assertIsNone(body['group_estimate'])
        for hidden in ('"account_cost"', '"balance"', '"invalid"', '"fixed_cost"'):
            self.assertNotIn(hidden, response.text, "no profit, no account cost, no partial-zero flags")
        self.assertEqual(self.client.get("/_helper/api/admin/analytics/models", headers=self.auth).status_code, 200)
        self.assertEqual(self.upstream.model_tokens, [None, None])

    def test_pricing_totals_are_site_wide_for_members_and_admin_in_the_same_group(self):
        self.enable_modules(pricing=True)
        self.set_basis('10', '10')
        own = self.usage('gpt-sample', 70, input_tokens=1_000_000, requests=3)
        other = self.usage('gpt-sample', 120, input_tokens=2_000_000, requests=7)
        all_users = self.usage('gpt-sample', 190, input_tokens=3_000_000, requests=10,
                               user_id=7, email='private@example.test', username='private-user',
                               upstream_model='private-alias', diagnostic='private-error', account_id=9)
        b_only = self.usage('b-only-model', 50, input_tokens=1_000_000, requests=1)
        self.catalog.models['b-only-model'] = self.catalog.models['gpt-sample']

        async def grouped(start, end, token=None, group_id=None, *, balance_only=False):
            self.assertEqual(group_id, 3)
            self.assertTrue(balance_only)
            return {'models': {'user-jwt': [own], 'other-user-jwt': [other, b_only], None: [all_users, b_only]}[token]}

        self.upstream.models = grouped
        for token in ('user-jwt', 'other-user-jwt', 'admin-jwt'):
            headers = self.portal(token)
            for query in ('', '?group_id=3'):
                with self.subTest(token=token, query=query):
                    response = self.client.get('/_helper/api/portal/models' + query, headers=headers)
                    self.assertEqual(response.status_code, 200, response.text)
                    data = response.json()
                    rows = {item['model']: item for item in data['models']}
                    self.assertEqual(set(rows), {'gpt-sample', 'b-only-model'})
                    row = rows['gpt-sample']
                    self.assertEqual((row['requests'], row['total_tokens'], row['actual_cost']),
                                     (10, 3_000_000, 190))
                    self.assertEqual(data['group_id'], 3)
                    self.assertEqual(row['comparison']['difference_cny'], '-11.00')
                    self.assertEqual(data['comparison']['official']['difference_cny'], '-16.00')
                    self.assertEqual(data['summary']['actual_cost'], '240.00')
                    estimate = data['group_estimate']
                    self.assertEqual((estimate['actual_credits'], estimate['actual_cny']), ('240.00', '24.00'))
                    self.assertIsNone(estimate['monthly_cny'])
                    self.assertIsNone(estimate['status'])
                    self.assertIn('未配置', estimate['reason'])
                    for private in ('group_meter', 'account_cost', 'account_id', 'user_id', 'email', 'username',
                                    'upstream_model', 'private-', 'diagnostic', 'allocations'):
                        self.assertNotIn(private, response.text)

    def test_price_picker_needs_no_key_and_bills_the_recorded_group_for_all_users(self):
        self.enable_modules(pricing=True)
        group = {'platform': 'openai', 'subscription_type': 'standard', 'is_exclusive': False, 'status': 'active'}
        directory = [dict(group, id=i, name=f'公开组 {i}') for i in (2, 3, 4)]
        self.upstream.available_group_rows = AsyncMock(return_value=directory)
        self.upstream.list_groups = AsyncMock(return_value=[dict(g, i18n={'zh-CN': {'name': g['name']+'（中文）'}}) for g in directory])
        self.upstream.user_key_group_ids = AsyncMock(return_value=set())
        # Recorded owner, key id, group at billing time, count; key 98 later moved from 3 to 4.
        logs = [(8, 99, 2, 9), (7, 97, 3, 2), (7, 98, 3, 3), (7, 98, 4, 4), (8, 99, 3, 11)]
        async def usage(start, end, token=None, group_id=None, *, balance_only=False):
            self.assertTrue(balance_only)
            count = sum(n for actor, key, billed_group, n in logs if billed_group == group_id and (token is None or actor == 7))
            return {'models': [self.usage('price-test-model', count, requests=count)]}
        self.upstream.models = AsyncMock(side_effect=usage)
        endpoint = '/_helper/api/portal/models'; member = self.portal()
        for suffix, wanted, count in [('', 2, 9), ('?group_id=3', 3, 16), ('?group_id=4', 4, 4)]:
            body = self.client.get(endpoint + suffix, headers=member).json()
            self.assertEqual([(g['id'], g['name']) for g in body['groups']], [(2, '公开组 2'), (3, '公开组 3'), (4, '公开组 4')])
            self.assertEqual((body['group_id'], body['models'][0]['requests']), (wanted, count))
            self.assertNotIn('group_meter', body)
            self.upstream.available_group_rows.assert_awaited_with('user-jwt', accept_language=None)
            self.assertIsNone(self.upstream.models.await_args.kwargs['token'])
        self.upstream.user_key_group_ids.assert_not_awaited()
        self.upstream.models.reset_mock()
        for gid in (97, 999):
            self.assertEqual(self.client.get(f'{endpoint}?group_id={gid}', headers=member).status_code, 403)
        self.upstream.models.assert_not_awaited()
        for path, headers in [(endpoint, self.portal('admin-jwt')), ('/_helper/api/admin/analytics/models', self.auth)]:
            data = self.client.get(path+'?group_id=3', headers={**headers, 'X-Locale': 'zh-CN'}).json()
            self.assertEqual([g['name'] for g in data['groups']], ['公开组 2（中文）', '公开组 3（中文）', '公开组 4（中文）'])
            self.assertEqual(data['models'][0]['requests'], 16)

    def test_public_group_still_has_to_be_available_to_this_user(self):
        self.enable_modules(pricing=True)
        self.upstream.list_groups = AsyncMock(return_value=[{"id": 4, "name": "Restricted public", "status": "active",
                                                             "subscription_type": "standard", "is_exclusive": False}])
        self.assertEqual(self.client.get("/_helper/api/portal/models?group_id=4", headers=self.portal()).status_code, 403)
        self.assertEqual(self.client.get("/_helper/api/portal/models?group_id=0", headers=self.portal()).status_code, 422)
        self.assertEqual(self.upstream.model_tokens, [])
        self.upstream.list_groups.assert_not_awaited()
        response = self.client.get("/_helper/api/portal/models?group_id=4", headers=self.portal("admin-jwt"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.upstream.model_tokens, [None])
        self.assertEqual(response.json()["group_id"], 4)

    def test_models_without_catalog_entry_show_no_official_price(self):
        self.enable_modules(pricing=True)
        self.catalog.models = {"other-model": self.catalog.models["gpt-sample"]}
        row = self.client.get("/_helper/api/portal/models?group_id=3", headers=self.portal()).json()["models"][0]
        self.assertIsNone(row["official"])
        self.assertIsNone(row["actual"])
        self.assertEqual(row["comparison"], {"source": None, "status": "unpriced", "site_cny": None, "reference_usd": None,
                                             "reference_cny": None, "difference_cny": None, "percent": None,
                                             "missing": {"reference_cny": "未收录参考价", "site_cny": "未设额度兑换率"}})

    def test_the_same_usage_is_compared_in_cny_under_the_current_basis(self):
        self.enable_modules(pricing=True)
        basis = self.set_basis("10", "7.20")
        self.upstream.models = AsyncMock(return_value={"models": [self.usage("gpt-sample", 72, input_tokens=1_000_000, output_tokens=62_500)]})
        body = self.client.get("/_helper/api/portal/models?group_id=3", headers=self.portal()).json()
        self.assertEqual(body["models"][0]["comparison"], {"source": "catalog", "status": "ok", "site_cny": "7.20", "reference_usd": "1.25",
                                                           "reference_cny": "9.00", "difference_cny": "-1.80", "percent": "-20.00"})
        self.assertEqual(body["comparison"]["basis"], basis, "the response names the basis it converted with, and when it took effect")
        self.assertEqual(body["comparison"]["official"], {"rows": 1, "actual_cost": "72.00", "reference_usd": "1.25", "site_cny": "7.20",
                                                          "reference_cny": "9.00", "difference_cny": "-1.80", "percent": "-20.00"})
        self.assertEqual(self.upstream.models.await_args.kwargs, {"token": None, "group_id": 3, "balance_only": True},
                         "compare the group's balance usage, not historical subscriptions on the same group")

    def test_pricing_accepts_only_active_public_standard_groups_even_for_admins(self):
        self.enable_modules(pricing=True)
        base = {"name": "按量", "platform": "openai", "status": "active", "subscription_type": "standard", "is_exclusive": False}
        self.upstream.user_key_group_ids = AsyncMock(return_value=set(range(1, 12)))
        excluded = [base | {"id": 1, "subscription_type": "subscription"}, base | {"id": 2, "is_exclusive": True},
                    base | {"id": 3, "status": "inactive"}, base | {"id": 4, "is_exclusive": 0},
                    {k: v for k, v in (base | {"id": 5}).items() if k != "is_exclusive"},
                    base | {"id": 6, "subscription_type": None}, base | {"id": 7, "status": None}, base | {"id": 2**63}]
        for path, headers in (("/_helper/api/portal/models", self.portal()),
                              ("/_helper/api/portal/models", self.portal("admin-jwt")),
                              ("/_helper/api/admin/analytics/models", self.auth)):
            with self.subTest(path=path, ordinary=headers != self.auth):
                rows = excluded + [base | {"id": 11}, base | {"id": 10}]
                self.upstream.available_group_rows = AsyncMock(return_value=rows)
                self.upstream.list_groups = AsyncMock(return_value=rows)
                self.upstream.models = AsyncMock(return_value={"models": []})
                for group_id in [item["id"] for item in excluded] + [999]:
                    denied = self.client.get(f"{path}?group_id={group_id}", headers=headers)
                    self.assertEqual(denied.status_code, 403, denied.text)
                self.upstream.models.assert_not_awaited()
                for query, chosen in (("", 11), ("?group_id=10", 10)):
                    body = self.client.get(path + query, headers=headers).json()
                    self.assertEqual(([g["id"] for g in body["groups"]], body["group_id"]), ([11, 10], chosen))
                    self.assertEqual(self.upstream.models.await_args.kwargs["group_id"], chosen)
                    self.assertIs(self.upstream.models.await_args.kwargs["balance_only"], True)
                del rows[len(excluded):]
                self.upstream.models.reset_mock()
                body = self.client.get(path, headers=headers).json()
                self.assertEqual((body["groups"], body["group_id"], body["models"]), ([], None, []))
                self.upstream.models.assert_not_awaited()

    def test_public_and_entered_prices_are_compared_apart_and_totals_sum_amounts(self):
        self.enable_modules(pricing=True)
        basis = self.set_basis()
        self.catalog.ensure = AsyncMock(return_value=True)
        self.catalog.reference_at = "2026-12-01T00:00:00+00:00"
        self.store.set_setting("pricing_settings", {"model_prices": {"local": {"input": "1.5", "output": "2"}}})
        self.upstream.models = AsyncMock(return_value={"models": [
            self.usage("gpt-sample", 72, input_tokens=1_000_000, output_tokens=62_500), self.usage("local", 30, input_tokens=1_000_000, output_tokens=1_000_000),
            self.usage("unknown", 5), self.usage("gpt-sample", 1, input_tokens=-1)]})
        admin = self.client.get("/_helper/api/portal/models?group_id=3", headers=self.portal("admin-jwt"))
        self.assertNotIn('"account_cost"', admin.text)
        body = admin.json()
        public, entered, unknown, broken = body["models"]
        self.assertEqual((public["price_source"], public["official"], public["comparison"]["status"]), ("catalog", {"input": 1.0, "output": 4.0, "cache_read": 0.1, "cache_write": 2.0}, "ok"))
        self.assertNotIn("custom", public)
        self.assertEqual((entered["price_source"], entered["official"], entered["custom"], entered["actual"], entered["comparison"]["difference_cny"]),
                         ("custom", None, {"input": 1.5, "output": 2.0, "cache_read": None, "cache_write": None},
                          {"input": 0.75, "output": 1.0, "cache_read": None, "cache_write": None}, "-22.20"))
        self.assertEqual((unknown["price_source"], unknown["comparison"]["status"]), (None, "unpriced"))
        self.assertEqual(broken["comparison"], {"source": "catalog", "status": "invalid", "site_cny": "0.10", "reference_usd": None,
                                                "reference_cny": None, "difference_cny": None, "percent": None,
                                                "missing": {"reference_cny": "Token 用量不全或无效"}},
                         "unreadable counts are not a free request and never a partial sum")
        for row in body["models"]:
            for retired in ("standard", "balance", "invalid", "incomplete"):
                self.assertNotIn(retired, row)
        self.assertEqual(body["summary"], {"rows": 4, "unpriced": 1, "estimated": 0, "actual_cost": "102.00", "net": None, "coverage": "ok"})
        self.assertEqual(body["comparison"], {"basis": basis, "break_even_credits_per_usd": "72", "reference_at": "2026-12-01T00:00:00+00:00", "excluded": 2, "scope": "standard",
                                              "excluded_usage": {"actual_cost": "6.00", "site_cny": "0.60"},
                                              "official": {"rows": 1, "actual_cost": "72.00", "reference_usd": "1.25", "site_cny": "7.20", "reference_cny": "9.00",
                                                           "difference_cny": "-1.80", "percent": "-20.00"},
                                              "custom": {"rows": 1, "actual_cost": "30.00", "reference_usd": "3.50", "site_cny": "3.00", "reference_cny": "25.20",
                                                         "difference_cny": "-22.20", "percent": "-88.10"}})
        user = self.client.get("/_helper/api/portal/models?group_id=3", headers=self.portal())
        self.assertEqual(user.json(), body, 'identical directory and usage give identical portal responses')

    def test_a_used_category_without_a_reference_price_excludes_the_whole_row(self):
        self.enable_modules(pricing=True)
        self.set_basis()
        self.catalog.ensure = AsyncMock(return_value=True)
        self.store.set_setting("pricing_settings", {"model_prices": {"out-only": {"output": "2"}, "both": {"output": "2"}}})
        self.upstream.models = AsyncMock(return_value={"models": [self.usage("out-only", 30, output_tokens=1_000_000),
                                                                  self.usage("both", 30, input_tokens=1_000_000, output_tokens=1_000_000)]})
        body = self.client.get("/_helper/api/portal/models?group_id=3", headers=self.portal("admin-jwt")).json()
        rows = {row["model"]: row for row in body["models"]}
        priced, unpriced_input = rows["out-only"], rows["both"]
        self.assertEqual((priced["comparison"]["status"], priced["comparison"]["difference_cny"]), ("ok", "-11.40"))
        self.assertEqual(unpriced_input["comparison"], {"source": "custom", "status": "incomplete", "site_cny": "3.00", "reference_usd": None,
                                                        "reference_cny": None, "difference_cny": None, "percent": None,
                                                        "missing": {"reference_cny": "缺少已用 Token 类别的单价"}}, "the priced output is not summed alone")
        self.assertEqual(body["summary"], {"rows": 2, "unpriced": 0, "estimated": 1, "actual_cost": "30.00", "net": None, "coverage": "ok"})
        self.assertEqual(body["comparison"]["custom"], {"rows": 1, "actual_cost": "30.00", "reference_usd": "2.00", "site_cny": "3.00",
                                                        "reference_cny": "14.40", "difference_cny": "-11.40", "percent": "-79.17"})
        self.assertEqual((body["comparison"]["official"], body["comparison"]["excluded"]), (None, 1))

    def test_an_unreadable_catalog_falls_back_to_entered_prices_which_stay_apart(self):
        self.enable_modules(pricing=True)
        self.set_basis()
        self.catalog.ensure = AsyncMock(return_value=False)
        self.store.set_setting("pricing_settings", {"model_prices": {"local": {"input": "1.5", "output": "2"}}})
        self.upstream.models = AsyncMock(return_value={"models": [self.usage("gpt-sample", 72, input_tokens=1_000_000), self.usage("LOCAL", 30, input_tokens=1_000_000, output_tokens=1_000_000),
                                                                  self.usage("unknown", 5)]})
        body = self.client.get("/_helper/api/portal/models?group_id=3", headers=self.portal("admin-jwt")).json()
        self.assertFalse(body["catalog"])
        public_model, local, unknown = body["models"]
        self.assertEqual([row["price_source"] for row in body["models"]], [None, "custom", None])
        self.assertEqual([row["comparison"]["status"] for row in body["models"]], ["unavailable", "ok", "unavailable"])
        self.assertIsNone(public_model["official"])
        self.assertEqual((local["comparison"]["difference_cny"], local["comparison"]["percent"]), ("-22.20", "-88.10"))
        self.assertEqual(body["summary"], {"rows": 3, "unpriced": None, "estimated": 0, "actual_cost": "30.00", "net": None, "coverage": "unavailable"})
        self.assertEqual(body["comparison"], {"basis": self.store.get_setting("price_basis"), "break_even_credits_per_usd": "72", "reference_at": None, "excluded": 2, "scope": "standard",
                                              "excluded_usage": {"actual_cost": "77.00", "site_cny": "7.70"},
                                              "official": None, "custom": {"rows": 1, "actual_cost": "30.00", "reference_usd": "3.50", "site_cny": "3.00",
                                                                          "reference_cny": "25.20", "difference_cny": "-22.20", "percent": "-88.10"}})

    def test_console_analytics_match_the_portal_and_keep_upstream_fields(self):
        self.enable_modules(pricing=True)
        self.set_basis()
        self.catalog.ensure = AsyncMock(return_value=True)
        self.store.set_setting("pricing_settings", {"model_prices": {"local": {"input": "1.50"}}})
        stat = {"actual_cost": 7, "cost": 10, "account_cost": 99, "input_tokens": 1_000_000, "output_tokens": 100,
                "cache_creation_tokens": 0, "cache_read_tokens": 0, "requests": 17, "total_tokens": 1_000_100, "extra_field": {"future": [1]}}
        stats = [stat | {"model": name} for name in ("gpt-sample", "local", "unknown")]
        self.upstream.models = AsyncMock(return_value={"models": stats, "scope": "admin"})
        default = self.client.get("/_helper/api/admin/analytics/models", headers=self.auth).json()
        self.assertEqual(default["group_id"], 3)
        self.assertEqual(default["groups"], [{"id": 3, "name": "OpenAI 主力", "platform": "openai", "subscription_type": "standard"}])
        portal = self.client.get("/_helper/api/portal/models?group_id=3", headers=self.portal("admin-jwt")).json()
        body = self.client.get("/_helper/api/admin/analytics/models?group_id=3", headers=self.auth).json()
        self.assertEqual([(call.kwargs["group_id"], call.kwargs["balance_only"]) for call in self.upstream.models.await_args_list],
                         [(3, True)] * 3)
        self.assertEqual(default, body)
        self.assertEqual(body["scope"], "admin")
        self.assertEqual(body["pricing"], {"coverage": "ok", "unpriced": 1, "estimated": 1})
        by_name = {row["model"]: row for row in portal["models"]}
        self.assertEqual([row["comparison"] for row in body["models"]], [by_name[row["model"]]["comparison"] for row in body["models"]])
        self.assertEqual(body["comparison"], portal["comparison"])
        self.assertEqual(body["models"][1], stat | {"model": "local", "price_source": "custom", "comparison": by_name["local"]["comparison"],
                                                 "calculation": by_name["local"]["calculation"]})
        self.assertEqual((body["models"][0]["cost"], body["models"][0]["account_cost"]), (10, 99), "secondary troubleshooting fields, as upstream sent them")
        for retired in ("official_standard", "margin"):
            self.assertNotIn(retired, body["models"][0])

    def test_group_monthly_estimate_uses_all_rows_only_for_the_current_30_days(self):
        self.enable_modules(pricing=True)
        self.set_basis()
        path = '/_helper/api/admin/group-costs'
        config = self.client.get(path, headers=self.auth)
        self.assertEqual(config.status_code, 200, config.text)
        body = {'group_id': 3, 'fixed_cny': '300.00', 'shares': []}
        saved = self.client.put(path, headers={**self.auth, 'If-Match': config.headers['etag']}, json=body)
        self.assertEqual(saved.status_code, 200, saved.text)
        # The group target is independent of catalog coverage, tokens and the account rate.
        rows = [self.usage('gpt-sample', 1200, cost=2000), self.usage('unlisted', 2400, cost=4000)]
        self.upstream.models = AsyncMock(return_value={'models': rows})
        portal = '/_helper/api/portal/models'
        admin = self.portal('admin-jwt')
        member = self.portal()
        for url, headers in (('/_helper/api/admin/analytics/models', self.auth), (portal, admin), (portal, member)):
            result = self.client.get(url, headers=headers).json()
            self.assertEqual((date.fromisoformat(result['end_date']) - date.fromisoformat(result['start_date'])).days, 29)
            estimate = result['group_estimate']
            self.assertEqual(float(estimate['monthly_cny']), 300)
            self.assertEqual(float(estimate['standard_credits']), 6000)
            self.assertEqual(float(estimate['effective_multiplier']), 0.6)
            self.assertEqual(float(estimate['break_even_multiplier']), 0.5)
            self.assertEqual((estimate['suggested_multiplier'], estimate['status'], estimate['fee_comparison']),
                             ('0.5', 'profit', '>'))
            self.assertEqual((estimate['difference_cny'], estimate['coverage_percent']), ('60.00', '120.00'))
            self.assertIsNone(estimate['lower_multiplier'])
            self.assertIsNone(estimate['upper_multiplier'])
            self.assertNotIn('shares', estimate)
            self.assertNotIn('cost_id', estimate)
            other = self.client.get(url + '?start_date=2026-01-01&end_date=2026-01-31', headers=headers).json()
            self.assertIsNone(other['group_estimate'])
            self.assertEqual(other['comparison'], result['comparison'])
        self.assertEqual(self.upstream.models.await_count, 6)
        self.assertTrue(all(call.kwargs['balance_only'] for call in self.upstream.models.await_args_list))
        for headers in (member, admin):
            self.assertEqual(self.client.get(path, headers=headers).status_code, 401)
            self.assertEqual(self.client.put(path, headers={**headers, 'If-Match': saved.headers['etag']},
                                             json={'group_id': 3, 'platforms': []}).status_code, 401)
        for broken in ({'models': rows, 'truncated': True}, {'models': rows, 'incomplete': True},
                       {'models': rows, 'start_date': result['end_date']}):
            self.upstream.models.return_value = broken
            for headers in (admin, member):
                with self.subTest(broken=list(broken), headers=headers):
                    self.assertEqual(self.client.get(portal, headers=headers).status_code, 502)
        # The console keeps its diagnostic answer for an incomplete report.
        self.upstream.models.return_value = {'models': rows, 'truncated': True}
        invalid = self.client.get('/_helper/api/admin/analytics/models?group_id=3',
                                  headers=self.auth).json()['group_estimate']
        self.assertTrue(invalid['reason'])
        for field in ('break_even_multiplier', 'suggested_multiplier', 'status', 'difference_cny', 'coverage_percent'):
            self.assertIsNone(invalid.get(field), field)  # Incomplete upstream reports can be reason-only.

    def test_reconcile_pre_multiplier_usage_with_official_custom_and_excluded_deductions(self):
        self.enable_modules(pricing=True)
        self.set_basis()
        self.catalog.ensure = AsyncMock(return_value=True)
        self.store.set_setting('pricing_settings', {'model_prices': {'local': {'input': '2'}}})
        self.catalog.models['partial'] = {'input_cost_per_token': 0.000002}
        rows = [self.usage('gpt-sample', 120, cost=100, input_tokens=1_000_000),
                self.usage('local', 24, cost=20, input_tokens=1_000_000),
                self.usage('partial', 8.25, cost=7, output_tokens=10),
                self.usage('unknown', 3.75, cost=3)]
        self.upstream.models = AsyncMock(return_value={'models': rows})
        portal = '/_helper/api/portal/models'
        admin = self.portal('admin-jwt')
        for url, headers in (('/_helper/api/admin/analytics/models', self.auth), (portal, admin)):
            data = self.client.get(url, headers=headers).json()
            group, cmp = data['group_estimate'], data['comparison']
            self.assertEqual((group['standard_credits'], group['effective_multiplier']), ('130.00', '1.2'))
            self.assertEqual((group['actual_credits'], group['actual_cny']), ('156.00', '15.60'))
            self.assertEqual((cmp['official']['site_cny'], cmp['custom']['site_cny'], cmp['excluded']), ('12.00', '2.40', 2))
            self.assertEqual(cmp['excluded_usage'], {'actual_cost': '12.00', 'site_cny': '1.20'})
        self.assertEqual(self.upstream.models.await_count, 2)
        self.upstream.models.return_value = {'models': [*rows, self.usage('bad', 1, actual_cost=None)]}
        invalid = self.client.get(portal, headers=admin).json()
        self.assertNotIn('excluded_usage', invalid['comparison'])
        self.assertIsNone(invalid['group_estimate'].get('actual_cny'))

    def test_pricing_shares_live_receipt_totals_without_legacy_flags_or_a_bound_key(self):
        self.enable_modules(pricing=True)
        self.set_basis()
        path = '/_helper/api/admin/group-costs'
        portal = '/_helper/api/portal/models'
        payment = '/_helper/api/admin/operations/entries'
        viewers = [self.portal(token) for token in ('admin-jwt', 'user-jwt', 'other-user-jwt')]
        self.upstream.user_key_group_ids = AsyncMock(return_value=set())

        def configure(visible, *, expected=200, **fields):
            tag = self.client.get(path, headers=self.auth).headers['etag']
            saved = self.client.put(path, headers={**self.auth, 'If-Match': tag}, json={
                'group_id': 3, 'platforms': [{'platform': 'openai', 'percent': '60'}],
                'public_meter': visible, **fields})
            self.assertEqual(saved.status_code, expected, saved.text)

        day = self.client.get(path, headers=self.auth).json()['end_date']
        entry = {'date': day, 'direction': 'expense', 'category': 'subscription', 'subscription_platform': 'openai',
                 'amount': '300', 'discounted_amount': '180', 'note': 'private-receipt'}
        created = self.client.post(payment, headers={**self.auth, 'Idempotency-Key': 'meter-purchase'}, json=entry)
        self.assertEqual(created.status_code, 200, created.text)
        url = f"{payment}/{created.json()['id']}"
        async def rows(start, end, token=None, group_id=None, *, balance_only=False):
            self.assertEqual((group_id, balance_only), (3, True))
            self.assertEqual((date.fromisoformat(end) - date.fromisoformat(start)).days, 29)
            self.upstream.model_tokens.append(token)
            self.assertIsNone(token)
            return {'models': [self.usage('group-model', 2500, cost=1675)]}
        self.upstream.models = rows
        def check_estimate(expected):
            baseline = None
            for headers in viewers:
                before = len(self.upstream.model_tokens)
                response = self.client.get(portal, headers=headers)
                self.assertEqual(len(self.upstream.model_tokens), before + 1, 'reuse the same group rows')
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                if baseline is None:
                    baseline = data
                self.assertEqual(data, baseline)
                self.assertEqual(data['models'][0]['model'], 'group-model')
                estimate = data['group_estimate']
                self.assertEqual({k: estimate[k] for k in expected}, expected)
                self.assertEqual((estimate['standard_credits'], estimate['actual_credits']), ('1675.00', '2500.00'))
                self.assertEqual(estimate['cost_breakdown'][0]['allocations'][0]['amount_cny'], expected['monthly_cny'])
                for private in ('private-receipt', 'account_cost', 'discounted_amount', 'group_meter', 'public_meter',
                                'public_details', 'cost_id', 'note', 'entry_id', 'revision', 'Idempotency-Key'):
                    self.assertNotIn(private, response.text)
            self.upstream.user_key_group_ids.assert_not_awaited()
            return baseline

        expected = {'break_even_multiplier': '1.074627', 'suggested_multiplier': '1.075', 'status': 'profit',
                    'monthly_cny': '180.00', 'effective_multiplier': '1.492537',
                    'difference_cny': '70.00', 'coverage_percent': '138.89'}
        configure(False, public_details=False)
        table = check_estimate(expected)
        self.assertEqual(table['group_estimate']['cost_breakdown'][0]['paid_cny'], '300.00')
        for details in (False, True):
            configure(True, public_details=details)
            self.assertEqual(check_estimate(expected), table)
        configure(True, expected=409)  # A legacy blind write still cannot drop a stored detail flag.
        configure(False)
        self.assertEqual(check_estimate(expected), table)
        row, = self.client.get(path, headers=self.auth).json()['allocations']
        self.assertIs(row['public_details'], False)
        tag = self.client.get(path, headers=self.auth).headers['etag']
        discount = self.client.put(url, headers=self.auth, json={**entry, 'discounted_amount': '0',
                                                                 'revision': 1, 'reason': '更正折扣'})
        self.assertEqual(discount.status_code, 200, discount.text)
        self.assertEqual(discount.json()['actual_amount'], '0.00')
        self.assertEqual(self.client.get(path, headers=self.auth).headers['etag'], tag)
        self.assertEqual(check_estimate(expected), table)  # Discounted cash does not change the original fee.
        corrected = self.client.put(url, headers=self.auth, json={**entry, 'amount': '450', 'discounted_amount': '0',
                                                                  'revision': 2, 'reason': '更正原价'})
        self.assertNotEqual(self.client.get(path, headers=self.auth).headers['etag'], tag)
        self.assertEqual(corrected.status_code, 200, corrected.text)
        check_estimate({'break_even_multiplier': '1.61194', 'suggested_multiplier': '1.612', 'status': 'loss',
                        'monthly_cny': '270.00', 'effective_multiplier': '1.492537',
                        'difference_cny': '-20.00', 'coverage_percent': '92.59'})
        self.set_basis('4')
        check_estimate({'break_even_multiplier': '0.644776', 'suggested_multiplier': '0.645', 'status': 'profit',
                        'monthly_cny': '270.00', 'effective_multiplier': '1.492537',
                        'difference_cny': '355.00', 'coverage_percent': '231.48'})
        voided = self.client.post(url + '/void', json={'revision': 3, 'reason': '撤销凭证'}, headers=self.auth)
        self.assertEqual(voided.status_code, 200, voided.text)
        missing = check_estimate({'monthly_cny': None, 'status': None, 'break_even_multiplier': None})['group_estimate']
        self.assertIn('OpenAI', missing['reason'])
        self.assertIsNone(missing['cost_breakdown'][0]['paid_cny'])

    def test_portal_combines_annual_and_monthly_platforms_using_only_authorized_local_names(self):
        self.enable_modules(pricing=True)
        self.set_basis()
        path = '/_helper/api/admin/group-costs'
        portal = '/_helper/api/portal/models?group_id=3'
        directory = [{'id': ident, 'status': 'active', 'name': f'原名 {ident}', 'is_exclusive': False,
                      'subscription_type': 'standard', 'platform': 'openai', 'i18n': {'en': {'name': name}}}
                     for ident, name in ((3, 'Group A'), (4, 'Group B'))]
        self.upstream.list_groups = AsyncMock(return_value=directory)
        localized = [dict(g, name=g['i18n']['en']['name']) for g in directory]
        self.upstream.available_group_rows = AsyncMock(return_value=localized)
        self.upstream.user_key_group_ids = AsyncMock(return_value=set())
        day = date.fromisoformat(self.client.get(path, headers=self.auth).json()['end_date'])
        # Two in-force annual purchases, a monthly payment and an expired monthly one.
        for i, (platform, days, amount) in enumerate((('openai', 90, '900'), ('openai', 60, '100'),
                                                      ('gemini', 0, '300.03'), ('gemini', 40, '500'))):
            payment = self.client.post('/_helper/api/admin/operations/entries',
                headers={**self.auth, 'Idempotency-Key': f'platform-purchase-{i}'}, json={
                    'date': (day - timedelta(days=days)).isoformat(), 'direction': 'expense', 'category': 'subscription',
                    'subscription_platform': platform, 'amount': amount, 'note': 'never-expose-receipt'})
            self.assertEqual(payment.status_code, 200, payment.text)
        for group_id, annual, monthly in ((3, '40', '33.33'), (4, '60', '66.67')):
            tag = self.client.get(path, headers=self.auth).headers['etag']
            answer = self.client.put(path, headers={**self.auth, 'If-Match': tag}, json={
                'group_id': group_id, 'platforms': [{'platform': 'openai', 'percent': annual, 'annual': True},
                                                     {'platform': 'gemini', 'percent': monthly}],
                'lower_multiplier': '0.7', 'upper_multiplier': '0.8', 'public_meter': False, 'public_details': False})
            self.assertEqual(answer.status_code, 200, answer.text)
        self.upstream.models = AsyncMock(return_value={
            'models': [self.usage('sample', 600, cost=1200, account_id=42, api_key='private-key')],
            'diagnostic': 'private-response'})
        self.upstream.list_groups.reset_mock()
        admin = {**self.portal('admin-jwt'), 'X-Locale': 'en'}
        member = {**self.portal(), 'X-Locale': 'en'}
        baseline = self.client.get(portal, headers=admin).json()
        self.assertEqual(set(baseline), {'start_date', 'end_date', 'group_id', 'groups', 'models', 'catalog',
                                         'summary', 'comparison', 'group_estimate'})
        result = self.client.get(portal, headers=member)
        self.assertEqual(result.json(), baseline)
        self.upstream.available_group_rows.assert_awaited_once_with('user-jwt', accept_language='en')
        for private in ('i18n', 'never-expose-receipt', 'account_cost', 'account_id', 'api_key', 'private-', 'diagnostic'):
            self.assertNotIn(private, result.text)
        estimate = baseline['group_estimate']
        console = self.client.get('/_helper/api/admin/analytics/models?group_id=3', headers={**self.auth, 'X-Locale': 'en'})
        self.assertEqual(console.json()['group_estimate'], estimate)
        self.assertEqual((estimate['monthly_cny'], estimate['break_even_multiplier'], estimate['suggested_multiplier']),
                         ('133.33333233', '1.111111', '1.112'))
        self.assertEqual((estimate['status'], estimate['lower_multiplier'], estimate['upper_multiplier']),
                         ('loss', None, None), 'legacy thresholds no longer decide the status')
        yearly, monthly = estimate['cost_breakdown']
        self.assertEqual((yearly['name'], yearly['annual'], yearly['entries'], yearly['paid_cny'], yearly['monthly_cny']),
                         ('OpenAI', True, 2, '1000.00', '83.33333333'))
        self.assertEqual((monthly['platform'], monthly['annual'], monthly['entries'], monthly['paid_cny'], monthly['monthly_cny']),
                         ('gemini', False, 1, '300.03', '300.03'))
        self.assertEqual([(s['group_name'], s['percent'], s['amount_cny'], s['current']) for s in yearly['allocations']],
                         [('Group A', '40', '33.33333333', True), ('Group B', '60', '50.00', False)])
        self.assertEqual([(s['group_name'], s['percent'], s['amount_cny'], s['current']) for s in monthly['allocations']],
                         [('Group A', '33.33', '99.999999', True), ('Group B', '66.67', '200.030001', False)])
        # A peer outside the viewer's directory still accounts for its share, not its name or usage.
        self.upstream.available_group_rows.return_value = [localized[0]]
        hidden = self.client.get(portal, headers=member)
        self.assertNotIn('Group B', hidden.text)
        self.assertNotIn('原名 4', hidden.text)
        anonymous = deepcopy(estimate)
        for platform in anonymous['cost_breakdown']:
            platform['allocations'][1]['group_name'] = None
        self.assertEqual(hidden.json()['group_estimate'], anonymous)
        self.assertEqual(self.client.get('/_helper/api/portal/models?group_id=4', headers=member).status_code, 403)
        self.assertEqual(self.upstream.list_groups.await_count, 2, 'no extra directory lookup for the breakdown')
        self.assertEqual(self.upstream.models.await_count, 4, 'one usage query per permitted view')
        for call in self.upstream.models.await_args_list:
            self.assertEqual((call.kwargs['group_id'], call.kwargs['balance_only']), (3, True))
        self.upstream.user_key_group_ids.assert_not_awaited()

        # Invalid deductions are not zero. Keep independently verified subscription costs.
        self.upstream.available_group_rows.return_value = localized
        self.upstream.models.return_value = {'models': [self.usage('sample', 600, actual_cost=None)]}
        for headers in (admin, member):
            invalid = self.client.get(portal, headers=headers).json()['group_estimate']
            self.assertEqual(invalid['cost_breakdown'], estimate['cost_breakdown'])
            self.assertEqual(invalid['monthly_cny'], estimate['monthly_cny'])
            self.assertTrue(invalid['reason'])
            for field in ('actual_credits', 'break_even_multiplier', 'status', 'difference_cny'):
                self.assertIsNone(invalid[field])

    def test_overhead_uses_the_same_site_directory_for_every_viewer_but_never_expands_access(self):
        self.enable_modules(pricing=True)
        self.set_basis()
        root = '/_helper/api/admin'
        endpoint = '/_helper/api/portal/models?group_id=3'
        group, = self.client.portal.call(self.upstream.list_groups)
        directory = [group, *[dict(group, id=n, name=f'unlisted-{n}', platform='gemini') for n in (4, 5, 6)],
                     dict(group, id=7, is_exclusive=True), dict(group, id=8, status='disabled'),
                     dict(group, id=9, subscription_type='subscription')]
        self.upstream.list_groups = AsyncMock(return_value=directory)
        self.upstream.models = AsyncMock(return_value={'models': [self.usage('m', 3300, cost=6000)]})
        costs = self.client.get(root + '/group-costs', headers=self.auth)
        saved = self.client.put(root + '/group-costs', headers={**self.auth, 'If-Match': costs.headers['etag']},
                                json={'group_id': 3, 'fixed_cny': '300', 'platforms': [], 'shares': []})
        self.assertEqual(saved.status_code, 200, saved.text)
        payment = self.client.post(root + '/operations/entries', headers={**self.auth, 'Idempotency-Key': 'overhead-1'},
            json={'date': costs.json()['end_date'], 'direction': 'expense', 'category': 'electricity',
                  'amount': '120', 'discounted_amount': '20', 'note': 'only-in-cashbook'})
        self.assertEqual(payment.status_code, 200, payment.text)
        editor = self.client.get(root + '/group-costs', headers=self.auth)
        self.assertNotEqual(editor.headers['etag'], saved.headers['etag'])
        self.upstream.list_groups.reset_mock()
        member = self.portal()
        result = self.client.get(endpoint, headers=member)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertNotIn('unlisted-', result.text)
        self.assertNotIn('only-in-cashbook', result.text)
        estimate = result.json()['group_estimate']
        self.assertEqual([estimate[k] for k in ('base_monthly_cny', 'monthly_cny', 'suggested_multiplier', 'status')],
                         ['300.00', '330.00', '0.55', 'balanced'])
        self.assertEqual(estimate['overhead'], editor.json()['overhead'])
        self.assertEqual(estimate['overhead']['group_count'], 4)
        self.assertEqual(estimate['overhead']['share_cny'], '30.00')
        self.assertEqual(self.client.get(endpoint, headers=self.portal('admin-jwt')).json()['group_estimate'], estimate)
        console = self.client.get(root + '/analytics/models?group_id=3', headers=self.auth)
        self.assertEqual(console.json()['group_estimate'], estimate)
        self.assertEqual(self.client.get('/_helper/api/portal/models?group_id=4', headers=member).status_code, 403)
        self.assertEqual(self.upstream.models.await_count, 3)
        self.assertEqual(self.upstream.list_groups.await_count, 3)
        self.upstream.list_groups.side_effect = UpstreamError('unlisted-failure', 403)
        other = self.client.get(endpoint + '&start_date=2026-01-01&end_date=2026-01-07', headers=member)
        self.assertIsNone(other.json()['group_estimate'])
        self.assertEqual(self.upstream.list_groups.await_count, 3)
        unavailable = self.client.get(endpoint, headers=member)
        self.assertNotIn('unlisted-', unavailable.text)
        partial = unavailable.json()['group_estimate']
        self.assertIsNone(partial['monthly_cny'])
        self.assertIsNone(partial['status'])
        self.assertEqual(partial['base_monthly_cny'], '300.00')
        self.assertEqual(partial['overhead']['total_cny'], '120.00')

    def test_custom_period_skips_binding_and_failed_group_usage_never_falls_back(self):
        self.enable_modules(pricing=True)
        self.set_basis()
        path = '/_helper/api/admin/group-costs'
        member = self.portal()
        tag = self.client.get(path, headers=self.auth).headers['etag']
        saved = self.client.put(path, headers={**self.auth, 'If-Match': tag}, json={
            'group_id': 3, 'fixed_cny': '100', 'lower_multiplier': '0', 'upper_multiplier': '1', 'public_meter': True})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.upstream.user_key_group_ids = AsyncMock(return_value={3})
        self.upstream.models = AsyncMock(return_value={'models': [self.usage('group-model', 11)]})
        path = '/_helper/api/portal/models'
        response = self.client.get(path + '?start_date=2026-01-01&end_date=2026-01-07', headers=member)
        self.assertEqual(response.json()['models'][0]['model'], 'group-model')
        self.assertNotIn('group_meter', response.json())
        self.assertIsNone(response.json()['group_estimate'])
        self.assertEqual(response.json()['summary']['rows'], 1)
        self.upstream.user_key_group_ids.assert_not_awaited()
        for error in (UpstreamError('private-error', 403), TimeoutError()):
            self.upstream.models = AsyncMock(side_effect=error)
            response = self.client.get(path, headers=member)
            self.assertEqual(response.status_code, 502)
            self.assertNotIn('private-error', response.text)
            self.assertNotIn('models', response.json())
            self.upstream.models.assert_awaited_once()
            self.assertEqual(self.upstream.models.await_args.kwargs, {'token': None, 'group_id': 3, 'balance_only': True})

    def test_console_analytics_sanitizes_invalid_costs_and_nested_nonfinite_values(self):
        stat = {"model": "gpt-sample", "input_tokens": 100, "output_tokens": 0, "cache_read_tokens": 0,
                "cache_creation_tokens": 0, "unknown": [1, {"a": float("-inf")}], "account_cost": 99}
        invalid = [float("nan"), float("inf"), -1, True, "0", None]
        self.upstream.models = AsyncMock(return_value={"models": [None, 1, *[stat | {"actual_cost": v} for v in invalid], stat,
                                                                  stat | {"actual_cost": 0}], "extra": float("inf")})
        for available in (False, True):
            with self.subTest(available=available):
                self.catalog.ensure = AsyncMock(return_value=available)
                response = self.client.get("/_helper/api/admin/analytics/models?group_id=3", headers=self.auth)
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertIsNone(body["extra"])
                self.assertEqual(body["pricing"], {"coverage": "ok" if available else "unavailable", "unpriced": 0, "estimated": 0})
                self.assertEqual(len(body["models"]), len(invalid) + 2)
                for row in body["models"][:-1]:
                    self.assertIs(row["invalid"], True)
                    self.assertEqual((row["actual_cost"], row["comparison"]), (None, {
                        "source": "catalog" if available else None, "status": "invalid", "site_cny": None, "reference_usd": "0.0001" if available else None,
                        "reference_cny": None, "difference_cny": None, "percent": None,
                        "missing": {"site_cny": "扣费数据无效", "reference_cny": "未设美元汇率" if available else "参考价暂不可用"}}))
                    self.assertEqual(row["unknown"], [1, {"a": None}])
                valid = body["models"][-1]
                self.assertNotIn("invalid", valid)
                self.assertEqual((valid["actual_cost"], valid["comparison"]["status"], valid["comparison"]["reference_usd"]),
                                 (0, "no_basis" if available else "unavailable", "0.0001" if available else None))

    def test_console_analytics_rejects_missing_null_and_nonlist_models(self):
        for payload in (None, [], {}, {"models": None}, {"models": {}}, {"models": "not a list"}):
            with self.subTest(payload=payload):
                self.upstream.models = AsyncMock(return_value=payload)
                response = self.client.get("/_helper/api/admin/analytics/models", headers=self.auth)
                self.assertEqual(response.status_code, 502, response.text)
                self.assertEqual(response.json()["detail"], "上游用量统计响应不兼容，请稍后重试")
        self.assertEqual(self.client.get("/_helper/api/admin/analytics/models?group_id=0", headers=self.auth).status_code, 422)

    def test_admin_totals_use_unrounded_rows_across_display_pages(self):
        self.enable_modules(pricing=True)
        self.catalog.ensure = AsyncMock(return_value=True)
        self.set_basis("1", "1")
        self.catalog.models = {f"tiny-{i}": {"input_cost_per_token": 3.3e-09} for i in range(25)}
        self.upstream.models = AsyncMock(return_value={"models": [self.usage(f"tiny-{i}", 1, input_tokens=1) for i in range(25)]})
        body = self.client.get("/_helper/api/portal/models?group_id=3", headers=self.portal("admin-jwt")).json()
        self.assertEqual([row["comparison"]["reference_usd"] for row in body["models"]], ["0.0000000033"] * 25,
                         "a nonzero amount smaller than the usual eight places must not appear free")
        self.assertEqual(body["comparison"]["official"], {"rows": 25, "actual_cost": "25.00", "reference_usd": "0.00000008", "site_cny": "25.00",
                                                          "reference_cny": "0.00000008", "difference_cny": "24.99999992", "percent": "30303030203.03"})
        self.assertEqual(body["summary"]["rows"], 25)

    def test_empty_admin_models_have_no_net_even_with_cost_items(self):
        self.enable_modules(pricing=True)
        self.catalog.ensure = AsyncMock(return_value=True)
        self.store.set_setting("pricing_settings", {"cost_items": [{"name": "rent", "amount": "0.50", "period": "day"}]})
        self.upstream.models = AsyncMock(return_value={"models": []})
        body = self.client.get("/_helper/api/portal/models?start_date=2024-01-01&end_date=2024-12-31", headers=self.portal("admin-jwt")).json()
        self.assertEqual(body["models"], [])
        self.assertEqual(body["summary"], {"rows": 0, "unpriced": 0, "estimated": 0, "actual_cost": "0.00", "net": None, "coverage": "ok"})
        self.assertEqual((body["group_id"], body["comparison"]["scope"]), (3, "standard"))
        # Budgeted cost items stay stored as they were: they are budgets, not payments, and enter no formula.
        self.assertEqual(self.client.get("/_helper/api/admin/pricing-settings", headers=self.auth).json()["cost_items"],
                         [{"name": "rent", "period": "day", "amount": "0.50", "payment_icon": "", "payment_method": "", "paid_at": None}])

    def test_an_unreadable_catalog_without_entered_prices_compares_nothing(self):
        self.enable_modules(pricing=True)
        self.store.set_setting("pricing_settings", {"cost_items": [{"name": "rent", "amount": "1", "period": "day"}],
                                                    "model_prices": {}})
        self.catalog.ensure = AsyncMock(return_value=False)
        body = self.client.get("/_helper/api/portal/models?group_id=3", headers=self.portal("admin-jwt")).json()
        self.assertIs(body["catalog"], False)
        row, = body["models"]
        for key in ("actual", "official", "price_source"):
            self.assertIsNone(row[key])
        self.assertNotIn("custom", row)
        self.assertEqual(row["comparison"], {"source": None, "status": "unavailable", "site_cny": None, "reference_usd": None,
                                             "reference_cny": None, "difference_cny": None, "percent": None,
                                             "missing": {"site_cny": "未设额度兑换率", "reference_cny": "参考价暂不可用"}})
        self.assertEqual(body["summary"], {"rows": 1, "unpriced": None, "estimated": 0, "actual_cost": "0.00", "net": None, "coverage": "unavailable"})
        self.assertEqual((body["comparison"]["official"], body["comparison"]["custom"], body["comparison"]["excluded"]), (None, None, 1))

    def test_malformed_model_statistics_are_an_error_rather_than_a_priced_loss(self):
        self.enable_modules(pricing=True)
        self.catalog.ensure = AsyncMock(return_value=True)
        self.store.set_setting("pricing_settings", {"cost_items": [{"name": "rent", "amount": "30", "period": "month"}]})
        incomplete = self.usage('gpt-sample', 10, input_tokens=100)
        del incomplete['input_tokens']
        for payload in ({"code": 0, "data": {"models": []}}, {"models": {"model": "gpt-sample"}}, {"models": "none"},
                        {"models": [incomplete]},
                        {"models": [None]}, {"models": [{}]}, {"models": [{"model": {"user_id": 42}}]}, [], None):
            with self.subTest(payload=payload):
                self.upstream.models = AsyncMock(return_value=payload)
                admin = self.client.get("/_helper/api/portal/models", headers=self.portal("admin-jwt"))
                self.assertEqual(admin.status_code, 502, admin.text)
                self.assertNotIn("summary", admin.text)
                ordinary = self.client.get("/_helper/api/portal/models", headers=self.portal())
                self.assertEqual(ordinary.status_code, 502, ordinary.text)
                self.assertNotIn("models", ordinary.json())
                self.assertNotIn("summary", ordinary.json())
        # An explicit null is what a gateway emits for no rows at all: it is an empty list, not an outage.
        for payload in ({"models": None}, {"models": []}):
            with self.subTest(payload=payload):
                self.upstream.models = AsyncMock(return_value=payload)
                body = self.client.get("/_helper/api/portal/models", headers=self.portal("admin-jwt")).json()
                self.assertEqual((body["models"], body["summary"]["rows"], body["summary"]["net"]), ([], 0, None))
                self.assertEqual(body["comparison"]["excluded"], 0)

    def test_smtp_save_explains_the_legacy_fallback_instead_of_denying_any_configuration(self):
        path = "/_helper/api/admin/smtp-settings"
        legacy = {"smtp_host": "legacy.example.test", "smtp_from_addr": "legacy@example.test"}
        with self.smtp_client(host="", sender="", **legacy) as client:
            response = client.put(path, json={"password": "unused-value"})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json(), {"detail": "sub2api 未配置 SMTP，当前使用 Helper 环境变量，无需填写密码"})
            self.assertIsNone(client.app.state.store.get_setting(SMTP_SETTING))

    def test_pricing_settings_admin_only_round_trip_and_invalid_stored_document(self):
        path = '/_helper/api/admin/pricing-settings'
        settings = {'cost_items': [{'name': 'rent', 'period': 'year', 'amount': '88.80', 'payment_icon': 'wechat',
                                    'payment_method': '微信支付', 'paid_at': '2024-02-29'}],
                    'model_prices': {'My-Model': {'input': '1.00000001', 'output': '0', 'cache_read': None, 'cache_write': None}}}
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.put(path, json=settings).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.auth).json(), {'cost_items': [], 'model_prices': {}})
        self.assertEqual(self.client.put(path, json=settings, headers=self.auth).json(), settings)
        self.assertEqual(self.client.get(path, headers=self.auth).json(), settings)
        self.assertEqual(self.store.get_setting('pricing_settings'), settings)
        user = self.portal()
        for headers in (user, {'Authorization': 'Bearer ' + user['X-Portal-Session']}):
            denied = self.client.get(path, headers=headers)
            self.assertEqual(denied.status_code, 401)
            self.assertNotIn('My-Model', denied.text)
            self.assertEqual(self.client.put(path, headers=headers, json={}).status_code, 401)
        self.assertEqual(self.store.get_setting('pricing_settings'), settings)
        audit, = self.store.audits()
        self.assertEqual(audit['action'], 'pricing.update')
        self.assertEqual(audit['detail'], 'cost_items=1, model_prices=1')
        self.store.set_setting('pricing_settings', {'model_prices': {'bad': {}}, 'cost_items': settings['cost_items']})
        self.assertEqual(self.client.get(path, headers=self.auth).json(), {'cost_items': [], 'model_prices': {}})

    def test_pricing_settings_refuse_to_overwrite_a_replaced_version(self):
        path = '/_helper/api/admin/pricing-settings'
        document = lambda name: {'cost_items': [{'name': name, 'period': 'month', 'amount': '1', 'payment_icon': '',
                                                  'payment_method': '', 'paid_at': None}], 'model_prices': {}}
        first = self.client.get(path, headers=self.auth)
        stale = first.headers['etag']
        self.assertRegex(stale, r'^"[0-9a-f]{32}"$')
        self.assertEqual(self.client.get(path, headers=self.auth).headers['etag'], stale, 'the same document has one tag')
        # Two editors read the same version; the first write wins and the second is refused, not merged.
        saved = self.client.put(path, json=document('first'), headers=self.auth | {'If-Match': stale})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertNotEqual(saved.headers['etag'], stale)
        self.assertEqual(self.client.get(path, headers=self.auth).json(), document('first'))
        refused = self.client.put(path, json=document('second'), headers=self.auth | {'If-Match': stale})
        self.assertEqual(refused.status_code, 412)
        self.assertEqual(refused.json(), {'detail': '定价设置已被其他管理员修改，请重新打开页面后重试'})
        self.assertEqual(self.store.get_setting('pricing_settings'), document('first'), 'the first edit survives')
        self.assertEqual([a['action'] for a in self.store.audits()], ['pricing.update'], 'a refused write changes nothing')
        # A client that sends no header keeps the unconditional write it always had.
        self.assertEqual(self.client.put(path, json=document('third'), headers=self.auth).status_code, 200)
        self.assertEqual(self.client.put(path, json=document('fourth'), headers=self.auth | {'If-Match': '"stale"'}).status_code, 412)

    def test_cost_payment_fields_validate_and_legacy_items_keep_empty_defaults(self):
        path = '/_helper/api/admin/pricing-settings'
        item = {'name': 'host', 'period': 'month', 'amount': '10.00'}
        legacy = {'cost_items': [item], 'model_prices': {'manual': {'input': '0.50'}}}
        self.store.set_setting('pricing_settings', legacy)
        saved = self.client.get(path, headers=self.auth).json()
        self.assertEqual(saved['cost_items'], [item | {'paid_at': None, 'payment_icon': '', 'payment_method': ''}])
        self.assertEqual(saved['model_prices'], {'manual': {'input': '0.50', 'output': None, 'cache_read': None, 'cache_write': None}})
        for key, value in [('payment_icon', 'unknown'), ('payment_method', 'a' * 41), ('payment_method', 'x\u0081y'),
                           ('payment_method', 'x\n'), *[('paid_at', v) for v in ('2026-02-30', '2026-13-01',
                               '20261102', '2026-1-1', '2026-11-02T00:00:00Z', '')]]:
            with self.subTest(key=key, value=value):
                response = self.client.put(path, headers=self.auth, json={'cost_items': [item | {key: value}]})
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.store.get_setting('pricing_settings'), legacy)

    def test_pricing_settings_accepts_full_sized_price_list(self):
        path = '/_helper/api/admin/pricing-settings'
        price = {'input': '1.00000001', 'output': '99.99', 'cache_read': '0.10', 'cache_write': '2.25'}
        settings = {'cost_items': [], 'model_prices': {f'{i:03}-' + 'a' * 196: price for i in range(500)}}
        response = self.client.put(path, json=settings, headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(path, headers=self.auth).json(), settings)

    def test_pricing_settings_reject_invalid_values_without_echoing_dynamic_keys(self):
        path = '/_helper/api/admin/pricing-settings'
        item = {'name': 'rent', 'period': 'day', 'amount': '1.00'}
        for body in ([{'cost_items': [item | {k: v}]} for k, v in [('amount', '-1'), ('amount', 'one'), ('amount', '0.0000001'),
                                                                       ('amount', '1000000001'), ('period', 'week'), ('name', '')]]
                     + [{'model_prices': {'x': {k: v}}} for k, v in [('input', '-1'), ('output', 'NaN'), ('input', '1000001'),
                                                                        ('input', '0.000000001'), ('input', None), ('input', True)]]
                     + [{'model_prices': {key: {'input': '0'}}} for key in (' ', 'bad\n', 'a' * 201)]
                     + [{'model_prices': {'AA': {'input': '0'}, ' aa ': {'output': '1'}}}, {'cost_items': [item] * 51},
                        {'model_prices': {str(i): {'input': '1'} for i in range(501)}}]):
            with self.subTest(fields=list(body)):
                self.assertEqual(self.client.put(path, json=body, headers=self.auth).status_code, 422)
        # A dynamic key can look exactly like a schema field; only the structural position matters.
        for name in ('input', 'model_prices'):
            response = self.client.put(path, json={'model_prices': {name: {'output': 'NaN'}}}, headers=self.auth)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()['detail'][0]['loc'], ['body', 'model_prices', '...', 'output'])
        for name in (self.config.admin_token, 'private_model'):
            for price, suffix in [({'input': 'bad-number'}, 'input'), ({'private_field': 2}, '...')]:
                response = self.client.put(path, json={'model_prices': {name: price}}, headers=self.auth)
                self.assertEqual(response.status_code, 422)
                self.assertNotIn(name, response.text)
                self.assertNotIn('private_field', response.text)
                self.assertNotIn('bad-number', response.text)
                self.assertEqual(response.json()['detail'][0]['loc'], ['body', 'model_prices', '...', suffix])
        # A malformed paid_at date must not echo the submitted string through the isoformat error.
        response = self.client.put(path, json={'cost_items': [{'name': 'x', 'period': 'month', 'amount': '1', 'paid_at': 'INVALID_MARKER_VALUE'}]}, headers=self.auth)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn('INVALID_MARKER_VALUE', response.text)
        self.assertEqual(response.json()['detail'][0]['loc'], ['body', 'cost_items', 0, 'paid_at'])
        self.assertFalse(self.store.audits())

    def test_price_comparison_basis_is_an_independent_admin_setting(self):
        path = "/_helper/api/admin/price-comparison"
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.put(path, json={}).status_code, 401)
        first = self.client.get(path, headers=self.auth)
        self.assertEqual(first.json(), {"credits_per_cny": None, "cny_per_usd": None, "effective_at": None}, "nothing is prefilled or fetched")
        self.assertRegex(first.headers["etag"], r'^"[0-9a-f]{32}"$')
        user = self.portal()
        for headers in (user, {"Authorization": "Bearer " + user["X-Portal-Session"]}):
            self.assertEqual(self.client.get(path, headers=headers).status_code, 401)
            self.assertEqual(self.client.put(path, headers=headers, json={"credits_per_cny": "10"}).status_code, 401)
        self.assertIsNone(self.store.get_setting("price_basis"))
        with patch("helper.app.datetime") as clock:
            clock.now.return_value.isoformat.side_effect = ["2026-12-01T00:00:00+00:00", "2026-12-03T00:00:00+00:00", "2026-12-05T00:00:00+00:00"]
            saved = self.client.put(path, headers=self.auth | {"If-Match": first.headers["etag"]}, json={"credits_per_cny": "10", "cny_per_usd": "7.20"})
            self.assertEqual(saved.status_code, 200, saved.text)
            basis = {"credits_per_cny": "10", "cny_per_usd": "7.20", "effective_at": "2026-12-01T00:00:00+00:00"}
            self.assertEqual(saved.json(), basis)
            self.assertEqual(self.store.get_setting("price_basis"), basis)
            again = self.client.get(path, headers=self.auth)
            self.assertEqual((again.json(), again.headers["etag"]), (basis, saved.headers["etag"]), "the same document has one tag")
            # The same values saved again keep the day they became effective; a change starts a new one.
            self.assertEqual(self.client.put(path, headers=self.auth, json={"credits_per_cny": 10, "cny_per_usd": 7.2}).json(), basis)
            changed = self.client.put(path, headers=self.auth, json={"credits_per_cny": "12.5", "cny_per_usd": "7.20"}).json()
            self.assertEqual(changed, {"credits_per_cny": "12.5", "cny_per_usd": "7.20", "effective_at": "2026-12-03T00:00:00+00:00"})
            # Either value may be left out; the comparison then waits. Clearing both resets the document.
            half = self.client.put(path, headers=self.auth, json={"cny_per_usd": "7.2"}).json()
            self.assertEqual(half, {"credits_per_cny": None, "cny_per_usd": "7.20", "effective_at": "2026-12-05T00:00:00+00:00"})
            self.assertEqual(self.client.get(path, headers=self.auth).json(), half)
            self.assertEqual(self.client.put(path, headers=self.auth, json={}).json(), {"credits_per_cny": None, "cny_per_usd": None, "effective_at": None})
        self.assertEqual(self.client.get("/_helper/api/admin/pricing-settings", headers=self.auth).json(), {"cost_items": [], "model_prices": {}},
                         "cost items and entered prices are another document and were not touched")
        self.assertEqual([(audit["action"], audit["target"]) for audit in self.store.audits()], [("price_basis.update", "pricing")] * 5)

    def test_price_comparison_rejects_values_that_are_not_finite_and_positive(self):
        path = "/_helper/api/admin/price-comparison"
        for body in ({"credits_per_cny": "0"}, {"credits_per_cny": "-1"}, {"credits_per_cny": "0.000000001"}, {"credits_per_cny": "1000000001"},
                     {"cny_per_usd": "NaN"}, {"cny_per_usd": "Infinity"}, {"credits_per_cny": True}, {"credits_per_cny": "abc"}, {"credits_per_cny": ""},
                     {"credits_per_cny": "private-rate-value", "cny_per_usd": "7.2"}, {"effective_at": "2025-01-01T00:00:00+00:00"}, {"rate": 7}):
            with self.subTest(body=body):
                response = self.client.put(path, headers=self.auth, json=body)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertNotIn("private-rate-value", response.text)
                self.assertNotIn("2025-01-01", response.text)
        self.assertIsNone(self.store.get_setting("price_basis"))
        refused = self.client.put(path, headers=self.auth, json={"credits_per_cny": "private-rate-value"})
        self.assertEqual(refused.json()["detail"][0]["loc"], ["body", "credits_per_cny"], "the field is named, the value is not echoed")
        self.assertEqual(self.client.put(path, headers=self.auth, json={"effective_at": "x"}).json()["detail"][0]["loc"], ["body", "..."],
                         "a client cannot set the effective date")
        self.assertFalse(self.store.audits())

    def test_price_comparison_refuses_to_overwrite_a_replaced_version(self):
        path = "/_helper/api/admin/price-comparison"
        stale = self.client.get(path, headers=self.auth).headers["etag"]
        saved = self.client.put(path, headers=self.auth | {"If-Match": stale}, json={"credits_per_cny": "10", "cny_per_usd": "7.2"})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertNotEqual(saved.headers["etag"], stale)
        refused = self.client.put(path, headers=self.auth | {"If-Match": stale}, json={"credits_per_cny": "20", "cny_per_usd": "7.2"})
        self.assertEqual((refused.status_code, refused.json()), (412, {"detail": "价格比较基准已被其他管理员修改，请重新打开页面后重试"}))
        self.assertEqual(self.client.get(path, headers=self.auth).json(), saved.json(), "the first edit survives")
        self.assertEqual(len(self.store.audits()), 1, "a refused write changes nothing")
        # A client that sends no header keeps the unconditional write; a header that matches nothing is refused.
        self.assertEqual(self.client.put(path, headers=self.auth, json={}).status_code, 200)
        self.assertEqual(self.client.put(path, headers=self.auth | {"If-Match": '"stale"'}, json={}).status_code, 412)

    def test_an_unreadable_stored_basis_reads_as_unset(self):
        path = "/_helper/api/admin/price-comparison"
        for stored in ({"credits_per_cny": "abc", "cny_per_usd": "7.2", "effective_at": "2026-12-01T00:00:00+00:00"},
                       {"credits_per_cny": "0", "cny_per_usd": "7.2", "effective_at": "2026-12-01T00:00:00+00:00"},
                       {"credits_per_cny": "10", "cny_per_usd": "NaN"}):
            with self.subTest(stored=stored):
                self.store.set_setting("price_basis", stored)
                self.assertEqual(self.client.get(path, headers=self.auth).json(), {"credits_per_cny": None, "cny_per_usd": None, "effective_at": None})
        self.store.set_setting("price_basis", {"credits_per_cny": "10", "cny_per_usd": "7.2", "effective_at": ["not", "a", "time"]})
        self.assertEqual(self.client.get(path, headers=self.auth).json(), {"credits_per_cny": "10", "cny_per_usd": "7.2", "effective_at": None})
        # Under such a basis the page compares nothing.
        self.enable_modules(pricing=True)
        self.catalog.ensure = AsyncMock(return_value=True)
        body = self.client.get("/_helper/api/portal/models?group_id=3", headers=self.portal()).json()
        self.assertEqual((body["comparison"]["basis"], body["models"][0]["comparison"]["status"]),
                         ({"credits_per_cny": "10", "cny_per_usd": "7.2", "effective_at": None}, "ok"))
        self.store.set_setting("price_basis", {"credits_per_cny": "NaN", "cny_per_usd": "7.2"})
        body = self.client.get("/_helper/api/portal/models?group_id=3", headers=self.portal()).json()
        self.assertEqual((body["comparison"]["basis"], body["models"][0]["comparison"]["status"]), (None, "no_basis"))

    ROW_KEYS = ["rank", "label", "requests", "input_tokens", "output_tokens", "cache_tokens", "total_tokens", "actual_cost", "unit_price", "is_me", "reward"]

    def monthly_rewards(self, zone="Asia/Shanghai", enabled=True, rewards=("30", "20", "10"), **extra):
        rule = {"type": "monthly_rewards", "enabled": enabled, "timezone": zone, "mode": "approval", "enabled_at": "2026-01-01T00:00:00+00:00",
                "last_error": "private", "rewards": [{"rank": rank, "amount": amount} for rank, amount in zip((1, 2, 3), rewards)]} | extra
        return self.store.create("automations", rule)

    def test_mask_identity(self):
        for value, expected in (
            ("alice@example.com", "al***@example.com"), ("ab@x.com", "a***@x.com"), ("a@x.com", "a***@x.com"),
            ("ab***@x.com", "***@x.com"), ("Alice", "Al***"), ("Bo", "B***"), ("用户甲@example.com", "用户***@example.com"),
            ("alice@team@Example.COM", "al***@Example.COM"), ("ab***", "***"), ("", None), ("  ", None), (None, None), (123, None),
            ("@", "***"), ("@x.com", "***@x.com"), ("alice@localhost", "***"), ("alice@x. com", "***"),
            ("alice@x.com ", "***"), ("alice@x.\x00com", "***"), ("alice@" + "d" * 250 + ".com", "***"),
        ):
            with self.subTest(value=value):
                self.assertEqual(mask_identity(value), expected)

    def test_user_ranking_is_masked_projection_and_marks_self(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        response = self.client.get("/_helper/api/portal/ranking", headers=self.portal())
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(set(body), {"start_date", "end_date", "timezone", "ranking", "rewards", "truncated",
                                     "ranking_admins", "claim_ttl_days", "economical", "my_claims"})
        self.assertIsNone(body["rewards"])
        self.assertIs(body["ranking_admins"], False)
        self.assertEqual((body["claim_ttl_days"], body["my_claims"]), (7, []))
        self.assertEqual(body["economical"], {"enabled": False, "min_tokens": 1_000_000_000, "amount": None,
                                               "tentative": False, "leader": None, "me": None})
        self.assertIs(body["truncated"], False)
        rows = body["ranking"]
        # Only the masked label identifies a user; raw identities and upstream-only fields stay private.
        self.assertEqual([list(row) for row in rows], [self.ROW_KEYS, self.ROW_KEYS])
        self.assertEqual(rows, [
            {"rank": 1, "label": "bo***@example.test", "requests": 200, "input_tokens": 5000, "output_tokens": 1000, "cache_tokens": 800,
             "total_tokens": 6000, "actual_cost": 2.5, "unit_price": "416.6667", "is_me": False, "reward": None},
            {"rank": 2, "label": "al***@example.test", "requests": 100, "input_tokens": 4000, "output_tokens": 500, "cache_tokens": 300,
             "total_tokens": 4500, "actual_cost": 1.5, "unit_price": "333.3333", "is_me": True, "reward": None},
        ])
        for forbidden in ("Alice", "Bob", "alice", "bob", "alice@example.test", "bob@example.test", "Administrator", "admin@example.test",
                          "removed@example.test", "email", "username", "user_id", "private_future_field", "account_cost", "secret"):
            self.assertNotIn(forbidden, response.text)
        start, end, zone = self.upstream.breakdown_calls[0]
        self.assertEqual((body["start_date"], body["end_date"], body["timezone"]), (start, end, zone))
        self.assertEqual(zone, "Asia/Shanghai")
        self.assertTrue(start.endswith("-01") and start[:7] == end[:7])

    def test_ranking_lists_only_reward_eligible_users_and_exposes_reward_summary(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        self.upstream.users[1]["status"] = "disabled"
        self.monthly_rewards()
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()
        self.assertEqual([(row["rank"], row["label"], row["reward"]) for row in body["ranking"]], [(1, "al***@example.test", "30.00")])
        rewards = body["rewards"]
        self.assertEqual(set(rewards), {"rewards", "timezone", "mode", "settlement_at", "claim_ttl_days",
                                        "economical_enabled", "economical_min_tokens", "economical_amount"})
        self.assertEqual((rewards["claim_ttl_days"], rewards["economical_min_tokens"]), (7, 1_000_000_000))
        self.assertEqual((rewards["economical_enabled"], rewards["economical_amount"]), (False, "0"))
        self.assertFalse(body["economical"]["enabled"])
        self.assertEqual(rewards["rewards"], [{"rank": 1, "amount": "30"}, {"rank": 2, "amount": "20"}, {"rank": 3, "amount": "10"}])
        self.assertEqual((rewards["mode"], rewards["timezone"]), ("approval", "Asia/Shanghai"))
        # The last second of the ranking month is the statistics cutoff, never the first day of the next one.
        self.assertRegex(rewards["settlement_at"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T23:59:59[+]08:00$")
        cutoff = date.fromisoformat(rewards["settlement_at"][:10])
        self.assertEqual((cutoff + timedelta(days=1)).day, 1, "cutoff must be the last day of the month")
        self.assertEqual(cutoff.replace(day=1).isoformat(), body["start_date"])
        self.assertEqual(self.upstream.breakdown_calls, [(body["start_date"], body["end_date"], "Asia/Shanghai")])
        self.assertNotIn("private", json_text(body))
        self.assertNotIn("enabled_at", json_text(body))

    def test_admin_is_rewarded_by_default_with_no_extra_identity_fields(self):
        self.enable_modules(ranking=True)
        self.monthly_rewards()
        path = "/_helper/api/portal/ranking"
        ordinary = self.client.get(path, headers=self.portal())
        self.assertIs(ordinary.json()["ranking_admins"], True)
        self.assertTrue(all(list(row) == self.ROW_KEYS for row in ordinary.json()["ranking"]))
        row = ordinary.json()["ranking"][0]
        self.assertEqual(list(row), self.ROW_KEYS)
        self.assertEqual((row["label"], row["rank"], row["reward"], row["is_me"]), ("ad***@example.test", 1, "30.00", False))
        self.assertNotIn("admin@example.test", ordinary.text)
        row = self.client.get(path, headers=self.portal("admin-jwt")).json()["ranking"][0]
        self.assertEqual(list(row), self.ROW_KEYS[:-1] + ["user_id", "reward"])
        self.assertEqual((row["label"], row["user_id"], row["is_me"]), ("admin@example.test", 99, True))

    def test_economical_projection_uses_eligible_users_and_unrounded_prices(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        self.monthly_rewards(economical_enabled=True, rewards=("30", "20", "10.125"))
        path = "/_helper/api/portal/ranking"
        bob, alice, admin, removed = self.upstream.usage
        bob.update(total_tokens=2_000_000_000, actual_cost=2)
        alice.update(total_tokens=1_000_000_000, actual_cost=1.01)
        admin.update(total_tokens=3_000_000_000, actual_cost=0.01)
        removed.update(total_tokens=3_000_000_000, actual_cost=0.001)
        response = self.client.get(path, headers=self.portal())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(self.upstream.breakdown_calls), 1)
        body = response.json()
        self.assertTrue(body["rewards"]["economical_enabled"])
        self.assertEqual(body["rewards"]["economical_amount"], "10.125")
        self.assertEqual(body["economical"], {
            "enabled": True, "min_tokens": 1_000_000_000, "amount": "10.125", "tentative": False,
            "leader": {"label": "bo***@example.test", "rank": 1, "total_tokens": 2_000_000_000, "actual_cost": 2,
                       "unit_price": "0.0010", "is_me": False, "dual_honor": True},
            "me": {"total_tokens": 1_000_000_000, "actual_cost": 1.01, "unit_price": "0.0010", "qualified": True,
                   "is_leader": False, "gap_to_leader": "0.000010"},
        })
        self.assertTrue(body["ranking"][0]["is_economical"] and body["ranking"][0]["dual_honor"])
        self.assertEqual(list(body["ranking"][1]), self.ROW_KEYS)
        self.assertNotIn("user_id", response.text)
        self.assertNotIn("bob@example.test", response.text)
        self.enable_modules(ranking=True, ranking_admins=True)
        admin_view = self.client.get(path, headers=self.portal("admin-jwt")).json()
        self.assertTrue(admin_view["ranking_admins"])
        self.assertTrue(admin_view["economical"]["me"]["is_leader"])
        self.assertIsNone(admin_view["economical"]["me"]["gap_to_leader"])
        self.assertEqual(admin_view["economical"]["leader"]["user_id"], 99)
        self.assertNotIn("role", admin_view["economical"]["leader"])
        self.assertNotIn("is_admin", admin_view["ranking"][2])

    def test_test_group_adjustment_rebuilds_full_order_without_leaking_splits_or_identity(self):
        self.enable_modules(ranking=True, ranking_admins=True)
        self.monthly_rewards(economical_enabled=True)
        self.upstream.users.extend({'id': uid, 'role': 'user', 'status': 'active'} for uid in range(1000, 1198))
        # Before adjustment, Alice (7) is outside the cost top 200. Removing probe-only
        # usage drops the admin below Alice and leaves their ordinary traffic intact.
        source = self.upstream.usage[0]
        self.upstream.usage = [self.upstream.usage[2], source] + [
            source | {'user_id': uid, 'actual_cost': 2} for uid in range(1000, 1198)]
        totals = [{k: row[k] for k in ('user_id', 'requests', 'total_tokens', 'actual_cost')}
                  for row in self.upstream.usage[1:]]
        totals += [dict(user_id=7, requests=2, total_tokens=10**9, actual_cost=1),
                   dict(user_id=99, requests=1, total_tokens=3000, actual_cost=0.25)]
        self.upstream.ranking_usage = AsyncMock(return_value=totals)
        self.app.state.engine.fingerprints.resources.inventory = lambda: [{'group_id': 18, 'owner_id': 99}]
        path = '/_helper/api/portal/ranking'
        response = self.client.get(path, headers=self.portal())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn('user_id', response.text)
        self.assertNotIn('alice@example.test', response.text)
        body = response.json()
        self.assertTrue(body['truncated'])
        self.assertEqual(len(body['ranking']), 200)
        last = body['ranking'][-1]
        self.assertTrue(last['is_me'] and last['is_economical'])
        self.assertIsNone(last['input_tokens'])
        self.assertEqual(body['ranking'][0]['input_tokens'], 5000)
        self.assertEqual(body['economical']['leader']['rank'], 200)
        self.assertFalse(body['economical']['tentative'])
        totals.pop(0)
        admin = self.client.get(path, headers=self.portal('admin-jwt')).json()['ranking'][-1]
        self.assertEqual((admin['user_id'], admin['actual_cost'], admin['input_tokens']), (99, .25, None))

    def test_economical_progress_without_payable_prize_or_qualifier(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        self.monthly_rewards(economical_enabled=True, rewards=("30", "20", "0"))
        self.upstream.usage[0].update(total_tokens=1_000_000_000, actual_cost=0)
        self.upstream.usage[1].update(total_tokens=999_999_999, actual_cost=1)
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()
        eco = body["economical"]
        self.assertTrue(eco["enabled"])
        self.assertIsNone(eco["amount"])
        self.assertIsNone(eco["leader"])
        self.assertFalse(eco["me"]["qualified"])
        self.assertIsNone(eco["me"]["gap_to_leader"])
        self.assertIsNone(body["ranking"][1]["unit_price"])

    def test_capped_cost_table_merges_token_leader_with_full_identity_collision_protection(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        self.monthly_rewards(zone="UTC", economical_enabled=True)
        self.upstream.users.append({"id": 9, "status": "disabled", "role": "user", "email": "AL***@example.test"})
        # Only Bob (8) is eligible in the capped cost list. Alice (7) appears only on the token list.
        base = self.upstream.usage[0]
        costs = [base | {"user_id": uid, "actual_cost": 3, "total_tokens": 1_000_000_000}
                 for uid in [8, *range(1000, 1199)]]
        tokens = [self.upstream.usage[1] | {"total_tokens": 2_000_000_000, "actual_cost": 2},
                  costs[0] | {"actual_cost": 0.01}, *costs[1:-1]]
        path = "/_helper/api/portal/ranking"
        for cutoff, tentative in ((1_000_000_000, True), (999_999_999, False)):
            tokens[-1] = tokens[-1] | {"total_tokens": cutoff}
            self.upstream.user_breakdown = AsyncMock(side_effect=[costs, tokens])
            response = self.client.get(path, headers=self.portal())
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual([call.kwargs for call in self.upstream.user_breakdown.await_args_list],
                             [{"timezone": "UTC"}, {"timezone": "UTC", "sort_by": "total_tokens"}])
            self.assertTrue(all(call.args == (body["start_date"], body["end_date"])
                                for call in self.upstream.user_breakdown.await_args_list))
            self.assertTrue(body["truncated"])
            self.assertEqual([row["label"] for row in body["ranking"]], ["bo***@example.test"])
            self.assertNotIn("is_economical", body["ranking"][0])
            eco = body["economical"]
            self.assertIs(eco["tentative"], tentative)
            self.assertEqual(eco["leader"]["label"], "***@example.test")
            self.assertIsNone(eco["leader"]["rank"])
            self.assertFalse(eco["leader"]["dual_honor"])
            self.assertTrue(eco["leader"]["is_me"] and eco["me"]["is_leader"])
            self.assertEqual(eco["me"]["total_tokens"], 2_000_000_000)
            for forbidden in ("user_id", "email", "username", "al***@example.test", "alice@example.test", "secret"):
                self.assertNotIn(forbidden, response.text.lower())
        self.upstream.user_breakdown = AsyncMock(side_effect=[costs, tokens])
        admin = self.client.get(path, headers=self.portal("admin-jwt")).json()["economical"]
        self.assertIsNone(admin["me"])
        self.assertEqual((admin["leader"]["user_id"], admin["leader"]["label"]), (7, "alice@example.test"))

    def test_mask_collisions_include_unlisted_identities_and_advance_past_rank_labels(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        path = "/_helper/api/portal/ranking"
        ordinary = self.portal()
        self.upstream.users[2].update(email="bo***@example.test", username="用户 #1")
        rows = self.client.get(path, headers=ordinary).json()["ranking"]
        self.assertEqual(rows[0]["label"], "***@example.test")
        self.upstream.users.append({"role": "user", "status": "disabled", "email": "***@example.test", "username": "用户 #1-2"})
        rows = self.client.get(path, headers=ordinary).json()["ranking"]
        self.assertEqual(rows[0]["label"], "用户 #1-3")

    def test_ranking_cutoff_is_the_last_second_of_the_window_month_in_the_rule_timezone(self):
        self.enable_modules(ranking=True)
        for zone in ("UTC", "America/New_York", "Pacific/Chatham"):
            with self.subTest(zone=zone):
                rule_id = self.monthly_rewards(zone)["id"]
                body = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()
                self.store.delete("automations", rule_id)
                self.assertEqual(self.upstream.breakdown_calls[-1], (body["start_date"], body["end_date"], zone))
                settlement_at = body["rewards"]["settlement_at"]
                self.assertRegex(settlement_at, r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T23:59:59[+-][0-9]{2}:[0-9]{2}$")
                cutoff = datetime.fromisoformat(settlement_at)
                self.assertEqual(cutoff.strftime("%Y-%m"), body["start_date"][:7])
                # The cutoff closes the month the window starts in: one second later is the next month's
                # first midnight, the boundary the engine settles after.
                self.assertEqual((cutoff + timedelta(seconds=1)).strftime("%dT%H:%M:%S"), "01T00:00:00")
                self.assertTrue(date.fromisoformat(body["end_date"]) <= cutoff.date())

    def test_ranking_without_enabled_rule_has_no_rewards_and_uses_the_configured_timezone(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        self.monthly_rewards(zone="Asia/Tokyo", enabled=False)
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()
        self.assertIsNone(body["rewards"])
        self.assertEqual([row["rank"] for row in body["ranking"]], [1, 2])
        self.assertTrue(all(row["reward"] is None for row in body["ranking"]))
        self.assertEqual(body["timezone"], "Asia/Shanghai")
        self.assertEqual(self.upstream.breakdown_calls[-1][2], "Asia/Shanghai")

    def test_ranking_orders_like_the_settlement_and_marks_provisional_rewards(self):
        self.enable_modules(ranking=True)
        self.upstream.users += [{"id": user_id, "username": name, "email": name.lower() + "@example.test", "role": "user", "status": "active"}
                                for user_id, name in ((9, "Carol"), (10, "Dave"), (11, "Erin"), (12, "Frank"))]

        def usage(user_id, cost, tokens):
            return {"user_id": user_id, "email": "", "requests": 7, "input_tokens": tokens - 15, "output_tokens": 10, "cache_tokens": 5,
                    "total_tokens": tokens, "actual_cost": cost, "cost": cost * 2, "account_cost": 1.0}

        # Returned in an order that disagrees with every tie-break. The cost leader has the fewest tokens;
        # 9 and 8 tie on cost and split by tokens against their user ids; 10 and 11 tie on both and split
        # by user id; 12 spent nothing.
        self.upstream.usage = [usage(12, 0, 50), usage(11, 1, 9000), usage(10, 1, 9000), usage(9, 3, 9000), usage(8, 3, 500), usage(7, 5, 100)]
        self.monthly_rewards(zone="Asia/Tokyo", rewards=("30", "20.5", "10.000000"))
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal("admin-jwt")).json()
        self.assertEqual([(row["rank"], row["label"], row["user_id"], row["total_tokens"], row["is_me"], row["reward"]) for row in body["ranking"]], [
            (1, "alice@example.test", 7, 100, False, "30.00"), (2, "carol@example.test", 9, 9000, False, "20.50"), (3, "bob@example.test", 8, 500, False, "10.00"),
            (4, "dave@example.test", 10, 9000, False, None), (5, "erin@example.test", 11, 9000, False, None), (6, "frank@example.test", 12, 50, False, None)])
        self.assertEqual(list(body["ranking"][0]), self.ROW_KEYS[:-1] + ["user_id", "reward"])
        # Day boundaries use the rule timezone, the same zone the month window is computed in.
        self.assertEqual(self.upstream.breakdown_calls, [(body["start_date"], body["end_date"], "Asia/Tokyo")])
        self.assertEqual(body["timezone"], "Asia/Tokyo")
        self.assertRegex(body["rewards"]["settlement_at"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T23:59:59[+]09:00$")
        ordinary = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()
        self.assertEqual([(row["rank"], row["label"], row["is_me"], row["reward"]) for row in ordinary["ranking"]], [
            (1, "al***@example.test", True, "30.00"), (2, "ca***@example.test", False, "20.50"), (3, "bo***@example.test", False, "10.00"),
            (4, "da***@example.test", False, None), (5, "er***@example.test", False, None), (6, "fr***@example.test", False, None)])
        self.assertEqual([list(row) for row in ordinary["ranking"]], [self.ROW_KEYS] * 6)
        for forbidden in ("Alice", "Bob", "Carol", "Dave", "Erin", "Frank", "alice", "bob", "carol", "dave", "erin", "frank", "user_id", "account_cost", "secret"):
            self.assertNotIn(forbidden, json_text(ordinary))

    def test_ranking_gives_zero_spend_rows_no_reward_even_in_the_top_three(self):
        self.enable_modules(ranking=True)
        self.upstream.usage = [{"user_id": 7, "requests": 9, "input_tokens": 90, "output_tokens": 10, "cache_tokens": 0, "total_tokens": 100, "actual_cost": 5},
                               {"user_id": 8, "requests": 3, "input_tokens": 30, "output_tokens": 5, "cache_tokens": 0, "total_tokens": 35, "actual_cost": 0}]
        self.monthly_rewards()
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()
        self.assertEqual([(row["rank"], row["is_me"], row["reward"]) for row in body["ranking"]], [(1, True, "30.00"), (2, False, None)])

    def test_ranking_drops_usage_without_a_user_instead_of_failing(self):
        self.enable_modules(ranking=True)
        # Upstream reports usage that has no user as user_id 0 (COALESCE(ul.user_id, 0)). It spends the most,
        # but it is nobody's reward: it must neither break the page nor take a rank.
        self.upstream.usage = [{"user_id": 0, "email": "", "requests": 50, "input_tokens": 5000, "output_tokens": 500, "cache_tokens": 0, "total_tokens": 5500, "actual_cost": 99},
                               {"user_id": 8, "requests": 3, "input_tokens": 30, "output_tokens": 5, "cache_tokens": 0, "total_tokens": 35, "actual_cost": 1},
                               {"user_id": 7, "requests": 9, "input_tokens": 90, "output_tokens": 10, "cache_tokens": 0, "total_tokens": 100, "actual_cost": 5}]
        self.monthly_rewards()
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal("admin-jwt")).json()
        self.assertEqual([(row["rank"], row["user_id"], row["label"], row["reward"]) for row in body["ranking"]],
                         [(1, 7, "alice@example.test", "30.00"), (2, 8, "bob@example.test", "20.00")])
        self.assertIs(body["truncated"], False)

    def test_ranking_gives_a_rank_without_amount_no_reward(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        self.upstream.users.append({"id": 9, "username": "Carol", "email": "carol@example.test", "role": "user", "status": "active"})
        self.upstream.usage.append({"user_id": 9, "requests": 1, "input_tokens": 100, "output_tokens": 10, "cache_tokens": 0, "total_tokens": 110, "actual_cost": 1.0})
        self.monthly_rewards(rewards=("30", "0", "10"))
        # The engine skips a rank whose amount is zero instead of crediting it, so no reward is promised for it.
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()
        self.assertEqual([(row["rank"], row["reward"]) for row in body["ranking"]], [(1, "30.00"), (2, None), (3, "10.00")])
        self.assertEqual(body["rewards"]["rewards"], [{"rank": 1, "amount": "30"}, {"rank": 2, "amount": "0"}, {"rank": 3, "amount": "10"}])

    def test_ranking_reports_a_capped_upstream_list_even_after_ineligible_rows_are_dropped(self):
        self.enable_modules(ranking=True)
        self.upstream.users.append({"id": 1100, "username": "Zed", "email": "zed@example.test", "role": "user", "status": "active"})
        self.upstream.usage = [{"user_id": user_id, "requests": 1, "input_tokens": 10, "output_tokens": 5, "cache_tokens": 0, "total_tokens": 15, "actual_cost": 0.5}
                               for user_id in range(1000, 1200)]  # the cap; 199 of these ids belong to unlisted users
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()
        self.assertIs(body["truncated"], True)
        self.assertEqual([row["label"] for row in body["ranking"]], ["ze***@example.test"])
        self.upstream.usage.pop()
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()
        self.assertIs(body["truncated"], False)
        self.assertEqual(len(body["ranking"]), 1)

    def test_ranking_shows_the_rule_amount_without_rounding(self):
        self.enable_modules(ranking=True)
        self.upstream.users += [{"id": user_id, "username": name, "email": name.lower() + "@example.test", "role": "user", "status": "active"}
                                for user_id, name in ((9, "Carol"), (10, "Dave"))]
        self.upstream.usage = [{"user_id": user_id, "requests": 1, "input_tokens": 100, "output_tokens": 10, "cache_tokens": 0, "total_tokens": 110, "actual_cost": float(cost)}
                               for user_id, cost in ((7, 5), (8, 3), (9, 2), (10, 1))]
        self.monthly_rewards(rewards=("0.004", "12.345", "0.005"))
        # The engine credits the exact amount, so a sub-cent prize must not read as $0.00.
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()
        self.assertEqual([row["reward"] for row in body["ranking"]], ["0.004", "12.345", "0.005", None])

    def test_ranking_promises_no_reward_for_a_rank_the_capped_list_cannot_settle(self):
        self.enable_modules(ranking=True)
        self.upstream.users += [{"id": user_id, "username": f"user{user_id}", "email": f"user{user_id}@example.test", "role": "user", "status": "active"}
                                for user_id in range(1000, 1200)]
        self.upstream.usage = [{"user_id": user_id, "requests": 1, "input_tokens": 10, "output_tokens": 5, "cache_tokens": 0, "total_tokens": 15, "actual_cost": 1.0}
                               for user_id in range(1000, 1200)]
        self.monthly_rewards()
        # Upstream cuts after ORDER BY actual_cost DESC without a tie-break. Every row shares the cut-off cost,
        # so an omitted peer could take any of the top ranks: nothing is promised until the list is complete.
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal("admin-jwt")).json()
        self.assertIs(body["truncated"], True)
        self.assertEqual([row["rank"] for row in body["ranking"][:3]], [1, 2, 3])
        self.assertTrue(all(row["reward"] is None and row["tentative"] is True for row in body["ranking"]))
        # Only the rows sharing the cut-off cost are provisional; rows safely above the cut keep their reward.
        for user_id, cost in ((1000, 5), (1001, 4), (1002, 3)):
            next(row for row in self.upstream.usage if row["user_id"] == user_id)["actual_cost"] = float(cost)
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal("admin-jwt")).json()
        self.assertEqual([(row["rank"], row["user_id"], row["reward"], row.get("tentative")) for row in body["ranking"][:4]],
                         [(1, 1000, "30.00", None), (2, 1001, "20.00", None), (3, 1002, "10.00", None), (4, 1003, None, True)])
        self.assertTrue(all(row.get("tentative") is True for row in body["ranking"][3:]))
        self.assertEqual(list(body["ranking"][0]), self.ROW_KEYS[:-1] + ["user_id", "reward"])
        self.assertEqual(list(body["ranking"][3]), self.ROW_KEYS[:-1] + ["user_id", "reward", "tentative"])
        self.upstream.usage.pop()
        body = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()
        self.assertIs(body["truncated"], False)
        self.assertEqual([row["reward"] for row in body["ranking"][:3]], ["30.00", "20.00", "10.00"])
        self.assertTrue(all("tentative" not in row for row in body["ranking"]))
        self.assertEqual([list(row) for row in body["ranking"]], [self.ROW_KEYS] * 199)

    def test_admin_portal_ranking_shows_real_names_and_ids_only(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        response = self.client.get("/_helper/api/portal/ranking", headers=self.portal("admin-jwt"))
        self.assertEqual(response.status_code, 200)
        rows = response.json()["ranking"]
        self.assertEqual([(row["rank"], row["label"], row["user_id"], row["is_me"]) for row in rows],
                         [(1, "bob@example.test", 8, False), (2, "alice@example.test", 7, False)])
        self.assertEqual([list(row) for row in rows], [self.ROW_KEYS[:-1] + ["user_id", "reward"]] * 2)
        self.assertEqual(rows[0], {"rank": 1, "label": "bob@example.test", "requests": 200, "input_tokens": 5000, "output_tokens": 1000, "cache_tokens": 800,
                                   "total_tokens": 6000, "actual_cost": 2.5, "unit_price": "416.6667", "is_me": False, "user_id": 8, "reward": None})
        for forbidden in ("private_future_field", "account_cost", "Administrator", "admin@example.test", "removed@example.test", "secret"):
            self.assertNotIn(forbidden, response.text)

    def test_user_ranking_label_falls_back_to_masked_username_then_rank(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        self.upstream.users[0].pop("email")
        self.upstream.users[1].update(username="", email=None)
        rows = self.client.get("/_helper/api/portal/ranking", headers=self.portal()).json()["ranking"]
        self.assertEqual([(row["label"], row["is_me"]) for row in rows], [("用户 #1", False), ("Al***", True)])
        self.assertEqual([list(row) for row in rows], [self.ROW_KEYS] * 2)

    def test_ranking_identity_projection_handles_unusual_stored_addresses(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        path = "/_helper/api/portal/ranking"
        ordinary, admin = self.portal(), self.portal("admin-jwt")
        first, second = self.upstream.users[:2]
        first["username"] = "PrivateHandle"
        second["email"] = "alpha+other@EXAMPLE.test"
        for email, expected in (
            ("", "Pr***"), (" \t", "Pr***"), ("q@EXAMPLE.test", "q***@EXAMPLE.test"), ("qr@EXAMPLE.test", "q***@EXAMPLE.test"),
            ("al" + "x" * 8192 + "@EXAMPLE.test", "al***@EXAMPLE.test"), ("alpha+private@EXAMPLE.test", "al***@EXAMPLE.test"),
            ("ab***@x.test", "***@x.test"), ("***@x.test", "***"), ("\x00q@x.test", "***@x.test"), ("bad@x.\ntest", "***"),
        ):
            with self.subTest(label=expected):
                first["email"] = email
                response = self.client.get(path, headers=ordinary)
                self.assertEqual(response.status_code, 200)
                rows = response.json()["ranking"]
                # Colliding labels must not merge rows or move the self marker to the other user.
                self.assertEqual([(row["label"], row["is_me"]) for row in rows], [("al***@EXAMPLE.test", False), (expected, True)])
                self.assertEqual([list(row) for row in rows], [self.ROW_KEYS] * 2)
                for raw in ("PrivateHandle", second["username"], second["email"], '"user_id"', '"email"', '"username"'):
                    self.assertNotIn(raw, response.text)
                if email.strip():
                    self.assertNotIn(email, response.text)
                admin_rows = self.client.get(path, headers=admin).json()["ranking"]
                self.assertEqual([(row["user_id"], row["label"]) for row in admin_rows],
                                 [(second["id"], second["email"]), (first["id"], email if email.strip() else first["username"])])

    def test_a_masked_label_never_equals_the_complete_address_of_another_listed_user(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        first, second = self.upstream.users[:2]
        # abigail@example.test is masked to ab***@example.test, which is the real address of the other user.
        first["email"], second["email"] = "ab***@example.test", "abigail@example.test"
        response = self.client.get("/_helper/api/portal/ranking", headers=self.portal())
        rows = response.json()["ranking"]
        self.assertEqual([row["label"] for row in rows], ["***@example.test"] * 2)
        for complete in ("ab***@example.test", "abigail@example.test", "user_id"):
            self.assertNotIn(complete, response.text)

    def test_admin_ranking_label_falls_back_to_username_then_user_id(self):
        self.enable_modules(ranking=True, ranking_admins=False)
        self.upstream.users[0].pop("email")
        self.upstream.users[1].update(username="", email=None)
        rows = self.client.get("/_helper/api/portal/ranking", headers=self.portal("admin-jwt")).json()["ranking"]
        self.assertEqual([(row["label"], row["user_id"]) for row in rows], [("用户 #8", 8), ("Alice", 7)])
        self.assertEqual(all(list(row) == self.ROW_KEYS[:-1] + ["user_id", "reward"] for row in rows), True)

    def test_disabled_module_denies_portal_data_and_page(self):
        portal = self.portal()
        self.assertEqual(self.client.get("/_helper/api/portal/ranking", headers=portal).status_code, 404)
        self.assertEqual(self.client.get("/_helper/features/ranking").status_code, 404)
        self.assertEqual(self.client.get("/_helper/features/unknown").status_code, 404)

    def test_menu_sync_preserves_unrelated_entries_and_commits_after_verification(self):
        original = deepcopy(self.upstream.settings_data["custom_menu_items"][0])
        response = self.client.put("/_helper/api/admin/modules", json={"pricing": True}, headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        menus = self.upstream.settings_data["custom_menu_items"]
        self.assertEqual(menus[0], original)
        self.assertEqual(menus[1]["id"], "sub2api-helper-pricing")
        self.assertEqual(menus[1]["sort_order"], 1)
        self.assertEqual(menus[1]["url"], "https://helper.example.test/_helper/features/pricing")
        self.assertEqual({key: self.store.get_setting("modules")[key] for key in ("benchmark", "pricing", "ranking", "catalog")},
                         {"benchmark": False, "pricing": True, "ranking": False, "catalog": False})
        response = self.client.put("/_helper/api/admin/modules", json={}, headers=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.upstream.settings_data["custom_menu_items"], [original])

    def test_operations_menu_sync_renames_in_place_and_preserves_user_placement(self):
        settings = {'operations': True, 'visibility': {'operations': 'user'}}
        path = '/_helper/api/admin/modules'
        self.assertEqual(self.client.put(path, json=settings, headers=self.auth).status_code, 200)
        current = self.upstream.settings_data['custom_menu_items']
        current[-1].update(label='运营流水', sort_order=21, future_option='keep')
        expected = deepcopy(current)
        expected[-1]['label'] = '站点收支公开'
        writes_before = len(self.upstream.writes)
        for _ in range(2):
            response = self.client.post('/_helper/api/admin/menu-settings/sync', headers=self.auth)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(self.upstream.settings_data['custom_menu_items'], expected)
        self.assertEqual(len(self.upstream.writes), writes_before + 1)

    def test_unconfirmed_or_failed_menu_write_never_changes_local_visibility(self):
        self.upstream.menu_write_applies = False
        response = self.client.put("/_helper/api/admin/modules", json={"ranking": True}, headers=self.auth)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(self.store.get_setting("modules", {}), {})
        self.assertEqual(self.client.get("/_helper/features/ranking").status_code, 404)
        self.upstream.menu_error = UpstreamError("Permission denied", 403)
        response = self.client.put("/_helper/api/admin/modules", json={"ranking": True}, headers=self.auth)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(self.store.get_setting("modules", {}), {})

    def test_malformed_upstream_menu_is_handled_as_incompatible(self):
        self.upstream.settings_data["custom_menu_items"] = [None]
        response = self.client.put("/_helper/api/admin/modules", json={"ranking": True}, headers=self.auth)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(self.upstream.writes, [])

    def test_date_validation_prevents_unbounded_or_inverted_requests(self):
        for query in ("start_date=2026-11-17&end_date=2026-01-01", "start_date=2020-01-01&end_date=2026-11-17", "start_date=tomorrow"):
            with self.subTest(query=query):
                response = self.client.get("/_helper/api/admin/analytics/models?" + query, headers=self.auth)
                self.assertEqual(response.status_code, 422)
        self.assertEqual(self.upstream.model_tokens, [])

    def test_email_templates_crud_and_benchmark_summary_persistence(self):
        created = self.client.post("/_helper/api/admin/email-templates", json={
            "name": "维护通知", "subject": "计划维护 {username}", "body": "请知悉 {email}",
        }, headers=self.auth)
        self.assertEqual(created.status_code, 200, created.text)
        tid = created.json()["id"]
        listed = self.client.get("/_helper/api/admin/email-templates", headers=self.auth).json()
        self.assertEqual([t['id'] for t in listed if not t.get('builtin')], [tid])
        defaults = [t for t in listed if t.get('builtin')]
        self.assertEqual([t['id'] for t in defaults], ['builtin:inactive', 'builtin:maintenance'])
        updated = self.client.put(f"/_helper/api/admin/email-templates/{tid}", json={
            "name": "紧急通知", "subject": "更新主题", "body": "更新正文",
        }, headers=self.auth)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["name"], "紧急通知")
        self.assertEqual(self.client.delete(f"/_helper/api/admin/email-templates/{tid}", headers=self.auth).status_code, 200)
        self.assertEqual(self.client.get("/_helper/api/admin/email-templates", headers=self.auth).json(), defaults)
        # Benchmark run recording keeps minimal summary only (no key/prompts/answers) and prunes to 20
        for idx in range(22):
            self.store.record_benchmark_run(
                group_id=3, model="gpt-5", api_format="responses",
                passed=4 if idx < 21 else 2, graded=5, total=5, error_count=0, latency_ms=120, status="ok",
            )
        count = self.store._db.execute(
            "SELECT COUNT(*) FROM benchmark_runs WHERE group_id=? AND model=?", (3, "gpt-5")
        ).fetchone()[0]
        self.assertEqual(count, 20)
        summary = self.store.benchmark_summaries([3])[(3, "gpt-5")]
        self.assertEqual(len(summary["graded"]), 2)
        self.assertEqual((summary["graded"][0]["passed"], summary["graded"][1]["passed"]), (2, 4))

    def test_admin_ranking_includes_date_range_and_timezone_for_default_and_explicit_window(self):
        default_resp = self.client.get("/_helper/api/admin/analytics/ranking", headers=self.auth)
        self.assertEqual(default_resp.status_code, 200, default_resp.text)
        body = default_resp.json()
        self.assertEqual(body["timezone"], self.config.timezone)
        start, end = date.fromisoformat(body["start_date"]), date.fromisoformat(body["end_date"])
        self.assertEqual((end - start).days, 29)
        self.assertEqual(self.upstream.ranking_calls[-1][:2], (body["start_date"], body["end_date"]))
        self.assertEqual(body["ranking"], [{"user_id": 8, "email": "bob@example.test", "actual_cost": 2.5}])

        explicit = self.client.get("/_helper/api/admin/analytics/ranking?start_date=2026-11-01&end_date=2026-11-30", headers=self.auth)
        self.assertEqual(explicit.status_code, 200, explicit.text)
        ebody = explicit.json()
        self.assertEqual((ebody["start_date"], ebody["end_date"], ebody["timezone"]),
                         ("2026-11-01", "2026-11-30", self.config.timezone))
        self.assertEqual(self.upstream.ranking_calls[-1][:2], ("2026-11-01", "2026-11-30"))

    def test_builtin_edits_and_reset_do_not_rewrite_sent_messages(self):
        root = '/_helper/api/admin'
        templates = root + '/email-templates'
        path = templates + '/builtin:maintenance'
        original = self.client.get(templates, headers=self.auth).json()
        change = {'name': '夜间维护', 'color': 'blue', 'subject': '维护 · {username}', 'body': '您好 {email}'}
        self.assertEqual(self.client.put(path, json=change, headers=self.portal()).status_code, 401)
        self.assertEqual(self.client.put(templates + '/builtin:nope', json=change, headers=self.auth).status_code, 404)
        self.assertEqual(self.client.delete(path, headers=self.auth).status_code, 409)
        self.assertEqual(self.client.put(path, json=change, headers=self.auth).json(),
                         {**change, 'id': 'builtin:maintenance', 'builtin': True})
        self.assertEqual(self.client.get(templates, headers=self.auth).json()[1]['color'], 'blue')
        mail = {'subject': '维护 · 本次通知', 'body': '您好！\n<em>临时调整至 03:00</em>'}
        sent = self.client.post(root + '/users/8/email', headers=self.auth,
                                json={**mail, 'template_id': 'builtin:maintenance'})
        self.assertEqual(sent.status_code, 200, sent.text)
        summary = self.client.get(root + '/mail-summaries', headers=self.auth).json()['summaries']['8']
        self.assertEqual(summary['tone'], 'blue')
        self.assertIn('夜间维护', summary['tone_label'])
        self.assertEqual(self.client.post(path + '/reset', headers=self.auth).json(), original[1])
        self.assertEqual(self.client.get(templates, headers=self.auth).json(), original)
        history = root + '/mail-history'
        item, = self.client.get(history, headers=self.auth).json()['items']
        self.assertTrue(item['has_content'])
        self.assertNotIn('body', item)
        url = f"{history}/{item['id']}"
        self.assertEqual(self.client.get(url, headers=self.portal('admin-jwt')).status_code, 401)
        detail = self.client.get(url, headers=self.auth)
        self.assertEqual(detail.json(), mail)
        self.assertEqual(detail.headers['cache-control'], 'no-store')
        self.assertNotIn('临时调整', self.client.get(root + '/audit', headers=self.auth).text)
        for site in (self.config.sub2api_url, 'https://other.example.test'):
            self.store.record_mail(scope=site, user_id=8, kind='manual_console', subject='old',
                                   **({'body': 'other'} if site != self.config.sub2api_url else {}))
            ident = self.store.mail_history_page(scope=site)['items'][0]['id']
            self.assertEqual(self.client.get(f'{history}/{ident}', headers=self.auth).status_code, 404)
        self.assertFalse(self.client.get(history, headers=self.auth).json()['items'][0]['has_content'])

    def test_admin_mail_history_pagination_filters_summaries_and_site_isolation(self):
        # Preview and failed sends never record mail history.
        rule = self.reminder_rule(enabled=True, disable_after_email=False)
        preview = self.preview_reminder(rule, 7).json()
        self.assertEqual(self.client.get("/_helper/api/admin/mail-history", headers=self.auth).json(), {
            "items": [], "page": 1, "page_size": 20, "total": 0, "max_id": None,
        })
        self.mailer.error = RuntimeError("smtp down")
        self.assertEqual(self.client.post("/_helper/api/admin/users/7/email", headers=self.auth,
                                          json={"subject": "失败", "body": "不应记录"}).status_code, 502)
        self.assertEqual(self.send_reminder(preview, 7).status_code, 502)
        self.assertEqual(self.client.get("/_helper/api/admin/mail-history", headers=self.auth).json()["total"], 0)
        self.mailer.error = None

        # Send manual console, reminder test, and scheduled idle reminder.
        self.assertEqual(self.client.post("/_helper/api/admin/users/7/email", headers=self.auth,
                                          json={"subject": "手工邮件", "body": "私密正文1"}).status_code, 200)
        self.assertEqual(self.send_reminder(preview, 7).status_code, 200)
        self.client.portal.call(self.app.state.engine.tick, datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertEqual(self.client.post("/_helper/api/admin/users/8/email", headers=self.auth,
                                          json={"subject": "给Bob", "body": "私密正文2"}).status_code, 200)

        # Page 1 snapshot stays stable when another mail arrives before reading page 2.
        p1 = self.client.get("/_helper/api/admin/mail-history?page=1&page_size=2", headers=self.auth)
        self.assertEqual(p1.status_code, 200, p1.text)
        d1 = p1.json()
        self.assertEqual((d1["total"], len(d1["items"])), (4, 2))
        self.assertNotIn("私密正文", p1.text)
        self.assertTrue(all("body" not in item for item in d1["items"]))

        self.assertEqual(self.client.post("/_helper/api/admin/users/8/email", headers=self.auth,
                                          json={"subject": "追加邮件", "body": "私密正文3"}).status_code, 200)
        p2 = self.client.get(f"/_helper/api/admin/mail-history?page=2&page_size=2&max_id={d1['max_id']}", headers=self.auth)
        d2 = p2.json()
        self.assertEqual((d2["total"], len(d2["items"]), d2["max_id"]), (4, 2, d1["max_id"]))
        self.assertEqual(len({item["id"] for item in d1["items"] + d2["items"]}), 4)
        for item, (_, subject, body) in zip(reversed(d1['items'] + d2['items']), self.mailer.sent[:4], strict=True):
            self.assertTrue(item['has_content'])
            self.assertEqual(self.client.get(f"/_helper/api/admin/mail-history/{item['id']}", headers=self.auth).json(),
                             {'subject': subject, 'body': body})

        # Kind & user_id filters
        manual = self.client.get("/_helper/api/admin/mail-history?kind=manual", headers=self.auth).json()
        self.assertEqual(manual["total"], 3)
        self.assertTrue(all(item["kind"] in ("manual_console", "manual_native") for item in manual["items"]))
        idle = self.client.get("/_helper/api/admin/mail-history?kind=idle_reminder", headers=self.auth).json()
        self.assertEqual([item["user_id"] for item in idle["items"]], [7])
        test_only = self.client.get("/_helper/api/admin/mail-history?kind=reminder_test&user_id=7", headers=self.auth).json()
        self.assertEqual(test_only["total"], 1)

        # Admin summaries and legacy reminder-marks backward compatibility
        summaries = self.client.get("/_helper/api/admin/mail-summaries", headers=self.auth).json()["summaries"]
        self.assertEqual(sorted(summaries), ["7", "8"])
        self.assertTrue(summaries["7"]["reminded"])
        self.assertEqual(summaries["7"]["count"], 3)
        self.assertIsNotNone(summaries["7"]["idle_reminder"])
        self.assertIsNotNone(summaries["7"]["reminder_test"])
        self.assertEqual(summaries["7"]["manual"]["kind"], "manual_console")
        self.assertFalse(summaries["8"]["reminded"])
        self.assertEqual(summaries["8"]["count"], 2)
        marks = self.client.get("/_helper/api/admin/reminder-marks", headers=self.auth).json()["marks"]
        self.assertEqual(list(marks), ["7"])

        # Console mail composed from a template tints the row; free-form does not.
        template = self.client.post("/_helper/api/admin/email-templates", headers=self.auth,
                                    json={"name": "续费", "subject": "s", "body": "b", "color": "green"}).json()
        self.assertEqual(template["color"], "green")
        self.assertEqual(self.client.post("/_helper/api/admin/email-templates", headers=self.auth,
                                          json={"name": "n", "subject": "s", "body": "b"}).json()["color"], "gray")
        self.assertEqual(self.client.post("/_helper/api/admin/email-templates", headers=self.auth,
                                          json={"name": "n", "subject": "s", "body": "b", "color": "#fff"}).status_code, 422)
        self.assertEqual([t["color"] for t in self.client.get("/_helper/api/admin/email-templates", headers=self.auth).json()][:1], ["green"])
        # User 8 only has manual mail, so a template tint is the only thing that can colour it.
        self.assertIsNone(self.client.get("/_helper/api/admin/mail-summaries", headers=self.auth).json()["summaries"]["8"]["tone"])
        sent = self.client.post("/_helper/api/admin/users/8/email", headers=self.auth, json={"subject": "s", "body": "b", "template_id": str(template["id"])})
        self.assertEqual(sent.status_code, 200, sent.text)
        tinted = self.client.get("/_helper/api/admin/mail-summaries", headers=self.auth).json()["summaries"]["8"]
        self.assertEqual((tinted["tone"], tinted["tone_label"]), ("green", "已发模板邮件「续费」"))

        # Clearing returns one user's row to normal without touching the others or the history.
        clear = "/_helper/api/admin/users/7/mail-marks/clear"
        self.assertEqual(self.client.post(clear).status_code, 401)
        cleared = self.client.post(clear, headers=self.auth)
        self.assertEqual(cleared.status_code, 200, cleared.text)
        self.assertTrue(cleared.json()["reminded"])
        after = self.client.get("/_helper/api/admin/mail-summaries", headers=self.auth).json()["summaries"]
        self.assertEqual(sorted(after), ["8"])
        self.assertEqual(self.client.get("/_helper/api/admin/reminder-marks", headers=self.auth).json()["marks"], {})
        self.assertGreaterEqual(self.client.get("/_helper/api/admin/mail-history?user_id=7", headers=self.auth).json()["total"], 3)
        self.assertEqual(self.client.post("/_helper/api/admin/users/0/mail-marks/clear", headers=self.auth).status_code, 422)

        # Auth & validation
        for path in ("/_helper/api/admin/mail-history", "/_helper/api/admin/mail-summaries"):
            self.assertEqual(self.client.get(path, headers=self.portal()).status_code, 401)
        for query in ("kind=bogus", "page=0", "page_size=101", "user_id=0", "max_id=0"):
            self.assertEqual(self.client.get("/_helper/api/admin/mail-history?" + query, headers=self.auth).status_code, 422)

        # Site-scope isolation: opening a persisted DB for a different upstream URL sees neither Site A's history nor legacy ledger marks.
        with tempfile.TemporaryDirectory() as tmp:
            db_path = tmp + "/helper.db"
            site_a_app = create_app(
                replace(self.config, db_path=db_path, sub2api_url="https://site-a.example.test"),
                upstream=self.upstream, mailer=self.mailer, background=False,
            )
            with TestClient(site_a_app) as client_a:
                client_a.app.state.store.ledger_set(
                    "reminder-test:user:7",
                    {"rule_id": 1, "rule_name": "旧规则", "at": "2026-10-01T00:00:00+00:00"},
                )
                self.assertEqual(client_a.post("/_helper/api/admin/users/7/email", headers=self.auth,
                                               json={"subject": "SiteA", "body": "body"}).status_code, 200)
                self.assertEqual(client_a.get("/_helper/api/admin/mail-history", headers=self.auth).json()["total"], 1)
                self.assertIn("7", client_a.get("/_helper/api/admin/mail-summaries", headers=self.auth).json()["summaries"])
                # Site A is the home scope, so the legacy ledger row still surfaces through reminder-marks.
                self.assertEqual(client_a.get("/_helper/api/admin/reminder-marks", headers=self.auth).json()["marks"],
                                 {"7": {"rule_id": 1, "rule_name": "旧规则", "at": "2026-10-01T00:00:00+00:00"}})
            site_b_app = create_app(
                replace(self.config, db_path=db_path, sub2api_url="https://site-b.example.test"),
                upstream=self.upstream, mailer=self.mailer, background=False,
            )
            with TestClient(site_b_app) as client_b:
                self.assertEqual(client_b.get("/_helper/api/admin/mail-history", headers=self.auth).json()["total"], 0)
                self.assertEqual(client_b.get("/_helper/api/admin/mail-summaries", headers=self.auth).json(), {"summaries": {}})
                # The legacy ledger row must not leak into a rebound site's marks either.
                self.assertEqual(client_b.get("/_helper/api/admin/reminder-marks", headers=self.auth).json(), {"marks": {}})

    def test_combined_usage_from_upstream_to_preview_console_and_native_tint(self):
        config = replace(self.config, db_path=':memory:', native_ui=True)
        users = {7: dict(self.upstream.users[0], balance=178.28), 8: dict(self.upstream.users[1], balance=0)}
        batches = []

        def handle(request):
            import json
            path = request.url.path
            if path == '/api/v1/settings/public':
                self.assertNotIn('x-api-key', request.headers)
                data = {'server_timezone': 'Asia/Shanghai'}
            elif path == '/api/v1/admin/settings':
                data = self.upstream.settings_data
            elif path == '/api/v1/admin/users':
                data = {'items': list(users.values()), 'total': 2}
            elif path == '/api/v1/admin/users/7':
                data = users[7]
            elif path == '/api/v1/admin/dashboard/users-usage':
                batches.append(json.loads(request.content)['user_ids'])
                data = {'stats': {'7': {'user_id': 7, 'today_actual_cost': 253.466, 'total_actual_cost': 2899.31},
                                  '8': {'user_id': 8, 'today_actual_cost': 0, 'total_actual_cost': 250}}}
            else:
                self.fail('unexpected upstream endpoint')
            return httpx.Response(200, json={'code': 0, 'data': data})

        raw = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        self.addCleanup(lambda: asyncio.run(raw.aclose()))
        proxy = AsyncMock()
        proxy.profile.return_value = self.upstream.users[2]
        app = create_app(config, upstream=Upstream(config, raw), native_proxy=proxy, mailer=self.mailer, background=False)
        with TestClient(app) as client:
            rule = app.state.store.create('automations', {'name': '余额', 'type': 'balance_below_usage', 'enabled': True,
                                                          'timezone': 'America/New_York', 'color': 'green'})
            path = f"/_helper/api/admin/automations/{rule['id']}"
            preview = client.post(path + '/preview', headers=self.auth).json()
            self.assertEqual([(a['user_id'], a['spent']) for a in preview['actions']], [(7, '253.466')])
            self.assertIsNone(app.state.store.get_setting('user_flags'))
            result = client.post(path + '/run', headers=self.auth).json()
            self.assertEqual(result['actions'], preview['actions'])
            console = client.get('/_helper/api/admin/users?with_marks=true', headers=self.auth).json()['summaries']
            self.assertEqual(list(console), ['7'])
            native = '/_helper/api/users/mail-summaries?user_id=7'
            auth = {'Authorization': 'Bearer offline-admin'}
            row = client.get(native, headers=auth).json()['items'][0]
            self.assertEqual((row['tone'], row['source'], row['tone_label']),
                             ('green', 'balance', '余额 $178.28 低于今日总消耗（含订阅） $253.47'))
            self.assertEqual(row['balance_flag_id'], console['7']['balance_flag_id'])
            users[7]['balance'] = 253.466
            self.assertEqual(client.get(native + '&refresh=true', headers=auth).json(), {'items': []})
            self.assertEqual(batches, [[7, 8], [7, 8]], 'display and recharge never trigger a usage scan')
            self.assertEqual(self.mailer.sent, [])

    def test_console_balance_marks_combined_read_live_check_and_dismiss(self):
        now = datetime.now(timezone.utc)
        rule = self.store.create("automations", {"name": "余额", "type": "balance_below_usage", "enabled": True, "color": "red", "timezone": "Asia/Shanghai"})
        self.store.record_balance_scan(rule_id=rule["id"], site=self.config.sub2api_url, zone="Asia/Shanghai", now=now, truncated=False,
                                       day=now.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat(), cleared=set(),
                                       flagged=[{"user_id": 7, "balance": "1", "spent": "3"}])
        self.upstream.users[0]["balance"] = 1
        base = "/_helper/api/admin/users"
        self.assertIsInstance(self.client.get(base, headers=self.auth).json(), list)
        self.assertNotIn("balance", str(self.client.get(base, headers=self.auth).json()))
        combined = self.client.get(base + "?with_marks=true", headers=self.auth).json()
        self.assertEqual(set(combined), {"users", "summaries", "marks"})
        mark = combined["summaries"]["7"]
        self.assertEqual((mark["source"], mark["tone"], mark["has_mail"]), ("balance", "red", False))
        flag_id = mark["balance_flag_id"]
        # The standalone summaries read checks the wallet live as well.
        self.upstream.users[0]["balance"] = 3
        self.assertEqual(self.client.get("/_helper/api/admin/mail-summaries", headers=self.auth).json(), {"summaries": {}})
        self.assertEqual(self.client.get(base + "?with_marks=true", headers=self.auth).json()["summaries"], {})
        dismiss = base + "/7/balance-flag/dismiss"
        self.assertEqual(self.client.post(dismiss, json={"balance_flag_id": flag_id}).status_code, 401)
        self.assertEqual(self.client.post(dismiss, headers=self.auth, json={"balance_flag_id": flag_id}).status_code, 409, "stale: wallet covers usage")
        self.upstream.users[0]["balance"] = 1
        self.assertEqual(self.client.post(dismiss, headers=self.auth, json={"balance_flag_id": "other"}).status_code, 409)
        self.assertEqual(self.client.post(dismiss, headers=self.auth, json={"balance_flag_id": flag_id}).json(), {"ok": True})
        self.assertEqual(self.client.get(base + "?with_marks=true", headers=self.auth).json()["summaries"], {})
        self.assertEqual(self.upstream.writes, [])

    def test_model_price_extended_capabilities_validation_and_cost_round_trip(self):
        path = "/_helper/api/admin/pricing-settings"
        payload = {
            "cost_items": [{"name": "rent", "period": "month", "amount": "10.00"}],
            "model_prices": {
                "cap-only": {
                    "context_tokens": "128000",
                    "max_output_tokens": 16384,
                    "input_modalities": ["image", "text", "image"],
                    "output_modalities": ["text"],
                    "reasoning_efforts": ["high", "low", "high"],
                },
                "non-reasoner": {"supports_reasoning": False},
                "mixed": {"input": "1.25", "context_tokens": 200000, "supports_reasoning": True},
            },
        }
        saved = self.client.put(path, headers=self.auth, json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        body = saved.json()
        self.assertEqual(body["model_prices"]["cap-only"], {
            "input": None, "output": None, "cache_read": None, "cache_write": None,
            "context_tokens": 128000, "max_output_tokens": 16384,
            "input_modalities": ["text", "image"], "output_modalities": ["text"],
            "reasoning_efforts": ["low", "high"],
        })
        self.assertEqual(body["model_prices"]["non-reasoner"], {
            "input": None, "output": None, "cache_read": None, "cache_write": None,
            "supports_reasoning": False,
        })
        # Round-trip through GET and PUT preserves everything identically.
        fetched = self.client.get(path, headers=self.auth).json()
        self.assertEqual(fetched, body)
        self.assertEqual(self.client.put(path, headers=self.auth, json=fetched).json(), body)

        # Editing a cost item via CostSettings.save (cost_items.py:315) round-trips extended model_prices intact.
        self.assertEqual(self.client.put("/_helper/api/admin/price-comparison", headers=self.auth,
                                         json={"credits_per_cny": "10", "cny_per_usd": "7.2"}).status_code, 200)
        listed = self.client.get("/_helper/api/admin/operations/cost-items", headers=self.auth)
        cost_id = listed.json()["items"][0]["cost_id"]
        category_id = next(c["id"] for c in listed.json()["categories"] if c["id"] not in ("subscription", "other_expense"))
        edited = self.client.put(
            f"/_helper/api/admin/operations/cost-items/{cost_id}",
            headers=self.auth | {"If-Match": listed.headers["etag"]},
            json={"currency": "CNY", "original_amount": "50.00", "category": category_id},
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(self.client.get(path, headers=self.auth).json()["model_prices"], body["model_prices"])

        # Invalid capability combinations and error text check
        empty = self.client.put(path, headers=self.auth, json={"model_prices": {"m": {}}})
        self.assertEqual(empty.status_code, 422)
        self.assertIn("至少填写一种单价或模型信息", empty.text)
        for bad in (
            {"input_modalities": []},
            {"reasoning_efforts": []},
            {"reasoning_efforts": ["none"]},
            {"reasoning_efforts": ["high"], "supports_reasoning": False},
            {"context_tokens": True},
            {"context_tokens": False},
            {"context_tokens": 0},
            {"context_tokens": -1},
            {"context_tokens": 100_000_001},
            {"context_tokens": 128000.5},
            {"context_tokens": "1e5"},
            {"max_output_tokens": "0"},
            {"input_modalities": ["hologram"]},
            {"output_modalities": "text"},
            {"supports_reasoning": "true"},
            {"supports_reasoning": 1},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.client.put(path, headers=self.auth, json={"model_prices": {"m": bad}}).status_code, 422)


class PortalReadConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store, self.upstream = Store(':memory:'), FakeUpstream()
        self.prices = PriceCatalog('')
        self.config = Config(sub2api_url='https://sub2api.example.test', sub2api_admin_key='fixture-key',
                             admin_token='fixture-token', db_path=':memory:')
        candidate = AsyncMock()
        candidate.request.return_value = {'required': False}
        self.app = create_app(self.config, store=self.store, upstream=self.upstream, mailer=FakeMailer(),
                              connector=lambda _: candidate, price_catalog=self.prices, background=False)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                                                    base_url='http://helper.test'))

    async def login(self):
        return await self.client.post('/_helper/api/portal/session', json={'token': 'other-user-jwt'})

    async def rebind(self):
        response = await self.client.post('/_helper/api/admin/connection',
                                          json={'url': self.config.sub2api_url, 'admin_key': self.config.sub2api_admin_key})
        self.assertEqual(response.status_code, 200)

    async def test_rebind_during_settings_or_profile_stops_session_exchange_and_reuse(self):
        url = '/_helper/api/portal/modules'
        for reuse in (False, True):
            for method in ('settings', 'profile'):
                with self.subTest(reuse=reuse, method=method):
                    headers = {'X-Portal-Session': (await self.login()).json()['session']} if reuse else {}
                    before = len(self.upstream.profile_tokens)
                    started, resume = asyncio.Event(), asyncio.Event()
                    original = getattr(self.upstream, method)

                    async def delayed(*args):
                        result = await original(*args)
                        started.set()
                        await resume.wait()
                        return result

                    with patch.object(self.upstream, method, delayed):
                        request = asyncio.create_task(self.client.get(url, headers=headers) if reuse else self.login())
                        try:
                            await asyncio.wait_for(started.wait(), 2)
                            await self.rebind()
                        finally:
                            resume.set()
                        response = await asyncio.wait_for(request, 2)
                    self.assertEqual(response.status_code, 409)
                    self.assertEqual(set(response.json()), {'detail'})
                    self.assertEqual(len(self.upstream.profile_tokens) - before, int(method == 'profile'))

    async def test_pricing_rechecks_costs_and_access_after_the_last_catalog_read(self):
        self.store.set_setting('price_basis', {'credits_per_cny': '10'})
        key = '/_helper/api/admin/group-costs'
        headers = {'Authorization': 'Bearer ' + self.config.admin_token}

        async def configure(fee):
            tag = (await self.client.get(key, headers=headers)).headers['etag']
            response = await self.client.put(key, headers={**headers, 'If-Match': tag}, json={
                'group_id': 3, 'fixed_cny': fee, 'platforms': [], 'shares': []})
            self.assertEqual(response.status_code, 200, response.text)

        for change, status in [('success', 200), ('cost', 200), ('hide', 403), ('disable', 404), ('rebind', 409)]:
            with self.subTest(change=change):
                self.store.set_setting('modules', {'pricing': True})
                await self.rebind()
                await configure('300')
                member = {'X-Portal-Session': (await self.login()).json()['session']}
                started, resume = asyncio.Event(), asyncio.Event()

                async def ensure():
                    started.set()
                    await resume.wait()
                    return False

                self.prices.ensure = ensure
                self.upstream.user_key_group_ids = AsyncMock()
                self.upstream.models = AsyncMock(return_value={'models': [AppTests.usage('public', 4000, cost=6000)]})
                request = asyncio.create_task(self.client.get('/_helper/api/portal/models', headers=member))
                try:
                    await asyncio.wait_for(started.wait(), 1)
                    if change == 'cost':
                        await configure('600')
                    elif change == 'rebind':
                        await self.rebind()
                    elif change in ('disable', 'hide'):
                        self.store.set_setting('modules', {'pricing': change != 'disable', 'visibility': {'pricing': 'admin'}})
                finally:
                    resume.set()
                result = await request
                self.assertEqual(result.status_code, status, result.text)
                if status == 200:
                    estimate = result.json()['group_estimate']
                    self.assertEqual((estimate['monthly_cny'], estimate['break_even_multiplier'], estimate['status']),
                                     ('600.00', '1', 'loss') if change == 'cost' else ('300.00', '0.5', 'profit'))
                else:
                    self.assertEqual(set(result.json()), {'detail'})
                self.upstream.models.assert_awaited_once()
                self.upstream.user_key_group_ids.assert_not_awaited()

    async def test_member_overhead_lookup_rechecks_module_and_binding_on_success_or_failure(self):
        auth = {'Authorization': 'Bearer ' + self.config.admin_token}
        day = (await self.client.get('/_helper/api/admin/group-costs', headers=auth)).json()['end_date']
        expense = await self.client.post('/_helper/api/admin/operations/entries',
            headers={**auth, 'Idempotency-Key': 'concurrent-fees'},
            json={'date': day, 'amount': '20', 'category': 'fees', 'direction': 'expense'})
        self.assertEqual(expense.status_code, 200, expense.text)
        for status in (403, 409):
            self.store.set_setting('modules', {'pricing': True})
            member = {'X-Portal-Session': (await self.login()).json()['session']}
            original = self.upstream.list_groups

            async def changed():
                if status == 403:
                    self.store.set_setting('modules', {'pricing': True, 'visibility': {'pricing': 'admin'}})
                    raise TimeoutError()
                await self.rebind()
                return await original()

            with patch.object(self.upstream, 'list_groups', changed):
                result = await self.client.get('/_helper/api/portal/models', headers=member)
            self.assertEqual(result.status_code, status, result.text)
            self.assertEqual(set(result.json()), {'detail'})

    async def test_catalog_overlaps_independent_reads_and_projects_current_access(self):
        headers = {'X-Portal-Session': (await self.login()).json()['session']}
        self.upstream.admin_model_keys = AsyncMock(return_value=[{'id': 3, 'group_id': 3, 'key': 'fixture-key'}])
        for change, status in [('prices', 200), ('hide', 403), ('disable', 404), ('rebind', 409)]:
            with self.subTest(change=change):
                self.store.set_setting('modules', {'catalog': True})
                await self.rebind()  # cold directory and cold group for every case
                gateway, prices, resume = asyncio.Event(), asyncio.Event(), asyncio.Event()

                async def listing(key):
                    gateway.set()
                    await prices.wait()
                    return [{'name': 'fixture-model'}]

                async def ensure():
                    prices.set()
                    await resume.wait()
                    return False

                self.prices.ensure, self.upstream.list_models = ensure, listing
                request = asyncio.create_task(self.client.get('/_helper/api/portal/catalog?view=quick', headers=headers))
                try:
                    await asyncio.wait_for(asyncio.gather(gateway.wait(), prices.wait()), 2)
                    if change == 'rebind':
                        await self.rebind()
                    else:
                        self.store.set_setting('modules', {'catalog': change != 'disable', 'catalog_prices': False,
                                                           'visibility': {'catalog': 'admin' if change == 'hide' else 'user'}})
                finally:
                    resume.set()
                response = await asyncio.wait_for(request, 2)
                self.assertEqual(response.status_code, status)
                if status == 200:
                    body = response.json()
                    self.assertIs(body['prices'], False)
                    self.assertIs(body['pending'], False)
                    self.assertNotIn('price', body['groups'][0]['models'][0])
                else:
                    self.assertEqual(set(response.json()), {'detail'})


class SchedulerConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_reminder_test_and_tick_are_independent_in_either_send_order(self):
        for first in ("tick", "test"):
            with self.subTest(first=first):
                await self.exercise_overlapping_reminders(first)

    async def exercise_overlapping_reminders(self, first):
        store, upstream, mailer = Store(":memory:"), FakeUpstream(), FakeMailer()
        config = Config(sub2api_url="https://sub2api.example.test", sub2api_admin_key="fixture-key", admin_token="fixture-token", db_path=":memory:")
        app = create_app(config, upstream=upstream, store=store, mailer=mailer, background=False)
        rule = store.create("rules", {"enabled": True, "disable_after_email": True, "name": "Idle", "days": 1})
        entered = [asyncio.Event(), asyncio.Event()]
        release = [asyncio.Event(), asyncio.Event()]

        async def blocked_send(*message):
            index = len(mailer.sent)
            mailer.sent.append(message)
            entered[index].set()
            await release[index].wait()

        mailer.send = blocked_send

        def test_mail_rows():
            return [row for row in store.mail_history_page(scope=config.sub2api_url)["items"] if row["kind"] == "reminder_test"]

        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                base_url="http://helper.test", headers={"Authorization": "Bearer " + config.admin_token}) as client:
            path = "/_helper/api/admin/users/7/reminder-"
            preview = (await client.get(path + "preview", params={"rule_id": rule["id"]})).json()
            calls = {"tick": lambda: app.state.engine.tick(datetime(2026, 12, 1, tzinfo=timezone.utc)),
                     "test": lambda: client.post(path + "test", json={"rule_id": rule["id"], "token": preview["token"]})}
            other = "test" if first == "tick" else "tick"
            async with asyncio.TaskGroup() as tasks:
                try:
                    active = {first: tasks.create_task(calls[first]())}
                    await asyncio.wait_for(entered[0].wait(), 2)
                    active[other] = tasks.create_task(calls[other]())
                    await asyncio.wait_for(entered[1].wait(), 2)
                    self.assertEqual(upstream.writes, [])
                    self.assertEqual(store.mail_history_page(scope=config.sub2api_url)["total"], 0)
                    self.assertEqual([s["status"] for s in store.ledger_list("rule:").values()], ["sending"])
                    release[0].set()
                    await asyncio.wait_for(active[first], 2)
                    self.assertEqual(bool(test_mail_rows()), first == "test")
                    self.assertEqual(bool(upstream.writes), first == "tick")
                finally:
                    for gate in release:
                        gate.set()
            self.assertEqual(active["test"].result().status_code, 200)
            self.assertEqual(mailer.sent, [(preview["recipient"], preview["subject"], preview["body"])] * 2)
            self.assertEqual(upstream.writes, [("user", 7, "disabled")])
            self.assertEqual([s["status"] for s in store.ledger_list("rule:").values()], ["done"])
            # Test sends never touch the ledger; the scoped mail records carry the mark.
            self.assertEqual(store.ledger_list("reminder-test:"), {})
            self.assertIn("7", store.reminder_test_marks(scope=config.sub2api_url))

    async def test_schedule_edit_waits_for_an_inflight_reconciliation(self):
        """A stop action cannot race a stale tick into writing after it completes."""
        store = Store(":memory:")
        upstream = FakeUpstream()
        config = Config(sub2api_url="https://sub2api.example.test", sub2api_admin_key="upstream-secret", admin_token="helper-local-secret")
        app = create_app(config, upstream=upstream, store=store, mailer=FakeMailer(), background=False)
        schedule = {"name": "Night", "account_ids": [1], "start": "23:00", "end": "09:00", "timezone": "Asia/Shanghai", "weekdays": list(range(7)), "enabled": True}
        saved = store.create("schedules", schedule)
        entered = asyncio.Event()
        resume = asyncio.Event()
        original_list = upstream.list_accounts

        async def delayed_accounts():
            entered.set()
            await resume.wait()
            return await original_list()

        upstream.list_accounts = delayed_accounts
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://helper.test") as client:
            tick = asyncio.create_task(app.state.engine.tick(datetime(2026, 11, 17, 15, tzinfo=timezone.utc)))
            await asyncio.wait_for(entered.wait(), 1)
            update = asyncio.create_task(client.put("/_helper/api/admin/schedules/" + str(saved["id"]), headers={"Authorization": "Bearer " + config.admin_token}, json=schedule | {"enabled": False}))
            try:
                await asyncio.sleep(0.02)
                self.assertFalse(update.done(), "Schedule mutation must wait until the current tick finishes")
                self.assertTrue(store.get("schedules", saved["id"])["enabled"])
            finally:
                resume.set()
                await asyncio.wait_for(tick, 1)
                response = await asyncio.wait_for(update, 1)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(store.get("schedules", saved["id"])["enabled"])
                self.assertEqual(upstream.writes, [("account", 1, True)])
                await upstream.close()
                store.close()


if __name__ == "__main__":
    unittest.main()
