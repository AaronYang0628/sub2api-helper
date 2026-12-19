/* 分组成本分摊与保本倍率. Self-contained component: the host passes its own authenticated `api`
 * (which prepends the admin prefix and answers {data, etag} when asked) and owns every request —
 * this file alone never fetches, so it is inert on ordinary user pages. The editor stays collapsed
 * until the administrator explicitly opens it; only then is GET /group-costs read once.
 *
 * Money and percent values are decimal strings end to end; cross-group share sums use scaled integer
 * arithmetic, never floats. All server-provided names become text nodes only: nothing here is markup,
 * no innerHTML and no inline styles (the pages run under a CSP whose style-src is 'self'). Colours
 * live in group-costs.css. */
'use strict';
(() => {
  const DECIMAL = /^\d+(\.\d+)?$/;
  const MONEY = /^\d+(\.\d{1,2})?$/;
  const SCALE = 1000000n; // six fractional digits are enough for share arithmetic and display sums.

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === 'class') node.setAttribute('class', value);
      else if (key === 'value' || key === 'disabled' || key === 'hidden' || key === 'checked') node[key] = value;
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? '' : String(value));
    }
    for (const child of children.flat(Infinity)) {
      if (child !== null && child !== undefined && child !== false) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }
  const text = value => value === undefined || value === null ? '' : String(value);

  // A non-negative decimal string as integer millionths; null when malformed or too precise to compare exactly.
  function scaled(value) {
    if (typeof value !== 'string' || !DECIMAL.test(value.trim())) return null;
    const [whole, fraction = ''] = value.trim().split('.');
    if (fraction.length > 6) return null;
    return BigInt(whole) * SCALE + BigInt((fraction + '000000').slice(0, 6) || '0');
  }
  function trimDecimal(scaledValue) {
    const digits = scaledValue.toString().padStart(7, '0');
    const whole = digits.slice(0, -6);
    let fraction = digits.slice(-6).replace(/0+$/, '');
    return fraction ? `${whole}.${fraction}` : whole;
  }
  function sumDecimals(values) {
    let total = 0n;
    for (const value of values) {
      const parsed = scaled(value);
      if (parsed === null) return null;
      total += parsed;
    }
    return trimDecimal(total);
  }
  // Zero is a real figure; only the absence of a value is missing.
  const present = value => typeof value === 'string' && DECIMAL.test(value.trim());
  const money = value => present(value) ? `¥${value.trim()}` : '—';
  const times = value => present(value) ? `${value.trim()}×` : '—';

  function editor(container, api, onSaved) {
    const state = {
      phase: 'collapsed', // collapsed | loading | ready | error
      groups: [], items: [], allocations: [], etag: '',
      groupId: null, draft: null, dirty: false, saving: false, error: '', loadError: '',
    };
    const root = el('div', { class: 'helper-gc' });
    container.append(root);

    const allocationFor = groupId => state.allocations.find(entry => Number(entry?.group_id) === Number(groupId)) || null;
    const itemIds = () => new Set(state.items.map(item => String(item.cost_id)));
    const groupIds = () => new Set(state.groups.map(group => Number(group.id)));
    // Shares of one cost item across every group except the one being edited: the reference the
    // administrator compares against, and the budget the input is validated within.
    function sharesElsewhere(costId, exceptGroupId) {
      const parts = [];
      for (const entry of state.allocations) {
        if (Number(entry?.group_id) === Number(exceptGroupId)) continue;
        for (const share of Array.isArray(entry?.shares) ? entry.shares : []) {
          if (!share.invalid && String(share?.cost_id) === String(costId) && present(String(share?.percent ?? ''))) parts.push(String(share.percent));
        }
      }
      return parts.length ? sumDecimals(parts) : '0';
    }
    function describeAllocation(entry) {
      if (!entry) return '未分摊';
      const parts = [];
      if (present(String(entry.fixed_cny ?? ''))) parts.push(`固定 ${money(String(entry.fixed_cny))}/月`);
      const shares = (Array.isArray(entry.shares) ? entry.shares : []).map(share => {
        const item = state.items.find(candidate => String(candidate.cost_id) === String(share?.cost_id));
        const name = item ? item.name : `失效成本项 ${text(share?.cost_id)}`;
        return `${name} ${text(share?.percent)}%`;
      });
      return [...parts, ...shares].join(' + ') || '未分摊';
    }

    function freshDraft(groupId) {
      const entry = allocationFor(groupId);
      const shares = new Map();
      for (const share of entry && Array.isArray(entry.shares) ? entry.shares : []) {
        if (share?.cost_id != null) shares.set(String(share.cost_id), { percent: text(share.percent) || '100', invalid: Boolean(share.invalid) || !itemIds().has(String(share.cost_id)) });
      }
      return { fixed: present(String(entry?.fixed_cny ?? '')) ? String(entry.fixed_cny).trim() : '', shares };
    }
    function serialized(draft) {
      return {
        fixed_cny: draft.fixed.trim() === '' ? null : draft.fixed.trim(),
        shares: [...draft.shares].map(([cost_id, share]) => ({ cost_id, percent: share.percent.trim() })),
      };
    }

    function validate() {
      if (!state.draft) return { ok: false, message: '' };
      const draft = state.draft;
      if (draft.fixed.trim() && serialized(draft).shares.length) {
        return { ok: false, message: '固定月费和关联成本项只能选一种，请清空金额或取消关联。' };
      }
      if (draft.fixed.trim() !== '') {
        if (!MONEY.test(draft.fixed.trim()) || scaled(draft.fixed.trim()) <= 0n) return { ok: false, message: '固定月费需为大于 0 的人民币金额，最多两位小数' };
      }
      for (const [costId, share] of draft.shares) {
        if (share.invalid) return { ok: false, message: '请先解除失效关联，再选择有效月费成本项。' };
        const value = share.percent.trim();
        const parsed = MONEY.test(value) ? scaled(value) : null;
        if (parsed === null || parsed <= 0n || parsed > 100n * SCALE) return { ok: false, message: '占比需大于 0 且不超过 100%，最多两位小数' };
        const elsewhere = scaled(sharesElsewhere(costId, state.groupId) || '0') ?? 0n;
        const budget = 100n * SCALE - elsewhere;
        if (parsed > budget) return { ok: false, message: `该成本项其他分组已分配 ${trimDecimal(elsewhere)}%，本组最多 ${trimDecimal(budget)}%` };
      }
      return { ok: true, message: '' };
    }

    async function save(groupId, payload) {
      if (state.saving) return;
      if (!state.etag) { state.error = '缺少配置版本号，请重新读取后再保存。'; paint(); return; }
      state.saving = true;
      state.error = '';
      paint(); // disables every control while the write is in flight
      let result = null, failure = null;
      try {
        result = await api('/group-costs', 'PUT', { group_id: groupId, ...payload }, { etag: true, headers: { 'If-Match': state.etag } });
      } catch (error) {
        failure = error;
      }
      state.saving = false;
      if (failure) {
        state.error = failure?.status === 412
          ? `${failure.message || '分组成本配置已被其他管理员修改'}；请点「重新读取」核对后再保存，当前填写内容已保留。`
          : `保存失败：${failure?.message || failure}`;
        paint();
        return;
      }
      applySnapshot(result);
      // A write answer without a version header cannot arm the next write: read it back once.
      if (!state.etag) await refreshEtag();
      // A save of the group on screen replaces its draft with the server's truth; a write for
      // another group (unlinking a decommissioned one) must not discard unsaved edits here.
      if (Number(groupId) === Number(state.groupId)) {
        state.dirty = false;
        state.draft = state.groupId != null ? freshDraft(state.groupId) : null;
      }
      paint();
      if (typeof onSaved === 'function') onSaved();
    }
    function applySnapshot(result) {
      const data = result?.data && typeof result.data === 'object' ? result.data : result;
      if (data && typeof data === 'object') {
        if (Array.isArray(data.groups)) state.groups = data.groups;
        if (Array.isArray(data.items)) state.items = data.items;
        if (Array.isArray(data.allocations)) state.allocations = data.allocations;
      }
      // A write answer without a version header cannot arm the next write: read it back once.
      if (result && typeof result === 'object' && 'etag' in result) state.etag = result.etag || '';
    }
    async function refreshEtag() {
      try {
        const result = await api('/group-costs', 'GET', undefined, { etag: true });
        applySnapshot(result);
      } catch (_) { /* The next save states the missing version instead of guessing. */ }
    }

    async function open() {
      if (state.phase === 'loading' || state.saving) return;
      state.phase = 'loading';
      state.error = state.loadError = '';
      paint();
      try {
        const result = await api('/group-costs', 'GET', undefined, { etag: true });
        if (!['groups', 'items', 'allocations'].every(key => Array.isArray(result?.data?.[key]))) throw new Error('配置响应不完整');
        applySnapshot(result);
        if (!groupIds().has(state.groupId)) state.groupId = state.groups.length ? Number(state.groups[0].id) : null;
        state.draft = state.groupId != null ? freshDraft(state.groupId) : null;
        state.dirty = false;
        state.phase = 'ready';
      } catch (failure) {
        state.phase = 'error';
        state.loadError = failure?.message || String(failure);
      }
      paint();
    }

    function switchGroup(value) {
      const next = Number(value);
      if (next === state.groupId) return;
      if (state.dirty && !window.confirm('当前分组有未保存的修改，切换分组将丢弃这些修改。确认切换？')) {
        paint();
        return;
      }
      state.groupId = next;
      state.draft = freshDraft(next);
      state.dirty = false;
      state.error = '';
      paint();
    }

    function shareRow(item) {
      const id = String(item.cost_id);
      const share = state.draft.shares.get(id) || { percent: '100', invalid: false };
      const elsewhere = sharesElsewhere(id, state.groupId);
      const elsewhereScaled = scaled(elsewhere || '0');
      const budget = elsewhereScaled !== null ? trimDecimal(100n * SCALE - elsewhereScaled) : null;
      const percent = el('input', {
        class: 'gc-percent input', type: 'text', inputmode: 'decimal', 'aria-label': `${item.name} 在本组的占比（%）`,
        value: share.percent,
      });
      const box = el('input', { type: 'checkbox', class: 'gc-check', checked: state.draft.shares.has(id), disabled: state.saving });
      const hint = el('small', { class: 'gc-share-hint' });
      const updateHint = () => {
        const elsewhereNow = sharesElsewhere(id, state.groupId);
        hint.textContent = elsewhereNow && elsewhereNow !== '0' ? `其他分组已分配 ${elsewhereNow}%` : '';
      };
      box.addEventListener('change', () => {
        if (box.checked) {
          state.draft.shares.set(id, { percent: percent.value.trim() || '100', invalid: false });
          percent.disabled = false;
        } else {
          state.draft.shares.delete(id);
          percent.disabled = true;
        }
        state.dirty = true;
        updateHint();
        refreshFoot();
      });
      percent.addEventListener('input', () => {
        if (box.checked && state.draft.shares.has(id)) state.draft.shares.get(id).percent = percent.value;
        state.dirty = true;
        refreshFoot();
      });
      percent.disabled = !(state.draft.shares.has(id)) || state.saving;
      updateHint();
      return el('li', { class: 'gc-share' },
        el('label', { class: 'gc-share-main' }, box,
          el('span', { class: 'gc-share-name' }, text(item.name)),
          el('span', { class: 'gc-share-amount' }, `${money(text(item.cny_amount))}/月`)),
        el('span', { class: 'gc-share-input' }, percent, el('span', { 'aria-hidden': 'true' }, '%')),
        hint,
        budget !== null && elsewhere !== '0' ? el('small', { class: 'gc-share-budget' }, `本组最多 ${budget}%`) : null);
    }
    function invalidRow(costId, share) {
      const unlink = el('button', { type: 'button', class: 'button small gc-unlink', disabled: state.saving, onclick: () => { state.draft.shares.delete(costId); state.dirty = true; paint(); } }, '解除');
      return el('li', { class: 'gc-share gc-invalid' },
        el('span', { class: 'gc-share-main gc-invalid-main' },
          el('span', { class: 'pill amber' }, '需重新关联'),
          el('span', { class: 'gc-share-name' }, `失效成本项 ${costId}`)),
        el('span', { class: 'gc-share-input' }, `${share.percent}%`),
        el('small', { class: 'gc-share-hint' }, '成本项已删除或不再是月费。请解除后重新选择并保存。'),
        unlink);
    }

    // The foot revalidates in place on every keystroke; nothing re-renders, so focus never moves.
    let footNodes = null;
    function refreshFoot() {
      if (!footNodes) return;
      const { saveButton, feedback, status } = footNodes;
      // A write error must surface even when no group is selectable (no draft exists then).
      if (state.error) { feedback.textContent = state.error; feedback.className = 'gc-feedback gc-error'; return; }
      if (!state.draft) return;
      const verdict = validate();
      const empty = serialized(state.draft).fixed_cny === null && !serialized(state.draft).shares.length;
      saveButton.disabled = state.saving || !verdict.ok || !state.etag;
      if (!state.etag) { feedback.textContent = '缺少配置版本号，无法保存；请重新读取。'; feedback.className = 'gc-feedback gc-error'; }
      else if (!verdict.ok && state.dirty) { feedback.textContent = verdict.message; feedback.className = 'gc-feedback gc-error'; }
      else {
        feedback.textContent = empty ? '保存后该分组不参与成本分摊。' : '';
        feedback.className = 'gc-feedback';
      }
      status.textContent = allocationFor(state.groupId) ? `已保存：${describeAllocation(allocationFor(state.groupId))}` : '该分组尚未分摊成本';
    }

    function paint() {
      footNodes = null;
      if (state.phase === 'collapsed') {
        root.replaceChildren(
          el('button', { type: 'button', class: 'button small gc-open', onclick: open }, '编辑分组成本'),
          el('p', { class: 'caption gc-caption' }, '按分组登记固定月费或关联月费成本项，用于估算保本倍率；只影响统计展示，不改变计费、不产生流水。'));
        return;
      }
      if (state.phase === 'loading') {
        root.replaceChildren(el('div', { class: 'loading gc-loading' }, el('span', { class: 'spinner' }), '正在读取分组成本配置…'));
        return;
      }
      if (state.phase === 'error') {
        root.replaceChildren(
          el('div', { class: 'notice error' }, el('span', {}, `分组成本配置读取失败：${state.loadError}`)),
          el('div', { class: 'button-group' },
            el('button', { type: 'button', class: 'button small', onclick: () => { state.phase = 'collapsed'; paint(); open(); } }, '重试'),
            el('button', { type: 'button', class: 'button ghost small', onclick: () => { state.phase = 'collapsed'; paint(); } }, '收起')));
        return;
      }

      // Ready: the group picker first, then the fixed fee, the share checklist, the cross-group
      // reference (excluding the edited group) and the save row.
      const picker = el('select', { class: 'input gc-group', 'aria-label': '选择分组', disabled: state.saving },
        state.groups.map(group => el('option', { value: String(group.id) }, text(group.name) || `分组 #${group.id}`)));
      picker.value = String(state.groupId ?? '');
      picker.addEventListener('change', () => switchGroup(picker.value));

      const fixed = el('input', { class: 'input gc-fixed', type: 'text', inputmode: 'decimal', placeholder: '留空表示无固定月费', disabled: state.saving, value: state.draft?.fixed ?? '', 'aria-label': '固定人民币月费' });
      fixed.addEventListener('input', () => { if (!state.draft) return; state.draft.fixed = fixed.value; state.dirty = true; refreshFoot(); });

      // Without a selectable group there is no draft at all; the editing inputs never exist then,
      // only the explanation and the stale-allocation reference below.
      const invalidShares = state.draft ? [...state.draft.shares.entries()].filter(([, share]) => share.invalid) : [];
      const checklist = !state.draft ? null
        : state.items.length
          ? el('ul', { class: 'gc-shares' }, state.items.filter(item => !state.draft.shares.get(item.cost_id)?.invalid).map(shareRow), invalidShares.map(([costId, share]) => invalidRow(costId, share)))
          : invalidShares.length
            ? el('ul', { class: 'gc-shares' }, invalidShares.map(([costId, share]) => invalidRow(costId, share)))
            : null;

      const referenceEntries = state.allocations.filter(entry => Number(entry?.group_id) !== Number(state.groupId));
      const reference = referenceEntries.length ? el('ul', { class: 'gc-ref-list' }, referenceEntries.map(entry => {
        const known = groupIds().has(Number(entry.group_id));
        const name = known ? (state.groups.find(group => Number(group.id) === Number(entry.group_id))?.name || `分组 #${entry.group_id}`) : `已下线分组 #${entry.group_id}`;
        const unlink = el('button', {
          type: 'button', class: 'button small gc-unlink', disabled: state.saving || !state.etag,
          onclick: async () => {
            if (!window.confirm(`确认解除「${name}」的全部分摊？该操作立即保存。`)) return;
            await save(Number(entry.group_id), { fixed_cny: null, shares: [] });
          },
        }, '解除');
        return el('li', { class: known ? 'gc-ref-item' : 'gc-ref-item gc-ref-stale' },
          el('span', { class: 'gc-ref-name' }, text(name)),
          el('span', { class: 'gc-ref-desc' }, describeAllocation(entry)),
          known ? null : unlink);
      })) : el('p', { class: 'caption gc-caption' }, '其他分组暂无分摊。');

      const saveButton = el('button', { type: 'button', class: 'button primary small', disabled: state.saving, onclick: () => {
        state.error = '';
        const verdict = validate();
        if (!verdict.ok) { refreshFoot(); return; }
        save(state.groupId, serialized(state.draft));
      } }, state.saving ? '正在保存…' : '保存');
      const reloadButton = el('button', { type: 'button', class: 'button ghost small', disabled: state.saving, onclick: async () => {
        if (state.dirty && !window.confirm('重新读取将丢弃未保存的修改。确认重新读取？')) return;
        await open();
      } }, '重新读取');
      const feedback = el('p', { class: 'gc-feedback', role: 'status' });
      const status = el('p', { class: 'caption gc-caption gc-status' });
      footNodes = { saveButton, feedback, status };

      const body = state.groups.length ? [
        el('div', { class: 'gc-row' },
          el('label', { class: 'field gc-field-group' }, el('span', {}, '分组'), picker),
          status),
        el('label', { class: 'field gc-field-fixed' }, el('span', {}, '固定人民币月费（元/月）'), fixed,
          el('small', {}, '固定金额和下方的月费成本项二选一；两项都留空可解除分摊。')),
        el('div', { class: 'field' }, el('span', {}, '关联月费成本项'),
          checklist || el('p', { class: 'caption gc-caption' }, '暂无可关联的月费成本项。'),
          state.items.length ? el('small', { class: 'gc-share-note' }, '勾选后填写本组承担占比，默认 100%；同一成本项各组占比合计不得超过 100%。') : null),
        el('details', { class: 'gc-ref' },
          el('summary', {}, '其他分组分摊参考'),
          reference),
      ] : [
        el('p', { class: 'caption gc-caption' }, '暂无可用于价格统计的公开按量分组。'),
        referenceEntries.length ? el('div', { class: 'field' }, el('span', {}, '仍有历史分摊记录'), reference) : null,
      ];

      root.replaceChildren(
        el('div', { class: 'gc-editor' },
          ...body,
          el('div', { class: 'gc-actions' },
            state.groups.length ? saveButton : null,
            reloadButton,
            el('button', { type: 'button', class: 'button ghost small', disabled: state.saving, onclick: () => { if (!state.dirty || window.confirm('收起将丢弃未保存的修改。确认收起？')) { state.phase = 'collapsed'; state.dirty = false; paint(); } } }, '收起')),
          feedback));
      refreshFoot();
    }

    paint();
    return { reload: () => { if (state.phase === 'ready' || state.phase === 'error') { state.phase = 'collapsed'; paint(); } }, root };
  }

  /* Read-only break-even panel shared by the console metrics and the administrator portal. Renders
   * exactly what the server computed — zero is a figure, null is missing — plus the derivation in a
   * collapsed details block. Ordinary users never receive this payload, so the panel never asks for it. */
  function summary(data) {
    const value = data && typeof data === 'object' ? data : {};
    const reason = typeof value.reason === 'string' ? value.reason.trim() : '';
    const figures = [
      ['保本有效倍率', times(value.break_even_multiplier)],
      ['同期实际有效倍率', times(value.effective_multiplier)],
      ['分组月费', present(value.monthly_cny) ? `${money(value.monthly_cny)}/月` : '—'],
      ['近 30 天标准用量', present(value.standard_credits) ? `${value.standard_credits.trim()} 额度` : '—'],
    ];
    const grid = el('dl', { class: 'gc-sum-grid' }, figures.map(([label, figure]) => el('div', { class: 'gc-sum-item' }, el('dt', {}, label), el('dd', { class: figure === '—' ? 'gc-sum-missing' : '' }, figure))));
    const monthly = present(value.monthly_cny) ? money(value.monthly_cny) : '分组月费';
    const credits = present(value.standard_credits) ? `${value.standard_credits.trim()} 额度` : '近 30 天该组标准用量';
    const derivation = el('details', { class: 'gc-sum-detail' },
      el('summary', {}, '计算过程'),
      el('p', {}, `保本有效倍率 = 分组月费（${monthly}/月）× 每元额度 ÷ 近 30 天该组标准用量（${credits}）。`),
      el('p', {}, '同期实际有效倍率 = 同期实际扣费合计 ÷ 同期标准用量合计。标准用量是倍率前的计费额度，包含未收录参考价的模型。'),
      el('p', {}, '月费按整月假设一次性对比近 30 天用量，不按模型重复计入；这是估算，不是实收，不代表利润，也不会修改任何费率。'));
    return el('div', { class: 'helper-gc-summary' },
      grid,
      reason ? el('p', { class: 'caption gc-caption gc-sum-reason' }, reason) : null,
      el('p', { class: 'caption gc-caption' }, '近 30 天估算 · 非实收 · 不代表利润'),
      derivation);
  }

  window.helperGroupCosts = { editor, summary };
})();
