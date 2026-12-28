"""Offline contract tests for group price planning, not channel or public catalog pricing."""

from copy import deepcopy
import unittest

from helper.group_pricing_sync import plan_pricing, pricing_equal


def group(*cards, platform='openai'):
    return {'platform': platform, 'model_pricing': list(cards), 'description': 'private', 'api_key': 'private'}


def card(*models, **fields):
    return {'models': list(models), **fields}


class TestGroupPricingSync(unittest.TestCase):
    def test_merge_splits_only_overlapping_models_and_preserves_units(self):
        unit = 0.0000012345678901234567
        source = group(card(' A ', 'New', input_price=unit, output_price=0, id=5, channel_id=8,
                            updated_at='private', reasoning_effort_multipliers={'none': 1, 'high': 3}))
        target = group(card('a', 'B', 'C', input_price=1e-6, output_price=None, created_at='private'))
        original = deepcopy((source, target))
        cards, diff = plan_pricing(source, target, 'merge')
        self.assertEqual([row['models'] for row in cards], [['A', 'New'], ['B', 'C']])
        self.assertEqual(cards[0]['input_price'], unit)
        self.assertEqual(cards[0]['reasoning_effort_multipliers'], {'none': 1, 'high': 3})
        self.assertEqual(cards[0]['output_price'], 0)
        self.assertIsNone(cards[1]['output_price'])
        self.assertEqual(cards[1]['input_price'], 1e-6)
        self.assertEqual(diff['updated'], ['A'])
        self.assertEqual(diff['added'], ['New'])
        self.assertEqual(diff['removed'], [])
        self.assertEqual([c['model'] for c in diff['changes']], ['A', 'New'])
        self.assertIn('1.2345678901234567', diff['changes'][0]['after'])
        self.assertIn('high ×3', diff['changes'][0]['after'])
        self.assertIn('输出 0', diff['changes'][0]['after'])
        self.assertNotIn('private', str((cards, diff)))
        self.assertFalse({'id', 'channel_id', 'description', 'api_key'} & cards[0].keys())
        cards[0]['reasoning_effort_multipliers']['high'] = 1
        self.assertEqual((source, target), original)

    def test_merge_keeps_unchanged_target_spelling_and_grouping(self):
        source = group(card('a', 'new', input_price=1))
        target = group(card('A', 'Model B', input_price=1))
        cards, diff = plan_pricing(source, target, 'merge')
        self.assertEqual([row['models'] for row in cards], [['new'], ['A', 'Model B']])
        self.assertEqual(diff['added'], ['new'])
        self.assertEqual(diff['updated'], [])

    def test_mirror_removes_every_extra_model_but_merge_rejects_overlapping_result(self):
        source = group(card('GPT-*', input_price=2e-6))
        target = group(card('gpt-4', 'other', 'third', input_price=3e-6))
        with self.assertRaisesRegex(ValueError, '通配'):
            plan_pricing(source, target, 'merge')
        cards, diff = plan_pricing(source, target, 'mirror')
        self.assertTrue(pricing_equal(cards, source['model_pricing']))
        self.assertEqual(diff['added'], ['GPT-*'])
        self.assertEqual(diff['removed'], ['gpt-4', 'other', 'third'])
        self.assertEqual(len(diff['changes']), 4)
        for change in diff['changes'][1:]:
            self.assertIn('输入 3', change['before'])
            if change['model'] == 'gpt-4':
                self.assertIn('匹配 GPT-*', change['after'])
                self.assertIn('输入 2', change['after'])
            else:
                self.assertEqual(change['after'], '无此分组价卡')

    def test_new_tag_shows_the_previous_group_fallback_in_preview(self):
        source = group(card('deepseek-v4-flash:0731', input_price=1e-6))
        target = group(card('deepseek-v4-flash', input_price=2e-6))
        _, diff = plan_pricing(source, target, 'merge')
        self.assertEqual(diff['added'], ['deepseek-v4-flash:0731'])
        self.assertIn('沿用 deepseek-v4-flash', diff['changes'][0]['before'])
        self.assertIn('输入 2', diff['changes'][0]['before'])

    def test_match_upstream_model_identity_not_tag_fallback(self):
        source = group(card('claude-a.1', 'gpt:0', 'gpt.1', input_price=1))
        target = group(card('CLAUDE-a-1', 'gpt', 'gpt-1', input_price=2))
        _, diff = plan_pricing(source, target, 'merge')
        self.assertEqual(diff['updated'], ['claude-a.1'])
        self.assertEqual(diff['added'], ['gpt:0', 'gpt.1'])
        for names in [('A', ' a '), ('claude-3.5*', 'Claude-3-5-haiku'), ('*', 'other'),
                      ('abc', 'abc*'), ('a*', 'abc*'), ('abc*', 'abc*')]:
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, '通配'):
                plan_pricing(group(card(*names)), group(), 'mirror')
        plan_pricing(group(card('ab', 'abc*', 'abx*', 'other')), group(), 'merge')

    def test_readback_ignores_generated_fields_order_and_default_values(self):
        left = [card('A', 'b', input_price=1, billing_mode='', intervals=None)]
        right = [card('B', input_price=1.0, billing_mode='token', intervals=[], id=9, channel_id=22,
                      platform='openai', output_price=None, time_pricing=None, created_at='server time'),
                 card('a', input_price=1, reasoning_effort_multipliers={}, time_pricing={'periods': []})]
        self.assertTrue(pricing_equal(left, right))
        _, diff = plan_pricing(group(*left), group(*right), 'merge')
        self.assertEqual(diff, {'added': [], 'updated': [], 'removed': [], 'changes': []})
        self.assertTrue(pricing_equal([], []))
        self.assertFalse(pricing_equal([card('a', platform='openai')], [card('a', platform='gemini')]))
        self.assertFalse(pricing_equal(left, right[:1]))
        self.assertFalse(pricing_equal(None, None))
        self.assertFalse(pricing_equal(None, []))
        self.assertFalse(pricing_equal([card('a', output_price=0)], [card('a', output_price=None)]))

    def test_every_top_level_rate_changes_preview_without_rounding(self):
        for key in ('input_price', 'output_price', 'cache_write_price', 'cache_write_1h_price',
                    'cache_write_12h_price', 'cache_read_price', 'image_input_price', 'image_output_price',
                    'per_request_price', 'fast_multiplier', 'flex_multiplier', 'ultrafast_multiplier'):
            with self.subTest(field=key):
                before = card('a', **{key: 1.0000000000000002})
                after = card('a', **{key: 1.0000000000000004})
                cards, diff = plan_pricing(group(after), group(before), 'merge')
                self.assertEqual(cards[0][key], after[key])
                self.assertFalse(pricing_equal(cards, [before]))
                self.assertEqual(diff['updated'], ['a'])
                change, = diff['changes']
                self.assertNotEqual(change['before'], change['after'])

    def test_label_tiers_allow_shared_ranges_and_keep_order_rates_and_labels(self):
        tiers = [{'tier_label': '1K', 'per_request_price': 0, 'id': 1, 'pricing_id': 42, 'sort_order': 2},
                 {'tier_label': '4K', 'per_request_price': 0.03125, 'created_at': 'private',
                  'min_tokens': 0, 'max_tokens': None, 'cache_write_12h_price': 1e-9,
                  'cache_read_multiplier': 1.5, 'cache_write_multiplier': 2,
                  'input_multiplier': 3, 'output_multiplier': 4},
                 {'tier_label': '8K', 'per_request_price': 0.0625}]
        for mode in ('image', 'video', 'per_request'):
            with self.subTest(mode=mode):
                raw = card('a', billing_mode=mode, intervals=tiers)
                cards, diff = plan_pricing(group(raw), group(), 'merge')
                result = cards[0]['intervals']
                self.assertFalse({'id', 'pricing_id', 'created_at'} & result[0].keys())
                self.assertEqual(result[0]['sort_order'], 2)
                self.assertEqual(result[0]['per_request_price'], 0)
                self.assertNotIn('private', str(cards))
                self.assertEqual(result[1]['cache_write_12h_price'], 1e-9)
                self.assertEqual((result[2]['tier_label'], result[2]['per_request_price']), ('8K', 0.0625))
                self.assertTrue(pricing_equal(cards, [raw]))
                self.assertFalse(pricing_equal(cards, [{**raw, 'intervals': tiers[::-1]}]))
                self.assertIn('4K', diff['changes'][0]['after'])
                self.assertIn('0.03125', diff['changes'][0]['after'])
                self.assertIn('缓存读取 ×1.5', diff['changes'][0]['after'])
                result[0]['sort_order'] = 7
                self.assertTrue(pricing_equal(cards, [raw]))
                result[1]['input_multiplier'] = 5
                self.assertFalse(pricing_equal(cards, [raw]))

    def test_token_ranges_keep_stored_values_but_explain_resolver_behavior(self):
        tiers = [{'min_tokens': 128, 'input_multiplier': 2}, {'max_tokens': 128, 'input_price': 0}]
        raw = card('a', intervals=tiers)
        cards, diff = plan_pricing(group(raw), group(), 'merge')
        self.assertTrue(pricing_equal(cards, [raw]))
        self.assertIn('分组计费不采用', diff['changes'][0]['after'])
        tiers[0]['min_tokens'] = 127
        with self.assertRaisesRegex(ValueError, '重叠'):
            plan_pricing(group(raw), group(), 'merge')

    def test_block_unknown_prices_null_targets_empty_sources_and_platform_mismatches(self):
        valid = group(card('model', input_price=0))
        for mode in ('merge', 'mirror'):
            for group_data in ({'platform': 'openai'}, {'platform': 'openai', 'model_pricing': None}):
                with self.assertRaisesRegex(ValueError, '原站.*保存空价卡'):
                    plan_pricing(valid, group_data, mode)
                with self.assertRaisesRegex(ValueError, '来源'):
                    plan_pricing(group_data, valid, mode)
            with self.assertRaisesRegex(ValueError, '来源'):
                plan_pricing(group(), valid, mode)
            with self.assertRaisesRegex(ValueError, '平台'):
                plan_pricing(valid, group(platform='gemini'), mode)
            with self.assertRaisesRegex(ValueError, '平台'):
                plan_pricing(group(card('a', platform='gemini')), valid, mode)
        with self.assertRaises(ValueError):
            plan_pricing(valid, group(), 'other')

    def test_bad_data_fails_closed_without_leaking_upstream_content(self):
        for row in [None, {}, card(), card(''), card(42), card('a*b'), card('a\t*'), card('a', input_price=True),
                    card('a', input_price=float('nan')), card('a', per_request_price=float('inf')),
                    card('a', output_price=-1), card('a', output_price='private'), card('a', fast_multiplier=0),
                    card('a', reasoning_effort_multipliers={'private': 1}), card('a', billing_mode='video'),
                    card('a', reasoning_effort_multipliers={'high': 0}), card('a', billing_mode=['private']),
                    card('a', time_pricing={'periods': [{'private': True}]}), card('a', intervals=[{}]),
                    card('a', intervals=[{'input_multiplier': 0}]), card('a', private='unknown'),
                    card('a', intervals=[{'min_tokens': 1, 'max_tokens': 1, 'input_price': 0}])]:
            with self.subTest(row=row):
                with self.assertRaises(ValueError) as caught:
                    plan_pricing(group(row), group(), 'mirror')
                self.assertNotIn('private', str(caught.exception))
                self.assertFalse(pricing_equal([row], [row]))
