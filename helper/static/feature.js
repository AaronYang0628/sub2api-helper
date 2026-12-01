'use strict';
// Tokens supplied by sub2api's custom-page URL are removed before any API call.
const params = new URLSearchParams(location.search);
const requestedTheme = params.get('theme');
// sub2api names a group in the viewer's interface language; ask for the same one it sends here.
const requestedLocale = params.get('lang') || '';
if (requestedTheme === 'dark' || requestedTheme === 'light') { document.documentElement.dataset.theme = requestedTheme; document.documentElement.classList.toggle('dark', requestedTheme === 'dark'); }
let loginToken = params.get('token') || '';
history.replaceState(null, '', location.pathname);
let portalSession = '';
const featureMain = document.querySelector('#feature-main');
const feature = location.pathname.split('/').filter(Boolean).pop();
const titles = { benchmark: '智商检测', pricing: '模型价格统计', ranking: '用户用量排名', catalog: '可用模型' };
function node(tag, attrs = {}, ...children) {
  const result = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') result.className = value;
    else if (key === 'value' || key === 'disabled') result[key] = value;
    else if (key.startsWith('on')) result.addEventListener(key.slice(2), value);
    else result.setAttribute(key, value === true ? '' : value);
  }
  children.flat(Infinity).forEach(child => { if (child !== undefined && child !== null && child !== false) result.append(child instanceof Node ? child : document.createTextNode(String(child))); });
  return result;
}
async function request(endpoint, method = 'GET', data) {
  const response = await fetch(`/_helper/api/portal${endpoint}`, { method, credentials: 'omit', redirect: 'error', headers: { ...(portalSession ? { 'X-Portal-Session': portalSession } : {}), ...(requestedLocale ? { 'X-Locale': requestedLocale } : {}), ...(data !== undefined ? { 'Content-Type': 'application/json' } : {}) }, ...(data !== undefined ? { body: JSON.stringify(data) } : {}) });
  let body; try { body = await response.json(); } catch (_) { body = null; }
  if (!response.ok) {
    const detail = body?.detail || body?.message || `请求失败 (${response.status})`;
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return body;
}
const PLATFORMS = new Set(['anthropic', 'openai', 'gemini', 'antigravity', 'grok', 'kimi', 'zhipu', 'deepseek', 'minimax', 'composite']);
const platformClass = value => PLATFORMS.has(String(value || '').toLowerCase()) ? String(value).toLowerCase() : 'default';
const groupBadge = group => node('span', { class: `helper-group-badge helper-group-${platformClass(group?.platform)}` }, group?.name || `分组 #${group?.id}`);
const num = value => Number(value || 0).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
const usd = (value, digits = 4) => `$${Number(value || 0).toFixed(digits)}`;
const unitPrice = value => value === null || value === undefined ? '—' : `$${Number(Number(value).toFixed(4))}`;
const isoDay = date => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
function presetRange(kind) {
  const end = new Date(), start = new Date(end);
  if (kind === 'month') start.setDate(1); else start.setDate(end.getDate() - (kind === '7' ? 6 : 29));
  return { start_date: isoDay(start), end_date: isoDay(end) };
}
const PRICE_KEYS = ['input', 'output', 'cache_read', 'cache_write'];
const PRICE_LABELS = ['输入', '输出', '缓存读', '缓存写'];
const PRICE_SPAN = PRICE_KEYS.length * 2 + 5;
const PRICING_FOOT = '单位：USD / 百万 Token。实际价 = 官方价 × 实际倍率（实付 ÷ 标准计费）。';
const BALANCE_HELP = '实际结余 = 实付费用 − 标准价。标准价 = Σ 各类 Token 用量 × 每百万 Token 单价；单价优先取公开价格库，未收录的模型取管理员补录的官方价。这是按当前单价的估算，不是供应商账单；有 Token 用量但缺少单价的类别按 0 计，结余偏高。红色为盈利，绿色为亏损。';
const marginColor = value => value > 0 ? 'text-red-600 dark:text-red-400' : value < 0 ? 'text-green-600 dark:text-green-400' : '';
const marginMoney = (value, digits) => value == null ? '—' : (value > 0 ? '+' : value < 0 ? '−' : '') + usd(Math.abs(value), digits);
function pricingHelp(id, lines) {
  return node('span', { class: 'group relative ml-1 inline-flex items-center align-middle' },
    node('button', { type: 'button', 'aria-label': '说明', 'aria-describedby': id },
      strokeIcon('M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z', 'h-4 w-4 cursor-help text-gray-400 transition-colors hover:text-primary-600 dark:text-gray-500 dark:hover:text-primary-400')),
    node('div', { id, role: 'tooltip', class: 'fv-help-bubble hidden group-hover:block group-focus-within:block rounded-lg bg-gray-900 p-3 text-xs leading-relaxed text-white shadow-xl ring-1 ring-white/10 dark:bg-gray-800' },
      lines.map(line => node('div', {}, line))));
}
function pricingSummary(summary) {
  const group = summary.scope === 'group', costs = summary.costs;
  const period = { day: '日', month: '月', year: '年' };
  const netHelp = group ? ['选择具体分组时不扣除固定成本；固定成本只在「全部分组」下按日期范围分摊后从结余中减去。']
    : ['净盈亏 = 实际结余 − 固定成本。固定成本 = Σ 成本项折合每月 × 所选天数 ÷ 30（日 ×30、月 ×1、年 ÷12）。',
      ...costs.map(item => `${item.name}：${usd(item.amount, 2)} /${period[item.period]} → ${usd(item.monthly, 2)} /月 → 本时段 ${usd(item.share, 2)}`),
      '成本项与补录官方价在 Helper 管理台「排名与奖励 → 定价与成本」维护。'];
  const estimate = summary.unpriced > 0 ? `${summary.unpriced} 个模型缺少参考价，未计入`
    : summary.estimated > 0 ? `${summary.estimated} 个模型按已知单价估算` : '按参考单价估算';
  const paidCaption = `${summary.rows} 个模型`;
  const tile = (label, amount, caption, help) => node('div', { class: 'card p-4 overflow-visible min-w-0 mb-0' },
    node('p', { class: 'text-xs font-medium text-gray-500 dark:text-gray-400' }, label, help),
    node('p', { class: `text-xl font-bold break-words ${help ? marginColor(amount) : ''}` }, help ? marginMoney(amount, 2) : amount == null ? '—' : usd(amount, 2)),
    node('p', { class: 'text-xs text-gray-500 dark:text-gray-400' }, caption));
  return node('div', { class: 'fv-pricing-stats grid grid-cols-2 gap-4 lg:grid-cols-4' },
    tile('实付费用', summary.actual_cost, paidCaption),
    tile('标准价（官方价）', summary.standard, '按参考单价估算'),
    tile('实际结余', summary.balance, estimate, pricingHelp('fv-balance-help', [BALANCE_HELP])),
    tile('净盈亏', group ? null : summary.net, group ? '选择「全部分组」后扣除固定成本' : `已扣除 ${costs.length} 项固定成本`, pricingHelp('fv-net-help', netHelp)));
}
// Public and manually supplied prices are whole-model alternatives, never mixed category by category.
function pricingRow(row, admin) {
  const custom = admin && row.price_source === 'custom';
  const reference = row.official ?? (custom ? row.custom : null);
  const margin = admin && row.balance > 0 ? ' fv-profit' : admin && row.balance < 0 ? ' fv-loss' : '';
  const diff = row.multiplier == null ? null : row.multiplier - 1;
  const paid = key => {
    const tone = diff === null || reference?.[key] == null ? '' : diff < -0.0005 ? 'fv-down' : diff > 0.0005 ? 'fv-up' : '';
    return node('td', { class: ['fv-num', 'fv-strong', tone].filter(Boolean).join(' ') }, unitPrice(row.actual?.[key]));
  };
  return node('tr', { class: `fv-pricing-row${margin}` },
    node('td', { class: 'fv-sticky-col fv-model-cell', title: row.model },
      node('div', { class: 'fv-model-name-wrap' }, node('span', { class: 'fv-model-name' }, row.model),
        custom ? node('span', { class: 'pill blue', title: '管理员补录：公开价格库未收录' }, '补录官方价') : !reference ? node('span', { class: 'pill gray' }, '未收录官方价') : null)),
    node('td', { class: 'fv-num', title: num(row.requests) }, compact(row.requests)),
    node('td', { class: 'fv-num', title: `总 Token ${num(row.total_tokens)} · 输入 ${num(row.input_tokens)} · 输出 ${num(row.output_tokens)} · 缓存读 ${num(row.cache_read_tokens)} · 缓存写 ${num(row.cache_write_tokens)}` }, compact(row.total_tokens)),
    node('td', { class: 'fv-num' }, admin && row.actual_cost == null ? '—' : usd(row.actual_cost)),
    PRICE_KEYS.map(key => node('td', { class: 'fv-num' }, unitPrice(reference?.[key]))),
    PRICE_KEYS.map(paid),
    node('td', { class: 'fv-num' }, row.multiplier !== null && row.multiplier !== undefined ? node('span', { class: 'pill blue' }, `×${Number(row.multiplier.toFixed(4))}`) : '—'),
    admin ? node('td', { class: 'fv-num' }, node('span', { class: marginColor(row.balance) }, marginMoney(row.balance, 4)),
      row.invalid ? node('span', { class: 'pill gray ml-1', title: '上游返回的用量或费用字段缺失或无效，未计入合计' }, '数据不全') : null,
      row.incomplete?.length ? node('span', { class: 'pill amber ml-1', title: row.incomplete.map(key => PRICE_LABELS[PRICE_KEYS.indexOf(key)] ?? key).join('、') }, '单价不全') : null) : null);
}
async function pricing(admin) {
  const state = { group_id: '', range: '30', page: 1, pageSize: 20, ...presetRange('30') };
  const controls = node('div', { class: 'fv-toolbar' });
  const output = node('div', { class: 'fv' });
  featureMain.replaceChildren(node('section', { class: 'fv' }, controls, output));
  let models = [], summary = null, sequence = 0;
  // Usage, official and paid prices each get a title over their own columns.
  const head = node('thead', {},
    node('tr', {},
      node('th', { rowspan: '2', class: 'fv-sticky-col', scope: 'col' }, '模型'),
      node('th', { colspan: '3', class: 'fv-group-head', scope: 'colgroup' }, '用量统计'),
      node('th', { colspan: '4', class: 'fv-group-head', scope: 'colgroup' }, '官方单价（$ / 1M）'),
      node('th', { colspan: '4', class: 'fv-group-head', scope: 'colgroup' }, '实际单价（$ / 1M）'),
      node('th', { rowspan: '2', class: 'fv-num', scope: 'col' }, '实际倍率'),
      admin ? node('th', { rowspan: '2', class: 'fv-num', scope: 'col' }, '实际结余') : null),
    node('tr', {}, ['请求数', '总 Token', '实付费用', ...PRICE_LABELS, ...PRICE_LABELS].map(label => node('th', { class: 'fv-num', scope: 'col' }, label))));
  const table = body => node('div', { class: 'fv-table-scroll' }, node('table', { class: 'table fv-table fv-pricing-table' }, head, body));
  const placeholder = content => node('tr', {}, node('td', { colspan: String(PRICE_SPAN + Number(admin)), class: 'fv-table-state' }, content));
  // The wide table scrolls sideways with its model column pinned; the page bar closes the card.
  function draw() {
    const pages = Math.max(1, Math.ceil(models.length / state.pageSize));
    state.page = Math.min(Math.max(1, state.page), pages);
    output.replaceChildren();
    if (admin && summary) output.append(pricingSummary(summary));
    if (!models.length) { output.append(node('p', { class: 'fv-muted' }, '当前条件下暂无使用记录')); return; }
    output.append(node('section', { class: 'card fv-pricing-card' },
      table(node('tbody', {}, models.slice((state.page - 1) * state.pageSize, state.page * state.pageSize).map(row => pricingRow(row, admin)))),
      pagination({ total: models.length, page: state.page, pageSize: state.pageSize,
        onPage: page => { state.page = page; draw(); },
        onPageSize: pageSize => { state.pageSize = pageSize; state.page = 1; draw(); } })),
      node('p', { class: 'fv-muted fv-foot' }, PRICING_FOOT, admin ? '结余按当前参考单价估算，不是供应商账单；红色为盈利，绿色为亏损。' : null));
  }
  output.replaceChildren(node('section', { class: 'card fv-pricing-card' }, table(node('tbody', {},
    placeholder(node('span', { class: 'spinner', role: 'status', 'aria-label': '加载中' }))))));
  function drawControls(groups) {
    const groupSelect = node('select', { class: 'fv-input', 'aria-label': '分组', onchange: event => { state.group_id = event.target.value; load(); } },
      node('option', { value: '' }, '全部分组'),
      groups.map(group => node('option', { value: String(group.id) }, group.name || `分组 #${group.id}`)));
    groupSelect.value = state.group_id;
    const rangeSelect = node('select', { class: 'fv-input', 'aria-label': '时间段', onchange: event => {
      state.range = event.target.value;
      if (state.range !== 'custom') Object.assign(state, presetRange(state.range));
      drawControls(groups); load();
    } }, [['7', '近 7 天'], ['30', '近 30 天'], ['month', '本月'], ['custom', '自定义']].map(([value, label]) => node('option', { value }, label)));
    rangeSelect.value = state.range;
    const date = key => node('input', { type: 'date', class: 'fv-input', 'aria-label': key === 'start_date' ? '开始日期' : '结束日期', value: state[key], onchange: event => { if (event.target.value) { state[key] = event.target.value; load(); } } });
    const current = groups.find(group => String(group.id) === state.group_id);
    controls.replaceChildren(...[groupSelect, current ? groupBadge(current) : null, rangeSelect, ...(state.range === 'custom' ? [date('start_date'), node('span', { class: 'fv-muted' }, '至'), date('end_date')] : [])].filter(Boolean));
  }
  async function load() {
    const current = ++sequence;
    // Every load follows a new group or date range, so the list is read from its first page again.
    state.page = 1;
    const query = new URLSearchParams({ start_date: state.start_date, end_date: state.end_date, ...(state.group_id ? { group_id: state.group_id } : {}) });
    try {
      const data = await request(`/models?${query}`);
      if (current !== sequence) return;
      drawControls(data.groups || []);
      models = Array.isArray(data.models) ? data.models : [];
      summary = data.summary;
      draw();
    } catch (error) { if (current === sequence) output.replaceChildren(node('p', { class: 'fv-error', role: 'alert' }, error.message)); }
  }
  drawControls([]);
  await load();
}
// Pagination mirrors upstream Pagination.vue (components/common/Pagination.vue): the range shown, the page
// size and page buttons with the first, the last and the pages around the current one. Nothing for an empty list.
const PAGE_SIZES = [10, 20, 50, 100];
const PAGER_PATHS = { prev: 'M15.75 19.5L8.25 12l7.5-7.5', next: 'M8.25 4.5l7.5 7.5-7.5 7.5' };
function visiblePages(page, totalPages) {
  if (totalPages <= 7) return Array.from({ length: totalPages }, (_, index) => index + 1);
  const start = Math.max(2, page - 2), end = Math.min(totalPages - 1, page + 2);
  return [1, ...(start > 2 ? ['…'] : []), ...Array.from({ length: end - start + 1 }, (_, index) => start + index), ...(end < totalPages - 1 ? ['…'] : []), totalPages];
}
function pagination({ total, page, pageSize, onPage, onPageSize }) {
  if (!(total > 0)) return null;
  const totalPages = Math.ceil(total / pageSize);
  const current = Math.min(Math.max(1, page), totalPages);
  const strong = text => node('span', { class: 'fv-page-strong' }, String(text));
  const size = node('select', { class: 'fv-input fv-page-size', 'aria-label': '每页条数', onchange: event => onPageSize(Number(event.target.value)) },
    PAGE_SIZES.map(value => node('option', { value: String(value) }, `${value} 条/页`)));
  size.value = String(pageSize);
  // Chevron buttons like upstream's desktop bar; the narrow bar keeps the words.
  const step = (label, target, path, extra) => node('button', { type: 'button', class: `fv-page-btn fv-page-step ${extra}`, 'aria-label': label, disabled: target < 1 || target > totalPages || target === current, onclick: () => { if (target >= 1 && target <= totalPages && target !== current) onPage(target); } },
    strokeIcon(path, 'fv-page-icon'), node('span', { class: 'fv-page-text' }, label));
  return node('div', { class: 'fv-pagination' },
    node('div', { class: 'fv-page-info' },
      node('p', { class: 'fv-page-summary' }, '显示第 ', strong((current - 1) * pageSize + 1), ' 到 ', strong(Math.min(current * pageSize, total)), ' 条，共 ', strong(total), ' 条'),
      node('label', { class: 'fv-page-size-wrap' }, node('span', { 'aria-hidden': 'true' }, '每页'), size)),
    node('nav', { class: 'fv-page-nav', 'aria-label': '分页' },
      step('上一页', current - 1, PAGER_PATHS.prev, 'is-prev'),
      visiblePages(current, totalPages).map(item => item === '…'
        ? node('span', { class: 'fv-page-ellipsis', 'aria-hidden': 'true' }, '…')
        : node('button', { type: 'button', class: `fv-page-btn fv-page-number${item === current ? ' is-active' : ''}`, 'aria-label': `第 ${item} 页`, 'aria-current': item === current ? 'page' : undefined, onclick: () => { if (item !== current) onPage(item); } }, String(item))),
      step('下一页', current + 1, PAGER_PATHS.next, 'is-next')));
}
// Ranking mirrors upstream's usage table (components/admin/usage/UserTokenRanking.vue) plus one reward column.
// Every Tailwind class stays in a full literal so the style build keeps it.
const RK_CARD = 'card mb-0';
const RK_TOOLBAR = 'flex flex-wrap items-center justify-between gap-3 border-b border-gray-100 px-4 py-3 dark:border-dark-700/50 sm:px-6';
const RK_NOTE = 'text-xs text-gray-400 dark:text-gray-500';
const RK_TOOLS = 'flex items-center gap-3';
const RK_SCROLL = 'overflow-x-auto';
const RK_TABLE = 'w-full min-w-max divide-y divide-gray-200 dark:divide-dark-700';
const RK_HEAD = 'bg-gray-50 dark:bg-dark-800';
const RK_TH_RANK = 'w-16 px-4 py-3 text-left text-xs font-medium uppercase tracking-wider text-gray-500 dark:text-dark-400 sm:px-6';
const RK_TH_USER = 'px-4 py-3 text-left text-xs font-medium uppercase tracking-wider text-gray-500 dark:text-dark-400';
const RK_TH_REWARD = 'px-4 py-3 text-left text-xs font-medium uppercase tracking-wider text-gray-500 dark:text-dark-400 whitespace-nowrap';
// The sortable th keeps the upstream typography; its button fills the cell and owns the colour and hover.
// Preflight resets text-transform on buttons, so the button repeats uppercase.
const RK_TH_SORT = 'p-0 text-xs font-medium uppercase tracking-wider';
const RK_SORT = 'block w-full cursor-pointer select-none whitespace-nowrap px-4 py-3 text-right text-xs font-medium uppercase tracking-wider transition-colors hover:bg-gray-100 dark:hover:bg-dark-700';
const RK_SORT_ON = 'text-primary-600 dark:text-primary-400';
const RK_SORT_OFF = 'text-gray-500 dark:text-dark-400';
const RK_BODY = 'divide-y divide-gray-200 bg-white dark:divide-dark-700 dark:bg-dark-900';
const RK_ROW = 'transition-colors hover:bg-gray-50 dark:hover:bg-dark-700/40';
const RK_RANK_CELL = 'px-4 py-3 sm:px-6';
const RK_MEDAL = 'inline-flex h-6 w-6 items-center justify-center rounded-full text-xs font-semibold';
const RK_MEDALS = ['bg-amber-100 text-amber-700 dark:bg-amber-500/20 dark:text-amber-400', 'bg-gray-200 text-gray-600 dark:bg-gray-500/20 dark:text-gray-300', 'bg-orange-100 text-orange-700 dark:bg-orange-500/20 dark:text-orange-400'];
const RK_PLAIN = 'inline-block w-6 text-center text-sm tabular-nums text-gray-400';
const RK_USER = 'max-w-[260px] truncate px-4 py-3 text-sm font-medium text-gray-700 dark:text-gray-200';
const RK_ME = 'badge badge-primary ml-1';
const RK_USER_ID = 'ml-1 font-normal text-gray-400 dark:text-gray-500';
const RK_NUM = 'whitespace-nowrap px-4 py-3 text-right text-sm tabular-nums text-gray-500 dark:text-gray-400';
const RK_TOTAL = 'whitespace-nowrap px-4 py-3 text-right text-sm font-medium tabular-nums text-gray-900 dark:text-gray-100';
const RK_COST = 'whitespace-nowrap px-4 py-3 text-right text-sm font-medium tabular-nums text-green-600 dark:text-green-400';
const RK_REWARD = 'whitespace-nowrap px-4 py-3 text-left text-sm';
const RK_PRIZE = 'badge badge-warning';
const RK_NONE = 'text-gray-400 dark:text-gray-500';
const RK_EMPTY = 'py-12 text-center text-sm text-gray-400';
const RK_LOADING = 'py-12 text-center';
const RK_COLUMNS = [['requests', '请求数'], ['input_tokens', '输入 Token'], ['output_tokens', '输出 Token'], ['cache_tokens', '缓存 Token'], ['total_tokens', '总 Token'], ['actual_cost', '费用']];
const RK_SPAN = RK_COLUMNS.length + 3;
// Upstream formatCompactNumber: 950, 1.2K, 18.3M, 1.1B.
const compact = value => { const n = Number(value) || 0; const [scale, unit] = n >= 1e9 ? [1e9, 'B'] : n >= 1e6 ? [1e6, 'M'] : n >= 1e3 ? [1e3, 'K'] : [1, '']; return unit ? (n / scale).toFixed(1) + unit : String(n); };
// zh-CN with numeric fields prints "11/30", so the Chinese order 11月30日 is assembled from the parts.
function settlementText(rewards) {
  try {
    const parts = Object.fromEntries(new Intl.DateTimeFormat('zh-CN', { timeZone: rewards.timezone, month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }).formatToParts(new Date(rewards.settlement_at)).map(part => [part.type, part.value]));
    return `${parts.month}月${parts.day}日 ${parts.hour}:${parts.minute}:${parts.second}`;
  } catch (_) { return ''; }
}
function rankingSubtitle(data) {
  if (!data) return '';
  // The month belongs to the window, not to the browser clock: start_date read in the window's zone.
  let month = Number(String(data.start_date).slice(5, 7));
  try { month = Number(new Intl.DateTimeFormat('en-US', { timeZone: data.timezone, month: 'numeric' }).format(new Date(`${data.start_date}T12:00:00Z`))); } catch (_) { /* keep the calendar month of start_date */ }
  const text = `${month || ''} 月用量排行`;
  if (!data.rewards) return text;
  const settlement = settlementText(data.rewards);
  // The cutoff ends the statistics; it never promises a payout at that second.
  return text + ' · ' + (settlement ? `统计至 ${settlement}，` : '') + (data.rewards.mode === 'approval' ? '审核后发放' : '月结后自动发放');
}
function rankingRow(item) {
  const rank = Number(item.rank) || 0;
  // A row the API marks tentative has no settled order yet (the upstream list was cut inside a tie):
  // plain number instead of a medal, and the reward cell says so instead of showing a prize.
  const medal = item.tentative ? '' : RK_MEDALS[rank - 1];
  return node('tr', { class: medal ? `${RK_ROW} fv-rk-top-${rank}` : RK_ROW },
    node('td', { class: `${RK_RANK_CELL} fv-rk-sticky-rank` }, medal ? node('span', { class: `${RK_MEDAL} ${medal}` }, String(rank))
      : node('span', { class: RK_PLAIN, title: item.tentative ? '榜单可能不完整，该名次暂定' : undefined }, String(rank))),
    node('td', { class: `${RK_USER} fv-rk-sticky-user`, title: item.label },
      item.label,
      item.is_me ? node('span', { class: RK_ME }, '我') : null,
      item.user_id ? node('span', { class: RK_USER_ID }, `#${item.user_id}`) : null),
    node('td', { class: RK_NUM }, Number(item.requests).toLocaleString()),
    node('td', { class: RK_NUM }, compact(item.input_tokens)),
    node('td', { class: RK_NUM }, compact(item.output_tokens)),
    node('td', { class: RK_NUM }, compact(item.cache_tokens)),
    node('td', { class: RK_TOTAL }, compact(item.total_tokens)),
    node('td', { class: RK_COST }, `$${Number(item.actual_cost).toFixed(4)}`),
    // The API sends the rule amount ready to show (30.00, 0.50, 0.004): a sub-cent prize must not read as $0.00.
    node('td', { class: RK_REWARD }, item.reward == null ? node('span', { class: RK_NONE }, item.tentative ? '暂定' : '—') : node('span', { class: RK_PRIZE }, `$${item.reward}`)));
}
// data === null draws the upstream loading row.
function rankingTable(data) {
  const rows = Array.isArray(data?.ranking) ? data.ranking : [];
  const state = { sort: 'actual_cost', page: 1, pageSize: 20 };
  const head = node('thead', { class: RK_HEAD }), body = node('tbody', { class: RK_BODY }), foot = node('div');
  // A new sort column or page size starts again at the first page; the page always stays inside the list.
  function draw(reset = false) {
    if (reset) state.page = 1;
    state.page = Math.min(Math.max(1, state.page), Math.max(1, Math.ceil(rows.length / state.pageSize)));
    // Sorting only reorders rows on screen: rank and reward stay those of the official settlement order.
    const amount = (item, key) => Number(item[key]) || 0;
    const sorted = state.sort === 'actual_cost' ? rows : [...rows].sort((a, b) => amount(b, state.sort) - amount(a, state.sort) || amount(b, 'actual_cost') - amount(a, 'actual_cost') || amount(b, 'total_tokens') - amount(a, 'total_tokens') || a.rank - b.rank);
    const placeholder = (classes, content) => node('tr', {}, node('td', { colspan: RK_SPAN, class: classes }, content));
    head.replaceChildren(node('tr', {},
      node('th', { class: `${RK_TH_RANK} fv-rk-sticky-rank`, scope: 'col' }, '#'),
      node('th', { class: `${RK_TH_USER} fv-rk-sticky-user`, scope: 'col' }, '用户'),
      RK_COLUMNS.map(([key, label]) => node('th', { class: RK_TH_SORT, 'aria-sort': key === state.sort ? 'descending' : undefined },
        node('button', { type: 'button', class: `${RK_SORT} ${key === state.sort ? RK_SORT_ON : RK_SORT_OFF}`, onclick: () => { if (key !== state.sort) { state.sort = key; draw(true); } } },
          label, key === state.sort ? [' ', node('span', { 'aria-hidden': 'true' }, '↓')] : null))),
      node('th', { class: RK_TH_REWARD }, '预计奖励')));
    body.replaceChildren(...(data ? rows.length ? sorted.slice((state.page - 1) * state.pageSize, state.page * state.pageSize).map(rankingRow)
      : [placeholder(RK_EMPTY, '暂无数据')] : [placeholder(RK_LOADING, node('span', { class: 'spinner', role: 'status', 'aria-label': '加载中' }))]));
    const bar = pagination({ total: rows.length, page: state.page, pageSize: state.pageSize,
      onPage: page => { state.page = page; draw(); },
      onPageSize: pageSize => { state.pageSize = pageSize; draw(true); } });
    foot.hidden = !bar;
    if (bar) foot.replaceChildren(bar);
  }
  draw();
  return node('section', { class: RK_CARD },
    node('div', { class: RK_TOOLBAR },
      node('p', { class: RK_NOTE }, rankingSubtitle(data)),
      // A capped upstream list is cut before ineligible accounts are dropped, so only the listed rows are
      // counted - and the caveat shows even when none of the cut rows is eligible.
      data && (rows.length || data.truncated) ? node('div', { class: RK_TOOLS },
        node('span', { class: RK_NOTE }, data.truncated ? `已列出 ${rows.length} 位用户，榜单可能不完整` : `共 ${rows.length} 位用户`)) : null),
    node('div', { class: RK_SCROLL }, node('table', { class: RK_TABLE }, head, body)),
    foot);
}
async function ranking() {
  featureMain.replaceChildren(rankingTable(null));
  featureMain.replaceChildren(rankingTable(await request('/ranking')));
}
// 可用模型 is display only. Names are the gateway's own listing for each group; capabilities and
// reference prices are what the public model catalog states. Nothing here is this site's pricing.
const EFFORT_LABELS = { none: '关闭', minimal: '最低', low: '低', medium: '中', high: '高', xhigh: '很高', max: '最高' };
const MODALITY_LABELS = { text: '文本', image: '图片', audio: '音频', video: '视频' };
const MODE_LABELS = { image_generation: '图像生成', video_generation: '视频生成', embedding: '向量', realtime: '实时', audio_speech: '语音合成', audio_transcription: '语音转写', completion: '文本补全' };
// Same geometry and stroke as upstream Icon.vue (see helper/static/icons.js for the licence).
function strokeIcon(d, className) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  for (const [key, value] of Object.entries({ viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.5', 'aria-hidden': 'true', class: className })) svg.setAttribute(key, value);
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  for (const [key, value] of Object.entries({ 'stroke-linecap': 'round', 'stroke-linejoin': 'round', d })) path.setAttribute(key, value);
  svg.append(path); return svg;
}
const CATALOG_ICONS = { copy: 'M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z', check: 'M4.5 12.75l6 6 9-13.5' };
const catalogIcon = name => strokeIcon(CATALOG_ICONS[name], 'fv-copy-icon');
// sub2api embeds custom pages in an iframe without a clipboard permission, so the Clipboard API is
// only the first choice; selecting a hidden textarea works in any frame while the click is active.
async function copyText(text) {
  const allowed = !document.permissionsPolicy || document.permissionsPolicy.allows('clipboard-write');
  if (window.isSecureContext && allowed && navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(text); return true; } catch (_) { /* try the selection below */ }
  }
  const area = node('textarea', { class: 'fv-copy-source', readonly: true, tabindex: '-1' }); area.value = text;
  document.body.append(area); area.select();
  let copied = false;
  try { copied = document.execCommand('copy'); } catch (_) { copied = false; }
  area.remove(); return copied;
}
function announce(live, message) {
  live.textContent = '';
  setTimeout(() => { live.textContent = message; }, 30);
}
function copyButton(text, live, label = text, name) {
  const button = node('button', { type: 'button', class: 'fv-copy', title: '复制模型名', 'aria-label': `复制 ${label}` }, catalogIcon('copy'));
  button.addEventListener('click', async () => {
    if (await copyText(text)) {
      announce(live, `已复制 ${label}`);
      button.classList.add('is-copied'); button.replaceChildren(catalogIcon('check'));
      clearTimeout(button._reset); button._reset = setTimeout(() => { button.classList.remove('is-copied'); button.replaceChildren(catalogIcon('copy')); }, 1600);
    } else {
      // Nothing copied: select the name so Ctrl/⌘+C still works.
      announce(live, `复制失败，请手动复制 ${label}`);
      if (name) { const range = document.createRange(); range.selectNodeContents(name); const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(range); }
    }
  });
  return button;
}
function modalities(labels) { return labels.map(kind => MODALITY_LABELS[kind] || kind).join(' '); }
function catalogCells(model, data) {
  const known = model.known === true;
  const name = node('code', {}, model.name);
  const mode = MODE_LABELS[model.mode] ? node('span', { class: 'badge badge-gray fv-cat-mode' }, MODE_LABELS[model.mode]) : null;
  const inputs = model.input_modalities?.length ? modalities(model.input_modalities) : null;
  const outputs = model.output_modalities?.length ? modalities(model.output_modalities) : null;
  const reasoning = model.reasoning;
  const efforts = reasoning?.efforts || [];
  const cells = {
    model: node('td', { class: 'fv-cat-model' }, node('div', { class: 'fv-cat-model-cell' },
      node('div', { class: 'fv-cat-name' }, name, mode), copyButton(model.name, data.live, model.name, name))),
    modalities: node('td', { class: 'fv-cat-modal', 'data-label': '输入 → 输出' },
      inputs || outputs ? [node('span', { class: known ? '' : 'fv-muted' }, inputs || '—'), node('span', { 'aria-hidden': 'true' }, ' → '),
        node('span', { class: known ? '' : 'fv-muted' }, outputs || '—')] : null),
    reasoning: node('td', { class: 'fv-cat-reasoning', 'data-label': '思考强度' },
      efforts.length ? [node('span', { class: 'fv-cat-efforts' },
        efforts.map(level => node('span', { class: `fv-cat-effort${level === reasoning.default ? ' is-default' : ''}`,
          title: `${level === reasoning.default ? '模型默认 · ' : ''}${EFFORT_LABELS[level] || level}` }, level))),
        reasoning.default ? node('span', { class: 'fv-muted' }, '默认') : null]
        : reasoning?.supported ? node('span', { class: 'fv-cat-thinking', title: '公开模型库未公布具体档位' }, '支持思考') : null),
    tokens: node('td', { class: 'fv-cat-tokens', 'data-label': '上下文 / 最大输出' },
      model.context_tokens || model.max_output_tokens
        ? [model.context_tokens ? compact(model.context_tokens) : '—', node('span', { class: 'fv-cat-sep' }, ' / '), model.max_output_tokens ? compact(model.max_output_tokens) : '—'] : null),
    price: node('td', { class: 'fv-cat-price', 'data-label': '公开参考价' }, priceCell(model, data)),
  };
  // A missing fact reads as "not stated", never as a blank or an invented value.
  for (const cell of Object.values(cells)) if (!cell.firstChild) cell.append('—');
  return cells;
}
function priceCell(model, data) {
  const price = model.price;
  if (!price) return data.catalog ? node('span', { class: 'fv-muted' }, '未收录公开价') : null;
  const cache = [['cache_read', '缓存读'], ['cache_write', '缓存写']].filter(([key]) => price[key] !== null && price[key] !== undefined);
  return node('span', { class: 'fv-cat-prices' },
    node('span', {}, node('span', { class: 'fv-muted' }, '输入 '), unitPrice(price.input), node('span', { class: 'fv-cat-sep' }, ' · '),
      node('span', { class: 'fv-muted' }, '输出 '), unitPrice(price.output)),
    cache.length ? node('span', { class: 'fv-cat-cache' }, cache.flatMap(([key, label], index) =>
      [index ? node('span', { class: 'fv-cat-sep' }, ' · ') : null, node('span', { class: 'fv-muted' }, `${label} `), unitPrice(price[key])])) : null);
}
// Column, header, and a header tooltip saying where the fact comes from.
const CATALOG_COLUMNS = [['model', '模型'], ['modalities', '输入 → 输出', '公开模型库给出的输入与输出模态'],
  ['reasoning', '思考强度', 'reasoning_effort 的取值：网关另有说明时以网关为准，否则为公开模型库公布的档位'], ['tokens', '上下文 / 最大输出', '公开模型库给出的 Token 上限'],
  ['price', '公开参考价', '公开模型库的厂商公开价（USD / 百万 Token），不是本站售价', 'right']];
function catalogGroup(item, data) {
  // Facts and prices need the public catalog; prices also need the administrator's switch.
  const columns = CATALOG_COLUMNS.filter(([key]) => key === 'model' || (key === 'price' ? data.prices && data.catalog : data.catalog));
  const rows = item.models.map(model => {
    const cells = catalogCells(model, data);
    return { name: model.name, key: model.name.toLowerCase(), element: node('tr', { class: 'fv-cat-row' }, columns.map(([key]) => cells[key])) };
  });
  const copyAll = node('button', { type: 'button', class: 'btn btn-sm btn-secondary fv-cat-copy-all' }, '复制全部');
  copyAll.addEventListener('click', async () => {
    const listed = rows.filter(row => !row.element.hidden).map(row => row.name);
    if (!listed.length) return;
    copyAll.disabled = true;
    const copied = await copyText(listed.join('\n'));
    announce(data.live, copied ? `已复制 ${listed.length} 个模型名` : '复制失败，请逐个复制模型名');
    copyAll.disabled = false;
  });
  const listed = item.status === 'ok' || item.status === 'empty';
  // An unreadable listing has no count: "0 个模型" would read as an empty group.
  const count = node('span', { class: 'fv-muted fv-cat-count' }, !listed ? '' : item.status === 'empty' ? '当前未公布可用模型' : `${rows.length} 个模型`);
  // Why a listing is stale or missing is sent to administrators only.
  const card = node('article', { class: 'card fv-cat-group' },
    node('header', { class: 'fv-cat-head' }, groupBadge(item), count, listed && rows.length ? copyAll : null),
    item.stale ? node('p', { class: 'fv-muted fv-cat-stale' }, '暂时无法更新，以下为上次读取的清单', item.note ? `：${item.note}` : null) : null,
    listed ? null : node('p', { class: 'fv-muted fv-cat-state' }, '暂时无法读取该分组的模型清单，请稍后再试', item.note ? node('span', { class: 'fv-cat-note' }, item.note) : null),
    rows.length ? node('div', { class: 'table-wrap' }, node('table', { class: 'table fv-table fv-cat-table' },
      node('thead', {}, node('tr', {}, columns.map(([key, label, hint, align]) => node('th', { class: `fv-cat-th${align === 'right' ? ' fv-num' : ''}`, scope: 'col', title: hint }, label)))),
      node('tbody', {}, rows.map(row => row.element)))) : null);
  return { name: String(item.name || '').toLowerCase(), element: card, rows, count, total: rows.length };
}
const localTime = value => { try { return new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(value)); } catch (_) { return ''; } };
async function catalog() {
  const live = node('p', { class: 'fv-sr-only', role: 'status', 'aria-live': 'polite' });
  const search = node('input', { type: 'search', class: 'fv-input fv-cat-search', placeholder: '搜索模型或分组', 'aria-label': '搜索模型或分组', autocomplete: 'off' });
  const summary = node('span', { class: 'fv-muted' });
  const groups = node('div', { class: 'fv-cat-groups' });
  const none = node('div', { class: 'fv-muted fv-cat-none' }, '没有匹配的模型或分组');
  featureMain.replaceChildren(node('section', { class: 'fv fv-cat' }, node('div', { class: 'fv-toolbar fv-cat-toolbar' }, search, summary), live, groups, none));
  let cards = [];
  const filter = () => {
    const query = search.value.trim().toLowerCase();
    let visible = 0;
    for (const card of cards) {
      // A group matched by its name keeps every model; otherwise only its matching models stay.
      const whole = card.name.includes(query);
      let shown = 0;
      for (const row of card.rows) { row.element.hidden = !whole && !row.key.includes(query); shown += row.element.hidden ? 0 : 1; }
      card.element.hidden = shown === 0 && Boolean(query);
      if (card.total) card.count.textContent = !query || shown === card.total ? `${card.total} 个模型` : `${shown} / ${card.total} 个模型`;
      visible += card.element.hidden ? 0 : shown;
    }
    none.hidden = !(query && visible === 0);
  };
  search.addEventListener('input', filter);
  const data = await request('/catalog');
  data.live = live;
  cards = data.groups.map(item => catalogGroup(item, data));
  const total = cards.reduce((sum, card) => sum + card.total, 0);
  summary.textContent = `${cards.length} 个分组 · ${total} 个模型` + (data.updated_at ? ` · 更新于 ${localTime(data.updated_at)}` : '');
  const notes = ['清单为各分组网关当前公布的模型，不保证每个模型此刻都可调用。',
    data.catalog ? '输入/输出模态与思考强度来自公开模型库，仅供参考。' : '公开模型库暂不可用，暂无法展示模型能力与参考价。'];
  if (data.prices) notes.push('参考价为公开模型库的厂商公开价（USD / 百万 Token），不是本站售价。');
  groups.replaceChildren(...cards.map(card => card.element), node('p', { class: 'fv-muted fv-foot fv-cat-foot' }, notes.join(' ')));
  filter();
}
async function benchmark(role) {
  const gallery = node('div'); featureMain.append(gallery);
  const controller = helperGallery(gallery, { request, settingsUrl: role === 'admin' ? '/_helper/setup#analytics' : undefined });
  await controller.ready;
}
async function initialize() {
  document.title = `${titles[feature] || '用户工具'} · sub2api Helper`;
  featureMain.setAttribute('aria-label', titles[feature] || '用户工具');
  try {
    if (!titles[feature]) throw new Error('此功能页面不存在。');
    if (!loginToken) throw new Error('请从 sub2api 的自定义菜单进入此页面，以验证你的登录身份。');
    const session = await request('/session', 'POST', { token: loginToken }); loginToken = '';
    portalSession = session.session;
    if (!portalSession) throw new Error('登录身份验证失败，请从 sub2api 菜单重新打开。');
    const modules = await request('/modules');
    if (!modules[feature]) throw new Error('此功能尚未上线，或已被管理员关闭。');
    if (feature === 'benchmark') { featureMain.replaceChildren(); await benchmark(session.role); return; }
    if (feature === 'pricing') await pricing(session.role === 'admin'); else if (feature === 'catalog') await catalog(); else await ranking();
  } catch (err) {
    loginToken = '';
    featureMain.replaceChildren(node('div', { class: 'feature-context', role: 'alert' }, node('p', {}, err.message)));
  }
}
initialize();
