/* 分组成本分摊与回本倍率. Self-contained component: the host passes its own authenticated `api`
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

  // Each cent × a two-decimal percent is exact in millionths. Sum in twelfths
  // of a millionth so ¥1,000 / 12 retains its full precision during allocation.
  function monthlyText(twelfths) {
    const digits = ((twelfths * 100n + 6n) / 12n).toString().padStart(9, '0');
    return `${digits.slice(0, -8)}.${digits.slice(-8).replace(/0+$/, '').padEnd(2, '0')}`;
  }

  function editor(container, api, onSaved) {
    const state = {
      phase: 'collapsed', // collapsed | loading | ready | error
      groups: [], items: [], subscriptions: [], period: '', annualPeriod: '', allocations: [], etag: '',
      groupId: null, draft: null, dirty: false, saving: false, error: '', loadError: '',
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
      return { fixed, shares, platforms, source: fixed ? 'fixed' : shares.size ? 'template' : 'paid',
        low: text(entry?.lower_multiplier), high: text(entry?.upper_multiplier), publish: entry?.public_meter === true };
    }
    function serialized(draft) {
      if (draft.source === 'clear') return { fixed_cny: null, shares: [], platforms: [], public_meter: false };
      return {
        fixed_cny: draft.source === 'fixed' ? draft.fixed.trim() || null : null,
        shares: draft.source === 'template' ? [...draft.shares].map(([cost_id, s]) => ({ cost_id, percent: s.percent.trim() })) : [],
        platforms: draft.source === 'paid' ? [...draft.platforms].map(([platform, s]) => ({
          platform, percent: s.percent.trim(), ...(s.annual !== (platformById(platform)?.annual === true) ? { annual: s.annual } : {}),
        })) : [],
        lower_multiplier: draft.low.trim() || null, upper_multiplier: draft.high.trim() || null, public_meter: draft.publish,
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
        if (!selected.size) return { ok: false, message: paid ? '请选择要分摊的订阅平台。' : '请选择月费预算。' };
        for (const [id, share] of selected) {
          if (share.invalid) return { ok: false, message: '请先解除失效关联，再选择有效订阅月费。' };
          const value = share.percent.trim();
          const parsed = MONEY.test(value) ? scaled(value) : null;
          if (!parsed || parsed > 100n * SCALE) return { ok: false, message: '占比需大于 0 且不超过 100%，最多两位小数' };
          const elsewhere = scaled(sharesElsewhere(id, paid)), budget = 100n * SCALE - elsewhere;
          if (parsed > budget) return { ok: false, message: `该${paid ? '平台' : '成本项'}其他分组已分配 ${trimDecimal(elsewhere)}%，本组最多 ${trimDecimal(budget)}%` };
        }
      }
      if (draft.low.trim() || draft.high.trim() || draft.publish) {
        const low = scaled(draft.low), high = scaled(draft.high);
        if (low === null || high === null || low >= high || high > 1000000000n * SCALE) {
          return { ok: false, message: '请填写倍率区间：0 ≤ 下限 < 上限 ≤ 10 亿，最多 6 位小数。' };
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
      state.saving = false;
      if (failure) {
        state.error = failure?.status === 412
          ? `${failure.message || '分组成本配置已被其他管理员修改'}。请点「重新读取配置与流水」核对后再保存，当前填写内容已保留。`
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
      onSaved?.(state.groupId);
    }
    function applySnapshot(result) {
      const data = result?.data && typeof result.data === 'object' ? result.data : result;
      if (data && typeof data === 'object') {
        if (Array.isArray(data.groups)) state.groups = data.groups;
        if (Array.isArray(data.items)) state.items = data.items;
        if (Array.isArray(data.subscriptions)) state.subscriptions = data.subscriptions;
        state.period = `${data.start_date} 至 ${data.end_date}`;
        state.annualPeriod = data.annual_start_date ? `${data.annual_start_date} 至 ${data.end_date}` : '';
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
        if (!['groups', 'items', 'allocations', 'subscriptions'].every(key => Array.isArray(result?.data?.[key]))
            || !result.data.start_date || !result.data.end_date) throw new Error('配置响应不完整');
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
        el('small', { class: 'gc-share-note' }, '不含未核实的定期流水和公共开支。同一平台各组占比合计最多 100%。'));
    }
    function preview(draft) {
      if (draft.source !== 'paid') return '';
      const missing = [];
      let total = 0n;
      for (const [id, share] of draft.platforms) {
        const row = platformById(id);
        const paid = scaled(share.annual ? row?.annual_paid_cny : row?.paid_cny);
        if (paid === null) missing.push(row?.name || '未知平台');
        else total += paid * scaled(share.percent) * (share.annual ? 1n : 12n) / (100n * SCALE);
      }
      if (missing.length) return `${missing.join('、')} 暂无付款记录。可先保存，有流水后再计算。`;
      return `本组折合月费：¥${monthlyText(total)}`;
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
      const { saveButton, feedback, status } = footNodes;
      // A write error must surface even when no group is selectable (no draft exists then).
      if (state.error) { feedback.textContent = state.error; feedback.className = 'gc-feedback gc-error'; return; }
      if (!state.draft) return;
      const verdict = validate();
      saveButton.disabled = state.saving || !verdict.ok || !state.etag;
      if (!state.etag) { feedback.textContent = '缺少配置版本号，无法保存；请重新读取。'; feedback.className = 'gc-feedback gc-error'; }
      else if (!verdict.ok) { feedback.textContent = verdict.message; feedback.className = state.dirty ? 'gc-feedback gc-error' : 'gc-feedback'; }
      else {
        feedback.textContent = state.draft.source === 'clear' ? '保存后将解除分摊、清除区间并关闭用户展示。' : preview(state.draft);
        feedback.className = 'gc-feedback';
      }
      status.textContent = allocationFor(state.groupId) ? `已保存：${describeAllocation(allocationFor(state.groupId))}` : '该分组尚未分摊成本';
    }

    function paint() {
      footNodes = null;
      if (state.phase === 'collapsed') {
        root.replaceChildren(
          el('button', { type: 'button', class: 'button small gc-open', onclick: open }, '编辑分组成本'),
          el('p', { class: 'caption gc-caption' }, '从「运营流水 → 官方订阅」读取付款记录。已关联的分组也按折扣前原价计算，不用重新绑定。'));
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
      function numeric(key, label, placeholder) {
        return el('label', { class: `field gc-field-${key}` }, el('span', {}, label),
          el('input', { class: `input gc-${key}`, type: 'text', inputmode: 'decimal', 'aria-label': label,
            maxlength: 20, placeholder, disabled: state.saving, value: draft[key],
            oninput: event => { draft[key] = event.target.value; changed(); } }));
      }
      function sourceFields() {
        if (draft.source === 'paid') return paymentFields();
        if (draft.source === 'fixed') return numeric('fixed', '固定人民币月费', '元 / 月');
        if (draft.source !== 'template') return null;
        const invalid = [...draft.shares].filter(([, share]) => share.invalid);
        return el('div', { class: 'field' }, el('span', {}, '官方订阅月费预算'),
          el('small', {}, '按月费模板的金额分摊，不代表已付款。只列官方订阅，不含电费等公共开支。'),
          el('ul', { class: 'gc-shares' }, state.items.filter(item => !draft.shares.get(item.cost_id)?.invalid).map(item => shareRow(item)),
            invalid.map(([id, share]) => invalidRow(id, share))),
          !state.items.length && !invalid.length ? el('small', {}, '暂无可关联的官方订阅月费模板。') : null);
      }
      function meterFields() {
        const notice = el('small', { hidden: !draft.publish }, '用户可见回本倍率、上下限和状态，看不到分组成本、全组用量或扣费。');
        return el('div', { class: 'gc-limits' },
          el('div', { class: 'gc-row' }, numeric('low', '倍率下限', '例如 0.4'), numeric('high', '倍率上限', '例如 0.6'),
            el('label', { class: 'gc-publish' }, el('input', { type: 'checkbox', checked: draft.publish, disabled: state.saving,
              onchange: event => { draft.publish = event.target.checked; notice.hidden = !draft.publish; changed(); } }), '向本组用户展示倍率与状态')),
          el('small', {}, '回本倍率低于下限显示「预计有结余」，高于上限显示「可能要贴钱」，其余显示「基本持平」。向用户展示时须填写两项，否则可同时留空。'), notice);
      }

      const referenceEntries = state.allocations.filter(entry => Number(entry?.group_id) !== Number(state.groupId));
      const reference = referenceEntries.length ? el('ul', { class: 'gc-ref-list' }, referenceEntries.map(entry => {
        const known = groupIds().has(Number(entry.group_id));
        const name = known ? (state.groups.find(group => Number(group.id) === Number(entry.group_id))?.name || `分组 #${entry.group_id}`) : `已下线分组 #${entry.group_id}`;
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
        if (state.dirty && !window.confirm('重新读取将丢弃未保存的修改。确认重新读取？')) return;
        await open();
        if (state.phase === 'ready') onSaved?.(state.groupId);
      } }, '重新读取配置与流水');
      const feedback = el('p', { class: 'gc-feedback', role: 'status' });
      const status = el('p', { class: 'caption gc-caption gc-status' });
      footNodes = { saveButton, feedback, status };

      const body = state.groups.length ? [
        el('div', { class: 'gc-row' },
          el('label', { class: 'field gc-field-group' }, el('span', {}, '分组'), picker),
          el('label', { class: 'field gc-field-group' }, el('span', {}, '成本来源'), source), status),
        sourceFields(), draft.source === 'clear' ? null : meterFields(),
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

  const bands = {
    profit: ['🌱', '预计有结余', '低于下限'], balanced: ['⚖️', '基本持平', '在区间内'], loss: ['📉', '可能要贴钱', '高于上限'],
  };

  // A linear scale centred on the configured interval. Clamp outliers to the edge,
  // not the threshold; the headline and accessible description always give the true value.
  function meter(value, band) {
    const amounts = [value.lower_multiplier, value.upper_multiplier, value.break_even_multiplier];
    if (!band || !amounts.every(present)) return null;
    const [low, high, current] = amounts.map(Number);
    if (!(high > low && low >= 0 && current >= 0)) return null;
    const width = high - low, start = Math.max(0, low - width), end = high + width;
    const pos = v => 100 * (Math.max(start, Math.min(end, v)) - start) / (end - start);
    const svg = (tag, attrs) => {
      const element = document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [name, val] of Object.entries(attrs)) element.setAttribute(name, val);
      return element;
    };
    const lower = times(value.lower_multiplier), upper = times(value.upper_multiplier), now = times(value.break_even_multiplier);
    // Keep long decimal labels in a wrapping key instead of overlapping on phones.
    const longLabels = Math.max(lower.length, upper.length) > 5;
    const track = svg('svg', { width: '100%', height: longLabels ? 28 : 44, 'aria-hidden': 'true' });
    for (const [name, from, to] of [['profit', start, low], ['balanced', low, high], ['loss', high, end]]) {
      if (to > from) track.append(svg('rect', { class: `gc-band-${name}`, x: `${pos(from)}%`, width: `${pos(to) - pos(from)}%`, y: 10, height: 8, rx: 3 }));
    }
    for (const [boundary, label] of [[low, `下限 ${lower}`], [high, `上限 ${upper}`]]) {
      const x = `${pos(boundary)}%`;
      track.append(svg('line', { class: 'gc-bound', x1: x, x2: x, y1: 5, y2: 23 }));
      if (!longLabels) {
        const tick = svg('text', { class: 'gc-tick', x, y: 39, 'text-anchor': pos(low) < 20 ? 'start' : 'middle' });
        tick.textContent = label;
        track.append(tick);
      }
    }
    track.append(svg('circle', { class: 'gc-pin', cx: `${pos(current)}%`, cy: 14, r: 7 }));
    const hint = `${now} · ${band[2]}${current < start || current > end ? '（超出图示范围）' : ''}`;
    return el('div', { class: 'gc-meter', role: 'img', tabindex: 0,
      'aria-label': `回本倍率 ${hint}，下限 ${lower}，上限 ${upper}，${band[1]}` }, track,
      longLabels ? el('div', { class: 'gc-scale' }, el('span', {}, `下限 ${lower}`), el('span', {}, `上限 ${upper}`)) : null,
      el('span', { class: 'gc-tooltip', 'aria-hidden': 'true' }, hint));
  }

  // Typeset fixed, trusted formula structures using native MathML. No scripts, fonts,
  // TeX parser, external assets, or substitution of private figures on member pages.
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

  function costBreakdown(rows, total) {
    const platforms = rows.map(row => {
      const cycle = row.annual ? '年付' : '月付';
      const period = row.annual ? '一年有效期内' : '近 30 天';
      const calculation = present(row.paid_cny)
        ? `${period} ${row.entries} 笔，原价合计 ${money(row.paid_cny)}${row.annual ? ` ÷ 12 ≈ ${money(row.monthly_cny)}/月` : ''}`
        : `${period}暂无付款记录，不按零元计算`;
      const shares = [...row.allocations].sort((a, b) => Number(b.current) - Number(a.current));
      return el('section', { class: 'gc-cost-platform' },
        el('div', { class: 'gc-cost-title' }, el('strong', {}, row.name), el('span', {}, cycle)),
        el('p', {}, calculation),
        el('ul', {}, shares.map(share => el('li', { class: share.current ? 'gc-cost-current' : '' },
          el('span', {}, share.group_name || `已下线分组 #${share.group_id}`, share.current ? el('b', {}, '本组') : null),
          el('span', {}, `${share.percent}%`), el('span', {}, money(share.amount_cny))))));
    });
    return el('div', { class: 'gc-cost-breakdown' }, el('strong', {}, '订阅成本分摊'), platforms,
      el('div', { class: 'gc-cost-total' }, el('strong', {}, '本组折合月费合计'), el('strong', {}, money(total))),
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

  function summary(data, { member = false } = {}) {
    const v = data || {}, band = Object.hasOwn(bands, v.status) ? bands[v.status] : null;
    const paid = v.source === 'paid';
    const breakdown = !member && paid && Array.isArray(v.cost_breakdown) ? v.cost_breakdown : [];
    const costLabel = paid ? '本组折合月费' : v.source === 'template' ? '月费预算' : '分组月费';
    const figures = member ? [] : [
      ['近 30 天平均收费倍率', times(v.effective_multiplier)],
      ['全组用量（乘倍率前）', present(v.standard_credits) ? `${compactAmount(v.standard_credits)} 额度` : '—'],
      [costLabel, present(v.monthly_cny) ? money(v.monthly_cny) + (paid ? '' : '/月') : '—'],
    ];
    const term = (label, figure) => el('div', { class: 'gc-sum-item' }, el('dt', {}, label), el('dd', {}, figure));
    const details = el('details', { class: 'gc-sum-detail' }, el('summary', {}, '计算过程'),
      breakdown.length ? costBreakdown(breakdown, v.monthly_cny) : null,
      formula('回本倍率', '本组月费 × 每元额度', '全组用量（乘倍率前）'),
      !member && present(v.break_even_multiplier) && present(v.credits_per_cny)
        ? formula('代入', `${v.monthly_cny} × ${v.credits_per_cny}`, v.standard_credits, v.break_even_multiplier) : null,
      !member ? formula('平均收费倍率', '全组实际扣费', '全组用量（乘倍率前）') : null,
      !member && present(v.effective_multiplier) && present(v.actual_credits)
        ? formula('代入', v.actual_credits, v.standard_credits, v.effective_multiplier) : null,
      el('p', {}, '按全组近 30 天从余额扣费的用量估算。没有官方参考价的模型也算在内。'),
      !member && [v.actual_credits, v.credits_per_cny, v.actual_cny].every(present)
        ? el('p', {}, `全组折算：${v.actual_credits} 额度 ÷ ${v.credits_per_cny} 额度/元 ≈ ¥${v.actual_cny}。实际扣费已经乘过倍率，不用再乘一次。`) : null,
      band ? el('p', {}, '回本倍率越低，越容易覆盖月费。低于下限时预计有结余，高于上限时可能要贴钱，两者之间（含两端）算基本持平。') : null);
    return el('section', { class: 'helper-gc-summary', 'aria-label': '分组回本估算' },
      el('div', { class: 'gc-heading' },
        el('dl', { class: 'gc-headline' }, term('这个分组收多少倍能回本？', times(v.break_even_multiplier))),
        band ? el('span', { class: `gc-status-label gc-${v.status}` }, el('span', { 'aria-hidden': 'true' }, band[0]), band[1]) : null,
        !member ? el('dl', { class: 'gc-sum-grid' }, figures.map(pair => term(...pair))) : null),
      member ? el('p', { class: 'gc-caption' }, '按近 30 天全组的用量算，平均按这个倍数收费，就够付本组月费。这不是你的扣费倍率。') : groupDeduction(v, costLabel),
      meter(v, band),
      !member && v.reason ? el('p', { class: 'gc-caption gc-sum-reason' }, v.reason) : null,
      !member && !v.reason && !band ? el('p', { class: 'gc-caption' }, '在「分组月费」中设置倍率上下限后显示区间条。') : null,
      el('div', { class: 'gc-foot' }, el('p', { class: 'gc-caption' }, band ? '状态按管理员设置的区间估算，不代表实际利润。' : '近 30 天估算，不代表实际收入或利润。'), details));
  }

  window.helperGroupCosts = { editor, summary };
})();
