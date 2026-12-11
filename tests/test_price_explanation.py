"""Auditable billing operands, independent of rounded UI prices and raw statistics."""
from decimal import Decimal, localcontext
import unittest

from helper.pricing_catalog import PriceCatalog, PriceComparison, admin_models, console_analytics, model_row


class RowExplanationTests(unittest.TestCase):
    def setUp(self):
        self.catalog = PriceCatalog('')
        self.catalog.models = {
            'alias': {'alias_of': 'model'},
            'model': {'input_cost_per_token': Decimal('.000001'), 'output_cost_per_token': Decimal('.000004'),
                      'cache_read_input_token_cost': Decimal('.0000001'), 'cache_creation_input_token_cost': 0},
        }
        self.basis = {'credits_per_cny': '10', 'cny_per_usd': '7.20'}
        self.stat = {'model': 'provider/alias-20260101', 'actual_cost': 72, 'cost': 90, 'requests': 3,
                     'input_tokens': 1_000_000, 'output_tokens': 62500, 'cache_read_tokens': 0, 'cache_creation_tokens': 0,
                     'total_tokens': 1062500, 'account_cost': 93}

    def compare(self, **settings):
        return PriceComparison(self.catalog, settings.get('prices', {}), settings.get('available', True),
                               settings.get('basis', self.basis), 'standard')

    def test_same_operands_for_member_admin_and_console_exactly_once(self):
        for audience in ('user', 'admin', 'console'):
            with self.subTest(audience=audience):
                comparison = self.compare()
                if audience == 'console':
                    row, = console_analytics({'models': [self.stat]}, True, comparison)['models']
                elif audience == 'admin':
                    rows, _ = admin_models([self.stat], self.catalog, True, comparison)
                    row, = rows
                else:
                    row = model_row(self.stat, self.catalog, comparison)
                self.assertEqual(row['calculation'], {'paid': '72', 'standard_cost': '90', 'reference_model': 'model', 'break_even_credits': '90', 'parts': [
                    {'kind': 'input', 'tokens': '1000000', 'unit_usd_million': '1', 'subtotal_usd': '1'},
                    {'kind': 'output', 'tokens': '62500', 'unit_usd_million': '4', 'subtotal_usd': '0.25'},
                    {'kind': 'cache_read', 'tokens': '0', 'unit_usd_million': '0.1', 'subtotal_usd': '0'},
                    {'kind': 'cache_write', 'tokens': '0', 'unit_usd_million': '0', 'subtotal_usd': '0'},
                ]})
                self.assertEqual(row['comparison']['site_cny'], '7.20')
                self.assertEqual(row['comparison']['reference_cny'], '9.00')
                self.assertEqual(row['comparison']['percent'], '-20.00')
                self.assertEqual(comparison.summary()['official']['rows'], 1)
                self.assertEqual(comparison.summary()['official']['actual_cost'], '72.00')

    def test_sub_display_precision_keeps_direction_and_nonzero_denominator(self):
        self.catalog.models['model']['input_cost_per_token'] = Decimal('0.0000000001')
        stat = self.stat | {'actual_cost': 0, 'input_tokens': 1, 'output_tokens': 0}
        comparison = self.compare()
        row = model_row(stat, self.catalog, comparison)
        for result in (row['comparison'], comparison.summary()['official']):
            self.assertEqual(Decimal(result['reference_cny']), Decimal('0.00000000072'))
            self.assertEqual(Decimal(result['difference_cny']), -Decimal(result['reference_cny']))
            self.assertEqual(result['percent'], '-100.00')

    def test_cache_dominates_and_even_a_free_write_remains_an_explicit_price(self):
        stat = self.stat | {'input_tokens': 5000, 'output_tokens': 2500, 'cache_read_tokens': 992000, 'cache_creation_tokens': 500,
                            'total_tokens': 1000000}
        row = model_row(stat, self.catalog, self.compare())
        parts = row['calculation']['parts']
        self.assertEqual([p['subtotal_usd'] for p in parts], ['0.005', '0.01', '0.0992', '0'])
        self.assertEqual(sum(Decimal(p['subtotal_usd']) for p in parts), Decimal(row['comparison']['reference_usd']))
        self.assertEqual(Decimal(row['comparison']['reference_usd']), Decimal('0.1142'))

    def test_unavailable_values_dont_become_zero_or_exclude_known_operands(self):
        del self.catalog.models['model']['output_cost_per_token']
        stat = self.stat | {'input_tokens': None, 'cache_read_tokens': False, 'cache_creation_tokens': -1,
                            'cost': None, 'actual_cost': 0}
        row = model_row(stat, self.catalog, self.compare())
        calc = row['calculation']
        self.assertIsNone(calc['standard_cost'])
        self.assertEqual(calc['paid'], '0')
        self.assertEqual([p['tokens'] for p in calc['parts']], [None, '62500', None, None])
        self.assertEqual([p['subtotal_usd'] for p in calc['parts']], [None] * 4)
        self.assertIsNone(row['comparison']['reference_usd'])
        self.assertEqual(row['comparison']['site_cny'], '0.00')
        self.stat['actual_cost'] = None
        self.stat['output_tokens'] = 0
        valid = model_row(self.stat, self.catalog, self.compare())
        self.assertIsNone(valid['calculation']['paid'])
        self.assertIsNone(valid['calculation']['parts'][1]['unit_usd_million'])
        self.assertEqual(valid['calculation']['parts'][1]['subtotal_usd'], '0')
        self.assertEqual(valid['comparison']['reference_usd'], '1.00')

    def test_not_the_rounded_display_price_and_no_guessed_match(self):
        self.catalog.models['model']['input_cost_per_token'] = Decimal('0.000000000000015')
        row = model_row(self.stat, self.catalog, self.compare())
        self.assertEqual(row['official']['input'], 0.0, 'legacy unit display rounds beyond six places')
        self.assertEqual(row['calculation']['parts'][0], {'kind': 'input', 'tokens': '1000000',
                         'unit_usd_million': '0.000000015', 'subtotal_usd': '0.000000015'})
        custom = self.compare(available=False, prices={'Local': {'input': '0.0000000001023'}})
        row = model_row(self.stat | {'model': 'provider/Local-2026-01-01'}, self.catalog, custom)
        self.assertEqual((row['price_source'], row['calculation']['reference_model']), ('custom', 'local'))
        self.assertEqual(row['calculation']['parts'][0]['subtotal_usd'], '0.0000000001023')
        unknown = model_row(self.stat | {'model': 'unknown'}, self.catalog, custom)
        self.assertIsNone(unknown['calculation']['reference_model'])
        self.assertTrue(all(p['unit_usd_million'] is None for p in unknown['calculation']['parts']))

    def test_break_even_uses_both_current_rates_without_quantizing(self):
        basis = {'credits_per_cny': '123456789.12345678', 'cny_per_usd': '234567891.23456789'}
        with localcontext() as ctx:
            ctx.prec = 40
            expected = Decimal(basis['credits_per_cny']) * Decimal(basis['cny_per_usd'])
        self.assertEqual(Decimal(self.compare(basis=basis).summary()['break_even_credits_per_usd']), expected)
        self.assertEqual(self.compare(basis={'credits_per_cny': '10', 'cny_per_usd': '6.7'}).summary()['break_even_credits_per_usd'], '67')
        self.assertNotIn('break_even_credits_per_usd', self.compare(basis={'credits_per_cny': '10'}).summary())

    def test_capability_only_custom_entry_never_acts_as_custom_price_reference(self):
        stat = self.stat | {'model': 'meta-only-model'}
        prices = {'meta-only-model': {'input': None, 'output': None, 'cache_read': None, 'cache_write': None,
                                      'context_tokens': 256000, 'input_modalities': ['text', 'image']}}
        for audience in ('user', 'admin', 'console'):
            with self.subTest(audience=audience):
                comp = self.compare(prices=prices)
                if audience == 'console':
                    row, = console_analytics({'models': [stat]}, True, comp)['models']
                elif audience == 'admin':
                    rows, _ = admin_models([stat], self.catalog, True, comp)
                    row, = rows
                else:
                    row = model_row(stat, self.catalog, comp)
                self.assertIsNone(row['price_source'])
                self.assertEqual(row['comparison']['status'], 'unpriced')
                self.assertIsNone(row['calculation']['reference_model'])
                self.assertIsNone(comp.summary()['custom'])
