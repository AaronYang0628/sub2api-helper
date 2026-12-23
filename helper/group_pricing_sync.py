"""Plan group model_pricing writes against sub2api's ChannelModelPricing DTO, without I/O."""

from decimal import Decimal
from itertools import pairwise
from sys import float_info


_MODES = {'token': '按 Token', 'per_request': '按次', 'image': '图片', 'video': '视频'}
_TOKEN = {
    'input_price': '输入', 'output_price': '输出', 'cache_write_price': '缓存写入',
    'cache_write_1h_price': '缓存写入 1h', 'cache_write_12h_price': '缓存写入 12h',
    'cache_read_price': '缓存读取', 'per_request_price': '每次',
}
_CARD = {**_TOKEN, 'image_input_price': '图片输入', 'image_output_price': '图片输出',
         'fast_multiplier': 'Fast', 'flex_multiplier': 'Flex', 'ultrafast_multiplier': 'Ultrafast'}
_TIER = {**_TOKEN, 'input_multiplier': '输入', 'output_multiplier': '输出',
         'cache_write_multiplier': '缓存写入', 'cache_read_multiplier': '缓存读取'}
_EFFORTS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')
_METADATA = {'id', 'channel_id', 'pricing_id', 'created_at', 'updated_at'}
_INVALID = '模型价卡数据不完整或格式不受支持，请先在原站核对。'
_CONFLICT = '模型名重复或通配范围重叠，请先在原站调整价卡。'


def _number(value, multiplier):
    if type(value) not in (int, float) or not 0 <= value <= float_info.max or (multiplier and not value):
        raise ValueError('价卡单价必须为非负数，倍率必须为正数。')
    return value


def _rates(row, fields):
    # Preserve upstream units and precision. Missing pointer fields round-trip as null, not zero.
    return {key: None if row.get(key) is None else _number(row[key], key.endswith('_multiplier'))
            for key in fields}


def _interval(row):
    if not isinstance(row, dict) or row.keys() - _METADATA - _TIER.keys() - {
            'min_tokens', 'max_tokens', 'tier_label', 'sort_order'}:
        raise ValueError(_INVALID)
    low, high = row.get('min_tokens', 0), row.get('max_tokens')
    label, order = row.get('tier_label', ''), row.get('sort_order', 0)
    if (type(low) is not int or not 0 <= low < 2**63 or not isinstance(label, str)
            or type(order) is not int or not -(2**63) <= order < 2**63
            or high is not None and (type(high) is not int or not low < high < 2**63)):
        raise ValueError(_INVALID)
    rates = _rates(row, _TIER)
    if all(value is None for value in rates.values()):
        raise ValueError('价卡分层缺少单价或倍率。')
    return {'min_tokens': low, 'max_tokens': high, 'tier_label': label, 'sort_order': order, **rates}


def _card(row, platform):
    if not isinstance(row, dict) or row.keys() - _METADATA - _CARD.keys() - {
            'platform', 'models', 'billing_mode', 'intervals', 'reasoning_effort_multipliers', 'time_pricing'}:
        raise ValueError(_INVALID)
    reported = row.get('platform', '')
    if not isinstance(reported, str) or (platform and reported.strip() and reported != platform):
        raise ValueError('价卡所属平台与分组不一致。')
    mode = row.get('billing_mode', '')
    if mode == '':
        mode = 'token'
    if not isinstance(mode, str) or mode not in _MODES:
        raise ValueError('模型价卡的计费模式不受支持。')
    time = row.get('time_pricing')
    if time is not None and (not isinstance(time, dict) or time.get('periods') not in (None, [])):
        raise ValueError('分组价卡不支持分时倍率。')
    card = {'platform': platform or reported.strip(), 'billing_mode': mode, **_rates(row, _CARD)}
    efforts = row.get('reasoning_effort_multipliers')
    if efforts is not None:
        if not isinstance(efforts, dict) or efforts.keys() - set(_EFFORTS):
            raise ValueError('价卡的思考强度倍率不受支持。')
        if efforts:
            card['reasoning_effort_multipliers'] = {k: _number(efforts[k], True) for k in _EFFORTS if k in efforts}
    rows = row.get('intervals')
    if rows is not None and not isinstance(rows, list):
        raise ValueError(_INVALID)
    tiers = card['intervals'] = [_interval(item) for item in rows or []]
    # Only token ranges must not overlap. Image/video/request labels can share identical bounds.
    if mode == 'token':
        for a, b in pairwise(sorted(tiers, key=lambda t: t['min_tokens'])):
            if a['max_tokens'] is None or a['max_tokens'] > b['min_tokens']:
                raise ValueError('价卡的 Token 分层区间重叠。')
    elif card['per_request_price'] is None and not tiers:
        raise ValueError('按次、图片或视频价卡缺少单价或分层。')
    return card


def _check_patterns(index):
    # A wildcard's first neighbour by prefix suffices, including an exact match for that prefix.
    prefixes = sorted(key.removesuffix('*') for key in index)
    if any(a + '*' in index and b.startswith(a) for a, b in pairwise(prefixes)):
        raise ValueError(_CONFLICT)


def _index(rows, platform=''):
    if not isinstance(rows, list):
        raise ValueError(_INVALID)
    index = {}
    for row in rows:
        card = _card(row, platform)
        models = row.get('models')
        if not isinstance(models, list) or not models:
            raise ValueError(_INVALID)
        for name in models:
            if not isinstance(name, str) or not (name := name.strip()) or '*' in name[:-1]:
                raise ValueError(_INVALID)
            if name.endswith('*') and name[:-1] != name[:-1].rstrip():
                raise ValueError(_INVALID)
            # normalizeChannelPricingModelName; a literal :tag is NOT part of normalization.
            key = name.lower()
            if key.startswith('claude-'):
                key = key.replace('.', '-')
            if key in index:
                raise ValueError(_CONFLICT)
            index[key] = (name, card)
    _check_patterns(index)
    return index


def _same(a, b):
    # Blank platform is filled from the group by upstream. Preserve tier order (first match
    # wins) but ignore the UI's sort_order, which is not used by the group resolver.
    if a['platform'] and b['platform'] and a['platform'] != b['platform']:
        return False
    return (all(a.get(k) == b.get(k) for k in (*_CARD, 'billing_mode', 'reasoning_effort_multipliers'))
            and len(a['intervals']) == len(b['intervals'])
            and all(x[k] == y[k] for x, y in zip(a['intervals'], b['intervals']) for k in x if k != 'sort_order'))


def pricing_equal(left, right) -> bool:
    """Compare raw price lists per model; absent or invalid readback never verifies a write."""
    try:
        before, after = _index(left), _index(right)
    except ValueError:
        return False
    return before.keys() == after.keys() and all(_same(before[k][1], after[k][1]) for k in before)


def _labels(row, fields):
    for key, label in fields.items():
        value = row[key]
        if value is None:
            continue
        if key.endswith('_multiplier'):
            yield f'{label} ×{value}'
        elif key == 'per_request_price':
            yield f'{label} {value} 美元'
        else:
            # Display only: the upstream group editor also shows USD per million tokens.
            yield f'{label} {Decimal(str(value)).scaleb(6):f} 美元/百万 Token'


def _summary(card):
    mode = card['billing_mode']
    parts = [_MODES[mode], *_labels(card, _CARD)]
    for effort, value in card.get('reasoning_effort_multipliers', {}).items():
        parts.append(f'思考 {effort} ×{value}')
    if mode == 'token' and card['intervals']:
        parts.append('以下 Token 分层仅保存，分组计费不采用')
    for tier in card['intervals']:
        bounds = f"({tier['min_tokens']}, {tier['max_tokens'] or '∞'}]"
        parts.append(f"分层 {tier['tier_label']} {bounds}：{'、'.join(_labels(tier, _TIER))}")
    return '；'.join(parts) if len(parts) > 1 else parts[0] + '（未设置单价或倍率）'


def _fallback(index, key):
    """No literal entry: show any remaining group price, not a claim of free usage."""
    if not key.endswith('*'):
        base, _, tag = key.rpartition(':')
        for lookup in (key, base) if base and tag else (key,):
            if lookup in index:
                name, card = index[lookup]
                return f'沿用 {name}：{_summary(card)}'
            for pattern, (name, card) in index.items():
                if pattern.endswith('*') and lookup.startswith(pattern[:-1]):
                    return f'匹配 {name}：{_summary(card)}'
    return '无此分组价卡'


def plan_pricing(source: dict, target: dict, mode: str) -> tuple[list[dict], dict]:
    """Return a PUT-ready list and a per-model diff. Never infer an empty list from null."""
    if mode not in ('merge', 'mirror') or not isinstance(source, dict) or not isinstance(target, dict):
        raise ValueError('请选择有效的分组和同步方式。')
    platform = source.get('platform')
    if not isinstance(platform, str) or not platform.strip() or platform != target.get('platform'):
        raise ValueError('只能在同一平台的分组之间同步价卡。')
    if not source.get('model_pricing'):
        raise ValueError('来源分组没有可同步的模型价卡。')
    if target.get('model_pricing') is None:
        raise ValueError('无法确认目标分组的价卡，请先在原站核对；若确实为空，请确认保存空价卡。')
    incoming = _index(source['model_pricing'], platform)
    before = _index(target['model_pricing'], platform)
    after = {}
    diff = {'added': [], 'updated': [], 'removed': [], 'changes': []}
    for key, (name, card) in incoming.items():
        old = before[key][1] if key in before else None
        if old is None or not _same(old, card):
            diff['added' if old is None else 'updated'].append(name)
            diff['changes'].append({'model': name, 'before': _summary(old) if old else _fallback(before, key),
                                    'after': _summary(card)})
        elif mode == 'merge':
            continue  # Keep the unchanged target spelling and card grouping below.
        after[key] = (name, card)
    for key, (name, card) in before.items():
        if key not in after:
            if mode == 'merge':
                after[key] = (name, card)
            else:
                diff['removed'].append(name)
                diff['changes'].append({'model': name, 'before': _summary(card), 'after': _fallback(after, key)})
    _check_patterns(after)

    # Models still belonging to one card remain adjacent and share its normalized dict.
    cards, previous = [], None
    for name, card in after.values():
        if card is not previous:
            cards.append({**card, 'models': []})
            previous = card
        cards[-1]['models'].append(name)
    return cards, diff
