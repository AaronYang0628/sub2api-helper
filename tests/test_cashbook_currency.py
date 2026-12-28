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

    async def test_discounted_usd_expense_freezes_with_its_booking_and_never_reprices(self):
        self.rate('7.20')
        entry = await self.book.create(expense('20.00', currency='USD', discounted_amount='15.00'), 'discounted')
        self.assertEqual((entry['amount'], entry['actual_amount'], entry['original_amount'], entry['discounted_original_amount'], entry['cny_per_usd']),
                         ('144.00', '108.00', '20.00', '15.00', '7.20'))
        view = await self.book.view('2026-12')
        self.assertEqual(view['summary'], {'income': '0.00', 'expense': '144.00', 'net': '-144.00', 'actual_expense': '108.00', 'actual_net': '-108.00'})
        self.assertEqual(view['annual_summary'], {'year': 2026, 'income': '0.00', 'expense': '144.00', 'net': '-144.00', 'count': 1, 'actual_expense': '108.00', 'actual_net': '-108.00'})
        self.assertEqual(view['categories']['expense'], [{'category': 'subscription', 'amount': '144.00', 'actual_amount': '108.00'}])
        # A new or cleared rate never reprices what the book already froze, on read or on edit.
        for basis in ('8.00', None):
            if basis is None:
                self.store.delete_setting('price_basis')
            else:
                self.rate(basis)
            reread = (await self.book.view('2026-12'))['items'][0]
            self.assertEqual((reread['amount'], reread['actual_amount'], reread['original_amount'], reread['discounted_original_amount'], reread['cny_per_usd']),
                             ('144.00', '108.00', '20.00', '15.00', '7.20'), basis)
            # A non-monetary edit by a client without the discount field keeps both frozen amounts.
            edited = await self.book.update(entry['id'], change(reread, '补备注', note='已对账'))
            self.assertEqual((edited['amount'], edited['actual_amount'], edited['discounted_original_amount'], edited['cny_per_usd']),
                             ('144.00', '108.00', '15.00', '7.20'), basis)
            entry = edited
        # Editing only the discount still converts at the frozen rate, not today's missing or moved one.
        revised = await self.book.update(entry['id'], change(entry, '改折扣', discounted_amount='10.00', note='已对账'))
        self.assertEqual((revised['amount'], revised['actual_amount'], revised['original_amount'], revised['discounted_original_amount'], revised['cny_per_usd']),
                         ('144.00', '72.00', '20.00', '10.00', '7.20'))
        self.assertEqual((await self.book.view('2026-12'))['summary']['actual_expense'], '72.00')
        # Echoing the unchanged discount is a no-op that keeps the stored booking exactly.
        echoed = await self.book.update(revised['id'], change(revised, '回声', discounted_amount='10.00', payment_method='银行'))
        self.assertEqual((echoed['actual_amount'], echoed['discounted_original_amount'], echoed['cny_per_usd']), ('72.00', '10.00', '7.20'))

    async def test_a_usd_discount_without_a_valid_rate_or_beyond_the_book_is_refused(self):
        for rate in (None, 'garbled', '0', '-1'):
            self.rate(rate)
            with self.subTest(rate=rate), self.assertRaisesRegex(CashbookError, '汇率'):
                await self.book.create(expense('1', currency='USD', discounted_amount='0.50'), 'key')
        self.store.delete_setting('price_basis')
        with self.assertRaisesRegex(CashbookError, '汇率'):
            await self.book.create(expense('1', currency='USD', discounted_amount='0.50'), 'key')
        self.rate('7.20')
        with self.assertRaisesRegex(CashbookError, '实际支出'):
            await self.book.create(expense('100000000', currency='USD', discounted_amount='200000000'), 'key')
        self.assertEqual((await self.book.view('2026'))['total'], 0)
        self.assertFalse(self.store.audits())

    async def test_an_invalid_stored_rate_refuses_reconversion_without_changing_anything(self):
        self.rate('7.20')
        entry = await self.book.create(expense('20.00', currency='USD', discounted_amount='15.00'), 'discounted')
        for broken in ('0', '-1', 'nonsense'):
            with self.store._db as db:
                db.execute('UPDATE cashbook_entries SET cny_per_usd=? WHERE id=?', (broken, entry['id']))
            before = self.store._db.execute('SELECT amount, revision FROM cashbook_entries WHERE id=?', (entry['id'],)).fetchone()
            with self.subTest(broken=broken), self.assertRaises(CashbookError) as refused:
                await self.book.update(entry['id'], change(entry, '改折扣', discounted_amount='10.00', note='force reconversion'))
            self.assertEqual(refused.exception.status, 422)
            after = self.store._db.execute('SELECT amount, revision, discounted_amount FROM cashbook_entries WHERE id=?', (entry['id'],)).fetchone()
            # nothing moved: neither a zero-dollar conversion nor today's rate replaced the booking
            self.assertEqual((after['amount'], after['revision'], after['discounted_amount']), (before['amount'], before['revision'], 10800))
            # merely echoing the stored discount still needs no conversion and stays untouched
            echo = await self.book.update(entry['id'], change(entry, '补备注', discounted_amount='15.00', note='no reconversion'))
            self.assertEqual((echo['actual_amount'], echo['revision']), ('108.00', 2))
            with self.store._db as db:
                db.execute('UPDATE cashbook_entries SET revision=1, cny_per_usd=? WHERE id=?', (broken, entry['id']))

    async def test_an_explicit_zero_discount_is_stored_as_zero_and_never_read_as_missing(self):
        self.rate('7.20')
        free = await self.book.create(expense('20.00', currency='USD', discounted_amount='0.00'), 'free')
        self.assertEqual((free['amount'], free['discounted_original_amount'], free['actual_amount']), ('144.00', '0.00', '0.00'))
        row = self.store._db.execute('SELECT discounted_original_amount, discounted_amount FROM cashbook_entries WHERE id=?', (free['id'],)).fetchone()
        self.assertEqual((row['discounted_original_amount'], row['discounted_amount']), (0, 0))  # exactly zero, never NULL
        view = await self.book.view('2026-12')
        self.assertEqual((view['summary']['expense'], view['summary']['actual_expense'], view['summary']['actual_net']), ('144.00', '0.00', '0.00'))
        self.assertEqual(view['categories']['expense'][0]['actual_amount'], '0.00')
        # Zero survives an edit that keeps it, and it still differs from a missing discount.
        kept = await self.book.update(free['id'], change(free, '补备注', note='赠券全额抵扣'))
        self.assertEqual((kept['discounted_original_amount'], kept['actual_amount']), ('0.00', '0.00'))

    async def test_a_pre_discount_database_gains_columns_and_legacy_rows_read_as_full_amount(self):
        store = Store(':memory:')
        self.addCleanup(store._db.close)
        with store._db as db:
            db.execute('''CREATE TABLE cashbook_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT, date TEXT,
                          direction TEXT, category TEXT, amount INTEGER, person_raw TEXT, payment_icon TEXT, payment_method TEXT,
                          note TEXT, reference TEXT, source TEXT, order_id INTEGER, state TEXT, revision INTEGER,
                          request_key TEXT, fingerprint TEXT, created_at TEXT, updated_at TEXT)''')
            db.execute('''INSERT INTO cashbook_entries VALUES (7,?,'2026-12-01','expense','subscription',14400,NULL,'','','','',
                          'manual',NULL,'valid',1,NULL,NULL,'then','then')''', (SITE,))
        book, _ = make(store=store)
        columns = {row['name'] for row in store._db.execute('PRAGMA table_info(cashbook_entries)')}
        self.assertIn('discounted_original_amount', columns)
        self.assertIn('discounted_amount', columns)
        item = (await book.view('2026-12'))['items'][0]
        self.assertEqual((item['amount'], item['actual_amount'], item['discounted_original_amount']), ('144.00', '144.00', None))
        view = await book.view('2026-12')
        self.assertEqual((view['summary']['actual_expense'], view['annual_summary']['actual_expense']), ('144.00', '144.00'))
        self.assertEqual(view['categories']['expense'][0]['actual_amount'], '144.00')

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
        self.assertIsNone((await book.create(income('5'), 'old'))['paid_time'])
        book, _ = make(store=store)  # a second startup is idempotent too
        replay = await book.create(income('5', currency='CNY', paid_time=None), 'old')
        self.assertEqual((replay['id'], replay['revision'], snapshot(replay)), (15, 1, ('CNY', '5.00', None, '5.00')))
        corrected = await book.update(15, change(replay, '补备注', note='已核对'))
        self.assertEqual(snapshot(corrected), snapshot(replay))
        self.assertIsNone(corrected['paid_time'])
        self.assertEqual((await book.history(15))[0]['new'], old_revision)
        self.assertEqual((await book.view('2026'))['total'], 1)
