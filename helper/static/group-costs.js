/* 分组成本分摊与回本倍率. Self-contained component: the host passes its own authenticated `api`
 * (which prepends the admin prefix and answers {data, etag} when asked) and owns every request —
 * the shared portal summary renders only the estimate it receives. Mounting the admin editor
 * reads GET /group-costs once; changing groups only switches the local draft.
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

  // Each cent × a two-decimal percent is exact in millionths. Sum in twelfths
  // of a millionth so ¥1,000 / 12 retains its full precision during allocation.
  function monthlyText(twelfths, groups = 1n) {
    // Match money_text's eight-place half-even rounding, once after combining shares.
    const n = twelfths * 100n, d = 12n * groups;
    const whole = n / d, twice = (n % d) * 2n;
    const digits = (whole + (twice > d || (twice === d && whole % 2n) ? 1n : 0n)).toString().padStart(9, '0');
    return `${digits.slice(0, -8)}.${digits.slice(-8).replace(/0+$/, '').padEnd(2, '0')}`;
  }

  const knownCount = overhead => Number.isSafeInteger(overhead.group_count) && overhead.group_count > 0;
  function baseLabel(source) {
    return source === 'paid' ? '本组订阅小计' : source === 'template' ? '本组订阅预算' : source === 'fixed' ? '固定月费' : '基础月费';
  }
  function overheadBreakdown(overhead, source, base, monthly, editing = false) {
    const row = (label, value, cls = '') => el('div', { class: `gc-expense-row ${cls}` }, el('span', {}, label), el('span', {}, value));
    const label = baseLabel(source);
    const count = Number.isSafeInteger(overhead.group_count) ? `${overhead.group_count} 个` : '数量待确认';
    const split = knownCount(overhead) && present(overhead.share_cny)
      ? `${money(overhead.total_cny)} ÷ ${overhead.group_count} ≈ ${money(overhead.share_cny)}` : '—';
    return el('section', { class: 'gc-overhead' },
      el('strong', {}, '运维费用分摊'),
      el('small', {}, '近 30 天已付支出按记账原价平摊，不计折扣和未核实的定期流水。'),
      overhead.categories.map(item => row(`${item.name} · ${item.entries} 笔`, money(item.amount_cny))),
      row('运维费合计', money(overhead.total_cny)),
      row(`本组运维份额（全站公开按量分组：${count}）`, split, 'gc-expense-share'),
      row(label, money(base)),
      row(editing ? '本组总月费预览' : '本组总月费', present(monthly)
        ? `${money(base)} + ${money(overhead.share_cny)} ≈ ${money(monthly)}` : '—', 'gc-expense-total'),
      overhead.group_count === 0 ? el('small', {}, '暂无可分摊的公开按量分组。')
        : !present(base) ? el('small', {}, '基础月费未确定，不能只用运维份额估算回本倍率。') : null);
  }

  function editor(container, api, onSaved, selected = null) {
    const state = {
      phase: 'idle', // idle | loading | ready | error
      groups: [], items: [], subscriptions: [], overhead: null, period: '', annualPeriod: '', allocations: [], etag: '',
      groupId: selected ? Number(selected) : null, draft: null, dirty: false, saving: false, error: '',
    };
    const root = el('div', { class: 'helper-gc' });
    container.append(root);

    const allocationFor = groupId => state.allocations.find(entry => Number(entry?.group_id) === Number(groupId)) || null;
    const itemIds = () => new Set(state.items.map(item => String(item.cost_id)));
    const groupIds = () => new Set(state.groups.map(group => Number(group.id)));
    // Shares of one cost item across every group except the one being edited: the reference the
    // administrator compares against, and the budget the input is validated within.
    const platformById = id => state.subscriptions.find(row => row.platform === id);
    function sharesElsewhere(id, paid = false) {
      const parts = [];
      for (const entry of state.allocations) {
        if (Number(entry.group_id) === state.groupId) continue;
        for (const share of (paid ? entry.platforms : entry.shares) || []) {
          if (!share.invalid && (paid ? share.platform : share.cost_id) === id) parts.push(String(share.percent));
        }
      }
      return sumDecimals(parts) || '0';
    }
    function describeAllocation(entry) {
      if (!entry) return '未分摊';
      const parts = [];
      if (present(String(entry.fixed_cny ?? ''))) parts.push(`固定 ${money(String(entry.fixed_cny))}/月`);
      for (const part of entry.platforms || []) parts.push(`${platformById(part.platform)?.name || '未知平台'} ${part.annual ? '年付折月' : '月付原价'} ${part.percent}%`);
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
      const fixed = text(entry?.fixed_cny);
      const platforms = new Map((entry?.platforms || []).map(p => [p.platform, {
        percent: text(p.percent), annual: platformById(p.platform)?.annual === true,
      }]));
      return { fixed, shares, platforms, source: fixed ? 'fixed' : shares.size ? 'template' : 'paid' };
    }
    function serialized(draft) {
      if (draft.source === 'clear') return { fixed_cny: null, shares: [], platforms: [] };
      return {
        fixed_cny: draft.source === 'fixed' ? draft.fixed.trim() || null : null,
        shares: draft.source === 'template' ? [...draft.shares].map(([cost_id, s]) => ({ cost_id, percent: s.percent.trim() })) : [],
        platforms: draft.source === 'paid' ? [...draft.platforms].map(([platform, s]) => ({
          platform, percent: s.percent.trim(), ...(s.annual !== (platformById(platform)?.annual === true) ? { annual: s.annual } : {}),
        })) : [],
      };
    }

    function validate() {
      if (!state.draft) return { ok: false, message: '' };
      const draft = state.draft, paid = draft.source === 'paid';
      if (draft.source === 'clear') return { ok: true };
      if (draft.source === 'fixed') {
        const amount = MONEY.test(draft.fixed.trim()) ? scaled(draft.fixed) : null;
        if (!amount || amount > 1000000000n * SCALE) return { ok: false, message: '固定月费需大于 0 且不超过 10 亿元，最多两位小数' };
      } else {
        const selected = paid ? draft.platforms : draft.shares;
        if (!selected.size) {
          if (!(paid ? state.subscriptions : state.items).length) {
            return { ok: false, message: `暂无可选的${paid ? '订阅平台' : '月费预算'}，请改用其他成本来源。` };
          }
          return { ok: false, message: paid ? '请选择要分摊的订阅平台。' : '请选择月费预算。' };
        }
        for (const [id, share] of selected) {
          if (share.invalid) return { ok: false, message: '请先解除失效关联，再选择有效订阅月费。' };
          const value = share.percent.trim();
          const parsed = MONEY.test(value) ? scaled(value) : null;
          if (!parsed || parsed > 100n * SCALE) return { ok: false, message: '占比需大于 0 且不超过 100%，最多两位小数' };
          const elsewhere = scaled(sharesElsewhere(id, paid)), budget = 100n * SCALE - elsewhere;
          if (parsed > budget) return { ok: false, message: `该${paid ? '平台' : '成本项'}其他分组已分配 ${trimDecimal(elsewhere)}%，本组最多 ${trimDecimal(budget)}%` };
        }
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
      if (failure) {
        state.saving = false;
        if (failure.status === 412) {
          state.error = `${failure.message || '分组成本配置已被其他管理员修改'}。请点「重新读取配置与流水」核对后再保存，当前填写内容已保留。`;
        } else if (failure.status === 403) {
          state.error = `无法保存，请核对管理权限和分组状态。${failure.message || ''}`;
        } else {
          state.error = `保存失败：${failure.message || failure}`;
        }
        paint();
        return;
      }
      applySnapshot(result);
      // Keep the draft locked until a missing write version has been read back once.
      if (!state.etag) await refreshEtag();
      state.saving = false;
      // A save of the group on screen replaces its draft with the server's truth; a write for
      // another group (unlinking a decommissioned one) must not discard unsaved edits here.
      if (Number(groupId) === Number(state.groupId)) {
        state.dirty = false;
        state.draft = state.groupId != null ? freshDraft(state.groupId) : null;
      }
      paint();
      onSaved?.(state.groupId);
    }
    function applySnapshot(result) {
      const data = result?.data && typeof result.data === 'object' ? result.data : result;
      if (data && typeof data === 'object') {
        if (Array.isArray(data.groups)) state.groups = data.groups;
        if (Array.isArray(data.items)) state.items = data.items;
        if (Array.isArray(data.subscriptions)) state.subscriptions = data.subscriptions;
        state.overhead = data.overhead || null;
        state.period = `${data.start_date} 至 ${data.end_date}`;
        state.annualPeriod = data.annual_start_date ? `${data.annual_start_date} 至 ${data.end_date}` : '';
        if (Array.isArray(data.allocations)) state.allocations = data.allocations;
      }
      // Never reuse a previous snapshot's version when the response lacks an ETag.
      state.etag = result?.etag || '';
    }
    async function refreshEtag() {
      try {
        const result = await api('/group-costs', 'GET', undefined, { etag: true });
        applySnapshot(result);
      } catch (_) { /* The next save states the missing version instead of guessing. */ }
    }

    async function reload() {
      if (state.phase === 'loading' || state.saving) return false;
      if (state.dirty && !window.confirm('重新读取将丢弃未保存的修改。确认重新读取？')) return false;
      state.phase = 'loading';
      state.dirty = false;
      state.error = '';
      paint();
      try {
        const result = await api('/group-costs', 'GET', undefined, { etag: true });
        if (!['groups', 'items', 'allocations', 'subscriptions'].every(key => Array.isArray(result?.data?.[key]))
            || !result.data.start_date || !result.data.end_date) throw new Error('配置响应不完整');
        applySnapshot(result);
        if (!groupIds().has(state.groupId)) state.groupId = state.groups.length ? Number(state.groups[0].id) : null;
        state.draft = state.groupId != null ? freshDraft(state.groupId) : null;
        state.phase = 'ready';
      } catch (failure) {
        state.phase = 'error';
        state.error = failure?.status === 403
          ? `无权读取分组成本配置，请核对管理权限。${failure.message || ''}`
          : `分组成本配置读取失败：${failure?.message || failure}`;
      }
      paint();
      return state.phase === 'ready';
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

    function changed() {
      state.dirty = true;
      state.error = '';
      refreshFoot();
    }
    function shareRow(item, paid = false) {
      const id = paid ? item.platform : item.cost_id;
      const selected = paid ? state.draft.platforms : state.draft.shares;
      const elsewhere = sharesElsewhere(id, paid);
      const budget = trimDecimal(100n * SCALE - scaled(elsewhere));
      const fullyAllocated = paid && budget === '0' && !selected.has(id);
      const locked = state.saving || fullyAllocated;
      const percent = el('input', {
        class: 'gc-percent input', type: 'text', inputmode: 'decimal', 'aria-label': `${item.name} 在本组的占比（%）`,
        value: selected.get(id)?.percent ?? (paid ? budget : '100'), disabled: !selected.has(id) || locked,
        oninput: () => { selected.get(id).percent = percent.value; changed(); },
      });
      const amount = el('span', { class: 'gc-share-amount' });
      const box = el('input', { type: 'checkbox', class: 'gc-check', checked: selected.has(id), disabled: locked,
        onchange: updateSelection });
      // An annual receipt may be the only one on file. Let the user start with
      // the cycle switch, even when the 30-day amount and the share are empty.
      const directCycle = item.annual_entries > 0 || item.annual === true;
      const annual = paid && state.annualPeriod ? el('input', {
        type: 'checkbox', role: 'switch', 'aria-label': `${item.name} 年付`,
        checked: selected.get(id)?.annual ?? (item.annual === true), disabled: locked || (!box.checked && !directCycle),
        onchange: () => {
          box.checked = true;
          updateSelection();
        },
      }) : null;
      function showAmount() {
        if (!paid) return `${money(text(item.cny_amount))}/月`;
        if (annual?.checked && !box.checked && !fullyAllocated) {
          return item.annual ? '平台已设年付，勾选后参与本组分摊' : '已选年付，勾选后参与本组分摊';
        }
        return receiptLabel(item, annual?.checked, fullyAllocated);
      }
      function updateSelection() {
        if (box.checked) selected.set(id, { percent: percent.value, annual: annual?.checked === true });
        else selected.delete(id);
        percent.disabled = !box.checked || locked;
        if (annual) annual.disabled = locked || (!box.checked && !directCycle);
        amount.textContent = showAmount();
        changed();
      }
      amount.textContent = showAmount();
      return el('li', { class: 'gc-share' },
        el('label', { class: 'gc-share-main' }, box,
          el('span', { class: 'gc-share-name' }, text(item.name)), amount),
        el('span', { class: 'gc-share-input' }, percent, el('span', { 'aria-hidden': 'true' }, '%')),
        annual ? el('label', { class: 'helper-switch' }, annual,
          el('span', { class: 'switch', 'aria-hidden': 'true' }, el('span', { class: 'switch-thumb' })), '年付') : null,
        elsewhere !== '0' ? el('small', { class: 'gc-share-hint' }, `其他分组已分配 ${elsewhere}%`) : null,
        elsewhere !== '0' ? el('small', { class: 'gc-share-budget' }, fullyAllocated ? '请先调低其他分组的占比' : `本组最多 ${budget}%`) : null);
    }
    function receiptLabel(row, annual, fullyAllocated) {
      if (annual) {
        const value = scaled(row.annual_paid_cny);
        return value === null ? '暂无有效年付' : `${money(row.annual_paid_cny)} · ${row.annual_entries} 笔 ÷ 12 ≈ ¥${monthlyText(value)}/月`;
      }
      if (row.entries) return `${money(row.paid_cny)} · ${row.entries} 笔`;
      if (state.annualPeriod && row.annual_entries > 0) {
        const yearly = `近一年 ${row.annual_entries} 笔，原价合计 ${money(row.annual_paid_cny)}`;
        return fullyAllocated ? yearly : `近 30 天无付款，${yearly}，可直接开启年付`;
      }
      return '暂无付款记录';
    }
    function paymentFields() {
      // Don't hide a still-active annual payment just because it left the 30-day window.
      const visible = [], others = [];
      for (const row of state.subscriptions) {
        const show = row.entries || row.annual_entries || row.annual || state.draft.platforms.has(row.platform);
        (show ? visible : others).push(row);
      }
      return el('div', { class: 'field' },
        el('span', {}, '按平台分摊订阅原价'),
        el('small', {}, '只看已登记的付款记录。人民币直接用原币金额，美元按记账时的汇率换算，不用折扣后金额。'),
        el('small', {}, `月付：统计近 30 天（${state.period}）的付款。`),
        state.annualPeriod ? el('small', {}, `年付：付款日起一年内有效（${state.annualPeriod}），先除以 12 再分摊。同一平台的所有分组共用此开关。`) : null,
        visible.length ? el('ul', { class: 'gc-shares' }, visible.map(row => shareRow(row, true))) : null,
        others.length ? el('details', { class: 'gc-other', open: !visible.length },
          el('summary', {}, '添加暂无付款记录的平台'),
          el('ul', { class: 'gc-shares' }, others.map(row => shareRow(row, true)))) : null,
        el('small', { class: 'gc-share-note' }, '订阅小计不含未核实的定期流水和另行分摊的运维费。同一平台各组占比合计最多 100%。'));
    }
    function preview(draft) {
      if (draft.source === 'clear') return { message: state.overhead
        ? '保存后将解除基础月费配置，运维份额仍按全站公开按量分组平摊。' : '保存后本组将不再分摊月费。' };
      const missing = [], paid = draft.source === 'paid';
      let total = 0n;
      if (draft.source === 'fixed') total = scaled(draft.fixed) * 12n;
      else {
        for (const [id, share] of paid ? draft.platforms : draft.shares) {
          if (share.invalid) return {};
          const row = paid ? platformById(id) : state.items.find(item => item.cost_id === id);
          const amount = scaled(paid ? (share.annual ? row?.annual_paid_cny : row?.paid_cny) : row?.cny_amount);
          if (amount === null) missing.push(row?.name || '未知平台');
          else total += amount * scaled(share.percent) * (share.annual ? 1n : 12n) / (100n * SCALE);
        }
      }
      if (missing.length) return { message: `${missing.join('、')} 暂无付款记录。可先保存，有流水后再计算。` };
      const base = monthlyText(total), overhead = state.overhead;
      if (!overhead) return { message: paid ? `本组折合月费：¥${base}` : '' };
      const expenses = scaled(overhead.total_cny);
      if (!knownCount(overhead) || !present(overhead.share_cny) || expenses === null) return { base };
      const groups = BigInt(overhead.group_count);
      return { base, monthly: monthlyText(total * groups + expenses * 12n, groups) };
    }
    function invalidRow(costId, share) {
      const unlink = el('button', { type: 'button', class: 'button small gc-unlink', disabled: state.saving, onclick: () => { state.draft.shares.delete(costId); state.dirty = true; paint(); } }, '解除');
      return el('li', { class: 'gc-share gc-invalid' },
        el('span', { class: 'gc-share-main gc-invalid-main' },
          el('span', { class: 'pill amber' }, '需重新关联'),
          el('span', { class: 'gc-share-name' }, `失效成本项 ${costId}`)),
        el('span', { class: 'gc-share-input' }, `${share.percent}%`),
        el('small', { class: 'gc-share-hint' }, '成本项已删除或不再是官方订阅月费。请重新选择，或在成本来源中解除本组配置。'),
        unlink);
    }

    // The foot revalidates in place on every keystroke; nothing re-renders, so focus never moves.
    let footNodes = null;
    function refreshFoot() {
      if (!footNodes) return;
      const { saveButton, feedback, expenses } = footNodes;
      const verdict = validate();
      const estimate = verdict.ok ? preview(state.draft) : {};
      expenses?.replaceChildren(overheadBreakdown(state.overhead, state.draft.source, estimate.base, estimate.monthly, true));
      saveButton.disabled = state.saving || !verdict.ok || !state.etag;
      // A write error must surface even when no group is selectable (no draft exists then).
      if (state.error) { feedback.textContent = state.error; feedback.className = 'gc-feedback gc-error'; return; }
      if (!state.etag) { feedback.textContent = '缺少配置版本号，无法保存；请重新读取。'; feedback.className = 'gc-feedback gc-error'; }
      else if (!verdict.ok) { feedback.textContent = verdict.message; feedback.className = state.dirty ? 'gc-feedback gc-error' : 'gc-feedback'; }
      else {
        feedback.textContent = estimate.message || '';
        feedback.className = 'gc-feedback';
      }
    }

    function paint() {
      footNodes = null;
      if (state.phase === 'loading') {
        root.replaceChildren(el('div', { class: 'loading gc-loading', role: 'status' }, el('span', { class: 'spinner' }), '正在读取分组成本配置…'));
        return;
      }
      if (state.phase === 'error') {
        root.replaceChildren(
          el('div', { class: 'notice error', role: 'alert' }, el('span', {}, state.error)),
          el('div', { class: 'gc-actions' }, el('button', { type: 'button', class: 'button small', onclick: reload }, '重试')));
        return;
      }

      // The three sources are mutually exclusive. Keep the inactive drafts until save.
      const picker = el('select', { class: 'input gc-group', 'aria-label': '选择分组', disabled: state.saving },
        state.groups.map(group => el('option', { value: String(group.id) }, text(group.name) || `分组 #${group.id}`)));
      picker.value = String(state.groupId ?? '');
      picker.addEventListener('change', () => switchGroup(picker.value));

      const draft = state.draft;
      const source = el('select', { class: 'input', 'aria-label': '成本来源', disabled: state.saving,
        onchange: () => { draft.source = source.value; state.dirty = true; state.error = ''; paint(); } },
        [['paid', '官方订阅原价（按流水）'], ['fixed', '固定人民币月费'], ['template', '官方订阅月费预算'],
          ...(allocationFor(state.groupId) ? [['clear', '解除本组配置']] : [])].map(([value, label]) => el('option', { value }, label)));
      source.value = draft?.source || 'paid';
      function sourceFields() {
        if (draft.source === 'paid') return paymentFields();
        if (draft.source === 'fixed') return el('label', { class: 'field gc-field-fixed' }, el('span', {}, '固定人民币月费'),
          el('input', { class: 'input gc-fixed', type: 'text', inputmode: 'decimal', 'aria-label': '固定人民币月费',
            maxlength: 20, placeholder: '元 / 月', disabled: state.saving, value: draft.fixed,
            oninput: event => { draft.fixed = event.target.value; changed(); } }),
          el('small', {}, '运维费另行分摊，请勿重复计入固定月费。'));
        if (draft.source !== 'template') return null;
        const invalid = [...draft.shares].filter(([, share]) => share.invalid);
        return el('div', { class: 'field' }, el('span', {}, '官方订阅月费预算'),
          el('small', {}, '按月费模板的金额分摊，不代表已付款。只列官方订阅，不含电费等公共开支。'),
          el('ul', { class: 'gc-shares' }, state.items.filter(item => !draft.shares.get(item.cost_id)?.invalid).map(item => shareRow(item)),
            invalid.map(([id, share]) => invalidRow(id, share))));
      }
      const referenceEntries = state.allocations.filter(entry => Number(entry?.group_id) !== Number(state.groupId));
      const reference = referenceEntries.length ? el('ul', { class: 'gc-ref-list' }, referenceEntries.map(entry => {
        const known = groupIds().has(Number(entry.group_id));
        const name = state.groups.find(group => Number(group.id) === Number(entry.group_id))?.name || `分组 #${entry.group_id}`;
        const unlink = el('button', {
          type: 'button', class: 'button small gc-unlink', disabled: state.saving || !state.etag,
          onclick: async () => {
            if (!window.confirm(`确认解除「${name}」的全部分摊？该操作立即保存。`)) return;
            await save(Number(entry.group_id), serialized({ source: 'clear' }));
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
        const payload = serialized(state.draft);
        const changes = payload.platforms.filter(part => 'annual' in part && sharesElsewhere(part.platform, true) !== '0');
        if (changes.length) {
          const list = changes.map(part => `${platformById(part.platform).name} → ${part.annual ? '年付' : '月付'}`).join('、');
          if (!window.confirm(`${list}。此修改会同时改变该平台其他关联分组的成本和回本倍率，不修改流水。确认保存？`)) return;
        }
        save(state.groupId, payload);
      } }, state.saving ? '正在保存…' : '保存');
      const reloadButton = el('button', { type: 'button', class: 'button ghost small', disabled: state.saving, onclick: async () => {
        if (await reload()) onSaved?.(state.groupId);
      } }, '重新读取配置与流水');
      const feedback = el('p', { class: 'gc-feedback', role: 'status' });
      const entry = allocationFor(state.groupId);
      const expenses = state.overhead && draft ? el('div', { 'aria-live': 'polite' }) : null;
      const saved = expenses && entry ? preview(freshDraft(state.groupId)) : null;
      const status = el('p', { class: 'caption gc-caption gc-status' },
        entry ? `已保存：${describeAllocation(entry)}` : state.overhead ? '该分组尚未配置基础月费' : '该分组尚未分摊成本',
        saved ? ` · 含运维总月费 ${money(saved.monthly)}` : null);
      footNodes = { saveButton, feedback, expenses };

      const body = state.groups.length ? [
        el('div', { class: 'gc-row' },
          el('label', { class: 'field gc-field-group' }, el('span', {}, '分组'), picker),
          el('label', { class: 'field gc-field-group' }, el('span', {}, '成本来源'), source), status),
        sourceFields(), expenses,
        el('small', { class: 'gc-visibility' }, '所有能在「模型价格统计」查看本组的成员，都能看到运维和订阅成本分摊、经营数据和计算过程。'),
        el('details', { class: 'gc-ref' },
          el('summary', {}, '其他分组分摊参考'),
          reference),
      ] : [
        state.overhead ? overheadBreakdown(state.overhead) : el('p', { class: 'caption gc-caption' }, '暂无可用于价格统计的公开按量分组。'),
        referenceEntries.length ? el('div', { class: 'field' }, el('span', {}, '仍有历史分摊记录'), reference) : null,
      ];

      root.replaceChildren(
        el('div', { class: 'gc-editor' },
          ...body,
          el('div', { class: 'gc-actions' }, state.groups.length ? saveButton : null, reloadButton),
          feedback));
      refreshFoot();
    }

    reload();
    return {
      root, reload,
      follow(id) {
        if (state.dirty || state.saving) return;
        if (state.phase === 'loading') state.groupId = Number(id);
        else if (state.phase === 'ready' && groupIds().has(Number(id))) switchGroup(id);
      },
      refreshIfClean() {
        if (!state.dirty && !state.saving) return reload();
        // Never silently replace a split the administrator is editing. Its ETag
        // still guards the eventual save against a changed expense snapshot.
        state.error = '流水已变更。当前草稿已保留，请核对后重新读取配置与流水。';
        refreshFoot();
      },
      canLeave: () => !state.saving && (!state.dirty || window.confirm('放弃尚未保存的分组成本修改？')),
    };
  }

  const statuses = {
    profit: ['🎉', '在盈利啦'], balanced: ['😮‍💨', '刚刚保本'], loss: ['😭', '在亏钱啦'],
  };

  function differenceMoney(value) {
    if (typeof value !== 'string' || !/^-?\d+(\.\d+)?$/.test(value)) return '—';
    const amount = value.replace(/^-/, '');
    if (!/[1-9]/.test(amount)) return '¥0.00';
    const sign = value.startsWith('-') ? '−' : '+';
    return sign + money(amount);
  }

  // Typeset fixed, trusted formula structures using native MathML. No scripts, fonts,
  // TeX parser or external assets; each operand is a text node.
  function formula(label, numerator, denominator, result) {
    const math = (tag, ...children) => {
      const node = document.createElementNS('http://www.w3.org/1998/Math/MathML', tag);
      node.append(...children);
      return node;
    };
    const fraction = math('mfrac', math('mtext', numerator), math('mtext', denominator));
    const equation = math('math', math('mtext', label), math('mo', '='), fraction);
    if (present(result)) equation.append(math('mo', '≈'), math('mtext', times(result)));
    equation.setAttribute('display', 'block');
    return el('div', { class: 'gc-equation' }, equation);
  }

  function costBreakdown(rows, total, hasOverhead) {
    const amounts = [];
    const platforms = rows.map(row => {
      const cycle = row.annual ? '年付' : '月付';
      const period = row.annual ? '一年有效期内' : '近 30 天';
      const calculation = present(row.paid_cny)
        ? `${period} ${row.entries} 笔，原价合计 ${money(row.paid_cny)}${row.annual ? ` ÷ 12 ≈ ${money(row.monthly_cny)}/月` : ''}`
        : `${period}暂无付款记录，不按零元计算`;
      const shares = [...row.allocations].sort((a, b) => Number(b.current) - Number(a.current));
      amounts.push(shares.find(share => share.current)?.amount_cny);
      return el('section', { class: 'gc-cost-platform' },
        el('div', { class: 'gc-cost-title' }, el('strong', {}, row.name), el('span', {}, cycle)),
        el('p', {}, calculation),
        el('ul', {}, shares.map(share => el('li', { class: share.current ? 'gc-cost-current' : '' },
          el('span', {}, share.group_name || `分组 #${share.group_id}`, share.current ? el('b', {}, '本组') : null),
          el('div', {}, present(row.monthly_cny) ? `${money(row.monthly_cny)} × ${share.percent}% ≈ ` : `${share.percent}% · 待核算 `,
            el('span', {}, money(share.amount_cny)))))));
    });
    const sum = amounts.length > 1 && amounts.every(present) && present(total)
      ? `${amounts.map(money).join(' + ')} ≈ ` : '';
    return el('div', { class: 'gc-cost-breakdown' }, el('strong', {}, '订阅成本分摊'),
      el('div', { class: 'gc-cost-platforms' }, platforms),
      el('div', { class: 'gc-cost-total' }, el('strong', {}, hasOverhead ? '本组订阅小计' : '本组折合月费合计'),
        el('span', {}, sum, el('strong', {}, money(total)))),
      el('p', {}, '按付款记录的原价分摊，美元用记账时的汇率，不计折扣。只加总标有「本组」的金额。'));
  }

  // Keep the server's full operands in the derivation. Shorten large figures only
  // for display; the conversion never uses these strings or the displayed multiplier.
  function compactAmount(value, digits = 0) {
    if (Number(value) < 1) return value;
    return Number(value).toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: 2 });
  }
  function groupDeduction(v, costLabel) {
    if (!present(v.actual_credits)) return null;
    const conversion = el('strong', {}, `${compactAmount(v.actual_credits)} 额度`);
    const line = el('p', { class: 'gc-deduction' }, '全组实际扣费（乘倍率后，含未比价模型）：', conversion);
    if (!present(v.actual_cny) || !present(v.credits_per_cny)) return line;
    let amount = compactAmount(v.actual_cny, 2);
    const sign = v.fee_comparison;
    if (present(v.monthly_cny) && ['>', '<', '='].includes(sign)) {
      // Show finer digits when rounding to cents would obscure the server's comparison.
      if (Math.abs(Number(v.actual_cny) - Number(v.monthly_cny)) < 0.01) amount = v.actual_cny;
      const symbol = sign !== '=' && v.actual_cny === v.monthly_cny ? '≈' : sign;
      line.append(' ', el('strong', {}, `${symbol} ${costLabel} ${money(v.monthly_cny)}`));
    }
    conversion.append(` ÷ ${v.credits_per_cny} 额度/元 ≈ ¥${amount}`);
    return line;
  }

  // Use original prices for the ceiling step: even 200 / 12 rounded to eight
  // places would turn an exact 0.500 into a suggested 0.501 in some groups.
  function subscriptionTerm(row) {
    const share = row.allocations?.find(item => item.current);
    if (!present(row.paid_cny) || !present(share?.percent)) return null;
    return `${row.paid_cny}${row.annual ? ' ÷ 12' : ''} × ${share.percent}%`;
  }
  function feeExpression(v, breakdown) {
    const terms = [];
    if (v.source === 'paid') {
      if (!breakdown.length) return null;
      for (const row of breakdown) {
        const term = subscriptionTerm(row);
        if (!term) return null;
        terms.push(term);
      }
    } else {
      if (!v.overhead) return v.monthly_cny;
      if (!present(v.base_monthly_cny)) return null;
      terms.push(v.base_monthly_cny);
    }
    if (v.overhead) {
      if (!knownCount(v.overhead) || !present(v.overhead.total_cny) || !present(v.overhead.share_cny)) return null;
      terms.push(`${v.overhead.total_cny} ÷ ${v.overhead.group_count}`);
    }
    return `(${terms.join(' + ')})`;
  }

  // Use the server's answers throughout: the displayed amounts and theoretical
  // multiplier may already be rounded, even on opposite sides of a threshold.
  function calculation(v, status, breakdown) {
    const target = [v.monthly_cny, v.credits_per_cny, v.standard_credits, v.break_even_multiplier].every(present);
    const average = [v.actual_credits, v.standard_credits, v.effective_multiplier].every(present);
    const converted = [v.actual_credits, v.credits_per_cny, v.actual_cny].every(present);
    const fee = money(v.monthly_cny), actual = money(v.actual_cny), difference = differenceMoney(v.difference_cny);
    const comparable = present(v.monthly_cny) && present(v.actual_cny);
    const exactFee = target && feeExpression(v, breakdown);
    return el('details', { class: 'gc-sum-detail' }, el('summary', {}, '计算过程'),
      el('p', {}, '按全组近 30 天从余额扣费的用量估算。没有官方参考价的模型也算在内。金额和倍率按未舍入的数值计算和判定。'),
      target ? [
        formula('回本倍率', '本组月费 × 每元额度', '全组用量（乘倍率前）'),
        formula('代入', `${v.overhead && exactFee ? exactFee : v.monthly_cny} × ${v.credits_per_cny}`, v.standard_credits, v.break_even_multiplier),
      ] : null,
      average ? [
        formula('平均收费倍率', '全组实际扣费', '全组用量（乘倍率前）'),
        formula('代入', v.actual_credits, v.standard_credits, v.effective_multiplier),
      ] : null,
      target ? el('p', {}, `理论回本倍率约为 ${times(v.break_even_multiplier)}。建议倍率：`,
        exactFee ? `将 ${exactFee} × ${v.credits_per_cny} ÷ ${v.standard_credits} 按 0.001 向上取整，`
          : '分摊明细不完整，无法列出取整算式。按未舍入的理论倍率向上取整至 0.001，',
        present(v.suggested_multiplier) ? `得到 ${times(v.suggested_multiplier)}。` : '结果超出可设置范围。',
        '假设用量不变、全组统一收费。专属倍率或高峰定价会影响结果。') : null,
      converted ? el('p', {}, `全组折算：${v.actual_credits} 额度 ÷ ${v.credits_per_cny} 额度/元 ≈ ${actual}。实际扣费已经乘过倍率，不用再乘一次。`) : null,
      comparable && difference !== '—' ? el('p', {}, `折算差额 = 全组扣费折算金额 − 本组月费 ≈ ${actual} − ${fee} ≈ ${difference}。`) : null,
      comparable && present(v.coverage_percent) ? el('p', {}, `月费覆盖率 = 全组扣费折算金额 ÷ 本组月费 × 100% ≈ ${actual} ÷ ${fee} × 100% ≈ ${v.coverage_percent}%。`) : null,
      status && present(v.monthly_cny) && difference !== '—' ? el('p', {},
        `状态判断：差额 < ¥0 为亏钱，¥0 ≤ 差额 ≤ ${fee} ÷ 30（一天月费）为刚刚保本，差额 > ${fee} ÷ 30 为盈利。`,
        `本组差额 ${difference}，${status[1]}。`) : null);
  }

  // Both the compact console overview and the full calculation use the server's
  // decimal answers. Never derive the suggestion from a rounded displayed fee.
  function summaryFigures(v) {
    const paid = v.source === 'paid';
    const breakdown = paid && Array.isArray(v.cost_breakdown) ? v.cost_breakdown : [];
    const base = v.overhead ? v.base_monthly_cny : v.monthly_cny;
    const suggestion = present(v.suggested_multiplier) ? `建议设置 ${times(v.suggested_multiplier)}`
      : present(v.break_even_multiplier) ? '超出可设置范围' : '—';
    return { paid, breakdown, base, suggestion, difference: differenceMoney(v.difference_cny),
      coverage: present(v.coverage_percent) ? `${v.coverage_percent}%` : '—' };
  }

  function summary(data) {
    const v = data || {}, status = Object.hasOwn(statuses, v.status) ? statuses[v.status] : null;
    const { paid, breakdown, base, suggestion, difference, coverage } = summaryFigures(v);
    const costLabel = v.overhead ? '本组总月费' : paid ? '本组折合月费' : v.source === 'template' ? '月费预算' : '分组月费';
    const figures = [
      ['近 30 天平均收费倍率', times(v.effective_multiplier)],
      [costLabel, present(v.monthly_cny) ? money(v.monthly_cny) + (paid ? '' : '/月') : '—'],
      ['折算差额', difference],
      ['月费覆盖率', coverage],
      ['全组用量（乘倍率前）', present(v.standard_credits) ? `${compactAmount(v.standard_credits)} 额度` : '—'],
    ];
    const term = (label, figure) => el('div', { class: 'gc-sum-item' }, el('dt', {}, label), el('dd', {}, figure));
    return el('section', { class: 'helper-gc-summary', 'aria-label': '分组回本估算' },
      el('div', { class: 'gc-heading' },
        el('dl', { class: 'gc-headline' }, term('这个分组设置什么倍率才能回本？', suggestion)),
        status ? el('span', { class: `gc-status-label gc-${v.status}` }, el('span', { 'aria-hidden': 'true' }, status[0]), status[1]) : null,
        el('dl', { class: 'gc-sum-grid' }, figures.map(pair => term(...pair)))),
      groupDeduction(v, costLabel),
      v.reason ? el('p', { class: 'gc-caption gc-sum-reason' }, v.reason) : null,
      breakdown.length ? costBreakdown(breakdown, base, v.overhead) : null,
      v.overhead ? overheadBreakdown(v.overhead, v.source, base, v.monthly_cny) : null,
      el('div', { class: 'gc-foot' }, el('p', { class: 'gc-caption' }, '建议倍率不是你的扣费倍率。状态反映近 30 天的月费覆盖情况，不代表实际利润。'), calculation(v, status, breakdown)));
  }

  window.helperGroupCosts = { editor, summary,
    estimate: { summaryFigures, baseLabel, subscriptionTerm, present, money, times, knownCount } };
})();
