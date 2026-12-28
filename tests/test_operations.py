import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import unittest
from types import SimpleNamespace
from unittest import mock

import httpx
from pydantic import ValidationError

from helper import operations
from helper.operations import (ADMIN_FIELDS, CATEGORIES, PUBLIC_FIELDS, SYNC_ERRORS, Cashbook, CashbookError, Entry, EntryChange,
                               EntryVoid, cents, masked_names, money)
from helper.store import Store
from helper.upstream import ORDER_FIELDS, Upstream, UpstreamError

SITE, OTHER_SITE = "https://sub.example.test", "https://other.example.test"
ZONE = "Asia/Shanghai"
ENTRY_FIELDS = ("date", "direction", "category", "amount", "person", "payment_icon", "payment_method", "note", "reference", "order_id")


def order(order_id, status="COMPLETED", pay_amount="72.00", **fields):
    """An order as the adapter projects it (amounts already exact Decimals), with the fields
    upstream also sends and the adapter drops."""
    try:
        amount = Decimal(pay_amount)
    except (InvalidOperation, TypeError, ValueError):
        amount = pay_amount  # a value upstream should never send: the book must send it to review
    return {"id": order_id, "status": status, "order_type": "balance", "currency": "CNY",
            "pay_amount": amount, "paid_at": "2026-12-05T02:00:00Z",
            "refund_at": None, "payment_type": "alipay", "provider_key": "alipay", "user_name": "alice",
            "amount": Decimal("10.5"), "bonus_amount": Decimal("2"), "refund_amount": Decimal("0"),
            "out_trade_no": "TRADE-SECRET", "recharge_code": "CODE-SECRET", **fields}


class FakeUpstream:
    def __init__(self, orders=(), enabled=True, error=None, gate=None):
        self.orders, self.enabled, self.error, self.gate = list(orders), enabled, error, gate
        self.calls = []

    async def payment_enabled(self):
        self.calls.append("enabled")
        return self.enabled

    async def payment_orders(self):
        self.calls.append("orders")
        if self.gate is not None:
            await self.gate.wait()
        if self.error is not None:
            raise self.error
        return self.orders


class SlowUpstream(FakeUpstream):
    async def payment_orders(self):
        await asyncio.sleep(5)


def income(amount, date="2026-12-01", **fields):
    return Entry(date=date, direction="income", category="recharge", amount=amount, **fields)


def expense(amount, date="2026-12-01", category="subscription", **fields):
    if category == 'subscription':
        fields.setdefault('subscription_platform', 'openai')
    return Entry(date=date, direction="expense", category=category, amount=amount, **fields)


def linked_refund(amount, order_id, reference, **fields):
    return expense(amount, category="refund", order_id=order_id, reference=reference, **fields)


def change(entry, reason, **fields):
    return EntryChange(**{**{name: entry[name] for name in ENTRY_FIELDS}, "revision": entry["revision"], "reason": reason, **fields})


def invalid(**fields):
    return Entry(**{"date": "2026-12-01", "direction": "income", "category": "recharge", "amount": "1", **fields})


def make(scope=SITE, zone=ZONE, store=None):
    store = store or Store(":memory:")
    return Cashbook(store, lambda: scope, lambda: zone), store


def codes(view):
    return {row["order_id"]: row["review"] for row in view["unresolved"]}


def entry_with(view, order_id):
    return next(item for item in view["items"] if item["order_id"] == order_id and not item.get("voided"))


class HelperTests(unittest.TestCase):
    def test_cents_accept_only_an_exact_amount_with_at_most_two_decimals(self):
        self.assertEqual((cents(Decimal("72.10")), cents(72), cents(Decimal("1E+2"))), (7210, 7200, 10000))
        for bad in (Decimal("72.555"), Decimal("0"), Decimal("-1"), Decimal("1000000000.01"), Decimal("1E+400"), Decimal("NaN"),
                    Decimal("Infinity"), 72.1, True, "72.10", None):
            self.assertIsNone(cents(bad), bad)

    def test_money_is_a_fixed_two_decimal_string(self):
        self.assertEqual([money(-20000), money(0), money(5), money(-5), money(12345678901)], ["-200.00", "0.00", "0.05", "-0.05", "123456789.01"])

    def test_masked_names_never_show_a_complete_name_or_an_e_mail(self):
        labels = masked_names(["alice", "bob@example.com", "", "ab***", " ab*** ", "李四", "王", "a‍b", None, "ALICE"])
        self.assertEqual(labels, {"alice": "al***", "bob@example.com": "用户", "": "用户", "ab***": "用户", " ab*** ": "用户",
                                  "李四": "李***", "王": "王***", "a‍b": "用户", None: "用户", "ALICE": "AL***"})

    def test_every_category_belongs_to_one_direction(self):
        self.assertEqual(CATEGORIES, {"income": ("recharge", "other_income"),
                                      "expense": ("subscription", "servers", "network", "electricity", "maintenance", "refund", "fees", "other_expense")})
        self.assertFalse(set(CATEGORIES["income"]) & set(CATEGORIES["expense"]))


class CashbookTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_300_recharge_and_a_500_subscription_payment_give_minus_200(self):
        book, _ = make()
        await book.create(income("300"), "k1")
        await book.create(expense("500", note="官方订阅年付", reference="V-9"), "k2")
        view = await book.view("2026-12")
        self.assertEqual(view["summary"], {"income": "300.00", "expense": "500.00", "net": "-200.00", "actual_expense": "500.00", "actual_net": "-200.00"})
        self.assertEqual(view["categories"], {"income": [{"category": "recharge", "amount": "300.00"}],
                                               "expense": [{"category": "subscription", "amount": "500.00", "actual_amount": "500.00"}]})
        self.assertEqual((view["period"], view["timezone"], view["currency"], view["page"], view["page_size"], view["total"]),
                         ("2026-12", ZONE, "CNY", 1, 20, 2))
        # the year gives the same figures; another month is empty, not zero income claimed as fact
        self.assertEqual((await book.view("2026"))["summary"], view["summary"])
        self.assertEqual((await book.view("2026-11"))["summary"], {"income": "0.00", "expense": "0.00", "net": "0.00", "actual_expense": "0.00", "actual_net": "0.00"})
        # the public book never carries the management-only actual figures
        self.assertEqual((await book.view("2026-12", public=True))["summary"], {"income": "300.00", "expense": "500.00", "net": "-200.00"})

    async def test_overhead_payments_only_group_real_original_expenses_on_this_site(self):
        book, store = make()
        other, _ = make(OTHER_SITE, store=store)
        first, last = '2026-12-01', '2026-12-30'
        self.assertEqual(book.overhead_payments(SITE, first, last), [])
        await other.create(expense('99', category='fees'), 'other-site')
        with self.assertRaises(CashbookError) as refused:
            book.overhead_payments(OTHER_SITE, first, last)
        self.assertEqual(refused.exception.status, 409)
        store.set_setting('price_basis', {'cny_per_usd': '7.25'})
        await book.create(expense('2', category='servers', currency='USD', discounted_amount='0.00'), 'dollars')
        store.set_setting('price_basis', {'cny_per_usd': '10'})
        await book.create(expense('0.01', last, category='servers'), 'fen')
        await book.create(expense('2', category='network'), 'network')
        await book.create(expense('3', category='electricity'), 'power')
        imported = await book.create(expense('4', category='maintenance'), 'import')
        with store._db:
            store._db.execute("UPDATE cashbook_entries SET source='import' WHERE id=?", (imported['id'],))
            cost = dict(cost_id='annual', category='fees', name='annual fee', currency='CNY',
                        paid_at=first, original_amount='60', cny_amount='60', payment_icon='', payment_method='')
            book.apply_cost_item(SITE, cost)
            book.post_recurring_cost(SITE, cost, '2026-12-05', {**cost, 'cny_per_usd': None})
        for category in ('subscription', 'refund', 'other_expense', book.add_category('自建')['id']):
            await book.create(expense('99', category=category), category)
        await book.create(income('99'), 'income')
        for day in ('2026-11-30', '2026-12-31'):
            await book.create(expense('99', day, category='fees'), day)
        voided = await book.create(expense('99', category='fees'), 'void')
        await book.void(voided['id'], EntryVoid(revision=1, reason='duplicate'))
        self.assertEqual(book.overhead_payments(SITE, first, last), [
            {'category': 'servers', 'name': '服务器', 'entries': 2, 'amount_cny': '14.51'},
            {'category': 'network', 'name': '网络', 'entries': 1, 'amount_cny': '2.00'},
            {'category': 'electricity', 'name': '电费', 'entries': 1, 'amount_cny': '3.00'},
            {'category': 'maintenance', 'name': '运维', 'entries': 1, 'amount_cny': '4.00'},
            {'category': 'fees', 'name': '手续费', 'entries': 1, 'amount_cny': '60.00'},
        ])
        self.assertEqual(book.overhead_payments(SITE, last, last), [
            {'category': 'servers', 'name': '服务器', 'entries': 1, 'amount_cny': '0.01'},
        ])

    async def test_amounts_are_added_as_exact_fen(self):
        book, _ = make()
        for index, amount in enumerate(["0.10", "0.20", "19.99", "0.01", "123456789.01"]):
            await book.create(income(amount), f"k{index}")
        self.assertEqual((await book.view("2026"))["summary"]["income"], "123456809.31")
        self.assertEqual((await book.view("2026-12", public=True))["items"][0]["amount"], "123456789.01")

    async def test_invalid_entries_are_rejected(self):
        for fields in ({"amount": 0}, {"amount": "-1"}, {"amount": "1.001"}, {"amount": "10.000"}, {"amount": "1000000000.01"}, {"date": "2027-02-29"},
                       {"date": "2026-2-01"}, {"date": "20261201"}, {"date": "1999-01-01"}, {"category": "refund"}, {"category": "unknown"},
                       {"person": "someone@example.com"}, {"person": "a\u0000b"}, {"note": "line\u0007"}, {"payment_icon": "bitcoin"},
                       {"order_id": True}, {"order_id": 0}, {"extra": 1}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                invalid(**fields)
        with self.assertRaises(ValidationError):
            expense("1", category="recharge")

    async def test_period_and_paging_are_validated(self):
        book, _ = make()
        for period in ("2026-13", "2026-1", "26", "2026-12-01", "２０２６", "１２", 2026, "", None):
            with self.subTest(period=period), self.assertRaises(CashbookError) as refused:
                await book.view(period)
            self.assertEqual(refused.exception.status, 422)
        for page, size in ((0, 20), (1, 0), (1, 201), (True, 20), ("1", 20)):
            with self.subTest(page=page, size=size), self.assertRaises(CashbookError):
                await book.view("2026", page, size)
        self.assertEqual((await book.view("2028-02"))["period"], "2028-02")

    async def test_the_paid_date_follows_the_site_calendar(self):
        # 16:30 UTC on New Year's Eve is already the next day in Shanghai; a leap day exists only in a leap year.
        book, _ = make()
        await book.sync(FakeUpstream([order(1, paid_at="2026-12-31T16:30:00Z"), order(2, pay_amount="5", paid_at="2028-02-28T16:30:00Z")]))
        self.assertEqual([(await book.view(period))["total"] for period in ("2026", "2026-12", "2027", "2027-01", "2028", "2028-02")], [0, 0, 1, 1, 1, 1])
        self.assertEqual([(await book.view(period))["items"][0]["date"] for period in ("2027-01", "2028-02")], ["2027-01-01", "2028-02-29"])
        west, _ = make(zone="America/Los_Angeles")
        await west.sync(FakeUpstream([order(1, paid_at="2026-04-30T03:30:00Z")]))
        self.assertEqual((await west.view("2026-04"))["items"][0]["date"], "2026-04-29")
        self.assertEqual((await west.view("2026-04"))["timezone"], "America/Los_Angeles")

    async def test_manual_defaults_use_save_minute_only_once_in_site_zone(self):
        book, store = make()
        self.addCleanup(store.close)
        await book.sync(FakeUpstream([order(1, currency='USD')]))
        with mock.patch.object(operations, 'utcnow', return_value='2027-01-31T16:07:59+00:00') as clock:
            for key, request in [('income', income('1')), ('expense', expense('2', paid_time=None)),
                                 ('linked', income('3', order_id=1, paid_time='')),
                                 ('refund', linked_refund('1', 1, 'voucher', paid_time=' '))]:
                row = await book.create(request, key)
                self.assertEqual((row['date'], row['paid_time']), ('2026-12-01', '00:07'))
                self.assertEqual((await book.history(row['id']))[0]['new']['paid_time'], '00:07')
            clock.return_value = '2027-01-31T16:28:00+00:00'
            for request in (income('1'), income('1', paid_time=None), income('1', paid_time='')):
                first = await book.create(request, 'income')
                self.assertEqual((first['paid_time'], first['revision']), ('00:07', 1))
            with self.assertRaises(CashbookError):
                await book.create(income('1', paid_time='00:07'), 'income')
            self.assertEqual((await book.create(income('1', paid_time='00:00'), 'midnight'))['paid_time'], '00:00')
            await book.update(first['id'], change(first, '清空', paid_time=''))
            self.assertIsNone((await book.create(income('1'), 'income'))['paid_time'])

    async def test_manual_time_replay_corrections_and_pagination(self):
        book, store = make()
        self.addCleanup(store.close)
        for bad in ('1:23', '01:2', '24:00', '12:60', '00:01:00', '１２:００', 1234):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                income('1', paid_time=bad)
        # Entry IDs break ties; even a known midnight precedes a date without a known time.
        for idx, minute in enumerate(('12:03', '23:59', '00:00', '12:03'), 1):
            await book.create(income(str(idx), paid_time=minute, note='旧账'), str(idx))
        unknown = await book.create(income('5', note='旧账'), '5')
        await book.update(unknown['id'], change(unknown, '无时间凭证', paid_time=None))
        expected = [('2.00', '23:59'), ('4.00', '12:03'), ('1.00', '12:03'), ('3.00', '00:00'), ('5.00', None)]
        for public in (False, True):
            pages = [await book.view('2026', n, 2, public=public) for n in (1, 2, 3)]
            self.assertEqual([(r['amount'], r['paid_time']) for p in pages for r in p['items']], expected)
        first = await book.create(income('1', paid_time='12:03', note='旧账'), '1')
        for minute in (None, '12:04'):
            with self.assertRaises(CashbookError) as refused:
                await book.create(income('1', paid_time=minute, note='旧账'), '1')
            self.assertEqual(refused.exception.status, 409)
        saved = await book.update(first['id'], change(first, '旧版更正', note='补记'))
        self.assertEqual(saved['paid_time'], '12:03')  # omitted by the old editor
        saved = await book.update(first['id'], change(saved, '核对凭证', paid_time='23:58', note='<b>更正</b>'))
        current = (await book.view('2026', public=True))['items'][1]
        self.assertEqual((current['paid_time'], current['note']), ('23:58', '<b>更正</b>'))
        self.assertNotIn('核对凭证', json.dumps(current, ensure_ascii=False))
        saved = await book.update(first['id'], change(saved, '无法确认', paid_time=None))
        self.assertIsNone(saved['paid_time'])
        history = await book.history(first['id'])
        self.assertEqual([(r['old']['paid_time'], r['new']['paid_time']) for r in history[1:]],
                         [('12:03', '12:03'), ('12:03', '23:58'), ('23:58', None)])

    async def test_order_minutes_are_local_immutable_and_reconciled_on_sync(self):
        book, store = make()
        self.addCleanup(store.close)
        await book.sync(FakeUpstream([order(1, paid_at='2026-12-31T16:00:59Z')]))
        booked, = (await book.view('2027'))['items']
        self.assertEqual((booked['date'], booked['paid_time']), ('2027-01-01', '00:00'))
        for bad in (None, '00:01'):
            with self.assertRaises(CashbookError):
                await book.update(booked['id'], change(booked, '不能篡改订单时间', paid_time=bad))
        updated = await book.update(booked['id'], change(booked, '旧版编辑', note='备注'))
        self.assertEqual(updated['paid_time'], '00:00')
        await book.sync(FakeUpstream([order(1, paid_at='2026-12-31T16:02:00Z')]))
        self.assertEqual(codes(await book.view('2027')), {1: 'changed'})
        self.assertEqual((await book.view('2027', public=True))['items'][0]['paid_time'], '00:00')
        await book.sync(FakeUpstream([order(1, status='REFUNDED', paid_at='2026-12-31T16:02:00Z')]))
        self.assertEqual(codes(await book.view('2027')), {1: 'refunded'})

    async def test_acknowledging_a_time_change_does_not_hide_later_payment_changes(self):
        book, store = make()
        self.addCleanup(store.close)

        async def sync(when, amount='100.00'):
            await book.sync(FakeUpstream([order(1, pay_amount=amount, paid_at=f'2026-12-{when}Z')]))
            view = await book.view('2026')
            self.assertEqual(view['summary']['income'], '100.00')
            return codes(view)

        self.assertEqual(await sync('05T02:00:00'), {})
        self.assertEqual(await sync('05T02:01:00'), {1: 'changed'})
        await book.acknowledge(1, '时分差异已核实')
        self.assertEqual(await sync('05T02:01:59'), {})
        for when, amount in [('05T02:01:59', '120.00'), ('05T02:03:00', '120.00'), ('06T02:03:00', '120.00')]:
            self.assertEqual(await sync(when, amount), {1: 'changed'})
            await book.acknowledge(1, '仅确认当前差异')
            self.assertEqual(await sync(when, amount), {})

    async def test_legacy_order_time_recovery_is_scoped_and_does_not_rewrite_history(self):
        east, store = make()
        self.addCleanup(store.close)
        west, _ = make(OTHER_SITE, 'UTC', store)
        await east.sync(FakeUpstream([order(n, paid_at='2026-12-05T18:05:59Z') for n in range(1, 8)]))
        await west.sync(FakeUpstream([order(1, paid_at='2026-12-05T18:05:59Z')]))
        await east.create(income('72', date='2026-12-06', note='旧备注'), 'manual')
        with store._db as db:
            db.execute('ALTER TABLE cashbook_entries DROP COLUMN paid_time')
            for ident, assignment in ((2, 'amount=1'), (3, "paid_date='2026-12-05'"), (4, "paid_at='2026-12-05T12:05:00Z'"),
                                      (5, "paid_at='bad date'"), (6, 'entry_id=1'), (7, "currency='USD'")):
                db.execute(f'UPDATE cashbook_orders SET {assignment} WHERE scope=? AND order_id=?', (SITE, ident))
            db.execute("UPDATE cashbook_revisions SET new_value='{}'")
        make('', store=store)  # an unbound startup must not guess the time zone of either site
        for _ in range(2):
            east, _ = make(store=store)
            items = (await east.view('2026'))['items']
            self.assertEqual([(r['order_id'], r['paid_time']) for r in items if r['paid_time']], [(1, '02:05')])
            self.assertEqual((items[0]['revision'], items[0]['amount']), (1, '72.00'))
            self.assertEqual((await east.history(items[0]['id']))[0]['new'], {})
            self.assertEqual((await east.view('2026', public=True))['items'][1]['note'], '旧备注')
            self.assertIsNone((await west.view('2026'))['items'][0]['paid_time'])
        west, _ = make(OTHER_SITE, 'UTC', store)
        self.assertEqual((await west.view('2026'))['items'][0]['paid_time'], '18:05')
        # A future complete sync can fill in a missing time only after matching the stored payment.
        await east.sync(FakeUpstream([order(2, paid_at='2026-12-05T19:30:00Z')]))
        self.assertEqual(entry_with(await east.view('2026'), 2)['paid_time'], '03:30')

    async def test_paging_never_changes_the_range_totals(self):
        book, _ = make()
        for day in range(1, 26):
            await book.create(income("2", date=f"2026-12-{day:02d}"), f"k{day}")
        first, last = await book.view("2026-12", 1, 10), await book.view("2026-12", 3, 10)
        self.assertEqual((first["total"], len(first["items"]), last["total"], len(last["items"])), (25, 10, 25, 5))
        self.assertEqual((first["summary"], first["categories"]), (last["summary"], last["categories"]))
        self.assertEqual(first["summary"]["income"], "50.00")
        self.assertEqual([item["date"] for item in first["items"]], sorted((item["date"] for item in first["items"]), reverse=True))

    async def test_public_projection_is_a_whitelist_without_identities_or_private_fields(self):
        book, store = make()
        await book.create(income("300", note="历史备注", reference="V-9", person="张伟", payment_method="微信"), "k1")
        upstream = FakeUpstream([order(1, user_name="alice"), order(2, user_name="bob@example.com"),
                                 order(3, user_name="ab***"), order(4, user_name="abcd"), order(5, currency="USD")])
        await book.sync(upstream)
        public, admin = await book.view("2026-12", public=True), await book.view("2026-12")
        for item in public["items"]:
            self.assertLessEqual(set(item), set(PUBLIC_FIELDS) | {"payment_icon", "payment_label"})
        for item in admin["items"]:
            self.assertEqual(set(item), set(ADMIN_FIELDS))
        # A receipt synced from upstream carries the mark of its payment type; the manual entry named
        # its method only in words, which are the administrator's and stay with management.
        self.assertEqual(sorted(f"{item.get('payment_icon', '')}|{item.get('payment_label', '')}" for item in public["items"]),
                         ["alipay|支付宝"] * 4 + ["|"])
        self.assertEqual(set(public), {"period", "timezone", "currency", "page", "page_size", "total", "summary", "annual_summary", "categories", "items", "sync"})
        self.assertEqual(set(public["sync"]), {"state", "last_complete_at", "review_count"})
        self.assertNotIn("unresolved", public)
        text = json.dumps(public, ensure_ascii=False)
        self.assertEqual(public['items'][-1]['note'], '历史备注')
        for secret in ("V-9", "张伟", "alice", "bob@example.com", "abcd", "ab***", "person", "order_id", "reference",
                       "payment_method", "微信", "TRADE-SECRET", "CODE-SECRET"):
            self.assertNotIn(secret, text)
        self.assertTrue(all("person" not in item for item in public["items"]), "the public ledger names no one, masked or not")
        typed = next(item for item in admin["items"] if item["source"] == "manual")
        self.assertEqual((typed["person"], typed["public_person"]), ("张伟", "张***"))  # management sees what it typed and the masked form it used to publish
        self.assertEqual(public["sync"]["review_count"], 1)
        self.assertEqual(set(admin["unresolved"][0]), {"order_id", "status", "review", "review_text", "amount", "currency", "paid_date", "entry_id", "payment_type", "updated_at"})
        stored = store._db.execute("SELECT * FROM cashbook_orders").fetchall()[0].keys()
        self.assertFalse({"out_trade_no", "recharge_code", "amount_credits", "user_email", "pay_url"} & set(stored))
        # voided entries and the review area are for administrators only
        await book.void(entry_with(admin, 1)["id"], EntryVoid(revision=1, reason="核对"))
        self.assertTrue(all("voided" not in item for item in (await book.view("2026-12", public=True, include_voided=True))["items"]))

    async def test_a_manual_entry_is_created_once_per_request_key(self):
        book, _ = make()
        first = await book.create(income("300", note="线下"), "key-1")
        replay = await book.create(income("300", note="线下"), "key-1")
        self.assertEqual((replay["id"], replay["revision"]), (first["id"], 1))
        with self.assertRaises(CashbookError) as conflict:
            await book.create(income("301", note="线下"), "key-1")
        self.assertEqual((conflict.exception.status, (await book.view("2026-12"))["total"]), (409, 1))
        for bad in ("", "has space", "键", "a" * 129, None):
            with self.subTest(key=bad), self.assertRaises(CashbookError):
                await book.create(income("1"), bad)
        # a replay after a later correction still returns that same entry and books nothing new
        await book.void(first["id"], EntryVoid(revision=1, reason="重复"))
        again = await book.create(income("300", note="线下"), "key-1")
        self.assertEqual((again["id"], again["voided"]), (first["id"], True))
        self.assertEqual((await book.view("2026-12"))["total"], 0)

    async def test_update_and_void_check_the_revision_and_keep_history(self):
        book, store = make()
        entry = await book.create(income("300"), "k1")
        with self.assertRaises(CashbookError) as stale:
            await book.update(entry["id"], change(entry, "录错了", revision=2, amount="301"))
        self.assertEqual(stale.exception.status, 409)
        updated = await book.update(entry["id"], change(entry, "录错了", amount="301.50", category="other_income"))
        self.assertEqual((updated["amount"], updated["category"], updated["revision"]), ("301.50", "other_income", 2))
        with self.assertRaises(CashbookError):
            await book.void(entry["id"], EntryVoid(revision=1, reason="重复"))
        voided = await book.void(entry["id"], EntryVoid(revision=2, reason="重复登记"))
        self.assertEqual((voided["revision"], voided["voided"]), (3, True))
        view = await book.view("2026-12")
        self.assertEqual((view["total"], view["summary"]["income"]), (0, "0.00"))
        self.assertEqual((await book.view("2026-12", include_voided=True))["total"], 1)
        for refused in (book.update(entry["id"], change(updated, "再改")), book.void(entry["id"], EntryVoid(revision=3, reason="再作废"))):
            with self.assertRaises(CashbookError) as closed:
                await refused
            self.assertEqual(closed.exception.status, 409)
        history = await book.history(entry["id"])
        self.assertEqual([(row["action"], row["revision"], row["reason"]) for row in history], [("create", 1, ""), ("update", 2, "录错了"), ("void", 3, "重复登记")])
        self.assertEqual((history[0]["old"], history[1]["old"]["amount"], history[1]["new"]["amount"], history[2]["old"]["amount"]), (None, "300.00", "301.50", "301.50"))
        with self.assertRaises(CashbookError):
            await book.history(999)
        self.assertEqual([row["action"] for row in store.audits()][:3], ["cashbook.void", "cashbook.update", "cashbook.create"])

    async def test_sync_books_only_verified_cny_balance_receipts(self):
        upstream = FakeUpstream([order(1), order(2, status="PAID", pay_amount="30", payment_type="wxpay_direct"),
                                 order(3, status="RECHARGING", pay_amount="15.5", user_name="张三"),
                                 order(4, status="PENDING", paid_at=None), order(5, status="EXPIRED", paid_at=None),
                                 order(6, status="CANCELLED", paid_at=None), order(7, status="FAILED", paid_at=None)])
        book, store = make()
        result = await book.sync(upstream)
        view = await book.view("2026-12")
        # 72.00 is what the user paid in yuan; the 10.5 credited and the 2 bonus are not money.
        self.assertEqual((result["orders"], result["booked"], view["total"], view["summary"]["income"]), (7, 3, 3, "117.50"))
        self.assertEqual(sorted((item["amount"], item["source"], item["category"]) for item in view["items"]),
                         [("15.50", "order", "recharge"), ("30.00", "order", "recharge"), ("72.00", "order", "recharge")])
        self.assertEqual((entry_with(view, 1)["payment_icon"], entry_with(view, 1)["payment_method"], entry_with(view, 2)["payment_icon"],
                          entry_with(view, 3)["public_person"], entry_with(view, 3)["person"]),
                         ("alipay", "alipay", "wechat", "张***", None))  # the upstream username itself stays out of every projection
        self.assertEqual((view["sync"]["state"], view["sync"]["review_count"]), ("ok", 0))
        self.assertIsNotNone(view["sync"]["last_complete_at"])
        self.assertEqual([(row["action"], row["reason"]) for row in await book.history(entry_with(view, 1)["id"])], [("sync", "")])
        # syncing the same orders again changes nothing
        again = await book.sync(upstream)
        self.assertEqual((again["booked"], (await book.view("2026-12"))["total"]), (0, 3))
        self.assertIn(("cashbook.sync", "ok"), [(row["action"], row["status"]) for row in store.audits()])

    async def test_expired_order_paid_later_is_booked_once_on_the_local_payment_date(self):
        book, _ = make()
        expired = order(1, status="EXPIRED", paid_at=None, created_at="2026-12-01T00:00:00Z")
        self.assertEqual((await book.sync(FakeUpstream([expired])))["booked"], 0)

        # v0.2.28 wakes an expired order on verified payment, even long after expiry.
        paid = {**expired, "status": "COMPLETED", "pay_amount": "28.40", "paid_at": "2026-12-31T16:30:00Z"}
        upstream = FakeUpstream([paid])
        self.assertEqual((await book.sync(upstream))["booked"], 1)
        self.assertEqual((await book.sync(upstream))["booked"], 0)
        self.assertEqual((await book.view("2026-12"))["summary"]["income"], "0.00")
        january = await book.view("2027-01")
        self.assertEqual((january["total"], january["summary"]["income"]), (1, "28.40"))
        self.assertEqual(entry_with(january, 1)["date"], "2027-01-01")

    async def test_json_amount_strings_are_exact_and_set_the_same_refund_cap(self):
        book, _ = make()
        upstream = FakeUpstream([{**order(i), "pay_amount": text} for i, text in enumerate(
            ("10.05", "10.050", "10.055", "1_000", "NaN"), start=1)])
        await book.sync(upstream)
        view = await book.view("2026-12")
        self.assertEqual((view['summary']['income'], codes(view)), ("10.05", {2: "amount", 3: "amount", 4: "amount", 5: "amount"}))
        with self.assertRaisesRegex(CashbookError, "超过"):
            await book.create(linked_refund("10.06", 1, "voucher-A"), "r1")

    async def test_questionable_orders_wait_for_review_instead_of_being_booked(self):
        upstream = FakeUpstream([order(1, currency="USD"), order(2, currency=None), order(3, pay_amount="72.555"), order(4, pay_amount=0),
                                 order(5, pay_amount="abc"), order(6, pay_amount=None), order(7, paid_at=None), order(7 + 1, status="FAILED"),
                                 order(9, order_type="subscription"), order(10, paid_at="yesterday")])
        book, _ = make()
        await book.sync(upstream)
        view = await book.view("2026-12")
        expected = {1: "currency", 2: "currency", 3: "amount", 4: "amount", 5: "amount", 6: "amount", 7: "amount", 8: "unconfirmed", 9: "subscription", 10: "amount"}
        self.assertEqual((view["total"], codes(view), view["sync"]["review_count"]), (0, expected, 10))
        self.assertEqual({row["review_text"] for row in view["unresolved"]}, {operations.REVIEW_REASONS[name] for name in expected.values()})
        self.assertEqual(sorted(row["order_id"] for row in view["unresolved"] if row["amount"] is None), [3, 4, 5, 6])
        # the administrator records what was actually received in yuan and links the source
        actual = await book.create(income("51.20", date="2026-12-05", order_id=1), "b1")
        self.assertEqual((actual["source"], actual["order_id"], actual["amount"]), ("manual", 1, "51.20"))
        view = await book.view("2026-12")
        self.assertEqual((codes(view).get(1), view["sync"]["review_count"]), (None, 9))
        await book.sync(upstream)
        self.assertEqual((await book.view("2026-12"))["summary"]["income"], "51.20")  # no double count
        await book.create(Entry(date="2026-12-05", direction="income", category="other_income", amount="20", order_id=9), "b2")
        with self.assertRaises(CashbookError) as duplicate:
            await book.create(income("1", order_id=1), "b3")
        self.assertEqual(duplicate.exception.status, 409)
        with self.assertRaises(CashbookError) as unknown:
            await book.create(income("1", order_id=999), "b4")
        self.assertEqual(unknown.exception.status, 409)
        # once upstream confirms a receipt it is booked by the next sync
        upstream.orders = [order(1, currency="USD"), order(2, currency=None), order(3, pay_amount="72.555"), order(4, pay_amount=0),
                           order(5, pay_amount="abc"), order(6, pay_amount=None), order(7, paid_at=None), order(8), order(9, order_type="subscription"), order(10)]
        await book.sync(upstream)
        view = await book.view("2026-12")
        self.assertEqual((view["summary"]["income"], view["sync"]["review_count"]), ("215.20", 6))  # 51.20 + 20 by hand, 72 + 72 booked; 2 to 7 still wait

    async def test_an_order_that_disappears_upstream_changes_nothing_locally(self):
        upstream = FakeUpstream([order(1), order(2, currency="USD")])
        book, _ = make()
        await book.sync(upstream)
        upstream.orders = [order(1)]
        await book.sync(upstream)
        view = await book.view("2026-12")  # a deletion upstream is neither a refund nor a reason to forget a hint
        self.assertEqual((view["summary"], codes(view)), ({"income": "72.00", "expense": "0.00", "net": "72.00", "actual_expense": "0.00", "actual_net": "72.00"}, {2: "currency"}))

    async def test_a_refund_keeps_the_gross_until_the_actual_refund_is_recorded(self):
        upstream = FakeUpstream([order(1, pay_amount="300"), order(2, pay_amount="100"), order(3, currency="USD")])
        book, _ = make()
        await book.sync(upstream)
        upstream.orders = [order(1, status="REFUNDED", pay_amount="300", refund_amount=300, refund_at="2026-12-20T00:00:00Z"),
                           order(2, pay_amount="100"), order(3, currency="USD")]
        await book.sync(upstream)
        view = await book.view("2026-12")
        # refund_amount counts credits: no yuan is derived from it and the receipt is kept
        self.assertEqual((view["summary"], codes(view)), ({"income": "400.00", "expense": "0.00", "net": "400.00", "actual_expense": "0.00", "actual_net": "400.00"}, {1: "refunded", 3: "currency"}))
        with self.assertRaisesRegex(CashbookError, "超过"):
            await book.create(linked_refund("300.01", 1, "voucher-A", date="2026-12-20"), "r1")
        await book.create(linked_refund("300", 1, "voucher-A", date="2026-12-20"), "r1")
        self.assertEqual(codes(await book.view("2026-12")), {3: "currency"})
        self.assertEqual((await book.view("2026-12"))["summary"]["net"], "100.00")
        with self.assertRaisesRegex(CashbookError, "超过"):
            await book.create(linked_refund("0.01", 1, "voucher-B"), "r2")
        with self.assertRaisesRegex(CashbookError, "先作废"):
            await book.void(entry_with(view, 1)["id"], EntryVoid(revision=1, reason="作废实收"))
        # several partial refunds of one order, each raising the hint again until its actual amount is recorded
        upstream.orders = [order(2, pay_amount="100", status="PARTIALLY_REFUNDED", refund_at="2026-12-21T00:00:00Z")]
        await book.sync(upstream)
        self.assertEqual(codes(await book.view("2026-12")), {2: "refunded", 3: "currency"})
        # recording part of it does not clear the hint: the rest must be recorded, or confirmed as final
        first = await book.create(linked_refund("40", 2, "voucher-C"), "r3")
        self.assertEqual(codes(await book.view("2026-12")), {2: "refund_partial", 3: "currency"})
        await book.sync(upstream)
        self.assertEqual(codes(await book.view("2026-12")), {2: "refund_partial", 3: "currency"})
        await book.acknowledge(2, "处理器实际只退了这些")
        await book.update(first['id'], change(first, "附对账说明", note="已核对"))
        self.assertEqual(codes(await book.view("2026-12")), {3: "currency"})
        # a second refund event raises it again; recording the remainder clears it by the amounts
        upstream.orders = [order(2, pay_amount="100", status="PARTIALLY_REFUNDED", refund_at="2026-12-22T00:00:00Z")]
        await book.sync(upstream)
        self.assertEqual(codes(await book.view("2026-12")), {2: "refund_partial", 3: "currency"})
        second = await book.create(linked_refund("60", 2, "voucher-D"), "r4")
        self.assertEqual(codes(await book.view("2026-12")), {3: "currency"})
        with self.assertRaisesRegex(CashbookError, "超过"):
            await book.create(linked_refund("0.01", 2, "voucher-E"), "r5")
        await book.void(second["id"], EntryVoid(revision=1, reason="登记错误"))  # voiding one reopens the difference
        self.assertEqual(codes(await book.view("2026-12")), {2: "refund_partial", 3: "currency"})
        await book.create(linked_refund("60", 2, "voucher-D"), "r4-again")
        self.assertEqual(codes(await book.view("2026-12")), {3: "currency"})
        self.assertEqual((await book.view("2026-12"))["summary"]["expense"], "400.00")
        # a refund needs a recorded receipt of the same order; an unlinked refund is a plain expense
        with self.assertRaisesRegex(CashbookError, "先登记"):
            await book.create(linked_refund("1", 3, "voucher-F"), "r6")
        with self.assertRaisesRegex(CashbookError, "尚未同步"):
            await book.create(linked_refund("1", 99, "voucher-G"), "r7")
        await book.create(expense("5", category="refund", note="线下退还，无订单"), "r8")
        self.assertEqual((await book.view("2026-12"))["summary"]["expense"], "405.00")
        # lowering a linked receipt below its recorded refunds is refused
        receipt = await book.create(income("50", order_id=3), "b1")
        await book.create(linked_refund("30", 3, "voucher-H"), "r9")
        with self.assertRaisesRegex(CashbookError, "超过"):
            await book.update(receipt["id"], change(receipt, "改少", amount="20"))
        lowered = await book.update(receipt["id"], change(receipt, "改少", amount="35"))
        self.assertEqual(lowered["amount"], "35.00")

    async def test_linked_refund_evidence_is_private_and_unique_per_order_not_per_request(self):
        book, store = make()
        await book.sync(FakeUpstream([order(1), order(2)]))
        await book.sync(FakeUpstream([order(1, status="REFUNDED")]))
        before = await book.view("2026-12")
        for missing in (None, "", "  "):
            with self.subTest(missing=missing), self.assertRaisesRegex(CashbookError, "凭证编号") as refused:
                await book.create(linked_refund("20", 1, missing), "first")
            self.assertEqual(refused.exception.status, 422)
        self.assertEqual(await book.view("2026-12"), before)

        first = linked_refund("20", 1, "private-voucher-A")
        saved = await book.create(first, "first")
        self.assertEqual(await book.create(first, "first"), saved)  # an ordinary retry
        before, audits = await book.view("2026-12"), store.audits()
        with self.assertRaisesRegex(CashbookError, "凭证已登记") as duplicate:
            await book.create(linked_refund("19", 1, " private-voucher-A "), "second")
        self.assertEqual(duplicate.exception.status, 409)
        self.assertEqual((await book.view("2026-12"), store.audits()), (before, audits))
        self.assertEqual(codes(before), {1: "refund_partial"})

        second = await book.create(linked_refund("52", 1, "private-voucher-B"), "second")
        for fields, message in (({"reference": None}, "凭证编号"), ({"reference": saved['reference']}, "凭证已登记"),
                                ({"amount": "52.01"}, "超过")):
            with self.subTest(fields=fields), self.assertRaisesRegex(CashbookError, message):
                await book.update(second['id'], change(second, "核对凭证", **fields))
        self.assertEqual(len(await book.history(second['id'])), 1)
        self.assertEqual(codes(await book.view("2026-12")), {})
        self.assertEqual((await book.view("2026-12"))['summary']['expense'], "72.00")
        # The voucher check is scoped to this order, including on reassignment by correction.
        other = await book.create(linked_refund("1", 2, saved['reference']), "other")
        with self.assertRaisesRegex(CashbookError, "凭证已登记"):
            await book.update(other['id'], change(other, "改关联订单", order_id=1))
        self.assertNotIn("private-voucher", json.dumps(await book.view("2026-12", public=True)))
        for invisible in ("​", "private-voucher-A​"):
            with self.subTest(invisible=invisible), self.assertRaises(ValidationError):
                linked_refund("1", 1, invisible)

    async def test_refund_changes_roll_back_the_entry_history_review_and_request_key_together(self):
        book, store = make()
        await book.sync(FakeUpstream([order(1)]))
        await book.sync(FakeUpstream([order(1, status="REFUNDED")]))
        # An audit write at the end of each transaction fails, after the earlier writes ran.
        async def rejected(write, entry_id=None):
            view, audit = await book.view("2026-12", include_voided=True), store.audits()
            history = await book.history(entry_id) if entry_id else None
            with mock.patch.object(book, "_audit", side_effect=RuntimeError("audit unavailable")), self.assertRaisesRegex(RuntimeError, "audit unavailable"):
                await write
            self.assertEqual(await book.view("2026-12", include_voided=True), view)
            self.assertEqual(store.audits(), audit)
            if entry_id:
                self.assertEqual(await book.history(entry_id), history)

        value = linked_refund("72", 1, "voucher-A")
        await rejected(book.create(value, "refund-key"))
        entry = await book.create(value, "refund-key")
        self.assertEqual(len(await book.history(entry['id'])), 1)
        await rejected(book.update(entry['id'], change(entry, "更正金额", amount="50")), entry['id'])
        await rejected(book.void(entry['id'], EntryVoid(revision=1, reason="错误关联")), entry['id'])
        await book.void(entry['id'], EntryVoid(revision=1, reason="错误关联"))
        self.assertEqual(codes(await book.view("2026-12")), {1: "refunded"})

    async def test_a_receipt_cannot_be_reclassified_as_its_own_refund(self):
        book, _ = make()
        await book.sync(FakeUpstream([order(1, currency="USD")]))
        receipt = await book.create(income("50", order_id=1), "receipt")
        before = await book.view("2026-12")
        with self.assertRaisesRegex(CashbookError, "先登记"):
            await book.update(receipt['id'], change(receipt, "改分类", direction="expense", category="refund", reference="voucher-A"))
        self.assertEqual(await book.view("2026-12"), before)
        self.assertEqual(len(await book.history(receipt['id'])), 1)

    async def test_correcting_a_receipt_rechecks_a_previously_settled_refund(self):
        book, _ = make()
        await book.sync(FakeUpstream([order(1, currency="USD", status="REFUNDED")]))
        receipt = await book.create(income("50", order_id=1), "receipt")
        await book.create(linked_refund("50", 1, "voucher-A"), "refund")
        self.assertEqual(codes(await book.view("2026-12")), {})
        await book.update(receipt['id'], change(receipt, "补正人民币实收", amount="55"))
        view = await book.view("2026-12")
        self.assertEqual((codes(view), view['summary']['net']), ({1: "refund_partial"}, "5.00"))

    async def test_refund_requests_in_progress_are_flagged_and_never_deducted(self):
        upstream = FakeUpstream([order(1)])
        book, _ = make()
        await book.sync(upstream)
        for status, code in (("REFUND_REQUESTED", "refund_pending"), ("REFUNDING", "refund_pending"), ("REFUND_PENDING", "refund_pending"),
                             ("REFUND_FAILED", "refund_failed"), ("COMPLETED", None)):
            upstream.orders = [order(1, status=status)]
            await book.sync(upstream)
            view = await book.view("2026-12")
            self.assertEqual((codes(view).get(1), view["summary"]), (code, {"income": "72.00", "expense": "0.00", "net": "72.00", "actual_expense": "0.00", "actual_net": "72.00"}), status)

    async def test_a_voided_receipt_is_not_booked_again_and_a_changed_order_is_flagged(self):
        upstream = FakeUpstream([order(1), order(2)])
        book, _ = make()
        await book.sync(upstream)
        await book.void(entry_with(await book.view("2026-12"), 1)["id"], EntryVoid(revision=1, reason="金额核对有误"))
        self.assertEqual(codes(await book.view("2026-12")), {1: "voided"})
        await book.sync(upstream)
        self.assertEqual((await book.view("2026-12"))["summary"]["income"], "72.00")
        actual = await book.create(income("70", date="2026-12-05", order_id=1), "m1")
        self.assertEqual((actual["source"], codes(await book.view("2026-12"))), ("manual", {}))
        await book.sync(upstream)
        self.assertEqual((await book.view("2026-12"))["summary"]["income"], "142.00")
        # unlinking the manual receipt leaves the order unbooked and flagged; a sync still does not book it
        unlinked = await book.update(actual["id"], change(actual, "关联错了", order_id=None))
        self.assertEqual((unlinked["order_id"], codes(await book.view("2026-12"))), (None, {1: "voided"}))
        await book.sync(upstream)
        self.assertEqual((await book.view("2026-12"))["summary"]["income"], "142.00")  # order 2 plus the unlinked manual receipt
        # upstream corrects order 2: the booked amount stays and the administrator is told
        upstream.orders = [order(1), order(2, pay_amount="75")]
        await book.sync(upstream)
        self.assertEqual(codes(await book.view("2026-12")), {1: "voided", 2: "changed"})
        second = entry_with(await book.view("2026-12"), 2)
        self.assertEqual(second["amount"], "72.00")
        with self.assertRaisesRegex(CashbookError, "不能直接修改"):
            await book.update(second["id"], EntryChange(date="2026-12-05", direction="income", category="recharge", amount="75", revision=1, reason="改成新金额"))
        # only the classification and the private fields may be edited on an automatic receipt
        with self.assertRaisesRegex(CashbookError, "不能直接修改"):
            await book.update(second["id"], EntryChange(date="2026-12-05", direction="income", category="other_income", amount="72", revision=1, reason="去掉关联", order_id=None))
        edited = await book.update(second["id"], EntryChange(date="2026-12-05", direction="income", category="other_income", amount="72", order_id=2, revision=1, reason="归类调整", note="已与上游核对"))
        self.assertEqual((edited["category"], edited["revision"], edited["amount"], edited["note"]), ("other_income", 2, "72.00", "已与上游核对"))
        await book.sync(upstream)
        self.assertEqual(codes(await book.view("2026-12")), {1: "voided", 2: "changed"})

    async def test_a_failed_sync_keeps_the_last_complete_snapshot(self):
        book, _ = make()
        await book.sync(FakeUpstream([order(1, pay_amount="30")]))
        complete = (await book.view("2026-12"))["sync"]["last_complete_at"]
        for error, code, status in ((UpstreamError("sub2api API Key 权限不足，无法执行此操作", 403), "forbidden", 502),
                                    (UpstreamError("sub2api 接口或对象不存在，请检查版本兼容性", 404), "missing", 502),
                                    (UpstreamError("sub2api 订单列表在读取期间发生变化，请重试", 409), "incomplete", 502),
                                    (UpstreamError("无法连接 sub2api，请检查服务地址、网络及证书"), "unavailable", 502),  # a timeout or network failure
                                    (UpstreamError("sub2api 请求失败（HTTP 500）", 500), "unavailable", 502)):
            with self.subTest(code=code), self.assertRaises(CashbookError) as failed:
                await book.sync(FakeUpstream([order(2)], error=error))
            self.assertEqual((failed.exception.status, str(failed.exception), failed.exception.status_code), (status, SYNC_ERRORS[code], status))
            sync = (await book.view("2026-12"))["sync"]
            self.assertEqual((sync["state"], sync["error"], sync["error_text"], sync["last_complete_at"]), ("failed", code, SYNC_ERRORS[code], complete))
            self.assertEqual((await book.view("2026-12"))["total"], 1)
        for broken in ({"id": 1}, [{"id": True}], [{"id": 0}], ["x"]):
            with self.subTest(broken=broken), self.assertRaises(CashbookError):
                await book.sync(FakeUpstream(broken))
        self.assertEqual((await book.view("2026-12"))["sync"]["error"], "incomplete")
        with mock.patch.object(operations, "SYNC_TIMEOUT_SECONDS", 0.05), self.assertRaises(CashbookError) as slow:
            await book.sync(SlowUpstream([order(3)]))
        self.assertEqual((slow.exception.status, str(slow.exception)), (504, SYNC_ERRORS["timeout"]))
        self.assertEqual((await book.view("2026-12"))["sync"]["error"], "timeout")
        self.assertEqual((await book.view("2026-12"))["total"], 1)
        self.assertEqual((await book.view("2026-12", public=True))["sync"], {"state": "failed", "last_complete_at": complete, "review_count": 0})

    async def test_disabled_payments_switch_to_the_manual_basis_with_a_cutoff(self):
        book, _ = make()
        await book.sync(FakeUpstream([order(1)]))
        complete = (await book.view("2026-12"))["sync"]["last_complete_at"]
        upstream = FakeUpstream(enabled=False)
        with self.assertRaises(CashbookError) as off:
            await book.sync(upstream)
        self.assertEqual((off.exception.status, str(off.exception)), (409, SYNC_ERRORS["payments_off"]))
        self.assertEqual(upstream.calls, ["enabled"])  # the order list is not even read
        sync = (await book.view("2026-12"))["sync"]
        self.assertEqual((sync["state"], sync["last_complete_at"], sync["error"]), ("disabled", complete, "payments_off"))
        self.assertEqual((await book.view("2026-12"))["total"], 1)
        # an unknown switch is neither disabled nor zero income
        self.assertEqual((await book.sync(FakeUpstream([order(1)], enabled=None)))["state"], "ok")

    async def test_sync_runs_one_at_a_time_and_needs_a_bound_site(self):
        book, _ = make()
        gate = asyncio.Event()
        upstream = FakeUpstream([order(1)], gate=gate)
        first = asyncio.create_task(book.sync(upstream))
        for _ in range(50):
            await asyncio.sleep(0)
            if "orders" in upstream.calls:
                break
        with self.assertRaises(CashbookError) as busy:
            await book.sync(FakeUpstream([order(2)]))
        self.assertEqual((busy.exception.status, busy.exception.status_code), (409, 409))
        gate.set()
        self.assertEqual((await first)["booked"], 1)
        self.assertEqual((await book.view("2026-12"))["total"], 1)
        unbound, _ = make("")
        with self.assertRaises(CashbookError) as refused:
            await unbound.sync(FakeUpstream([order(1)]))
        self.assertEqual(refused.exception.status, 503)

    async def test_sites_do_not_share_orders_or_entries(self):
        store = Store(":memory:")
        east, west = make(SITE, store=store)[0], make(OTHER_SITE, store=store)[0]
        await east.sync(FakeUpstream([order(7, pay_amount="10")]))
        await west.sync(FakeUpstream([order(7, pay_amount="99", user_name="bob")]))
        self.assertEqual((await east.view("2026-12"))["summary"]["income"], "10.00")
        self.assertEqual((await west.view("2026-12"))["summary"]["income"], "99.00")
        created = await west.create(expense("4", note="west"), "k-west")
        self.assertEqual((await east.view("2026-12"))["total"], 1)
        with self.assertRaisesRegex(CashbookError, "另一条记录"):
            await east.create(expense("4", note="west"), "k-west")  # same key and content still belong to the other site
        with self.assertRaises(CashbookError) as other_site:
            await east.void(created["id"], EntryVoid(revision=1, reason="不是本站记录"))
        self.assertEqual(other_site.exception.status, 404)
        with self.assertRaisesRegex(CashbookError, "重复"):
            await east.create(income("1", order_id=7), "k-east")
        unbound = make("", store=store)[0]
        with self.assertRaises(CashbookError):
            await unbound.create(income("12", date="2026-12-03"), "k-unbound")
        with self.assertRaises(CashbookError):
            await unbound.view("2026-12")
        # An unscoped row from a development build stays quarantined, even after a write or restart.
        with store._db:
            store._db.execute("UPDATE cashbook_entries SET scope='' WHERE id=?", (created['id'],))
        await east.create(expense("1", category="fees", date="2026-12-03"), "k-east-fee")
        self.assertEqual((await east.view("2026-12"))["summary"], {"income": "10.00", "expense": "1.00", "net": "9.00", "actual_expense": "1.00", "actual_net": "9.00"})
        self.assertEqual((await make(OTHER_SITE, store=store)[0].view("2026-12"))["summary"],
                         {"income": "99.00", "expense": "0.00", "net": "99.00", "actual_expense": "0.00", "actual_net": "99.00"})

    async def test_cny_currency_fallback_cannot_book_an_unverified_provider(self):
        book, _ = make()
        result = await book.sync(FakeUpstream([
            order(1, pay_amount="100", provider_key="stripe", currency="CNY"),
            order(2, pay_amount="100", provider_key=None, currency="CNY"),
            order(3, pay_amount="10", provider_key="wxpay", currency="CNY"),
        ]))
        view = await book.view("2026-12")
        self.assertEqual((result['booked'], view['summary']['income']), (1, '10.00'))
        self.assertEqual(codes(view), {1: 'currency_unverified', 2: 'currency_unverified'})

    async def test_acknowledging_quiets_a_hint_until_the_situation_changes(self):
        upstream = FakeUpstream([order(1, currency="USD"), order(2)])
        book, _ = make()
        await book.sync(upstream)
        self.assertEqual(codes(await book.view("2026-12")), {1: "currency"})
        for order_id, status in ((999, 404), (2, 409)):
            with self.assertRaises(CashbookError) as refused:
                await book.acknowledge(order_id, "已核对")
            self.assertEqual(refused.exception.status, status)
        await book.acknowledge(1, "外币订单已线下核对，暂不入账")
        await book.sync(upstream)
        self.assertEqual((await book.view("2026-12"))["sync"]["review_count"], 0)
        # a confirmed receipt still books itself later, whatever was acknowledged before
        upstream.orders = [order(1), order(2, status="REFUND_REQUESTED")]
        await book.sync(upstream)
        view = await book.view("2026-12")
        self.assertEqual((view["summary"]["income"], codes(view)), ("144.00", {2: "refund_pending"}))
        await book.acknowledge(2, "退款请求处理中")
        self.assertEqual((await book.view("2026-12"))["unresolved"], [])
        upstream.orders = [order(1), order(2, status="COMPLETED")]
        await book.sync(upstream)
        self.assertEqual((await book.view("2026-12"))["unresolved"], [])
        # the request was withdrawn and made again: it is shown again, not silenced by the old confirmation
        upstream.orders = [order(1), order(2, status="REFUND_REQUESTED")]
        await book.sync(upstream)
        self.assertEqual(codes(await book.view("2026-12")), {2: "refund_pending"})
        await book.acknowledge(2, "处理中")
        upstream.orders = [order(1), order(2, status="REFUNDED", refund_at="2026-12-20T00:00:00Z")]
        await book.sync(upstream)
        self.assertEqual(codes(await book.view("2026-12")), {2: "refunded"})
        # confirming that no refund expense is needed settles it; the next refund event raises it again
        await book.acknowledge(2, "仅退回站内额度，无人民币退款")
        upstream.orders = [order(1), order(2, status="REFUNDED", refund_at="2026-12-20T00:00:00Z")]
        await book.sync(upstream)
        self.assertEqual((await book.view("2026-12"))["unresolved"], [])

    async def test_an_unreadable_payment_switch_is_unknown_not_off(self):
        class Blinded(FakeUpstream):
            async def payment_enabled(self):
                raise UpstreamError("sub2api API Key 权限不足，无法执行此操作", 403)

        book, _ = make()
        self.assertEqual((await book.sync(Blinded([order(1)])))["booked"], 1)
        self.assertEqual((await book.view("2026-12"))["sync"]["state"], "ok")
        with self.assertRaises(CashbookError):
            await book.sync(Blinded([], error=UpstreamError("sub2api 请求失败（HTTP 500）", 500)))
        self.assertEqual((await book.view("2026-12"))["sync"]["error"], "unavailable")

    async def test_a_linked_expense_that_stops_being_a_refund_raises_the_hint_again(self):
        upstream = FakeUpstream([order(1)])
        book, _ = make()
        await book.sync(upstream)
        upstream.orders = [order(1, status="REFUNDED", refund_at="2026-12-20T00:00:00Z")]
        await book.sync(upstream)
        self.assertEqual(codes(await book.view("2026-12")), {1: "refunded"})
        refund = await book.create(linked_refund("72", 1, "voucher-A"), "r1")
        self.assertEqual(codes(await book.view("2026-12")), {})
        # reclassified as a processing fee, it no longer settles the refund
        reclassified = await book.update(refund["id"], change(refund, "其实是手续费", category="fees"))
        self.assertEqual((reclassified["category"], codes(await book.view("2026-12"))), ("fees", {1: "refunded"}))
        await book.update(refund["id"], change(reclassified, "改回退款", category="refund"))
        self.assertEqual(codes(await book.view("2026-12")), {})

    async def test_a_replay_with_equal_fields_spelled_differently_is_the_same_request(self):
        book, _ = make()
        first = await book.create(income("5", note=None), "nf-1")
        replay = await book.create(income("5.00", note="", person=None), "nf-1")
        self.assertEqual((replay["id"], (await book.view("2026-12"))["total"]), (first["id"], 1))

    async def test_a_linked_receipt_that_becomes_an_expense_releases_its_order(self):
        upstream = FakeUpstream([order(1, currency="USD")])
        book, _ = make()
        await book.sync(upstream)
        receipt = await book.create(income("50", order_id=1), "b1")
        self.assertEqual(codes(await book.view("2026-12")), {})
        turned = await book.update(receipt["id"], change(receipt, "记错了方向", direction="expense", category="fees"))
        self.assertEqual((turned["direction"], codes(await book.view("2026-12"))), ("expense", {1: "voided"}))
        # the order has no receipt now, so a refund of it is refused and a new receipt is accepted
        with self.assertRaisesRegex(CashbookError, "先登记"):
            await book.create(linked_refund("1", 1, "voucher-A"), "r1")
        again = await book.create(income("50", order_id=1), "b2")
        self.assertEqual((again["order_id"], codes(await book.view("2026-12"))), (1, {}))
        # a fee may be linked to an order that has no receipt at all
        await book.sync(FakeUpstream([order(1, currency="USD"), order(2, currency="USD")]))
        fee = await book.create(expense("2", category="fees", order_id=2), "f1")
        self.assertEqual((fee["order_id"], codes(await book.view("2026-12"))), (2, {2: "currency"}))

    async def test_a_correction_can_neither_strand_refunds_nor_add_a_second_receipt(self):
        upstream = FakeUpstream([order(1, currency="USD")])
        book, _ = make()
        await book.sync(upstream)
        receipt = await book.create(income("100", order_id=1), "b1")
        refund = await book.create(linked_refund("30", 1, "voucher-A"), "r1")
        for blocked in (change(receipt, "取消关联", order_id=None), change(receipt, "改成支出", direction="expense", category="fees"),
                        change(receipt, "改少", amount="20")):
            with self.assertRaises(CashbookError) as refused:
                await book.update(receipt["id"], blocked)
            self.assertEqual(refused.exception.status, 409)
        self.assertEqual((await book.view("2026-12"))["summary"], {"income": "100.00", "expense": "30.00", "net": "70.00", "actual_expense": "30.00", "actual_net": "70.00"})
        # an expense linked to the order cannot turn into a second receipt of it
        fee = await book.create(expense("2", category="fees", order_id=1), "f1")
        with self.assertRaisesRegex(CashbookError, "重复"):
            await book.update(fee["id"], change(fee, "改成收款", direction="income", category="recharge"))
        # once the refund is voided the receipt may be unlinked; the order then waits as unbooked
        await book.void(refund["id"], EntryVoid(revision=1, reason="登记错误"))
        unlinked = await book.update(receipt["id"], change(receipt, "取消关联", order_id=None))
        self.assertEqual((unlinked["order_id"], codes(await book.view("2026-12"))), (None, {1: "voided"}))

    async def test_a_refunded_order_stays_under_review_until_the_amounts_match_or_it_is_confirmed(self):
        upstream = FakeUpstream([order(1, pay_amount="300")])
        book, _ = make()
        await book.sync(upstream)
        upstream.orders = [order(1, pay_amount="300", status="REFUNDED", refund_at="2026-12-20T00:00:00Z")]
        await book.sync(upstream)
        partial = await book.create(linked_refund("10", 1, "voucher-A"), "r1")  # of a 300.00 receipt
        self.assertEqual(codes(await book.view("2026-12")), {1: "refund_partial"})
        await book.sync(upstream)
        self.assertEqual(codes(await book.view("2026-12")), {1: "refund_partial"})  # a sync never settles it
        await book.acknowledge(1, "当前人民币退款已核清")
        self.assertEqual(codes(await book.view("2026-12")), {})
        partial = await book.update(partial["id"], change(partial, "多记了", amount="5"))
        self.assertEqual(codes(await book.view("2026-12")), {1: "refund_partial"})
        await book.create(linked_refund("295", 1, "voucher-B"), "r2")
        self.assertEqual(codes(await book.view("2026-12")), {})  # 5 + 295 reach the receipt

    async def test_discounted_amount_input_is_validated_like_money(self):
        for fields in ({"discounted_amount": "-0.01"}, {"discounted_amount": "1.001"}, {"discounted_amount": "1000000000.01"},
                       {"discounted_amount": "NaN"}, {"discounted_amount": "Infinity"}, {"discounted_amount": True}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                expense("5", **fields)
        # an expense is the only direction that may carry a discount
        with self.assertRaises(ValidationError):
            income("5", discounted_amount="3")
        self.assertEqual(expense("5", category="fees", discounted_amount="1").discounted_amount, Decimal("1"))
        # empty or whitespace-only input is the same as no discount at all
        for blank in ("", "  "):
            with self.subTest(blank=blank):
                self.assertIsNone(expense("5", discounted_amount=blank).discounted_amount)
        for valid, expected in (("0", Decimal("0")), ("0.00", Decimal("0.00")), ("15", Decimal("15")), ("15.50", Decimal("15.50"))):
            with self.subTest(valid=valid):
                self.assertEqual(expense("5", discounted_amount=valid).discounted_amount, expected)

    async def test_an_unfilled_discount_defaults_the_actual_amount_to_the_full_amount(self):
        book, _ = make()
        full = await book.create(expense("144.00", category="servers", date="2026-12-01"), "full")
        self.assertEqual((full["discounted_original_amount"], full["actual_amount"]), (None, "144.00"))
        row = book._db.execute("SELECT discounted_original_amount, discounted_amount FROM cashbook_entries WHERE id=?", (full["id"],)).fetchone()
        self.assertEqual((row["discounted_original_amount"], row["discounted_amount"]), (None, None))
        # discounted and undiscounted expenses sum across pages; paging never changes the totals
        for day in range(2, 12):
            await book.create(expense("10", category="servers", date=f"2026-12-{day:02d}", discounted_amount="7.50"), f"disc-{day}")
        for month in ("2026-12", "2026"):
            first, second = await book.view(month, 1, 3), await book.view(month, 5, 3)
            self.assertEqual((first["summary"], first["categories"]), (second["summary"], second["categories"]))
            self.assertEqual((first["summary"]["expense"], first["summary"]["actual_expense"]), ("244.00", "219.00"))
            self.assertEqual((first["annual_summary"]["expense"], first["annual_summary"]["actual_expense"]), ("244.00", "219.00"))
            self.assertEqual(first["categories"]["expense"], [{"category": "servers", "amount": "244.00", "actual_amount": "219.00"}])
        self.assertEqual((await book.view("2026-12", 5, 3))["total"], 11)
        # an income never carries the actual figures
        income_entry = await book.create(income("50"), "receipt")
        self.assertEqual((income_entry["discounted_original_amount"], income_entry["actual_amount"]), (None, None))

    async def test_an_update_can_keep_clear_or_change_a_discount_and_a_direction_change_drops_it(self):
        book, _ = make()
        entry = await book.create(expense("100", category="servers", discounted_amount="80"), "d1")
        # an old client that never sends the field preserves the stored discount
        preserved = await book.update(entry["id"], change(entry, "补备注", note="已对账"))
        self.assertEqual((preserved["discounted_original_amount"], preserved["actual_amount"]), ("80.00", "80.00"))
        # explicitly clearing it falls back to the full amount
        cleared = await book.update(preserved["id"], change(preserved, "无折扣", discounted_amount=None))
        self.assertEqual((cleared["discounted_original_amount"], cleared["actual_amount"]), (None, "100.00"))
        row = book._db.execute("SELECT discounted_original_amount, discounted_amount FROM cashbook_entries WHERE id=?", (entry["id"],)).fetchone()
        self.assertEqual((row["discounted_original_amount"], row["discounted_amount"]), (None, None))
        # setting it again, then turning the expense into income, drops it for good
        again = await book.update(cleared["id"], change(cleared, "又有折扣", discounted_amount="90"))
        self.assertEqual(again["actual_amount"], "90.00")
        turned = await book.update(again["id"], change(again, "实为收入", direction="income", category="recharge", discounted_amount=None))
        self.assertEqual((turned["direction"], turned["discounted_original_amount"], turned["actual_amount"]), ("income", None, None))
        row = book._db.execute("SELECT discounted_original_amount, discounted_amount FROM cashbook_entries WHERE id=?", (entry["id"],)).fetchone()
        self.assertEqual((row["discounted_original_amount"], row["discounted_amount"]), (None, None))
        self.assertEqual((await book.view("2026-12"))["summary"], {"income": "100.00", "expense": "0.00", "net": "100.00", "actual_expense": "0.00", "actual_net": "100.00"})

    async def test_voiding_a_discounted_expense_removes_it_from_every_actual_total(self):
        book, _ = make()
        await book.create(expense("100", category="servers", discounted_amount="80", date="2026-11-15"), "november")
        december = await book.create(expense("50", category="servers", discounted_amount="40"), "december")
        before = await book.view("2026-12")
        self.assertEqual((before["summary"]["actual_expense"], before["summary"]["actual_net"],
                          before["annual_summary"]["actual_expense"], before["annual_summary"]["actual_net"]),
                         ("40.00", "-40.00", "120.00", "-120.00"))
        self.assertEqual(before["categories"]["expense"][0]["actual_amount"], "40.00")
        await book.void(december["id"], EntryVoid(revision=1, reason="登记错误"))
        after = await book.view("2026-12")
        self.assertEqual((after["summary"]["expense"], after["summary"]["actual_expense"], after["summary"]["actual_net"]), ("0.00", "0.00", "0.00"))
        self.assertEqual((after["annual_summary"]["expense"], after["annual_summary"]["actual_expense"], after["annual_summary"]["actual_net"]), ("100.00", "80.00", "-80.00"))
        self.assertEqual(after["categories"]["expense"], [])

    async def test_actual_net_handles_deficit_reduction_zero_and_surplus_flip_across_pages(self):
        book, _ = make()
        # November: income 100, nominal expense 144 -> deficit -44; discounted expense 108 -> smaller deficit -8.
        await book.create(income("100.00", date="2026-11-01"), "nov-inc")
        await book.create(expense("144.00", category="servers", date="2026-11-02", discounted_amount="108.00"), "nov-exp")
        nov = await book.view("2026-11")
        self.assertEqual(nov["summary"], {"income": "100.00", "expense": "144.00", "net": "-44.00", "actual_expense": "108.00", "actual_net": "-8.00"})
        # October: income 100, nominal expense 144 -> deficit -44; discounted expense 100 -> exact zero 0.00.
        await book.create(income("100.00", date="2026-10-01"), "oct-inc")
        await book.create(expense("144.00", category="servers", date="2026-10-02", discounted_amount="100.00"), "oct-exp")
        oct_view = await book.view("2026-10")
        self.assertEqual(oct_view["summary"], {"income": "100.00", "expense": "144.00", "net": "-44.00", "actual_expense": "100.00", "actual_net": "0.00"})
        # December: income 100, nominal expense 144 -> deficit -44; discounted expense 80 -> flips to surplus +20.00.
        await book.create(income("100.00", date="2026-12-01"), "dec-inc")
        await book.create(expense("144.00", category="servers", date="2026-12-02", discounted_amount="80.00"), "dec-exp")
        voided = await book.create(expense("500.00", category="servers", date="2026-12-03", discounted_amount="10.00"), "dec-void")
        await book.void(voided["id"], EntryVoid(revision=1, reason="作废不影响净现金流"))
        # Paging across December never changes period or annual actual_net.
        page1, page2 = await book.view("2026-12", 1, 1), await book.view("2026-12", 2, 1)
        expected_dec = {"income": "100.00", "expense": "144.00", "net": "-44.00", "actual_expense": "80.00", "actual_net": "20.00"}
        # Annual across Oct+Nov+Dec: income 300, nominal expense 432 -> net -132; actual expense 288 -> actual_net +12.00.
        expected_year = {"year": 2026, "income": "300.00", "expense": "432.00", "net": "-132.00", "count": 6, "actual_expense": "288.00", "actual_net": "12.00"}
        for view in (page1, page2):
            self.assertEqual(view["summary"], expected_dec)
            self.assertEqual(view["annual_summary"], expected_year)
        # Public projection omits actual_net and actual_expense completely.
        public_dec = await book.view("2026-12", public=True)
        self.assertEqual(public_dec["summary"], {"income": "100.00", "expense": "144.00", "net": "-44.00"})
        self.assertEqual(public_dec["annual_summary"], {"year": 2026, "income": "300.00", "expense": "432.00", "net": "-132.00", "count": 6})

    async def test_the_discount_joins_the_idempotency_fingerprint_without_breaking_old_replays(self):
        book, store = make()
        legacy = expense("50", category="servers", note="无折扣")
        first = await book.create(legacy, "legacy-key")
        replay = await book.create(legacy, "legacy-key")  # a stored pre-discount fingerprint still matches
        self.assertEqual((replay["id"], replay["revision"]), (first["id"], 1))
        for conflict in (expense("50", category="servers", note="无折扣", discounted_amount="40"),
                         expense("50", category="servers", note="无折扣", discounted_amount="0.00")):
            with self.subTest(conflict=conflict.discounted_amount), self.assertRaises(CashbookError) as refused:
                await book.create(conflict, "legacy-key")
            self.assertEqual(refused.exception.status, 409)
        discounted = expense("50", category="servers", note="有折扣", discounted_amount="40")
        saved = await book.create(discounted, "discount-key")
        self.assertEqual((await book.create(discounted, "discount-key"))["id"], saved["id"])
        for other in (expense("50", category="servers", note="有折扣"), expense("50", category="servers", note="有折扣", discounted_amount="41"),
                      expense("50", category="servers", note="有折扣", discounted_amount="0.00")):
            with self.subTest(other=other.discounted_amount), self.assertRaises(CashbookError) as mismatch:
                await book.create(other, "discount-key")
            self.assertEqual(mismatch.exception.status, 409)
        # an explicit zero is not a missing discount and replays only itself (signed zero normalizes too)
        zero = expense("50", category="servers", note="全额减免", discounted_amount="0")
        saved_zero = await book.create(zero, "zero-key")
        self.assertEqual((await book.create(expense("50", category="servers", note="全额减免", discounted_amount="0.00"), "zero-key"))["id"], saved_zero["id"])
        self.assertEqual((await book.create(expense("50", category="servers", note="全额减免", discounted_amount="-0.00"), "zero-key"))["id"], saved_zero["id"])
        neg_zero = await book.create(expense("50", category="servers", note="负零测试", discounted_amount="-0.00"), "neg-zero-key")
        self.assertEqual((await book.create(expense("50", category="servers", note="负零测试", discounted_amount="0.00"), "neg-zero-key"))["id"], neg_zero["id"])
        with self.assertRaises(CashbookError):
            await book.create(expense("50", category="servers", note="负零测试"), "neg-zero-key")
        with self.assertRaises(CashbookError):
            await book.create(expense("50", category="servers", note="全额减免"), "zero-key")
        with self.assertRaises(CashbookError):
            await book.create(expense("50", category="servers", note="全额减免", discounted_amount="0.01"), "zero-key")
        self.assertEqual((await book.view("2026-12"))["total"], 4)

    async def test_the_refund_cap_uses_the_full_amount_not_the_discounted_one(self):
        book, _ = make()
        await book.sync(FakeUpstream([order(1, pay_amount="100")]))
        refund = await book.create(linked_refund("60", 1, "voucher-A", discounted_amount="55"), "r1")
        self.assertEqual((refund["amount"], refund["actual_amount"]), ("60.00", "55.00"))
        # the cap still counts the recorded refund amount, not what it cost after a discount
        with self.assertRaisesRegex(CashbookError, "超过"):
            await book.create(linked_refund("40.01", 1, "voucher-B"), "r2")
        exact = await book.create(linked_refund("40", 1, "voucher-B"), "r2")
        self.assertEqual((exact["actual_amount"], (await book.view("2026-12"))["summary"]),
                         ("40.00", {"income": "100.00", "expense": "100.00", "net": "0.00", "actual_expense": "95.00", "actual_net": "5.00"}))
        with self.assertRaisesRegex(CashbookError, "超过"):
            await book.update(exact["id"], change(exact, "多退了", amount="40.01"))

    async def test_old_databases_only_gain_empty_tables(self):
        store = Store(":memory:")
        book = make(store=store)[0]
        tables = {row[0] for row in store._db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"cashbook_entries", "cashbook_revisions", "cashbook_orders", "cashbook_sync"} <= tables)
        self.assertEqual((await book.view("2026-12"))["sync"], {"state": "never", "last_complete_at": None, "review_count": 0, "error": "", "error_text": "", "last_attempt_at": None})
        self.assertEqual(store.get_setting("modules", {}), {})  # nothing is switched on by the book itself
        self.assertEqual(store.list("rules"), [])


class PaymentAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def use(self, handler):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.aclose)
        return Upstream(SimpleNamespace(upstream_url="https://upstream.test", admin_key="admin-secret", timezone=ZONE), client)

    async def test_orders_keep_their_exact_amounts_and_only_the_needed_fields(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, content=(
                '{"code":0,"message":"success","data":{"items":[{"id":7,"user_id":3,"amount":0.1,"pay_amount":0.123456789012345678901234567890,'
                '"bonus_amount":2,"currency":"CNY","order_type":"balance","status":"COMPLETED","paid_at":"2026-12-05T02:00:00Z","refund_at":null,'
                '"refund_amount":0,"payment_type":"alipay_direct","user_name":"alice","user_email":"alice@example.com","out_trade_no":"TRADE",'
                '"recharge_code":"CODE","payment_trade_no":"PTN","pay_url":"https://pay.invalid/x","qr_code":"QR","client_ip":"203.0.113.9",'
                '"src_url":"https://src","created_at":"2026-12-05T01:00:00Z"}],"total":1,"page":1,"page_size":100,"pages":1}}').encode(),
                headers={"content-type": "application/json"})

        orders = await (await self.use(handler)).payment_orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual(set(orders[0]), {"id", *ORDER_FIELDS})
        self.assertIs(type(orders[0]["pay_amount"]), Decimal)
        self.assertEqual(orders[0]["pay_amount"], Decimal("0.123456789012345678901234567890"))
        self.assertEqual((orders[0]["currency"], orders[0]["paid_at"], orders[0]["refund_at"], orders[0]["user_name"]), ("CNY", "2026-12-05T02:00:00Z", None, "alice"))
        request = seen[0]
        self.assertEqual((request.method, request.url.path), ("GET", "/api/v1/admin/payment/orders"))
        self.assertEqual(dict(request.url.params), {"page": "1", "page_size": "100"})
        self.assertEqual(request.headers["x-api-key"], "admin-secret")
        self.assertNotIn("authorization", request.headers)

    async def test_every_page_is_read_down_to_the_reported_total(self):
        pages = []
        start = datetime(2026, 12, 31, tzinfo=timezone.utc)

        def handler(request):
            page = int(request.url.params["page"])
            pages.append(page)
            first = (page - 1) * 100
            items = [{"id": 301 - first - offset, "created_at": (start - timedelta(minutes=first + offset)).isoformat()} for offset in range(100)]
            return self.envelope({"items": items[:max(0, 150 - first)], "total": 150, "page": page, "page_size": 100, "pages": 2})

        orders = await (await self.use(handler)).payment_orders()
        self.assertEqual((pages, len(orders), orders[0]["id"], orders[-1]["id"]), ([1, 2], 150, 301, 152))
        self.assertEqual(await (await self.use(lambda request: self.envelope({"items": [], "total": 0, "page": 1, "page_size": 100, "pages": 1}))).payment_orders(), [])

    @staticmethod
    def envelope(data):
        return httpx.Response(200, json={"code": 0, "message": "success", "data": data})

    async def test_a_broken_or_moving_list_is_refused_rather_than_read_partly(self):
        def page(number, items, total, **extra):
            return {"items": items, "total": total, "page": extra.get("page", number), "page_size": 100, "pages": max(1, (total + 99) // 100)}

        def item(order_id, minute=1):
            return {"id": order_id, "created_at": f"2026-12-05T01:{minute:02d}:00Z"}

        cases = {
            "changed total": [page(1, [item(i) for i in range(2, 102)], 101), page(2, [item(1)], 102)],
            "repeated order": [page(1, [item(i) for i in range(2, 102)], 101), page(2, [item(2)], 101)],
            "early end": [page(1, [item(i) for i in range(2, 102)], 101), page(2, [], 101)],
            "no page number": [{"items": [], "total": 0, "pages": 1, "page_size": 100}],
            "page count mismatch": [page(1, [item(1)], 1) | {"pages": 2}],
            "short non-final page": [page(1, [item(2)], 101)],
            "ID outside int64": [page(1, [item(2**63)], 1)],
            "wrong page": [page(1, [item(3, 3)], 1, page=2)],
            "too many": [page(1, [item(3, 3), item(2, 2)], 1)],
            "rows moved under the scan": [page(1, [item(3, 1), item(2, 2)], 2)],
            "items not a list": [{"items": None, "total": 0, "page": 1}],
            "total not a count": [{"items": [], "total": "0", "page": 1}],
            "order without an id": [{"items": [{"status": "COMPLETED"}], "total": 1, "page": 1}],
            "id not a positive integer": [{"items": [item(True)], "total": 1, "page": 1}],
        }
        for name, payload in cases.items():
            with self.subTest(name=name), self.assertRaises(UpstreamError):
                await (await self.use(lambda request: self.envelope(payload[min(len(payload) - 1, int(request.url.params["page"]) - 1)]))).payment_orders()
        with self.assertRaises(UpstreamError):
            await (await self.use(lambda request: self.envelope({"items": [{"id": 1}], "total": 300, "page": 1, "page_size": 100}))).payment_orders(max_pages=2)
        for response in (httpx.Response(200, text="<html>"), httpx.Response(200, json={"code": 1, "message": "error"}),
                         httpx.Response(403, json={"code": 403, "message": "forbidden"})):
            with self.subTest(status=response.status_code), self.assertRaises(UpstreamError):
                await (await self.use(lambda request: response)).payment_orders()
        with self.assertRaises(ValueError):
            await (await self.use(lambda request: self.envelope({}))).payment_orders(max_pages=0)

    async def test_the_payment_switch_comes_from_settings_and_unknown_is_not_off(self):
        for payload, expected in (({"payment_enabled": True}, True), ({"payment_enabled": False}, False), ({}, None), ({"payment_enabled": "false"}, None)):
            with self.subTest(payload=payload):
                self.assertIs(await (await self.use(lambda request: self.envelope(payload))).payment_enabled(), expected)
        with self.assertRaises(UpstreamError) as forbidden:
            await (await self.use(lambda request: httpx.Response(403, json={"code": 403}))).payment_enabled()
        self.assertEqual(forbidden.exception.status, 403)

    async def test_exact_number_parsing_is_opt_in(self):
        adapter = await self.use(lambda request: self.envelope({"rate": 0.1, "count": 3}))
        self.assertIs(type((await adapter.request("GET", "/api/v1/admin/settings"))["rate"]), float)
        self.assertIs(type((await adapter.request("GET", "/api/v1/admin/settings", exact=True))["rate"]), Decimal)

    async def test_an_incomplete_list_is_a_conflict_and_an_unreachable_upstream_is_not(self):
        adapter = await self.use(lambda request: self.envelope({"items": [{"id": 1}], "total": 2, "page": 1, "page_size": 100}))
        with self.assertRaises(UpstreamError) as moved:
            await adapter.payment_orders()
        self.assertEqual(moved.exception.status, 409)
        adapter = await self.use(lambda request: httpx.Response(502, text="bad gateway"))
        with self.assertRaises(UpstreamError) as down:
            await adapter.payment_orders()
        self.assertEqual(down.exception.status, 502)


if __name__ == "__main__":
    unittest.main()
