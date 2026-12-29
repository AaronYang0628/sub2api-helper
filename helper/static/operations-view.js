/* 运营流水: the period filter, a fixed three-column cash-flow diagram drawn as local SVG, and the
 * paginated ledger. The view only reads. Writing (new entry, edit, void, order sync, review) stays with
 * the host, which passes its own callbacks in `actions`.
 *
 * Money arrives as CNY strings with two decimals; every sum is integer fen (BigInt), never a float.
 * Nothing from the API becomes markup and nothing sets an inline style or innerHTML: the pages run under
 * a CSP whose style-src is 'self'. Colours live in operations-view.css as custom properties. */
'use strict';
(() => {
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const PERIOD = /^(\d{4})(?:-(0[1-9]|1[0-2]))?$/;
  const MONEY = /^\d{1,15}\.\d{2}$/;
  const SIGNED_MONEY = /^-?\d{1,15}\.\d{2}$/;
  const PAGE_SIZES = [10, 20, 50, 100];
  const DEFAULT_PAGE_SIZE = 20;
  const NODE_WIDTH = 10;
  // A 2px gap of the surface separates touching ribbons; a non-zero flow never gets thinner than this.
  const GAP = 2;
  const MIN_FLOW = 3;
  // Entity -> palette slot, fixed: a category keeps its hue in every period. Slots 1-2 are income and
  // 3-8 are expenses. Additional categories use neutral marks, not a substitute category name.
  const MAX_CATEGORY_FLOWS = 7;
  const CATEGORIES = new Map(Object.entries({
    recharge: { label: '充值', side: 'income', slot: 1 },
    other_income: { label: '其他收入', side: 'income', slot: 2 },
    subscription: { label: '官方订阅', side: 'expense', slot: 3 },
    servers: { label: '服务器', side: 'expense', slot: 4 },
    network: { label: '网络', side: 'expense', slot: 5 },
    electricity: { label: '电费', side: 'expense', slot: 6 },
    maintenance: { label: '运维', side: 'expense', slot: 7 },
    refund: { label: '退款', side: 'expense', slot: 8 },
    fees: { label: '手续费', side: 'expense', other: true },
    other_expense: { label: '其他支出', side: 'expense', other: true },
  }));
  // Slots that may touch inside a column. Each pair clears the colour-vision and normal-vision
  // separation gates in both light and dark mode (dataviz validate_palette.js on this page's card
  // surfaces); the neutral 其他 and the pool colour clear them against every slot.
  const TOUCH_OK = { 1: [2, 3, 4, 5, 6, 8], 2: [1, 3, 7], 3: [1, 2, 4, 7], 4: [1, 3, 5, 7], 5: [1, 4, 6, 7], 6: [1, 5, 7], 7: [2, 3, 4, 5, 6, 8], 8: [1, 7] };
  const SOURCE_LABELS = { manual: '手工录入', order: '订单同步', sync: '订单同步', import: '账单导入', cost_item: '成本项付款', recurring_cost: '定期成本' };
  const SIDE_LABELS = { income: '收入', expense: '支出' };
  const PAGE_PATHS = { prev: 'M15.75 19.5L8.25 12l7.5-7.5', next: 'M8.25 4.5l7.5 7.5-7.5 7.5' };

  const text = value => value === undefined || value === null ? '' : String(value);
  const sum = flows => flows.reduce((total, flow) => total + flow.amount, 0n);
  const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

  function toFen(value) {
    if (typeof value !== 'string') return null;
    if (!MONEY.test(value)) return null;
    const [yuan, cents] = value.split('.');
    return BigInt(yuan) * 100n + BigInt(cents);
  }
  function toSignedFen(value) {
    if (typeof value !== 'string' || !SIGNED_MONEY.test(value)) return null;
    const negative = value.startsWith('-');
    const fen = toFen(negative ? value.slice(1) : value);
    return fen === null ? null : negative ? -fen : fen;
  }
  // Grouped yuan with exactly two decimals, from integer fen.
  function yuan(fen) {
    const digits = fen.toString().padStart(3, '0');
    return `${digits.slice(0, -2).replace(/\B(?=(\d{3})+(?!\d))/g, ',')}.${digits.slice(-2)}`;
  }
  const money = fen => fen === null ? '—' : `¥${yuan(fen)}`;
  const signed = fen => fen === null ? '—' : fen > 0n ? `+¥${yuan(fen)}` : fen < 0n ? `−¥${yuan(-fen)}` : `¥0.00`;
  function percent(part, whole) {
    if (!whole) return '';
    const tenths = Number((part * 1000n) / whole);
    return `${tenths % 10 ? (tenths / 10).toFixed(1) : tenths / 10}%`;
  }
  function validPeriod(value) { return typeof value === 'string' && PERIOD.test(value) ? value : null; }
  function periodLabel(period) {
    const [year, month] = period.split('-');
    return month ? `${year} 年 ${Number(month)} 月` : `${year} 年`;
  }
  // The month of a date in a zone, as YYYY-MM; the browser zone when the zone is unknown.
  function monthKey(date, timezone) {
    try {
      const parts = new Intl.DateTimeFormat('en-US', { timeZone: timezone || undefined, year: 'numeric', month: '2-digit' }).formatToParts(date);
      const part = type => parts.find(item => item.type === type)?.value;
      return `${part('year')}-${part('month')}`;
    } catch (_) { return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}`; }
  }
  function formatTime(value, timezone) {
    if (typeof value !== 'string' || !value) return '';
    const date = new Date(value);
    if (!Number.isFinite(date.getTime())) return '';
    try {
      const parts = new Intl.DateTimeFormat('en-US', { timeZone: timezone || undefined, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).formatToParts(date);
      const part = type => parts.find(item => item.type === type)?.value;
      return `${part('year')}-${part('month')}-${part('day')} ${part('hour')}:${part('minute')}`;
    } catch (_) { return ''; }
  }

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === 'class') node.setAttribute('class', value);
      else if (key === 'value' || key === 'disabled' || key === 'hidden') node[key] = value;
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? '' : String(value));
    }
    append(node, children);
    return node;
  }
  function svg(tag, attrs = {}, ...children) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === undefined || value === null || value === false) continue;
      if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, String(value));
    }
    append(node, children);
    return node;
  }
  function append(node, children) {
    for (const child of children.flat(Infinity)) {
      if (child !== null && child !== undefined && child !== false) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
  }
  function chevron(path, extra = '') {
    const icon = svg('svg', { viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.5', 'aria-hidden': 'true', class: `ov-page-icon ${extra}`.trim() });
    icon.append(svg('path', { 'stroke-linecap': 'round', 'stroke-linejoin': 'round', d: path }));
    return icon;
  }
  // Width of a string in the page font, for labels that must not run into their neighbours.
  function measurerOf(root) {
    let context = null;
    try { context = document.createElement('canvas').getContext('2d'); } catch (_) { context = null; }
    const family = getComputedStyle(root).fontFamily || 'system-ui, sans-serif';
    return (value, weight = 400, size = 12) => {
      if (!context) return Array.from(value).reduce((width, char) => width + (char.charCodeAt(0) > 0x2e7f ? size : size * 0.58), 0);
      context.font = `${weight} ${size}px ${family}`;
      return context.measureText(value).width;
    };
  }
  // The longest start of the value that fits, followed by an ellipsis; the full text stays in the legend.
  function truncate(value, max, measure, weight, size = 12) {
    if (!(max > 0) || measure(value, weight, size) <= max) return value;
    const chars = Array.from(value);
    let low = 0, high = chars.length;
    while (low < high) {
      const mid = Math.ceil((low + high) / 2);
      if (measure(`${chars.slice(0, mid).join('')}…`, weight, size) <= max) low = mid; else high = mid - 1;
    }
    return `${chars.slice(0, low).join('')}…`;
  }

  // Order coloured categories for one column so that only validated pairs touch. When no order exists,
  // the arrangement that keeps the most money is used and the rest joins 其他.
  function safeOrder(flows) {
    if (flows.length < 2) return { kept: flows, dropped: [] };
    const ordered = [...flows].sort((a, b) => a.slot - b.slot);
    const subsets = [];
    for (let mask = 1; mask < (1 << ordered.length); mask++) {
      const members = ordered.filter((_, index) => mask & (1 << index));
      subsets.push({ mask, members, total: sum(members) });
    }
    subsets.sort((a, b) => a.total === b.total ? b.members.length - a.members.length || a.mask - b.mask : a.total < b.total ? 1 : -1);
    for (const subset of subsets) {
      const path = hamilton(subset.members);
      if (path) return { kept: path, dropped: ordered.filter(flow => !subset.members.includes(flow)) };
    }
    return { kept: [], dropped: ordered };
  }
  // Depth-first in slot order, so the documented slot order is the arrangement chosen whenever it is safe.
  function hamilton(flows) {
    const used = flows.map(() => false), path = [];
    function walk(previous) {
      if (path.length === flows.length) return true;
      for (let index = 0; index < flows.length; index++) {
        if (used[index] || (previous >= 0 && !TOUCH_OK[flows[previous].slot].includes(flows[index].slot))) continue;
        used[index] = true; path.push(index);
        if (walk(index)) return true;
        path.pop(); used[index] = false;
      }
      return false;
    }
    return walk(-1) ? path.map(index => flows[index]) : null;
  }

  // Period totals are independent of the page of entries. The overview uses these
  // same integer-fen parsers, without constructing the cash-flow diagram.
  function periodTotals(data, detail) {
    return {
      income: toFen(data.summary?.income), expense: toFen(data.summary?.expense), net: toSignedFen(data.summary?.net),
      actualExpense: detail ? toFen(data.summary?.actual_expense) : null,
      actualNet: detail ? toSignedFen(data.summary?.actual_net) : null,
    };
  }

  // Everything the diagram and the legend need, in integer fen. Invalid amounts never become zero:
  // they mark the data as not drawable and are reported instead. The discounted `actual` figures are
  // management-only annotations: `detail` is the same gate the ledger rows use, and nothing here ever
  // changes nominal totals or a ribbon's thickness.
  function buildModel(data, detail) {
    const labels = new Map(Object.entries(data.category_labels || {}));
    const labelOf = key => CATEGORIES.get(key)?.label || labels.get(key) || '待选分类';
    const coloured = { income: [], expense: [] }, neutral = { income: [], expense: [] };
    const problems = [];
    for (const side of ['income', 'expense']) {
      const rows = data.categories?.[side];
      if (!Array.isArray(rows)) { problems.push(`缺少${SIDE_LABELS[side]}分类`); continue; }
      for (const row of rows) {
        if (!row || typeof row !== 'object') { problems.push(`${SIDE_LABELS[side]}分类格式无法识别`); continue; }
        const key = text(row.category), amount = toFen(row.amount);
        if (amount === null) { problems.push(`${key || SIDE_LABELS[side]}的金额无法识别`); continue; }
        if (amount <= 0n) continue;
        const meta = CATEGORIES.get(key);
        const flow = { kind: 'category', side, key, label: labelOf(key), amount, actualAmount: detail && side === 'expense' ? toFen(row.actual_amount) : null };
        if (meta?.side === side && meta.slot) coloured[side].push({ ...flow, slot: meta.slot });
        else neutral[side].push(flow);
      }
    }
    function flowsFor(side) {
      // Only the six fixed expense slots ever enter the subset search, never custom categories.
      const { kept, dropped } = safeOrder(coloured[side]);
      const rest = [...neutral[side], ...dropped.map(flow => ({ ...flow, slot: null }))];
      if (kept.length + rest.length <= MAX_CATEGORY_FLOWS) return [...kept, ...rest];
      const cutoff = MAX_CATEGORY_FLOWS - kept.length - 1;
      const members = rest.slice(cutoff);
      // A grouped row can only state one actual figure, and only when every member carries its own.
      const actualAmount = detail && side === 'expense' && members.every(member => member.actualAmount !== null)
        ? members.reduce((total, member) => total + member.actualAmount, 0n) : null;
      return [...kept, ...rest.slice(0, cutoff), { kind: 'group', side, members, label: `更多分类（${members.length}）`, amount: sum(members), actualAmount }];
    }
    const left = flowsFor('income'), right = flowsFor('expense');
    const incomeTotal = sum(left), expenseTotal = sum(right), balance = incomeTotal - expenseTotal;
    // The actual-expense total is complete only when every expense category carries its figure.
    const expenseFlows = right.filter(flow => flow.kind !== 'balance');
    const localActualTotal = detail && expenseFlows.length > 0 && expenseFlows.every(flow => flow.actualAmount !== null)
      ? expenseFlows.reduce((total, flow) => total + flow.actualAmount, 0n) : null;
    if (balance < 0n) left.push({ kind: 'balance', side: 'income', label: '资金缺口', amount: -balance });
    if (balance > 0n) right.push({ kind: 'balance', side: 'expense', label: '盈余', amount: balance });
    const { actualExpense: serverActualExpense, actualNet: serverActualNet, ...server } = periodTotals(data, detail);
    const summary = server.income === null || server.expense === null || server.net === null ? { income: incomeTotal, expense: expenseTotal, net: balance } : server;
    summary.actualExpense = serverActualExpense !== null ? serverActualExpense : localActualTotal;
    summary.actualNet = serverActualNet !== null ? serverActualNet : (summary.actualExpense !== null ? summary.income - summary.actualExpense : null);
    const mismatch = server.net !== null && (server.income !== incomeTotal || server.expense !== expenseTotal);
    const diagramActualExpense = localActualTotal !== null ? localActualTotal : (!mismatch || expenseFlows.length === 0 ? serverActualExpense : null);
    const actualBalance = detail && diagramActualExpense !== null ? incomeTotal - diagramActualExpense : null;
    return {
      // The cash that passed through the pool: the larger side, which the balancing flow tops up.
      through: incomeTotal > expenseTotal ? incomeTotal : expenseTotal,
      left, right, incomeTotal, expenseTotal, balance, summary, mismatch, problems, labelOf,
      actualExpenseTotal: summary.actualExpense,
      actualBalance,
      drawable: !problems.length && (incomeTotal > 0n || expenseTotal > 0n),
      colourOf(side, key) {
        const slot = column(side).find(flow => flow.key === key)?.slot;
        return slot ? `ov-slot-${slot}` : 'ov-other';
      },
    };
    function column(side) { return side === 'income' ? left : right; }
  }

  // Thickness of each flow in whole pixels. The shares come from integer arithmetic; leftover pixels go
  // to the largest flows, so a column always fills its height exactly and both sides stay conserved.
  function stack(flows, height) {
    if (!flows.length) return [];
    const inner = height - GAP * (flows.length - 1), total = sum(flows);
    const heights = flows.map(flow => Number((BigInt(inner) * flow.amount) / total));
    let rest = inner - heights.reduce((a, b) => a + b, 0);
    const bySize = flows.map((flow, index) => index).sort((a, b) => flows[a].amount === flows[b].amount ? a - b : flows[a].amount < flows[b].amount ? 1 : -1);
    for (const index of bySize) { if (rest <= 0) break; heights[index]++; rest--; }
    // A visible minimum: the largest flows lend the pixels (the plot always has room for it).
    for (let guard = 0; guard < flows.length * MIN_FLOW; guard++) {
      const small = heights.map((h, index) => (h < MIN_FLOW ? index : -1)).filter(index => index >= 0);
      if (!small.length) break;
      let deficit = small.reduce((total, index) => total + MIN_FLOW - heights[index], 0);
      for (const index of small) heights[index] = MIN_FLOW;
      while (deficit > 0) {
        let donor = 0;
        for (let index = 1; index < heights.length; index++) if (heights[index] > heights[donor]) donor = index;
        if (heights[donor] <= MIN_FLOW) break;
        heights[donor]--; deficit--;
      }
    }
    let y = 0;
    return flows.map((flow, index) => { const segment = { flow, y0: y, y1: y + heights[index] }; y += heights[index] + GAP; return segment; });
  }

  // The sync states are those helper/operations.py records; `last_complete_at` only moves on a complete scan.
  function basisText(sync, timezone) {
    const cutoff = formatTime(sync.last_complete_at, timezone);
    switch (sync.state) {
      case 'never': return '记账口径：手工录入 · 订单尚未同步';
      case 'disabled': return cutoff ? `记账口径：手工录入 · 在线支付已关闭，已核实订单截至 ${cutoff}` : '记账口径：手工录入 · 在线支付已关闭';
      case 'ok': return `记账口径：手工录入 + 已同步订单${cutoff ? `（截至 ${cutoff}）` : ''}`;
      case 'failed': return cutoff ? `订单同步失败，合计沿用截至 ${cutoff} 的订单` : '订单同步失败，合计暂不含订单';
      default: return '订单同步状态未知，合计可能不完整';
    }
  }
  // True when the period runs past the last complete order sync, so later orders may be missing.
  function coveragePending(sync, period, timezone) {
    if (!['ok', 'failed'].includes(sync.state) || !sync.last_complete_at) return false;
    const last = new Date(sync.last_complete_at);
    if (!Number.isFinite(last.getTime())) return false;
    const end = period.length === 7 ? period : `${period}-12`;
    return monthKey(last, timezone) <= end;
  }

  window.helperOperationsView = function helperOperationsView(container, { request, admin = false, publicPage = false, actions = {}, period, timezone } = {}) {
    if (!(container instanceof Element) || typeof request !== 'function') throw new Error('Operations view requires a container and a request function');
    let destroyed = false, chart = null, sequence = 0, pending = null, busy = false;
    const now = new Date();
    const state = { period: validPeriod(period) || monthKey(now, timezone), page: 1, pageSize: DEFAULT_PAGE_SIZE, timezone: timezone || '', result: null };
    // The embedded page (`publicPage`) shows the public ledger to everyone, administrators included.
    // The private columns belong to the management console alone, and no field of a response switches
    // them on. A public ledger also right-aligns its amount heading (operations-view.css).
    const detail = admin && !publicPage;
    const root = el('section', { class: detail ? 'helper-ops' : 'helper-ops is-public', 'aria-label': publicPage ? '站点收支公开' : '运营流水' });
    const phones = window.matchMedia('(max-width: 639px)');
    const toolbar = el('div', { class: 'ov-toolbar' });
    const description = publicPage ? el('header', { class: 'ov-intro' },
      el('h2', { class: 'ov-heading' }, '站点收支公开'),
      el('p', {}, '本站以覆盖运行成本为目标，不以盈利为目的。这里公开已记账的充值收入，以及模型订阅、服务器、电费和手续费等支出。'))
      : el('p', { class: 'ov-muted' }, '按记账日期查看收支；未付款预算不计入合计。');
    const basis = el('p', { class: 'ov-basis' });
    const feedback = el('p', { class: 'ov-feedback', role: 'status', 'aria-live': 'polite', hidden: true });
    const alertBox = el('div', { class: 'ov-error', role: 'alert', hidden: true });
    const body = el('div', { class: 'ov-body' });
    const flowCard = el('section', { class: 'card ov-flow-card', 'aria-label': '期间现金流' });
    const listCard = el('section', { class: 'card ov-list-card', 'aria-label': '收支明细' });
    const unresolvedCard = el('section', { class: 'card ov-unresolved-card', 'aria-label': '待核对订单' });
    root.append(description, toolbar, basis, feedback, alertBox, body);
    body.append(el('div', { class: 'card ov-loading' }, el('span', { class: 'spinner', role: 'status', 'aria-label': '加载中' })));
    container.replaceChildren(root);
    // The page font is read once the view is in the document, so labels are measured with the font they get.
    const measure = measurerOf(root);
    const active = () => !destroyed && container.isConnected;

    function setFeedback(message) {
      feedback.textContent = message;
      feedback.hidden = !message;
    }
    // The actual (discounted) expense annotation, strictly management-only: the public page never
    // renders it even if a response carries the figure. A zero is real data, not a missing value.
    function actualHint(fen) {
      if (!detail || typeof fen !== 'bigint') return null;
      return el('span', { class: 'ov-actual', title: `实际支出：${money(fen)}` }, `（${money(fen)}）`);
    }
    function actualBalanceText(nominalNet, actualNet, { signedMode = false } = {}) {
      if (!detail || typeof actualNet !== 'bigint') return null;
      if (signedMode) {
        if (nominalNet < 0n && actualNet > 0n) return { text: `（折后结余 ${signed(actualNet)}）`, title: `折后实际净现金流：${signed(actualNet)}` };
        if (nominalNet > 0n && actualNet < 0n) return { text: `（折后缺口 ${signed(actualNet)}）`, title: `折后实际净现金流：${signed(actualNet)}` };
        if (nominalNet !== 0n && actualNet === 0n) return { text: '（折后持平 ¥0.00）', title: '折后实际净现金流：¥0.00' };
        return { text: `（${signed(actualNet)}）`, title: `折后实际净现金流：${signed(actualNet)}` };
      }
      if (nominalNet < 0n) {
        if (actualNet < 0n) return { text: `（${money(-actualNet)}）`, title: `折后实际资金缺口：${money(-actualNet)}` };
        if (actualNet === 0n) return { text: '（折后持平）', title: '折后实际收支平衡：¥0.00' };
        return { text: `（折后结余 ${money(actualNet)}）`, title: `折后实际结余：${money(actualNet)}` };
      }
      if (nominalNet > 0n) {
        if (actualNet > 0n) return { text: `（${money(actualNet)}）`, title: `折后实际结余：${money(actualNet)}` };
        if (actualNet === 0n) return { text: '（折后持平）', title: '折后实际收支平衡：¥0.00' };
        return { text: `（折后缺口 ${money(-actualNet)}）`, title: `折后实际资金缺口：${money(-actualNet)}` };
      }
      if (actualNet === 0n) return { text: '（¥0.00）', title: '折后实际收支平衡：¥0.00' };
      if (actualNet > 0n) return { text: `（折后结余 ${money(actualNet)}）`, title: `折后实际结余：${money(actualNet)}` };
      return { text: `（折后缺口 ${money(-actualNet)}）`, title: `折后实际资金缺口：${money(-actualNet)}` };
    }
    function actualBalanceHint(nominalNet, actualNet) {
      const pair = actualBalanceText(nominalNet, actualNet);
      return pair ? el('span', { class: 'ov-actual', title: pair.title }, pair.text) : null;
    }
    function actualNetHint(nominalNet, actualNet) {
      const pair = actualBalanceText(nominalNet, actualNet, { signedMode: true });
      return pair ? el('span', { class: 'ov-actual', title: pair.title }, pair.text) : null;
    }
    // A failed load clears the period's content: stale figures under a newly chosen period would mislead.
    function showError(failure) {
      chart?.observer.disconnect(); chart = null;
      state.result = null;
      body.replaceChildren();
      unresolvedCard.replaceChildren();
      basis.textContent = '';
      alertBox.textContent = text(failure?.message) || '收支数据读取失败，请稍后重试。';
      alertBox.hidden = false;
    }
    async function load() {
      if (destroyed) return;
      const current = ++sequence;
      alertBox.hidden = true;
      body.classList.add('is-loading'); body.setAttribute('aria-busy', 'true');
      let data;
      try {
        data = await request(new URLSearchParams({ period: state.period, page: String(state.page), page_size: String(state.pageSize) }));
      } catch (failure) {
        if (current === sequence && active()) showError(failure);
        return;
      } finally {
        if (current === sequence) { body.classList.remove('is-loading'); body.removeAttribute('aria-busy'); }
      }
      if (current !== sequence || !active()) return;
      try { draw(data); } catch (failure) {
        // A response the view cannot make sense of is reported in fixed words; the cause stays in the console.
        console.error(failure);
        showError(new Error('收支数据无法展示，请稍后重试。'));
      }
    }
    function refresh() {
      if (destroyed) return Promise.resolve();
      if (!pending) pending = load().finally(() => { pending = null; });
      return pending;
    }
    async function run(name, ...args) {
      if (busy || typeof actions[name] !== 'function') return;
      busy = true; setFeedback('');
      try {
        const outcome = await actions[name](...args);
        if (outcome !== false) await refresh();
      } catch (failure) {
        if (active()) setFeedback(text(failure?.message) || '操作未完成，请稍后重试。');
      } finally { busy = false; }
    }

    function draw(data) {
      if (!data || typeof data !== 'object' || !Array.isArray(data.items)) throw new Error('收支数据响应不完整，请稍后重试。');
      if (typeof data.timezone === 'string' && data.timezone && data.timezone.length <= 64) state.timezone = data.timezone;
      state.period = validPeriod(data.period) || state.period;
      const total = Number.isSafeInteger(data.total) && data.total >= 0 ? data.total : data.items.length;
      const pages = Math.max(1, Math.ceil(total / state.pageSize));
      if (state.page > pages) { state.page = pages; return load(); }
      const model = buildModel(data, detail);
      state.result = data;
      const sync = data.sync && typeof data.sync === 'object' ? data.sync : {};
      const review = Number.isSafeInteger(sync.review_count) && sync.review_count > 0 ? sync.review_count : 0;
      toolbar.replaceChildren(...periodControls(), el('div', { class: 'ov-actions' }, shortcuts(review)));
      basis.replaceChildren(basisLine(sync, review, model, detail));
      drawFlow(model);
      drawList(data, model, total, detail);
      drawUnresolved(data, sync, detail);
    }
    function periodControls() {
      const [year, month] = state.period.split('-'), current = Number(year);
      const yearSelect = el('select', { class: 'ov-select', 'aria-label': '年', onchange: event => changePeriod(month ? `${event.target.value}-${month}` : event.target.value) },
        Array.from({ length: 6 }, (_, index) => el('option', { value: String(current - 4 + index) }, `${current - 4 + index} 年`)));
      yearSelect.value = year;
      const monthSelect = el('select', { class: 'ov-select', 'aria-label': '月', onchange: event => changePeriod(event.target.value ? `${year}-${event.target.value}` : year) },
        el('option', { value: '' }, '全年'), Array.from({ length: 12 }, (_, index) => el('option', { value: String(index + 1).padStart(2, '0') }, `${index + 1} 月`)));
      monthSelect.value = month || '';
      return [yearSelect, monthSelect];
    }
    function changePeriod(next) {
      if (!validPeriod(next) || next === state.period) return;
      state.period = next; state.page = 1; load();
    }
    // Write shortcuts belong to the host; each receives the loaded result (and the row for row actions).
    function shortcuts(review) {
      if (!detail) return [];
      const items = [];
      if (typeof actions.create === 'function') items.push(el('button', { type: 'button', class: 'btn btn-primary btn-sm', onclick: () => run('create', state.result) }, '记一笔'));
      if (typeof actions.importBill === 'function') items.push(el('button', { type: 'button', class: 'btn btn-secondary btn-sm', onclick: () => run('importBill') }, '导入账单'));
      if (typeof actions.sync === 'function') items.push(el('button', { type: 'button', class: 'btn btn-secondary btn-sm', onclick: () => run('sync', state.result) }, '同步订单'));
      if (review && typeof actions.review === 'function') items.push(el('button', { type: 'button', class: 'btn btn-secondary btn-sm', onclick: () => run('review', { period: state.period, count: review }, state.result) }, `查看待核对 ${review} 笔`));
      return items;
    }
    function basisLine(sync, review, model, detail) {
      const parts = [`统计期间 ${periodLabel(state.period)}`, basisText(sync, state.timezone)];
      // The server's fixed reason is for administrators only; no upstream text is ever shown.
      if (detail && sync.state !== 'ok' && typeof sync.error_text === 'string' && sync.error_text) parts.push(sync.error_text);
      if (coveragePending(sync, state.period, state.timezone)) parts.push('该期间的订单可能尚未同步');
      if (model.mismatch) parts.push('分类合计与总计不一致，图按分类合计绘制');
      const line = el('span', {}, parts.join(' · '));
      if (!review) return line;
      return el('span', {}, line, ' · ', el('span', { class: 'pill amber' }, `待核对 ${review} 笔`));
    }

    function drawFlow(model) {
      hideTip();
      chart?.observer.disconnect(); chart = null;
      const annual = state.result.annual_summary;
      flowCard.replaceChildren(annualStats(annual));
      if (state.period.length !== 4) flowCard.append(el('h3', { class: 'ov-period-title' }, `${periodLabel(state.period)}收支`));
      if (state.period.length !== 4 || !annual) flowCard.append(stats(model));
      if (!model.drawable) { flowCard.append(fallback(model)); body.replaceChildren(flowCard); return; }
      const frame = el('div', { class: 'ov-chart' });
      const canvas = svg('svg', { class: 'ov-svg', role: 'group', 'aria-label': '期间现金流：收入分类、现金池与支出分类' });
      frame.append(canvas);
      flowCard.append(frame, legend(model));
      body.replaceChildren(flowCard);
      const instance = chart = { frame, canvas, model, tip: null, frameId: 0 };
      // The diagram is laid out in real pixels so that its text keeps its size; a resize lays it out again.
      instance.observer = new ResizeObserver(() => { cancelAnimationFrame(instance.frameId); instance.frameId = requestAnimationFrame(() => renderChart(instance)); });
      instance.observer.observe(frame);
      renderChart(instance);
    }
    function annualStats(summary) {
      const year = Number(state.period.slice(0, 4));
      const section = el('section', { class: 'ov-annual', 'aria-label': `${year} 年度收支` }, el('h3', { class: 'ov-heading' }, `${year} 年度收支`));
      const income = toFen(summary?.income), expense = toFen(summary?.expense);
      const actualExpense = detail ? toFen(summary?.actual_expense) : null;
      if (summary?.year !== year || !Number.isSafeInteger(summary.count) || summary.count < 0 || income === null || expense === null) {
        section.append(el('p', { class: 'ov-muted' }, '全年汇总暂不可用')); return section;
      }
      if (!summary.count) { section.append(el('p', { class: 'ov-muted' }, '本年度暂无已记账流水')); return section; }
      const net = income - expense;
      const serverActualNet = detail ? toSignedFen(summary?.actual_net) : null;
      const actualNet = serverActualNet !== null ? serverActualNet : (actualExpense !== null ? income - actualExpense : null);
      section.append(el('dl', { class: 'ov-year-values' }, statTile('已记账收入', income, 'income'), statTile('已记账支出', expense, 'expense', money, actualHint(actualExpense)),
        statTile(net > 0n ? '已记账结余' : net < 0n ? '资金缺口' : '收支平衡', net < 0n ? -net : net, net < 0n ? 'deficit' : '', money, actualBalanceHint(net, actualNet))),
        el('p', { class: 'ov-muted' }, '年度差额是已记账收入减支出，未扣除用户尚未使用的充值余额，不代表利润或可支配资金。'));
      return section;
    }
    function statTile(label, amount, tone, format = money, extra = null) {
      return el('div', { class: 'ov-stat' }, el('dt', { class: 'ov-stat-label' }, label),
        el('dd', { class: `ov-stat-value${amount && tone ? ` ov-${tone}` : ''}` }, format(amount), extra));
    }
    function stats(model) {
      const { income, expense, net, actualExpense, actualNet } = model.summary;
      return el('dl', { class: 'ov-stats' }, statTile('收入', income, 'income'), statTile('支出', expense, 'expense', money, actualHint(actualExpense)),
        statTile('净现金流', net, net < 0n ? 'deficit' : '', signed, actualNetHint(net, actualNet)));
    }
    // Without trustworthy numbers the figure is not drawn: the recorded net is stated and the gap named.
    function fallback(model) {
      const empty = !model.problems.length && !model.left.length && !model.right.length;
      return el('div', { class: 'ov-fallback', role: 'status' },
        el('p', { class: 'ov-fallback-net' }, empty ? '该期间暂无收支记录' : ['已记账净现金流 ', signed(model.summary.net), actualNetHint(model.summary.net, model.summary.actualNet)]),
        empty ? null : el('p', { class: 'ov-muted' }, '数据待核对，暂不绘制现金流图', model.problems.length ? `：${model.problems.join('、')}` : ''));
    }
    // A balancing amount on the left is a deficit, never an income category.
    const isDeficit = flow => flow.kind === 'balance' && flow.side === 'income';
    function legend(model) {
      const table = (title, column) => el('table', { class: 'ov-breakdown' },
        el('caption', {}, title),
        el('thead', {}, el('tr', {}, el('th', { scope: 'col' }, '分类'), el('th', { scope: 'col', class: 'ov-num' }, '金额'))),
        el('tbody', {}, column.map(flow => {
          const name = el('span', { class: 'ov-breakdown-name' }, flow.label);
          if (flow.members) return el('tr', {}, el('td', { colspan: '2' }, el('details', { class: 'ov-more' },
            el('summary', {}, name, el('span', { class: 'ov-num ov-strong' }, money(flow.amount), actualHint(flow.actualAmount))),
            el('dl', {}, flow.members.map(member => el('div', {}, el('dt', {}, member.label), el('dd', { class: 'ov-num' }, money(member.amount), actualHint(member.actualAmount))))))));
          const hint = flow.kind === 'balance' ? actualBalanceHint(model.balance, model.actualBalance) : actualHint(flow.actualAmount);
          return el('tr', {}, el('td', {}, el('span', { class: `ov-swatch ${colourClass(flow)}`, 'aria-hidden': 'true' }), name),
            el('td', { class: isDeficit(flow) ? 'ov-num ov-deficit' : 'ov-num ov-strong' }, money(flow.amount), hint));
        })));
      const balance = model.balance !== 0n;
      return el('div', { class: 'ov-legend' },
        el('div', {}, table('收入', model.left)),
        el('div', {}, table('支出', model.right)),
        balance ? el('p', { class: 'ov-muted ov-legend-note' }, '盈余与资金缺口是使收支相抵的差额，不计入收入或支出') : null);
    }
    const colourClass = flow => flow.kind === 'balance' ? 'ov-balance' : flow.slot ? `ov-slot-${flow.slot}` : 'ov-other';

    // SVG elements have no `hidden` property: the attribute itself is toggled.
    function hideTip() { chart?.tip?.setAttribute('hidden', ''); }
    function renderChart(instance) {
      if (!instance || instance !== chart || destroyed) return;
      hideTip();
      const { frame, canvas, model } = instance;
      const width = Math.floor(frame.getBoundingClientRect().width);
      if (!(width > 0)) return;
      const W = Math.max(232, width);
      // Labels stack name over amount on a narrow card; one line of 12px text is 17px tall.
      const twoLine = W < 560, labelBox = twoLine ? 36 : 18;
      const top = 42, pad = 4, labelGap = 6, minSpan = 44;
      const n = Math.max(model.left.length, model.right.length);
      const H = Math.min(384, Math.max(176, n * (labelBox + 10) + 12));
      const left = stack(model.left, H), right = stack(model.right, H);
      const amountOf = flow => `¥${yuan(flow.amount)}`;
      const amountWeight = flow => isDeficit(flow) ? 700 : 400;
      // The actual-expense and actual-balance suffixes are measured and drawn in a smaller, lighter
      // step than the amount. Base widths (without suffixes) take priority on both sides so optional
      // annotations never squeeze nominal amounts or leave dead space when a suffix cannot fit.
      const actualTextOf = flow => {
        if (!detail) return '';
        if (flow.kind === 'balance') return actualBalanceText(model.balance, model.actualBalance)?.text || '';
        return flow.side === 'expense' && typeof flow.actualAmount === 'bigint' ? `（${money(flow.actualAmount)}）` : '';
      };
      const baseWidth = flow => twoLine
        ? Math.max(measure(flow.label, 500), measure(amountOf(flow), amountWeight(flow)))
        : measure(`${flow.label} `, 500) + measure(amountOf(flow), amountWeight(flow));
      const fullWidth = flow => twoLine
        ? Math.max(measure(flow.label, 500), measure(amountOf(flow), amountWeight(flow)) + measure(actualTextOf(flow), 400, 10.5))
        : measure(`${flow.label} `, 500) + measure(amountOf(flow), amountWeight(flow)) + measure(actualTextOf(flow), 400, 10.5);
      const leftBase = Math.max(0, ...left.map(segment => baseWidth(segment.flow)));
      const leftFull = Math.max(0, ...left.map(segment => fullWidth(segment.flow)));
      const rightBase = Math.max(0, ...right.map(segment => baseWidth(segment.flow)));
      const rightFull = Math.max(0, ...right.map(segment => fullWidth(segment.flow)));
      const room = W - 2 * pad - 3 * NODE_WIDTH - 2 * minSpan - 2 * labelGap;
      let leftWant = leftFull, rightWant = rightFull;
      if (leftFull + rightFull > room) {
        if (leftBase + rightBase > room) {
          leftWant = leftBase;
          rightWant = rightBase;
        } else {
          leftWant = Math.max(leftBase, ...left.map(segment => fullWidth(segment.flow)).filter(w => w <= room - rightBase));
          rightWant = Math.max(rightBase, ...right.map(segment => fullWidth(segment.flow)).filter(w => w <= room - leftWant));
        }
      }
      const scale = leftWant + rightWant > room ? room / (leftWant + rightWant) : 1;
      // A few pixels of slack: a label measured on canvas must not be shortened by a rounding difference.
      const leftMax = Math.floor(leftWant * scale) + 3, rightMax = Math.floor(rightWant * scale) + 3;
      const leftX = pad + leftMax + labelGap, rightX = W - pad - rightMax - labelGap - NODE_WIDTH;
      const poolX = leftX + NODE_WIDTH + (rightX - leftX - 2 * NODE_WIDTH) / 2;
      placeLabels(left); placeLabels(right);

      const paint = svg('g', { class: 'ov-paint', 'aria-hidden': 'true' });
      const hits = svg('g', { class: 'ov-hits' });
      for (const segment of left) paint.append(ribbon(segment, leftX + NODE_WIDTH, poolX));
      for (const segment of right) paint.append(ribbon(segment, poolX + NODE_WIDTH, rightX));
      for (const segment of left) paint.append(node(segment, leftX));
      for (const segment of right) paint.append(node(segment, rightX));
      paint.append(svg('rect', { class: 'ov-node ov-pool', x: poolX, y: top, width: NODE_WIDTH, height: H, rx: 2 }));
      paint.append(svg('text', { class: 'ov-text', x: poolX + NODE_WIDTH / 2, y: top - 25, 'text-anchor': 'middle' }, '期间现金池'));
      paint.append(svg('text', { class: 'ov-text-2', x: poolX + NODE_WIDTH / 2, y: top - 7, 'text-anchor': 'middle' }, money(model.through)));
      for (const [column, x, anchor, max] of [[left, leftX - labelGap, 'end', leftMax], [right, rightX + NODE_WIDTH + labelGap, 'start', rightMax]]) {
        for (const segment of column) if (segment.labelY !== null) paint.append(...labelText(segment, x, anchor, max));
      }
      const tooltip = svg('g', { class: 'ov-tip', 'aria-hidden': 'true', hidden: true });
      for (const segment of left) hits.append(hit(segment, ribbonPath(leftX + NODE_WIDTH, poolX, segment), (leftX + NODE_WIDTH + poolX) / 2));
      hits.append(hit({ flow: { kind: 'pool', amount: model.through }, y0: 0, y1: H }, null, poolX + NODE_WIDTH / 2));
      for (const segment of right) hits.append(hit(segment, ribbonPath(poolX + NODE_WIDTH, rightX, segment), (poolX + NODE_WIDTH + rightX) / 2));
      canvas.replaceChildren(paint, hits, tooltip);
      canvas.setAttribute('viewBox', `0 0 ${W} ${top + H + 6}`);
      canvas.setAttribute('width', String(W)); canvas.setAttribute('height', String(top + H + 6));
      instance.tip = tooltip;

      // Labels sit at the centre of their ribbon. The largest flows claim their place first; a label
      // that would collide is left to the legend and the tooltip rather than pushed off its ribbon.
      function placeLabels(column) {
        const placed = [];
        const order = column.map((segment, index) => ({ segment, index })).sort((a, b) => a.segment.flow.amount === b.segment.flow.amount ? a.index - b.index : a.segment.flow.amount < b.segment.flow.amount ? 1 : -1);
        for (const { segment } of order) {
          const half = labelBox / 2 + 1;
          const cy = clamp((segment.y0 + segment.y1) / 2 + top, top + half, top + H - half);
          if (placed.some(box => cy - half < box.bottom + 2 && box.top - 2 < cy + half)) { segment.labelY = null; continue; }
          segment.labelY = cy; placed.push({ top: cy - half, bottom: cy + half });
        }
      }
      // A ribbon of constant thickness: cubic sides bend from the node's edge to the pool's edge.
      function ribbonPath(x0, x1, segment) {
        const cx = (x0 + x1) / 2, a0 = top + segment.y0, b0 = top + segment.y1, a1 = a0, b1 = b0;
        return `M${x0},${a0}C${cx},${a0} ${cx},${a1} ${x1},${a1}L${x1},${b1}C${cx},${b1} ${cx},${b0} ${x0},${b0}Z`;
      }
      function ribbon(segment, x0, x1) {
        const painted = svg('path', { class: `ov-ribbon ${colourClass(segment.flow)}`, d: ribbonPath(x0, x1, segment) });
        segment.painted = painted;
        return painted;
      }
      function node(segment, x) {
        return svg('rect', { class: `ov-node ${colourClass(segment.flow)}`, x, y: top + segment.y0, width: NODE_WIDTH, height: Math.max(1, segment.y1 - segment.y0), rx: 2 });
      }
      function labelText(segment, x, anchor, max) {
        const flow = segment.flow, weight = amountWeight(flow);
        const suffix = actualTextOf(flow);
        const suffixWidth = suffix ? measure(suffix, 400, 10.5) : 0;
        const ellipsisW = measure('…', 500);
        // The nominal amount keeps its width first: it truncates against the whole label box, and the
        // suffix joins only when the remainder really holds it. The full pair always stays in the
        // tooltip and the legend, so a narrow label never trades amount digits for the annotation.
        const shownAmount = truncate(amountOf(flow), max, measure, weight);
        const amountW = measure(shownAmount, weight);
        const amountClass = isDeficit(flow) ? 'ov-chart-deficit' : 'ov-text-2';
        if (twoLine) {
          const shownSuffix = suffix && amountW + suffixWidth <= max ? svg('tspan', { class: 'ov-svg-actual' }, suffix) : null;
          const name = max >= ellipsisW ? truncate(flow.label, max, measure, 500) : '';
          return [
            svg('text', { class: 'ov-text', x, y: segment.labelY - 6, 'text-anchor': anchor }, name),
            svg('text', { class: amountClass, x, y: segment.labelY + 12, 'text-anchor': anchor }, shownAmount, shownSuffix),
          ];
        }
        // One line: keep the nominal amount and category name before adding the optional suffix;
        // if even an ellipsis does not fit alongside the amount, drop the name instead of overflowing.
        const spaceW = measure(' ', 500);
        const minName = Math.min(measure(flow.label, 500), measure('汉…', 500));
        const shownSuffix = suffix && max - amountW - suffixWidth - spaceW >= minName ? svg('tspan', { class: 'ov-svg-actual' }, suffix) : null;
        const nameBudget = max - amountW - (shownSuffix ? suffixWidth : 0) - spaceW;
        const name = nameBudget >= ellipsisW ? truncate(flow.label, nameBudget, measure, 500) : '';
        const line = svg('text', { class: 'ov-text', x, y: segment.labelY + 4, 'text-anchor': anchor });
        // Node.append stringifies null as the text "null": the suffix joins only when it is an element.
        line.append(document.createTextNode(name ? `${name} ` : ''), svg('tspan', { class: amountClass }, shownAmount), ...(shownSuffix ? [shownSuffix] : []));
        return [line];
      }
      // The hit area is the ribbon plus a margin around it, and it is the keyboard target. Hover and
      // focus show the same tooltip, which is part of the SVG and so needs no inline style.
      function hit(segment, d, tipX) {
        const target = d ? svg('path', { class: 'ov-hit', d })
          : svg('rect', { class: 'ov-hit', x: tipX - NODE_WIDTH / 2 - 3, y: top - 3, width: NODE_WIDTH + 6, height: H + 6 });
        segment.tipX = tipX;
        target.setAttribute('tabindex', '0'); target.setAttribute('role', 'img');
        target.setAttribute('aria-label', tipLines(segment).filter(Boolean).join('，'));
        const light = on => { segment.painted?.classList.toggle('is-active', on); };
        target.addEventListener('pointerenter', () => { light(true); showTip(segment); });
        target.addEventListener('pointerleave', () => { light(false); hideTip(); });
        target.addEventListener('focus', () => { light(true); segment.painted?.classList.add('is-focused'); showTip(segment); });
        target.addEventListener('blur', () => { light(false); segment.painted?.classList.remove('is-focused'); hideTip(); });
        target.addEventListener('keydown', event => { if (event.key === 'Escape') hideTip(); });
        return target;
      }
      function showTip(segment) {
        const lines = tipLines(segment).filter(Boolean), deficit = isDeficit(segment.flow);
        const valueWeight = deficit ? 700 : 600;
        const widths = lines.map((line, index) => measure(line, index ? 400 : valueWeight, index ? 12 : 13));
        const boxW = Math.min(260, W - 8, Math.max(...widths) + 20), boxH = lines.length * 17 + 12;
        const x = clamp(segment.tipX - boxW / 2, 4, W - boxW - 4);
        const y = clamp((segment.y0 + segment.y1) / 2 + top - boxH / 2, 2, top + H - boxH - 2);
        tooltip.replaceChildren(svg('rect', { class: 'ov-tip-box', x, y, width: boxW, height: boxH, rx: 6 }));
        lines.forEach((line, index) => tooltip.append(svg('text', { class: index ? 'ov-tip-line' : deficit ? 'ov-tip-value ov-tip-deficit' : 'ov-tip-value', x: x + 10, y: y + (index ? 21 + 17 * index : 18) },
          truncate(line, boxW - 20, measure, index ? 400 : valueWeight, index ? 12 : 13))));
        tooltip.removeAttribute('hidden');
      }
      function tipLines(segment) {
        const flow = segment.flow, side = SIDE_LABELS[flow.side];
        const actual = actualTextOf(flow);
        const value = money(flow.amount) + actual;
        if (flow.kind === 'pool') {
          const poolActual = detail && model.actualExpenseTotal !== null ? `（${money(model.actualExpenseTotal)}）` : '';
          return [value, '期间现金池', `收入 ${money(model.incomeTotal)} · 支出 ${money(model.expenseTotal)}${poolActual}`];
        }
        if (flow.kind === 'balance') return [value, `${flow.label} · ${flow.side === 'income' ? '支出超过收入' : '收入超过支出'}的差额`, '不计入收入或支出'];
        const share = percent(flow.amount, flow.side === 'income' ? model.incomeTotal : model.expenseTotal);
        return [value, `${flow.label} · ${side}`, share ? `占期间${side} ${share}` : ''];
      }
    }

    function drawList(data, model, total, detail) {
      const items = data.items.filter(item => item && typeof item === 'object' && (detail || !item.voided));
      // Who paid is management's column. The public ledger has the payment instead, by its canonical mark.
      const columns = ['日期与时间', '分类', '金额', ...(detail ? ['用户', '来源'] : []), '支付方式', '备注', ...(detail ? ['凭证', '操作'] : [])];
      const head = el('thead', {}, el('tr', {}, columns.map(label => el('th', { scope: 'col', class: label === '金额' ? 'ov-num' : undefined }, label))));
      const rows = el('tbody');
      if (!items.length) rows.append(el('tr', {}, el('td', { colspan: String(columns.length), class: 'ov-table-state' }, '该期间暂无收支记录')));
      for (const item of items) rows.append(listRow(item, model, detail));
      listCard.replaceChildren(el('div', { class: 'table-wrap' }, el('table', { class: 'table ov-table' }, head, rows)));
      const pager = pagination(total);
      if (pager) listCard.append(pager);
      body.append(listCard);
    }
    // The public projection names a subscription's dollars only when the book stored them, as an exact
    // string of two decimals. The CNY figure is never a source, the rate behind it is never shown, and
    // a row without one says so instead of showing a number that was not recorded. Phones (the same
    // boundary as the stylesheet) scroll the ledger sideways inside its card, so there the caption
    // folds in two and never widens the amount column past its CNY figures.
    function usdCaption(value) {
      const dollars = typeof value === 'string' && MONEY.test(value) ? `US$${value}` : null;
      if (phones.matches) return ['美元原额', dollars || '未提供'];
      return [dollars ? `美元原额 ${dollars}` : '美元原额未提供'];
    }
    // The public payment cell. Both parts come from the marks payment-icons.js knows: the id selects
    // a preset and the preset's own label is printed. Nothing else of the response reaches this cell,
    // so an id that is not known gets a dash (never the card mark) and no wording is ever echoed.
    function publicPayment(item) {
      const method = typeof paymentMethod === 'function' ? paymentMethod(item.payment_icon) : null;
      return el('td', { class: 'ov-payment' }, method ? el('span', { class: 'ov-payment-badge' }, paymentIcon(method.id), method.label) : '—');
    }
    function listRow(item, model, detail) {
      const amount = toFen(item.amount), key = text(item.category);
      const colour = model.colourOf(text(item.direction), key);
      // The stored category key and direction qualify an official subscription. A display label, a
      // platform or a note never does.
      const subscription = key === 'subscription' && item.direction === 'expense';
      // Only the server's public platform label qualifies a subscription. Never infer it from a note.
      const platform = subscription
        ? el('span', { class: 'ov-platform' }, el('span', { class: 'ov-platform-separator' }, ' · '),
          helperSubscriptionPlatform(item.subscription_platform, item.subscription_platform_label)) : null;
      // A voided record is listed by the management response for its trace; it is outside every total.
      const voided = item.voided === true;
      const actualAmount = detail && item.direction === 'expense' ? toFen(item.actual_amount) : null;
      // A USD expense with an actual figure pairs the original dollars with the discounted ones.
      // Without a recorded discount the pair falls back to the original amount, mirroring the CNY
      // annotation that repeats the nominal figure.
      const discountedOriginal = detail && item.direction === 'expense' && item.currency === 'USD' && actualAmount !== null
        ? (typeof item.discounted_original_amount === 'string' && MONEY.test(item.discounted_original_amount) ? item.discounted_original_amount : text(item.original_amount))
        : null;
      // These are already the site's calendar and clock. Don't reinterpret them in the browser zone.
      const minute = /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(text(item.paid_time)) ? ` ${item.paid_time}` : '';
      const note = el('td', { class: 'ov-note' }, text(item.note) || '—');
      const cells = [
        el('td', {}, item.date ? `${item.date}${minute}` : '—'),
        el('td', { class: 'ov-category' }, el('span', { class: `ov-dot ${colour}`, 'aria-hidden': 'true' }), model.labelOf(key), platform,
          !detail && item.planned === true ? el('small', { class: 'secondary' }, '按计划登记，未核实扣款') : null, voided ? el('span', { class: 'pill gray ov-pill' }, '已作废') : null),
        el('td', { class: 'ov-num ov-strong' }, amount === null ? text(item.amount) || '—' : el('span', {
          class: !voided && amount > 0n && ['income', 'expense'].includes(item.direction) ? `ov-${item.direction}` : undefined,
          title: item.direction === 'income' ? '收入' : item.direction === 'expense' ? '支出' : undefined,
        }, money(amount)), actualAmount !== null ? actualHint(actualAmount) : null, amount === null ? el('span', { class: 'pill gray ov-pill' }, '待核对') : null,
          // Management keeps its own original-currency line; the public list adds the subscription's
          // dollars under the same CNY amount. Neither line enters a total.
          detail && item.currency === 'USD' ? el('span', { class: 'secondary', title: `记账汇率：${text(item.cny_per_usd)} 元/美元` },
            discountedOriginal !== null ? `US$${text(item.original_amount)}（US$${discountedOriginal}）` : `US$${text(item.original_amount)}`) : null,
          !detail && subscription ? usdCaption(item.original_usd_amount).map(line => el('span', { class: 'secondary font-normal' }, line)) : null),
      ];
      // Who paid is a column of the management console alone. The public ledger names the payment
      // instead, by the mark and the label the server chose from its allowlist: never the saved
      // wording (`payment_method`), and never a name.
      if (!detail) cells.push(publicPayment(item), note);
      else {
        // The brand mark comes from payment-icons.js when the host page loads it; the label is the saved text.
        const source = text(item.source), identified = !voided && item.id !== undefined && item.id !== null && item.id !== '';
        const rowButton = (name, label) => typeof actions[name] === 'function' && identified
          ? el('button', { type: 'button', class: 'btn btn-secondary btn-sm', onclick: () => run(name, item, state.result) }, label) : null;
        cells.push(
          el('td', { class: 'ov-person' }, text(item.person) || '—'),
          el('td', {}, source ? SOURCE_LABELS[source] || source : '—', source === 'recurring_cost' ? el('span', { class: 'secondary' }, '按计划登记，未核实实际扣款') : null,
            item.order_id != null ? el('span', { class: 'secondary' }, `订单 #${item.order_id}`) : null),
          el('td', { class: 'ov-payment' }, item.payment_icon && text(item.payment_method)
            ? el('span', { class: 'inline-flex items-center gap-2' }, typeof paymentIcon === 'function' ? paymentIcon(item.payment_icon, 'h-5 w-5') : null, text(item.payment_method))
            : text(item.payment_method) || '—'),
          note, el('td', { class: 'ov-reference' }, text(item.reference) || '—'),
          el('td', { class: 'ov-row-actions' }, rowButton('edit', '编辑'), rowButton('void', '作废')));
      }
      return el('tr', { class: voided ? 'is-voided' : undefined }, cells);
    }
    // Orders the server could not book (currency, amount, refund, …) wait here for an administrator.
    function drawUnresolved(data, sync, detail) {
      if (!detail || !Array.isArray(data.unresolved)) return;
      const orders = data.unresolved.filter(item => item && typeof item === 'object');
      unresolvedCard.replaceChildren();
      if (!orders.length && !sync.review_count) return;
      const review = Number(sync.review_count) > orders.length ? ` · 共 ${Number(sync.review_count)} 笔，仅列出前 ${orders.length} 笔` : '';
      unresolvedCard.append(
        el('h3', { class: 'ov-unresolved-title' }, `待核对订单 ${orders.length}${review}`),
        el('p', { class: 'ov-muted' }, '请核对实际收付的币种和金额后登记，或确认无需入账'),
        orders.length ? el('div', { class: 'table-wrap' }, el('table', { class: 'table ov-table' },
          el('thead', {}, el('tr', {}, ['原因', '金额', '支付日期', '状态', '支付方式'].map(label => el('th', { scope: 'col' }, label)))),
          el('tbody', {}, orders.map(order => el('tr', {},
            el('td', { class: 'ov-note' }, text(order.review_text) || text(order.review) || '需核对实际人民币金额'),
            el('td', { class: 'ov-num' }, order.amount == null ? '—' : order.currency === 'CNY' ? `¥${text(order.amount)}` : `${text(order.amount)} ${text(order.currency) || '币种未知'}`),
            el('td', {}, text(order.paid_date) || '—'),
            el('td', {}, text(order.status) || '—'),
            el('td', {}, text(order.payment_type) || '—')))))) : null);
      body.append(unresolvedCard);
    }
    function pagination(total) {
      if (!(total > 0)) return null;
      const pageSize = state.pageSize, totalPages = Math.ceil(total / pageSize), current = Math.min(Math.max(1, state.page), totalPages);
      const go = page => { if (page >= 1 && page <= totalPages && page !== current) { state.page = page; load(); } };
      const size = el('select', { class: 'ov-select ov-page-size', 'aria-label': '每页条数', onchange: event => { state.pageSize = Number(event.target.value); state.page = 1; load(); } },
        PAGE_SIZES.map(value => el('option', { value: String(value) }, `${value} 条/页`)));
      size.value = String(pageSize);
      const strong = value => el('span', { class: 'ov-page-strong' }, String(value));
      const step = (label, target, path, extra) => el('button', { type: 'button', class: `ov-page-btn ov-page-step ${extra}`, 'aria-label': label, disabled: target < 1 || target > totalPages || target === current, onclick: () => go(target) },
        chevron(path), el('span', { class: 'ov-page-text' }, label));
      return el('div', { class: 'ov-pagination' },
        el('div', { class: 'ov-page-info' },
          el('p', { class: 'ov-page-summary' }, '显示第 ', strong((current - 1) * pageSize + 1), ' 到 ', strong(Math.min(current * pageSize, total)), ' 条，共 ', strong(total), ' 条'),
          el('label', { class: 'ov-page-size-wrap' }, el('span', { 'aria-hidden': 'true' }, '每页'), size)),
        el('nav', { class: 'ov-page-nav', 'aria-label': '分页' },
          step('上一页', current - 1, PAGE_PATHS.prev, 'is-prev'),
          visiblePages(current, totalPages).map(item => item === '…'
            ? el('span', { class: 'ov-page-ellipsis', 'aria-hidden': 'true' }, '…')
            : el('button', { type: 'button', class: `ov-page-btn ov-page-number${item === current ? ' is-active' : ''}`, 'aria-label': `第 ${item} 页`, 'aria-current': item === current ? 'page' : undefined, onclick: () => go(item) }, String(item))),
          step('下一页', current + 1, PAGE_PATHS.next, 'is-next')));
    }

    function destroy() {
      if (destroyed) return;
      destroyed = true; sequence++;
      chart?.observer.disconnect(); chart = null;
      phones.removeEventListener('change', refold);
      window.removeEventListener('pagehide', destroy);
    }
    // Crossing the phone boundary folds or joins the captions of what is already loaded; nothing is
    // requested. While a period or page is still loading, that response draws with the new boundary.
    function refold() { if (state.result && !body.classList.contains('is-loading') && root.isConnected) draw(state.result); }
    phones.addEventListener('change', refold);
    window.addEventListener('pagehide', destroy);
    const ready = load();
    return { refresh, ready, destroy };
  };

  window.helperOperationsView.period = { monthKey, totals: periodTotals, money, signed, basisText };

  function visiblePages(page, totalPages) {
    if (totalPages <= 7) return Array.from({ length: totalPages }, (_, index) => index + 1);
    const start = Math.max(2, page - 2), end = Math.min(totalPages - 1, page + 2);
    return [1, ...(start > 2 ? ['…'] : []), ...Array.from({ length: end - start + 1 }, (_, index) => start + index), ...(end < totalPages - 1 ? ['…'] : []), totalPages];
  }
})();
