"""Manual cashbook amounts are entered in their original currency but booked in CNY."""
import hashlib
import json
import unittest

from pydantic import ValidationError

from helper.operations import CashbookError
from helper.store import Store
from test_operations import SITE, FakeUpstream, change, expense, income, linked_refund, make, order


def snapshot(row):
    return tuple(row[key] for key in ('currency', 'original_amount', 'cny_per_usd', 'amount'))


class CashbookCurrencyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.book, self.store = make()
        self.addCleanup(self.store._db.close)

    def rate(self, value):
        self.store.set_setting('price_basis', {'cny_per_usd': value})

    async def test_original_money_only_in_admin_projection_totals_in_cny(self):
        self.rate('7.2500')  # credits_per_cny is irrelevant for the cashbook
        usd = await self.book.create(expense('0.02', currency='USD'), 'foreign')
        self.assertEqual(snapshot(usd), ('USD', '0.02', '7.2500', '0.15'))  # 0.145 rounds up
        cny = await self.book.create(income('2'), 'local')
        self.assertEqual(snapshot(cny), ('CNY', '2.00', None, '2.00'))
        public = await self.book.view('2026-12', public=True)
        self.assertEqual(public['currency'], 'CNY')
        self.assertEqual(public['summary'], {'income': '2.00', 'expense': '0.15', 'net': '1.85'})
        self.assertEqual(public['categories']['expense'], [{'category': 'subscription', 'amount': '0.15'}])
        for item in public['items']:
            self.assertFalse(set(item) & {'currency', 'original_amount', 'cny_per_usd'})
        self.assertEqual(snapshot((await self.book.history(usd['id']))[0]['new']), snapshot(usd))

    async def test_retries_and_nonmonetary_corrections_do_not_read_new_rate(self):
        self.rate('7.11')
        value = expense('10', currency='USD')
        row = await self.book.create(value, 'once')
        self.store.delete_setting('price_basis')
        self.assertEqual(await self.book.create(value, 'once'), row)
        # Identical numeric input in a different currency isn't an idempotent retry.
        with self.assertRaises(CashbookError) as conflict:
            await self.book.create(expense('10'), 'once')
        self.assertEqual(conflict.exception.status, 409)
        edited = await self.book.update(row['id'], change(row, '补备注', amount='10', currency='USD', note='已对账'))
        # Old clients don't have currency: the unchanged projected CNY amount isn't a conversion request.
        older_client = await self.book.update(row['id'], change(edited, '改支付方式', payment_method='银行'))
        self.assertEqual(snapshot(edited), snapshot(older_client))
        self.assertEqual(snapshot(older_client), snapshot(row))
        with self.assertRaisesRegex(CashbookError, '汇率'):
            await self.book.update(row['id'], change(older_client, '改金额', amount='12', currency='USD'))
        self.rate('8')
        revised = await self.book.update(row['id'], change(older_client, '改金额', amount='12', currency='USD'))
        self.assertEqual(snapshot(revised), ('USD', '12.00', '8', '96.00'))
        cny = await self.book.update(row['id'], change(revised, '实为人民币付款', amount='96', currency='CNY'))
        self.assertEqual(snapshot(cny), ('CNY', '96.00', None, '96.00'))
        history = await self.book.history(row['id'])
        self.assertEqual([snapshot(r['new']) for r in history], [snapshot(r) for r in (row, edited, older_client, revised, cny)])
        self.assertEqual(await self.book.create(value, 'once'), cny)
        self.assertEqual((await self.book.view('2026'))['total'], 1)

    async def test_edit_without_retired_person_input_preserves_existing_name(self):
        entry = await self.book.create(income('10', person='Alice'), 'prior-entry')
        from helper.operations import EntryChange
        update = EntryChange(date=entry['date'], amount='10', direction='income', category=entry['category'],
                             revision=entry['revision'], reason='更新备注', note='已核对')
        saved = await self.book.update(entry['id'], update)
        self.assertEqual(saved['person'], 'Alice')

    async def test_missing_invalid_rate_or_unbookable_result_writes_nothing(self):
        for rate in (None, False, 'garbled', 'NaN', 'Infinity', '-2', '0', '1000000001'):
            self.rate(rate)
            with self.subTest(rate=rate), self.assertRaisesRegex(CashbookError, '汇率'):
                await self.book.create(expense('1', currency='USD'), 'key')
        for rate, amount in [('0.1', '0.01'), ('7', '999999999')]:
            self.rate(rate)
            with self.subTest(rate=rate), self.assertRaisesRegex(CashbookError, '折算'):
                await self.book.create(expense(amount, currency='USD'), 'key')
        self.assertEqual((await self.book.view('2026'))['total'], 0)
        self.assertFalse(self.store.audits())
        self.rate('2')
        biggest = await self.book.create(expense('500000000', currency='USD'), 'key')
        self.assertEqual(biggest['amount'], '1000000000.00')
        with self.assertRaises(ValidationError):
            expense('1.234', currency='USD')
        with self.assertRaises(ValidationError):
            expense('1', currency='EUR')

    async def test_order_money_is_immutable_and_refund_cap_is_in_booked_fen(self):
        self.rate('7.2')
        await self.book.sync(FakeUpstream([order(1, pay_amount='72'), order(2, currency='USD')]))
        receipt = (await self.book.view('2026-12'))['items'][0]
        self.assertEqual(snapshot(receipt), ('CNY', '72.00', None, '72.00'))
        with self.assertRaisesRegex(CashbookError, '不能直接修改'):
            await self.book.update(receipt['id'], change(receipt, '改币种，等值', amount='10', currency='USD'))
        with self.assertRaisesRegex(CashbookError, '超过'):
            await self.book.create(linked_refund('10.01', 1, 'ref', currency='USD'), 'refund')
        refund = await self.book.create(linked_refund('10', 1, 'ref', currency='USD'), 'refund')
        self.assertEqual(refund['amount'], receipt['amount'])
        with self.assertRaisesRegex(CashbookError, '超过'):
            await self.book.update(refund['id'], change(refund, '改金额', amount='10.01', currency='USD'))
        manual = await self.book.create(income('5', currency='USD', order_id=2), 'receipt')
        await self.book.create(linked_refund('35', 2, 'ref2'), 'refund2')
        self.rate('4')
        with self.assertRaisesRegex(CashbookError, '超过'):
            await self.book.update(manual['id'], change(manual, '改金额', amount='6', currency='USD'))
        self.assertEqual(len(await self.book.history(manual['id'])), 1)

    async def test_old_database_migrates_in_place_and_replays_preupgrade_fingerprint(self):
        store = Store(':memory:')
        self.addCleanup(store._db.close)
        # Actual pre-upgrade layout, including an existing request key and immutable history JSON.
        legacy_parts = ['2026-12-01', 'income', 'recharge', '5.00', '', '', '', '', '', None]
        fingerprint = hashlib.sha256(json.dumps(legacy_parts, separators=(',', ':')).encode()).hexdigest()
        old_revision = {'id': 15, 'revision': 1, 'source': 'manual', 'date': '2026-12-01', 'direction': 'income',
                        'category': 'recharge', 'amount': '5.00', 'person': None, 'public_person': None,
                        'payment_icon': '', 'payment_method': '', 'note': '', 'reference': '', 'order_id': None}
        with store._db as db:
            db.execute('''CREATE TABLE cashbook_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT, date TEXT,
                          direction TEXT, category TEXT, amount INTEGER, person_raw TEXT, payment_icon TEXT, payment_method TEXT,
                          note TEXT, reference TEXT, source TEXT, order_id INTEGER, state TEXT, revision INTEGER,
                          request_key TEXT, fingerprint TEXT, created_at TEXT, updated_at TEXT)''')
            db.execute('''INSERT INTO cashbook_entries VALUES (15,?,'2026-12-01','income','recharge',500,NULL,'','','','',
                          'manual',NULL,'valid',1,'old',?,'then','then')''', (SITE, fingerprint))
            db.execute('''CREATE TABLE cashbook_revisions (id INTEGER PRIMARY KEY, entry_id INTEGER, revision INTEGER,
                          action TEXT, old_value TEXT, new_value TEXT, reason TEXT, at TEXT)''')
            db.execute("INSERT INTO cashbook_revisions VALUES (1,15,1,'create',NULL,?,'','then')", (json.dumps(old_revision),))
        book, _ = make(store=store)
        await book.create(income('5'), 'old')
        book, _ = make(store=store)  # a second startup is idempotent too
        replay = await book.create(income('5', currency='CNY'), 'old')
        self.assertEqual((replay['id'], replay['revision'], snapshot(replay)), (15, 1, ('CNY', '5.00', None, '5.00')))
        corrected = await book.update(15, change(replay, '补备注', note='已核对'))
        self.assertEqual(snapshot(corrected), snapshot(replay))
        self.assertEqual((await book.history(15))[0]['new'], old_revision)
        self.assertEqual((await book.view('2026'))['total'], 1)
