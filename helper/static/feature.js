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
const titles = { benchmark: '智商检测', pricing: '模型价格统计', ranking: '用户用量排名', catalog: '可用模型', operations: '站点收支公开', guide: '使用前必读', polls: '公告投票' };
// sub2api embeds the outer custom-menu URL as src_url. It is a scroll hint,
// never an identity, a destination for a request, or an authorization grant.
function focusPoll() {
  try {
    const source = new URL(params.get('src_url'));
    const id = source.searchParams.get('poll');
    if (source.pathname === '/custom/sub2api-helper-polls' && /^[0-9a-f]{32}$/.test(id)) return id;
  } catch (_) { /* Opened through the menu without a deep link. */ }
  return '';
}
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
const quickerFeature = feature === 'benchmark' || feature === 'catalog';
let lifetime = new AbortController(), portalRole = '';
const openingLabels = { benchmark: '正在加载作品…', catalog: '正在加载可用模型…', pricing: '正在加载价格统计…', ranking: '正在加载用量排名…',
  operations: '正在加载收支流水…', guide: '正在加载教程…', polls: '正在加载公告投票…' };
function portalError(message, status = 0) { return Object.assign(new Error(message), { status }); }
function accessStopped(error) { return [401, 403, 404, 409].includes(error?.status); }
function loadingStatus(text) {
  return node('div', { class: 'loading', role: 'status' }, node('span', { class: 'spinner', 'aria-hidden': 'true' }), text);
}
// Only the handbook may use the browser cache: its text is revalidated by ETag and an uploaded picture never
// changes under its id. Every other read, and every write, bypasses it.
function readCache(method, endpoint) {
  if (method !== 'GET') return 'no-store';
  if (/^\/guide\/images\/[0-9a-f]{32}$/.test(endpoint)) return 'default';
  return endpoint === '/guide' ? 'no-cache' : 'no-store';
}
async function request(endpoint, method = 'GET', data, { signal } = {}) {
  // Only these feature pages use the bounded read policy; the shared request helper
  // also serves operations other than these read-only screens.
  const signals = signal ? [lifetime.signal, signal] : [lifetime.signal];
  const controller = new AbortController();
  const abort = () => controller.abort();
  let timedOut = false;
  // Some embedded browsers have AbortController but not AbortSignal.any/timeout.
  for (const source of signals) {
    if (source.aborted) abort();
    else source.addEventListener('abort', abort, { once: true });
  }
  const deadline = quickerFeature ? setTimeout(() => {
    timedOut = true;
    abort();
  }, endpoint === '/catalog' || endpoint === '/catalog?view=quick' ? 45000 : 30000) : null;
  function readFailed() {
    if (signals.some(source => source.aborted)) return new DOMException('读取已取消', 'AbortError');
    if (timedOut) return portalError('读取超时，请稍后重试。');
    return portalError('连接中断，未能读取完整数据，请重试。');
  }
  try {
    let response;
    try {
      response = await fetch(`/_helper/api/portal${endpoint}`, { method, credentials: 'omit', redirect: 'error', cache: readCache(method, endpoint), signal: controller.signal, headers: { ...(portalSession ? { 'X-Portal-Session': portalSession } : {}), ...(requestedLocale ? { 'X-Locale': requestedLocale } : {}), ...(data !== undefined ? { 'Content-Type': 'application/json' } : {}) }, ...(data !== undefined ? { body: JSON.stringify(data) } : {}) });
    } catch (_) { throw readFailed(); }
    if (controller.signal.aborted) throw readFailed();
    if (!response.ok && quickerFeature) {
      const messages = { 401: '登录身份已失效，请从 sub2api 的自定义菜单重新打开。', 403: '当前账号无权查看此内容。', 404: '内容已移除、尚未开放或没有查看权限。', 409: '站点连接或会话设置已变更，请从 sub2api 的自定义菜单重新打开。', 429: '请求过于频繁，请稍后重试。' };
      throw portalError(messages[response.status] || `暂时无法读取，请稍后重试（HTTP ${response.status}）。`, response.status);
    }
    let body;
    try { body = await response.json(); }
    catch (error) {
      if (controller.signal.aborted || !(error instanceof SyntaxError)) throw readFailed();
      if (response.ok) throw portalError('服务器未返回有效 JSON，数据可能不完整，请重试。', response.status);
      body = null;
    }
    if (controller.signal.aborted) throw readFailed();
    if (!response.ok) {
      const detail = body?.detail || body?.message || `请求失败 (${response.status})`;
      throw portalError(typeof detail === 'string' ? detail : `请求失败 (${response.status})`, response.status);
    }
    return body;
  } finally {
    clearTimeout(deadline);
    for (const source of signals) source.removeEventListener('abort', abort);
  }
}
const PLATFORMS = new Set(['anthropic', 'openai', 'gemini', 'antigravity', 'grok', 'kimi', 'zhipu', 'deepseek', 'minimax', 'composite']);
const platformClass = value => PLATFORMS.has(String(value || '').toLowerCase()) ? String(value).toLowerCase() : 'default';
const groupBadge = group => node('span', { class: `helper-group-badge helper-group-${platformClass(group?.platform)}` }, group?.name || `分组 #${group?.id}`);
const num = value => Number(value || 0).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
function finiteNumber(value) {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value === 'string' && value.trim() !== '') { const parsed = Number(value); return Number.isFinite(parsed) ? parsed : null; }
  return null;
}
// Money keeps the precision its amount needs: a sub-cent difference must not read as zero.
function decimalsFor(value, min, max) {
  let digits = min;
  while (digits < max && value !== 0 && Math.abs(value) < 10 ** (1 - digits)) digits += 1;
  return digits;
}
const plainNumber = value => { const [whole, fraction] = Number(value).toFixed(8).split('.'); return fraction.replace(/0+$/, '') ? `${whole}.${fraction.replace(/0+$/, '')}` : whole; };
function money(value, symbol, min, max) {
  const digits = decimalsFor(Math.abs(value), min, max);
  const text = Math.abs(value).toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
  // Below the last shown digit the amount is said to be smaller than that digit, never "0".
  if (Number(text.replace(/[^\d.]/g, '')) === 0 && value !== 0) return `${value < 0 ? '＞−' : '＜'}${symbol}${plainNumber(10 ** -max)}`;
  return `${value < 0 ? '−' : ''}${symbol}${text}`;
}
const usd = (value, digits = 4) => { const parsed = finiteNumber(value); return parsed === null ? '—' : money(parsed, '$', digits, 8); };
const cny = value => money(value, '¥', 2, 6);
const unitPrice = value => value === null || value === undefined ? '—' : `$${plainNumber(value)}`;
const isoDay = date => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
function presetRange(kind) {
  const end = new Date(), start = new Date(end);
  if (kind === 'month') start.setDate(1); else start.setDate(end.getDate() - (kind === '7' ? 6 : 29));
  return { start_date: isoDay(start), end_date: isoDay(end) };
}
// 模型价格统计 compares usage at this site with the public reference price. The server computes every amount
// and fails closed: a row without a complete price, a scope that mixes subscription usage or a missing conversion
// basis gets a note in place of a verdict, and a missing price is never shown as zero.
const PRICE_KEYS = ['input', 'output', 'cache_read', 'cache_write'];
const PRICE_LABELS = ['输入', '输出', '缓存读', '缓存写'];
const PRICE_FOOT = '官方定价是每百万 Token 的美元单价；官方标准价是这段用量按官方定价计算的总额，不是实际账单。有汇率时折合人民币，缺汇率时只显示美元。标有「补录」的价格只作参考。';
function creditAmount(value) {
  const n = finiteNumber(value);
  if (n === null) return '—';
  const amount = n !== 0 && Math.abs(n) < 1e-8 ? money(n, '', 8, 8) : n.toLocaleString('zh-CN', { maximumFractionDigits: 8 });
  return `${amount} 额度`;
}
const BASIS_HELP = [
  '本站折算价 = 这段用量已扣的站内额度 ÷ 每 ¥1 对应的额度。官方标准价：各类 Token 数分别除以 100 万，乘对应的官方定价，加总美元金额后按汇率折合人民币。',
  '比价只合计能完整比较的模型。扣费已经乘过倍率，换算成人民币时不用再乘一次。',
  '差价 = 本站折算价 − 官方标准价；负数表示比官方便宜，正数表示更贵。百分比以官方标准价为分母，为零时不计百分比。',
  '折算估算，非个人实付：不从优惠充值、赠送额度或订阅推算实际现金成本；基准是当前设置，不重写历史扣费，也不是历史成交汇率。',
  '官方定价取自公开价格库，取价日期见汇总。没有公开价时使用管理员补录的参考价，标「管理员补录 · 未核验为官方价」，单独汇总，不计入与官方的比较。',
  '选择按量分组后，仅统计实际记为余额扣费的用量，不含历史订阅记录。订阅分组或混合用量暂不可比；有用量但缺单价的行不按 0 计。',
];
// The only status that carries a verdict. Anything else, known or not, reads as a note.
const COMPARABLE = new Set(['ok']);
// Why a row has no verdict: the server's status names the reason, as a note, its explanation and a short label.
// "scope" depends on what the server found about the selected group, so it is worded from comparison.scope.
const COMPARISON_NOTES = {
  unpriced: ['未收录参考价', '公开价格库与管理员补录都没有该模型的参考单价，未计入汇总', '未收录参考价'],
  unavailable: ['参考价暂不可用', '公开价格库暂时无法读取，也没有管理员补录的参考价；恢复后公开价优先', '参考价暂不可用'],
  incomplete: ['无法完整比较', '有 Token 用量的类别缺少参考单价，不按 0 计，未计入汇总', '无法完整比较'],
  invalid: ['数据不全', '上游返回的用量或费用字段缺失或无效，未计入汇总', '数据不全'],
  no_basis: ['未设置折算基准，暂无法比较', '管理员设置折算基准后，才能把站内扣费折算成人民币再比较', '未设置折算基准'],
};
const SCOPE_NOTES = {
  mixed: ['未选定按量分组，暂不可比', '只有选定一个按量计费的分组，才能确认这些用量都按量扣费；请选择按量计费的分组', '未选定按量分组'],
  subscription: ['订阅分组，暂不可比', '订阅分组的额度与超量部分无法区分，不与官方单价比较；请选择按量计费的分组', '订阅分组'],
  unknown: ['计费方式未知，暂不可比', '无法确认该分组是否按量计费；请选择按量计费的分组', '计费方式未知'],
};
const comparisonNote = (status, scope) => (String(status || '').toLowerCase() === 'scope' && SCOPE_NOTES[scope])
  || COMPARISON_NOTES[String(status || '').toLowerCase()] || ['暂不可比', '未能确认这一行可以完整比较，未计入汇总', '暂不可比'];
const stamp = value => String(value || '').slice(0, 16).replace('T', ' ');
function basisReady(basis) {
  const credits = finiteNumber(basis?.credits_per_cny), rate = finiteNumber(basis?.cny_per_usd);
  return credits !== null && credits > 0 && rate !== null && rate > 0;
}
function rowComparison(row) {
  const comparison = row.comparison || null;
  const site = finiteNumber(comparison?.site_cny), reference = finiteNumber(comparison?.reference_cny), difference = finiteNumber(comparison?.difference_cny);
  // A comparable status without its three amounts is still not compared.
  return { comparison, custom: comparison?.source === 'custom' || row.price_source === 'custom', site, reference, difference,
    percent: finiteNumber(comparison?.percent), comparable: comparison !== null && COMPARABLE.has(String(comparison.status)) && site !== null && reference !== null && difference !== null };
}
// The server sends the share in percent with two decimals. Its sign is the word beside it, and a share that
// rounds to zero is said to be below what can be shown rather than "0%".
function percentText(percent) {
  const share = Math.round(Math.abs(percent) * 100) / 100;
  return share === 0 ? '＜0.01%' : `${share}%`;
}
// The text remains meaningful independently of the official-price row tint.
function verdictText(difference, percent, custom) {
  const reference = custom ? '补录参考价' : '官方';
  if (difference === 0) return `与${reference}持平`;
  return `${custom ? '相对' : '比'}${reference}${difference < 0 ? '便宜' : '贵'} ${cny(Math.abs(difference))}${percent === null ? '' : `（${percentText(percent)}）`}`;
}
function pricingHelp(id, lines) {
  const button = node('button', { type: 'button', 'aria-label': '说明', 'aria-describedby': id },
    strokeIcon('M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z', 'h-4 w-4 cursor-help text-gray-400 transition-colors hover:text-primary-600 dark:text-gray-500 dark:hover:text-primary-400'));
  const bubble = node('span', { id, role: 'tooltip', hidden: true, class: 'fv-help-bubble rounded-lg bg-gray-900 p-3 text-xs leading-relaxed text-white shadow-xl ring-1 ring-white/10 dark:bg-gray-800' },
    lines.map(line => node('span', {}, line)));
  const anchor = node('span', { class: 'fv-help-anchor' }, button, bubble);
  let listeners, pointerFocus = false;
  function close() { bubble.hidden = true; listeners?.abort(); listeners = null; }
  function place() {
    const rect = button.getBoundingClientRect(), viewport = document.documentElement, pad = 8;
    if (rect.bottom <= 0 || rect.top >= viewport.clientHeight) { close(); return; }
    const below = viewport.clientHeight - rect.bottom - pad, above = rect.top - pad;
    const upward = bubble.scrollHeight > below && above > below;
    bubble.style.maxHeight = `${Math.max(0, upward ? above : below)}px`;
    bubble.style.top = `${upward ? rect.top - bubble.offsetHeight : rect.bottom}px`;
    bubble.style.left = `${Math.max(pad, Math.min(rect.left, viewport.clientWidth - bubble.offsetWidth - pad))}px`;
  }
  function open() {
    if (!bubble.hidden) return;
    bubble.hidden = false;
    listeners = new AbortController();
    const options = { signal: listeners.signal };
    document.addEventListener('pointerdown', event => { if (!anchor.contains(event.target)) close(); }, { ...options, capture: true });
    document.addEventListener('keydown', event => { if (event.key === 'Escape') close(); }, options);
    window.addEventListener('resize', place, options);
    window.addEventListener('scroll', place, { ...options, capture: true, passive: true });
    window.addEventListener('blur', close, options);
    place();
  }
  anchor.addEventListener('pointerenter', event => { if (event.pointerType === 'mouse') open(); });
  anchor.addEventListener('pointerleave', event => { if (event.pointerType === 'mouse' && !button.matches(':focus-visible')) close(); });
  button.addEventListener('pointerdown', () => { pointerFocus = true; });
  button.addEventListener('pointercancel', () => { pointerFocus = false; });
  button.addEventListener('focus', () => { if (!pointerFocus) open(); });
  button.addEventListener('blur', () => { pointerFocus = false; close(); });
  button.addEventListener('click', () => { pointerFocus = false; if (bubble.hidden) open(); else close(); });
  return { anchor, close };
}
// The two conversion rates the administrator set, and when they took effect. Without them the page shows the
// raw deduction and the USD estimate and says why there is nothing to compare.
function basisStrip(comparison, help) {
  const basis = comparison?.basis;
  const credits = finiteNumber(basis?.credits_per_cny), rate = finiteNumber(basis?.cny_per_usd);
  const ready = basisReady(basis);
  return node('p', { class: 'fv-basis' }, help,
    ready
      ? [node('span', { class: 'fv-basis-label' }, '折算基准'), `每 ¥1 = ${plainNumber(credits)} 额度 · 每 US$1 = ${cny(rate)} · 生效 ${stamp(basis.effective_at)}`,
        node('span', { class: 'fv-basis-note' }, '折算估算，非个人实付')]
      : [node('span', { class: 'fv-basis-label' }, '未设置完整折算基准，暂无法比较'),
        [credits > 0 ? `每 ¥1 = ${plainNumber(credits)} 额度` : '未设额度兑换率', rate > 0 ? `每 US$1 = ${cny(rate)}` : '未设美元汇率'].join(' · '),
        node('span', { class: 'fv-basis-note' }, '由管理员在 Helper 管理台「站点经营 → 成本与定价」设置')]);
}
// The totals over the same comparable rows, exactly as the server summed them: public and supplied prices stay
// apart, the excluded rows are counted, and nothing is added up from the page on screen. Without a basis the
// totals still add up the raw deduction and the USD estimate, and no verdict is drawn from them.
function comparisonSummary(data, models, state) {
  const comparison = data?.comparison ?? data?.summary?.comparison;
  if (!comparison) return null;
  const ready = basisReady(comparison.basis), scope = String(comparison.scope || '');
  const countOf = value => typeof value === 'number' ? value : Array.isArray(value) ? value.length : finiteNumber(value?.rows ?? value?.count ?? value?.models);
  const block = (label, totals, custom) => {
    const count = countOf(totals), paid = finiteNumber(totals?.actual_cost), usdEstimate = finiteNumber(totals?.reference_usd);
    const site = finiteNumber(totals?.site_cny), reference = finiteNumber(totals?.reference_cny), difference = finiteNumber(totals?.difference_cny);
    const divider = () => node('span', { class: 'fv-cmp-sep', 'aria-hidden': 'true' }, ' ｜ ');
    const title = node('p', { class: 'fv-cmp-label' }, label, count === null ? '' : ` · ${num(count)} 个模型`);
    const explain = element => helperPriceDetail.attach(element, 'total', { comparison: totals, price_source: custom ? 'custom' : 'catalog' }, comparison);
    if (!ready) {
      if (paid === null || usdEstimate === null) return null;
      return node('div', {}, title, explain(node('p', { class: 'fv-cmp-line' }, site !== null ? `本站折算价 ${cny(site)}` : `本站扣费 ${creditAmount(paid)}`, divider(), `${custom ? '补录参考估算' : '官方标准价'} ${reference !== null ? cny(reference) : `${usd(usdEstimate, 2)}（USD）`}`)));
    }
    if (scope !== 'standard' || !(count > 0) || site === null || reference === null || difference === null) return null;
    const percent = reference > 0 ? finiteNumber(totals.percent) : null;
    const deduction = paid === null ? null : node('p', { class: 'fv-cmp-label' }, `站内扣费 ${creditAmount(paid)}（已乘倍率）`);
    if (custom) return node('div', {}, title,
      explain(node('p', { class: 'fv-cmp-line' }, `本站折算价 ${cny(site)}`, divider(), `补录参考估算 ${cny(reference)}`)),
      explain(node('p', { class: 'fv-cmp-line fv-cmp-verdict' }, verdictText(difference, percent, true))), deduction);
    const headline = difference === 0 ? '预计与官方持平' : `预计${difference < 0 ? '节省' : '多花'} ${cny(Math.abs(difference))}${percent === null ? '' : `（${percentText(percent)}）`}`;
    return node('div', {}, title, explain(node('h2', { class: 'fv-savings', 'aria-label': headline }, headline)),
      explain(node('p', { class: 'fv-cmp-line' }, `本站折算价 ${cny(site)}`, divider(), `官方标准价 ${cny(reference)}`)), deduction);
  };
  const official = block('按官方定价比较（仅可比模型）', comparison.official, false);
  const custom = block('管理员补录 · 未核验为官方价', comparison.custom, true);
  const excluded = countOf(comparison.excluded);
  const skipped = comparison.excluded_usage;
  const skippedCny = finiteNumber(skipped?.site_cny);
  const skippedLine = excluded && scope === 'standard' && finiteNumber(skipped?.actual_cost) !== null
    ? node('p', { class: 'fv-cmp-line' }, `共扣 ${creditAmount(skipped.actual_cost)}${skippedCny === null ? '' : `，折合 ${cny(skippedCny)}`}`) : null;
  const name = (data.groups || []).find(group => String(group.id) === String(state.group_id))?.name || `分组 #${data.group_id}`;
  const scopeLine = `比较范围：${name} · ${data.start_date || state.start_date} 至 ${data.end_date || state.end_date} · 全站用户的余额扣费`
    + (comparison.reference_bundled ? ` · 内置参考价 · 快照 ${stamp(comparison.reference_at)} UTC（非实时）`
      : comparison.reference_at ? ` · 参考价取价 ${stamp(comparison.reference_at)}${comparison.reference_stale ? ' UTC（使用上次核验的缓存）' : ''}` : '');
  if (!official && !custom) {
    if (!models.length) return null;
    // Why nothing could be judged is the server's own reason: a scope says which kind of group to pick instead.
    const scoped = models.some(row => String(row.comparison?.status).toLowerCase() === 'scope');
    const labels = [...new Set(models.map(row => comparisonNote(row.comparison?.status, scope)[2]))];
    return node('section', { class: 'card fv-compare' },
      node('p', { class: 'fv-cmp-scope' }, scopeLine),
      node('p', { class: 'fv-cmp-notice' }, scoped ? `${comparisonNote('scope', scope)[1]}。` : `所选范围内没有可完整比较的模型（${labels.join('、')}），未按 0 计。`),
      excluded ? node('p', { class: 'fv-cmp-label' }, `未计入比价：${num(excluded)} 个模型`) : null, skippedLine);
  }
  const reasons = new Map();
  // A row waiting for a basis is already inside the totals; only rows the server left out are counted here.
  for (const row of models) {
    const status = String(row.comparison?.status || '').toLowerCase();
    if (status === 'ok' || status === 'no_basis') continue;
    const label = comparisonNote(status, scope)[2];
    reasons.set(label, (reasons.get(label) || 0) + 1);
  }
  const listed = [...reasons];
  // A breakdown is shown only when it accounts for exactly the rows the server left out.
  const explained = excluded !== null && listed.reduce((sum, [, count]) => sum + count, 0) === excluded;
  return node('section', { class: 'card fv-compare' },
    node('p', { class: 'fv-cmp-scope' }, scopeLine),
    node('div', { class: 'fv-cmp-grid' }, official, custom,
      excluded ? node('div', {},
        node('p', { class: 'fv-cmp-label' }, `未计入比价：${num(excluded)} 个模型`), skippedLine,
        explained ? listed.map(([label, count]) => node('p', { class: 'fv-cmp-line fv-cmp-reason' }, `${num(count)} 个${label}`)) : null) : null));
}
// Public and supplied prices are whole-model alternatives, never mixed category by category.
function pricingRow(row, context) {
  const { comparison, custom, site, reference, difference, percent, comparable } = rowComparison(row);
  const referencePrices = row.official ?? (custom ? row.custom : null);
  // The raw deduction is shown as upstream records it; an unknown one is a dash, never a zero payment.
  const deduction = node('td', { class: 'fv-num', title: '这段用量已扣的站内额度，不是美元' }, creditAmount(row.actual_cost));
  const [note, detail] = comparisonNote(comparison?.status, context.scope);
  const missing = key => comparison?.missing?.[key] || (comparison ? note : '无折算数据');
  const siteCell = node('td', { class: 'fv-num fv-cmp-cell' }, site !== null ? cny(site) : missing('site_cny'));
  const referenceUsd = finiteNumber(comparison?.reference_usd);
  const referenceCell = node('td', { class: 'fv-num fv-cmp-cell' }, reference !== null ? cny(reference)
    : referenceUsd !== null ? `US${usd(referenceUsd)}（${missing('reference_cny')}）` : missing('reference_cny'));
  const explain = (element, kind, category) => helperPriceDetail.attach(element, kind, row, context.summary, category);
  explain(siteCell, 'site'); explain(referenceCell, 'reference');
  if (custom) referenceCell.append(node('span', { class: 'fv-cmp-source' }, '管理员补录 · 未核验为官方价'));
  const tint = comparable && !custom && comparison.source === 'catalog' && difference !== 0
    ? (difference < 0 ? ' price-cheaper' : ' price-dearer') : '';
  return node('tr', { class: 'fv-pricing-row' + tint },
    node('td', { class: 'fv-sticky-col fv-model-cell', title: row.model },
      node('div', { class: 'fv-model-name-wrap' }, node('span', { class: 'fv-model-name' }, row.model),
        custom ? node('span', { class: 'pill amber', title: '管理员补录 · 未核验为官方价' }, '补录参考价')
          : !referencePrices ? node('span', { class: 'pill gray' }, context.catalog === false ? '参考价暂不可用' : '未收录参考价') : null)),
    node('td', { class: 'fv-num', title: num(row.requests) }, compact(row.requests)),
    node('td', { class: 'fv-num', title: `总 Token ${num(row.total_tokens)} · 输入 ${num(row.input_tokens)} · 输出 ${num(row.output_tokens)} · 缓存读 ${num(row.cache_read_tokens)} · 缓存写 ${num(row.cache_write_tokens)}` }, compact(row.total_tokens)),
    deduction, siteCell,
    explain(node('td', { class: 'fv-cmp-cell fv-cmp-result' }, comparable ? verdictText(difference, percent, custom) : node('span', { class: 'fv-muted', title: detail }, comparison ? note : '暂无法比较')), 'difference'),
    PRICE_KEYS.map(key => {
      const part = row.calculation?.parts?.find(p => p.kind === key);
      const price = part ? (part.unit_usd_million == null ? '—' : `$${part.unit_usd_million}`) : unitPrice(referencePrices?.[key]);
      return explain(node('td', { class: 'fv-num' }, price, custom && price !== '—' ? node('span', { class: 'fv-cmp-source' }, '补录') : null), 'unit', key);
    }),
    referenceCell);
}
async function pricing() {
  const state = { group_id: '', range: '30', page: 1, pageSize: 20, ...presetRange('30') };
  const controls = node('div', { class: 'fv-toolbar' }), strip = node('div', { hidden: true }), output = node('div', { class: 'fv' });
  featureMain.replaceChildren(node('section', { class: 'fv' }, controls, strip, output));
  let models = [], groups = [], response = null, comparison = null, sequence = 0;
  const usageLabels = ['请求数', '总 Token', '站内扣费'];
  const loadingColumns = 1 + usageLabels.length + 2 + PRICE_LABELS.length + 1;
  function table(body) {
    const single = (label, title, numeric = true) => node('th', { rowspan: '2', class: numeric ? 'fv-num' : undefined, scope: 'col', title }, label);
    const group = (label, size) => node('th', { colspan: size, class: 'fv-group-head', scope: 'colgroup' }, label);
    const head = node('thead', {},
      node('tr', {},
        node('th', { rowspan: '2', class: 'fv-sticky-col', scope: 'col' }, '模型名'),
        group('用量统计', usageLabels.length),
        single('本站折算价', '这段用量已扣的站内额度折合多少元，不是个人充值实付金额'),
        single('与官方比较', '同一批用量比官方标准价便宜或贵多少；补录行只与补录价比较', false),
        group('官方定价（$ / 1M）', PRICE_LABELS.length),
        single('官方标准价', '这段用量按各类 Token 的官方定价计算的总额；标有补录的金额不是官方价')),
      node('tr', {}, [...usageLabels, ...PRICE_LABELS].map(label => node('th', { class: 'fv-num', scope: 'col' }, label))));
    return node('div', { class: 'fv-table-scroll' }, node('table', { class: 'table fv-table fv-pricing-table' }, head, body));
  }
  // The wide table scrolls sideways with its model column pinned; the page bar closes the card.
  function draw() {
    const pages = Math.max(1, Math.ceil(models.length / state.pageSize));
    state.page = Math.min(Math.max(1, state.page), pages);
    const context = { summary: comparison, scope: String(comparison?.scope || ''), catalog: response.catalog };
    const summary = comparisonSummary(response, models, state);
    output.replaceChildren();
    if (summary) output.append(summary);
    if (groups.length && state.range === '30') {
      if (response.group_estimate) output.append(helperGroupCosts.summary(response.group_estimate));
    } else if (groups.length) {
      output.append(node('p', { class: 'fv-muted' }, '切换到「近 30 天」查看这个分组设置什么倍率才能回本。'));
    }
    if (!models.length) { output.append(node('p', { class: 'fv-muted' }, groups.length ? '当前条件下暂无使用记录' : '暂无可用于价格统计的公开按量分组')); return; }
    output.append(node('section', { class: 'card fv-pricing-card' },
      table(node('tbody', {}, models.slice((state.page - 1) * state.pageSize, state.page * state.pageSize).map(row => pricingRow(row, context)))),
      pagination({ total: models.length, page: state.page, pageSize: state.pageSize,
        onPage: page => { state.page = page; draw(); },
        onPageSize: pageSize => { state.pageSize = pageSize; state.page = 1; draw(); } })),
      node('p', { class: 'fv-muted fv-foot' }, PRICE_FOOT));
  }
  const help = pricingHelp('fv-basis-help', BASIS_HELP);
  const loading = () => node('section', { class: 'card fv-pricing-card' },
    table(node('tbody', {}, node('tr', {}, node('td', { colspan: String(loadingColumns), class: 'fv-table-state' },
      node('span', { class: 'spinner', role: 'status', 'aria-label': '加载中' }))))));
  function drawControls() {
    const groupSelect = node('select', { class: 'fv-input', 'aria-label': '按量分组', onchange: event => { state.group_id = event.target.value; drawControls(); load(); } },
      groups.map(group => node('option', { value: String(group.id) }, group.name || `分组 #${group.id}`)));
    groupSelect.disabled = !groups.length;
    groupSelect.value = state.group_id;
    const rangeSelect = node('select', { class: 'fv-input', 'aria-label': '时间段', onchange: event => {
      state.range = event.target.value;
      if (state.range !== 'custom') Object.assign(state, presetRange(state.range));
      drawControls(); load();
    } }, [['7', '近 7 天'], ['30', '近 30 天'], ['month', '本月'], ['custom', '自定义']].map(([value, label]) => node('option', { value }, label)));
    rangeSelect.value = state.range;
    const date = key => node('input', { type: 'date', class: 'fv-input', 'aria-label': key === 'start_date' ? '开始日期' : '结束日期', value: state[key], onchange: event => { if (event.target.value) { state[key] = event.target.value; load(); } } });
    const groupField = node('label', { class: 'fv-key-group' }, '按量分组', groupSelect);
    controls.replaceChildren(...[groupField, rangeSelect, ...(state.range === 'custom' ? [date('start_date'), node('span', { class: 'fv-muted' }, '至'), date('end_date')] : [])].filter(Boolean));
  }
  async function load() {
    const pending = ++sequence;
    // Never leave the previous scope's verdict under a newly selected filter.
    help.close();
    strip.hidden = true;
    output.replaceChildren(loading());
    state.page = 1;
    // The group estimate and pricing table must share the site's rolling window.
    const range = state.range === '30' ? {} : { start_date: state.start_date, end_date: state.end_date };
    const query = new URLSearchParams({ ...range, ...(state.group_id ? { group_id: state.group_id } : {}) });
    try {
      const data = await request(`/models${query.size ? `?${query}` : ''}`);
      if (pending !== sequence) return;
      const source = data && typeof data === 'object' ? data : {};
      response = source;
      comparison = source.comparison || source.summary?.comparison || null;
      groups = Array.isArray(source.groups) ? source.groups : [];
      state.group_id = String(source.group_id ?? ''); // The server already scoped this response to its selected group.
      models = Array.isArray(source.models) ? source.models : [];
      if (comparison) strip.replaceChildren(basisStrip(comparison, help.anchor)); else strip.replaceChildren();
      strip.hidden = !comparison;
      drawControls();
      draw();
    } catch (error) {
      if (pending !== sequence) return;
      strip.hidden = true;
      output.replaceChildren(node('p', { class: 'fv-error', role: 'alert' }, error.message));
    }
  }
  drawControls();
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
// Ranking extends upstream's usage table (components/admin/usage/UserTokenRanking.vue) with prices and awards.
// Every Tailwind class stays in a full literal so the style build keeps it.
const RK_CARD = 'card mb-0';
const RK_TOOLBAR = 'flex flex-wrap items-center justify-between gap-3 border-b border-gray-100 px-4 py-3 dark:border-dark-700/50 sm:px-6';
const RK_NOTE = 'text-xs text-gray-500 dark:text-dark-400';
const RK_TOOLS = 'flex flex-wrap items-center gap-3';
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
const RK_HONORS = ['🍖 头牌干饭王', '🍜 招牌常客', '🧋 快乐续杯党'];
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
const RK_COLUMNS = [['requests', '请求数'], ['input_tokens', '输入 Token'], ['output_tokens', '输出 Token'], ['cache_tokens', '缓存 Token'], ['total_tokens', '总 Token'], ['actual_cost', '费用'], ['unit_price', '单价 (/1M)']];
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
  const parts = [`${month || ''} 月用量排行`];
  if (data.rewards) {
    const settlement = settlementText(data.rewards);
    // The cutoff ends the statistics; it never promises a payout at that second.
    parts.push((settlement ? `统计至 ${settlement}，` : '') + (data.rewards.mode === 'approval' ? '审核后可领取' : '月结后可领取'));
  }
  parts.push(data.ranking_admins === false ? '管理员不参与排名与获奖' : '管理员参与排名与获奖');
  return parts.join(' · ');
}
function rankingRuleGuide(data) {
  if (!data) return null;
  const ttl = data.claim_ttl_days || 7;
  const rewards = data.rewards?.rewards || [];
  const prizeOf = rank => {
    const item = rewards.find(entry => Number(entry.rank) === rank);
    if (!item || !(Number(item.amount) > 0)) return null;
    const raw = String(item.amount).trim();
    const [whole, frac = ''] = raw.split('.');
    return `$${whole}.${frac.padEnd(2, '0')}`;
  };
  const tierText = [1, 2, 3].map(rank => {
    const amount = prizeOf(rank);
    return amount ? `第 ${rank} 名 ${amount}` : null;
  }).filter(Boolean).join('、');
  const eco = data.economical;
  const items = [
    node('li', {}, node('strong', {}, '评奖范围：'),
      `按自然月统计启用中用户的实际消耗（含钱包与订阅）。${data.ranking_admins === false ? '仅普通用户参与排名与获奖，管理员不参与。' : '普通用户与管理员同等参与排名与获奖。'}`),
    node('li', {}, node('strong', {}, '👑 消费榜前三名：'),
      tierText ? `按当月实际消耗（actual_cost）从高到低排名，当前奖励为 ${tierText}（消费相同按总 Token 降序）。`
        : '按当月实际消耗（actual_cost）从高到低排名（消费相同按总 Token 降序）；当前未开启现金奖励。'),
    eco?.enabled ? node('li', {}, node('strong', {}, '🧾 拼单省钱王（最省特别奖）：'),
      `当月总 Token（输入 + 输出 + 缓存）达 ${compact(eco.min_tokens)} 且有正消费，单价（实际消耗 ÷ 总 Token）最低者获奖` +
      (Number(eco.amount) > 0 ? `，奖金 $${eco.amount}（与第 3 名相同）` : '') +
      '。若与消费前三名重合，保留 👑×🧾 干饭省钱王荣誉与动效，现金奖励在领奖时自主二选一。') : null,
    data.rewards ? node('li', {}, node('strong', {}, '🎁 领取与失效：'),
      `统计至月末 23:59:59，${data.rewards.mode === 'approval' ? '管理员审核确认' : '次月自动'}结算冻结名单；获奖用户须在 ${ttl} 天内点击领奖弹窗存入余额，逾期自动作废，未达资格不顺延。`) : null,
  ].filter(Boolean);
  return node('details', { class: 'fv-rk-guide' },
    node('summary', {}, '📜 评奖规则与奖项说明'),
    node('ul', {}, items));
}
function rankingCrown() {
  return strokeIcon('M4.5 16 2 6l6 5 4-8 4 8 6-5-2.5 10z M5 20h14', 'fv-rk-emblem');
}
function rankingName(item) {
  return [node('span', { class: 'fv-rk-name' }, item.label), item.is_me ? node('span', { class: RK_ME }, '我') : null];
}
function rankingPodium(title, rank, item) {
  return node('article', { class: `fv-rk-podium fv-rk-podium-${rank}` },
    node('h3', {}, title, rankingCrown()),
    item ? [node('div', { class: 'fv-rk-winner' }, rankingName(item)),
      node('div', { class: 'fv-rk-result' }, node('strong', {}, `$${Number(item.actual_cost).toFixed(4)}`),
        item.tentative ? node('span', { class: 'fv-rk-chip', title: '榜单可能不完整，该名次暂定' }, '暂定')
          : item.reward != null ? node('span', { class: 'fv-rk-chip' }, `💰 $${item.reward}`) : null)]
      : node('div', { class: 'fv-rk-vacant' }, '虚位以待'));
}
function economicalProgress({ me, min_tokens }) {
  if (!me) return null;
  const percent = Math.min(100, me.total_tokens / min_tokens * 100);
  const current = me.unit_price ? `当前 $${me.unit_price}/1M` : '';
  const gap = me.gap_to_leader ? `（距榜首差 $${me.gap_to_leader}/1M）` : '';
  const text = !me.qualified ? `🧭 我的干饭进度：${compact(me.total_tokens)} / ${compact(min_tokens)} (${Math.floor(percent)}%) ${current}`
    : me.is_leader ? `🔥 已满 1B 且暂居省钱榜首！${current}` : `🍽️ 已满 1B！${current}${gap}`;
  const fill = node('span');
  fill.style.width = `${percent}%`;
  return node('div', { class: 'fv-rk-quest' }, text,
    node('div', { class: 'fv-rk-progress', role: 'progressbar', 'aria-label': '我的干饭进度', 'aria-valuenow': Math.floor(percent),
      title: `${me.total_tokens.toLocaleString()} / ${min_tokens.toLocaleString()} Token` }, fill));
}
function economicalPodium(eco) {
  const { leader } = eco;
  return node('article', { class: 'fv-rk-podium fv-rk-podium-eco' },
    node('h3', {}, '🧾 拼单省钱王', Number(eco.amount) > 0 ? node('span', { class: 'fv-rk-chip' }, `💰 $${eco.amount}`) : null),
    node('div', {}, '🎯 ≥1B Token · 🧋 均价最低 · 🎁 同第 3 名'),
    leader ? [node('div', { class: 'fv-rk-winner' }, rankingName(leader),
      leader.dual_honor ? node('span', { class: 'fv-rk-chip fv-rk-dual' }, '👑×🧾 干饭省钱王') : null,
      eco.tentative ? node('span', { class: 'fv-rk-chip', title: '用量榜仅返回前 200 位用户，可能还有符合条件的用户，结果暂定' }, '暂定') : null),
    node('div', { class: 'fv-rk-result' }, node('strong', {}, `$${leader.unit_price}/1M`), `${compact(leader.total_tokens)} Token`)]
      : node('div', { class: 'fv-rk-vacant' }, '⏳ 席位待开张：首位月用量达 1B 的干饭人将暂居榜首！'),
    economicalProgress(eco));
}
function rankingHall(rows, eco) {
  if (!rows.length && !eco?.enabled) return null;
  // Podiums always use the server order, independent of the table's page and sort.
  return node('section', { class: 'fv-rk-honors' }, node('h2', {}, '🍽️ 本月干饭风云榜'),
    node('div', { class: eco?.enabled ? 'fv-rk-hall has-eco' : 'fv-rk-hall' },
      RK_HONORS.map((title, i) => rankingPodium(title, i + 1, rows.find(item => item.rank === i + 1))),
      eco?.enabled ? economicalPodium(eco) : null));
}
function rankingRow(item) {
  const rank = Number(item.rank) || 0;
  // A row the API marks tentative has no settled order yet (the upstream list was cut inside a tie):
  // plain number instead of a medal, and the reward cell says so instead of showing a prize.
  const medal = !item.tentative && RK_HONORS[rank - 1];
  return node('tr', { class: medal ? `${RK_ROW} fv-rk-top-${rank}` : RK_ROW },
    node('td', { class: `${RK_RANK_CELL} fv-rk-sticky-rank` }, medal
      ? node('span', { class: `fv-rk-crown fv-rk-crown-${rank}` }, rankingCrown(), node('span', {}, rank))
      : node('span', { class: RK_PLAIN, title: item.tentative ? '榜单可能不完整，该名次暂定' : undefined }, String(rank))),
    node('td', { class: `${RK_USER} fv-rk-sticky-user`, title: item.label },
      node('div', { class: 'fv-rk-identity' }, rankingName(item), item.user_id ? node('span', { class: RK_USER_ID }, `#${item.user_id}`) : null),
      item.is_economical ? node('span', { class: 'fv-rk-tag' }, item.dual_honor ? '👑🧾 干饭省钱王' : '🧾 省钱王') : null),
    node('td', { class: RK_NUM }, Number(item.requests).toLocaleString()),
    ['input_tokens', 'output_tokens', 'cache_tokens'].map(key => item[key] == null
      ? node('td', { class: RK_NUM, title: '已排除指纹验证用量，暂无可核对的分项数据' }, '—')
      : node('td', { class: RK_NUM }, compact(item[key]))),
    node('td', { class: RK_TOTAL }, compact(item.total_tokens)),
    node('td', { class: RK_COST }, `$${Number(item.actual_cost).toFixed(4)}`),
    node('td', { class: RK_NUM }, item.unit_price == null ? '—' : `$${item.unit_price}`),
    // The API sends the rule amount ready to show (30.00, 0.50, 0.004): a sub-cent prize must not read as $0.00.
    node('td', { class: RK_REWARD }, item.reward == null ? node('span', { class: RK_NONE }, item.tentative ? '暂定' : '—') : node('span', { class: RK_PRIZE }, `$${item.reward}`)));
}
// data === null draws the upstream loading row.
function rankingTable(data, showClaims) {
  const rows = Array.isArray(data?.ranking) ? data.ranking : [];
  const state = { sort: 'actual_cost', page: 1, pageSize: 20 };
  const head = node('thead', { class: RK_HEAD }), body = node('tbody', { class: RK_BODY }), foot = node('div');
  // A new sort column or page size starts again at the first page; the page always stays inside the list.
  function draw(reset = false) {
    if (reset) state.page = 1;
    state.page = Math.min(Math.max(1, state.page), Math.max(1, Math.ceil(rows.length / state.pageSize)));
    // Sorting only reorders rows on screen: rank and reward stay those of the official settlement order.
    const cheapest = state.sort === 'unit_price';
    const sortValue = item => cheapest ? (item.unit_price > 0 ? Number(item.unit_price) : Infinity) : -(Number(item[state.sort]) || 0);
    const sorted = state.sort === 'actual_cost' ? rows : [...rows].sort((a, b) => sortValue(a) - sortValue(b) || a.rank - b.rank);
    const placeholder = (classes, content) => node('tr', {}, node('td', { colspan: RK_SPAN, class: classes }, content));
    head.replaceChildren(node('tr', {},
      node('th', { class: `${RK_TH_RANK} fv-rk-sticky-rank`, scope: 'col' }, '#'),
      node('th', { class: `${RK_TH_USER} fv-rk-sticky-user`, scope: 'col' }, '用户'),
      RK_COLUMNS.map(([key, label]) => node('th', { class: RK_TH_SORT, 'aria-sort': key === state.sort ? (cheapest ? 'ascending' : 'descending') : undefined },
        node('button', { type: 'button', class: `${RK_SORT} ${key === state.sort ? RK_SORT_ON : RK_SORT_OFF}`, onclick: () => { if (key !== state.sort) { state.sort = key; draw(true); } } },
          label, key === state.sort ? [' ', node('span', { 'aria-hidden': 'true' }, cheapest ? '↑' : '↓')] : null))),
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
      data ? node('div', { class: RK_TOOLS },
        rows.length || data.truncated ? node('span', { class: RK_NOTE }, data.truncated ? `已列出 ${rows.length} 位用户，榜单可能不完整` : `共 ${rows.length} 位用户`) : null,
        showClaims ? node('button', { type: 'button', class: 'fv-rk-claim', onclick: showClaims }, '🎁 有奖励待领取') : null) : null),
    rankingHall(rows, data?.economical),
    rankingRuleGuide(data),
    node('div', { class: RK_SCROLL }, node('table', { class: RK_TABLE }, head, body)),
    foot);
}
function claimCard(award, dual) {
  const economical = award.award_type === 'economical';
  const title = economical ? (dual ? '🧾 拼单省钱王' : '🧾 拼单省钱王特别奖')
    : `👑 ${dual ? '消费' : '月度消耗'}第 ${award.rank} 名`;
  const stats = [`消耗 $${award.actual_cost}`, `${compact(award.tokens)} Token`];
  if (award.unit_price) stats.push(`$${award.unit_price}/1M`);
  return node(dual ? 'button' : 'div', dual ? { type: 'button', role: 'radio', class: 'fv-claim-card fv-claim-choice' } : { class: 'fv-claim-card' },
    node('strong', {}, title), node('span', { class: 'fv-claim-amount' }, `$${award.amount}`),
    node('span', { class: 'fv-claim-stats' }, stats.join(' · ')));
}
function celebrateClaim(dialog, result) {
  const particles = ['🎉', '✨', '🍖', '🍜', '🧋', '🧾'];
  const done = node('button', { type: 'button', class: 'fv-claim-primary', onclick: () => dialog.close() }, '🎊 开心收下');
  dialog.classList.add('is-claimed');
  dialog.replaceChildren(node('div', { class: 'fv-claim-panel' },
    node('div', { class: 'fv-claim-burst', 'aria-hidden': 'true' }, Array.from({ length: 24 }, (_, i) => node('span', {}, particles[i % particles.length]))),
    node('div', { class: 'fv-claim-amount' }, `+$${result.amount}`),
    node('h2', { id: 'fv-claim-title' }, '已存入您的账户余额'),
    result.forfeited_award_id ? node('p', {}, '另一项奖励已自动放弃，双料荣誉保留。') : null, done));
  done.focus();
}
function showRewardClaims(claims) {
  // Claim one month at a time. A fresh ranking read after closing determines what is still available.
  const newest = [...claims].sort((a, b) => b.month.localeCompare(a.month))[0];
  const awards = claims.filter(item => item === newest || (item.month === newest.month && newest.choice_group && item.choice_group === newest.choice_group));
  const dual = awards.length === 2;
  const [year, month] = newest.month.split('-');
  const badge = dual ? '👑×🧾' : newest.award_type === 'rank' ? '👑' : '🧾';
  const dialog = node('dialog', { class: 'fv-claim-dialog', 'aria-labelledby': 'fv-claim-title' });
  const countdown = node('time', { class: 'fv-claim-clock', datetime: newest.claim_expires_at });
  const cards = awards.map(award => claimCard(award, dual));
  const alert = node('p', { role: 'alert', hidden: true });
  const submit = node('button', { type: 'button', class: 'fv-claim-primary', onclick: claim });
  const later = node('button', { type: 'button', class: 'fv-claim-later', onclick: () => dialog.close() }, '稍后再领');
  let selected, timer, refreshOnClose = false;
  function choose(index) {
    selected = awards[index];
    submit.textContent = dual ? `✨ 确认领取所选奖励（$${selected.amount}）` : `✨ 立即领取 $${selected.amount}`;
    if (dual) cards.forEach((card, i) => {
      card.tabIndex = i === index ? 0 : -1;
      card.setAttribute('aria-checked', String(i === index));
    });
  }
  if (dual) cards.forEach((card, i) => {
    card.onclick = () => choose(i);
    card.onkeydown = event => {
      if (!['ArrowRight', 'ArrowLeft', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
      event.preventDefault();
      choose(1 - i);
      cards[1 - i].focus();
    };
  });
  choose(dual && Number(awards[1].amount) > Number(awards[0].amount) ? 1 : 0);
  function stopClaim(message) {
    clearInterval(timer);
    refreshOnClose = true;
    alert.textContent = message;
    alert.hidden = false;
    submit.disabled = submit.hidden = true;
    if (dual) cards.forEach(card => { card.disabled = true; });
    later.disabled = false;
    later.textContent = '关闭并刷新榜单';
    later.focus();
  }
  function tick() {
    const remaining = Date.parse(newest.claim_expires_at) - Date.now();
    if (remaining <= 0) {
      countdown.textContent = '⏳ 领取期限已过';
      stopClaim('按本机时间已到期，请刷新榜单核实奖励状态。');
      return;
    }
    const hours = Math.floor(remaining / 3600000);
    const left = hours ? `${Math.floor(hours / 24)} 天 ${hours % 24} 小时` : '不足 1 小时';
    countdown.textContent = `⏳ 剩余 ${left}失效，逾期作废`;
  }
  async function claim() {
    if (submit.disabled) return;
    tick();
    if (submit.disabled) return;
    clearInterval(timer);
    refreshOnClose = true;
    submit.disabled = later.disabled = true;
    if (dual) cards.forEach(card => { card.disabled = true; });
    submit.replaceChildren(node('span', { class: 'spinner', 'aria-hidden': 'true' }), '正在存入余额…');
    const controller = new AbortController();
    const deadline = setTimeout(() => controller.abort(), 45000);
    try {
      const result = await request('/ranking/claim', 'POST', { month: selected.month, award_id: selected.award_id }, { signal: controller.signal });
      if (result?.ok !== true) throw new Error();
      celebrateClaim(dialog, result);
    } catch (error) {
      // A disconnected POST may already have credited the account. Re-read before allowing another choice.
      stopClaim(error.status >= 400 ? error.message : '未能确认入账结果，请先核对余额，不要重复领取。');
    } finally {
      clearTimeout(deadline);
    }
  }
  dialog.append(node('div', { class: 'fv-claim-panel' },
    node('div', { class: 'fv-claim-aura', 'aria-hidden': 'true' }),
    node('div', { class: 'fv-claim-badge', 'aria-hidden': 'true' }, badge),
    node('h2', { id: 'fv-claim-title', tabindex: '-1', autofocus: true }, `🎉 恭喜获得 ${year}年${Number(month)}月 月度奖励！`), countdown,
    dual ? [node('div', { class: 'fv-claim-dual' }, node('strong', {}, '👑×🧾 干饭省钱王！您同时拿下消费榜与最省特别奖！'),
      node('p', {}, '荣誉与动效同享，现金奖励仅可二选一，确认领取后另一项将自动放弃。')),
    node('div', { class: 'fv-claim-options', role: 'radiogroup', 'aria-label': '选择一项奖励' }, cards)] : cards[0],
    alert, submit, later));
  dialog.oncancel = event => { if (later.disabled) event.preventDefault(); };
  dialog.onclose = () => {
    clearInterval(timer);
    dialog.remove();
    if (refreshOnClose) ranking(false);
  };
  featureMain.append(dialog);
  dialog.showModal();
  timer = setInterval(tick, 60000);
  tick();
}
async function ranking(autoOpen = true) {
  featureMain.replaceChildren(rankingTable(null));
  try {
    const data = await request('/ranking');
    const showClaims = Array.isArray(data.my_claims) && data.my_claims.length ? () => showRewardClaims(data.my_claims) : null;
    featureMain.replaceChildren(rankingTable(data, showClaims));
    if (autoOpen && showClaims) showClaims();
  } catch (error) {
    showReadError(featureMain, error, () => ranking(autoOpen));
  }
}
// 可用模型 is display only. Names are the gateway's own listing for each group; capabilities and
// reference prices are what the public model catalog states, or an administrator's supplied reference
// price where the catalog has none. Nothing here is this site's pricing.
const EFFORT_LABELS = { minimal: '最低', low: '低', medium: '中', high: '高', xhigh: '很高', max: '最高' };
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
// A level is copied as its raw value (low, high), never as its Chinese label; the iframe fallbacks of
// copyText apply here too.
function effortButton(level, isDefault, live) {
  const button = node('button', { type: 'button', class: `fv-cat-effort${isDefault ? ' is-default' : ''}`,
    title: `${level}${isDefault ? '（模型默认）' : ''} · ${EFFORT_LABELS[level] || level}`, 'aria-label': `复制档位 ${level}` }, level);
  button.addEventListener('click', async () => {
    if (!await copyText(level)) { announce(live, `复制失败，请手动复制 ${level}`); return; }
    announce(live, `已复制 ${level}`);
    button.classList.add('is-copied');
    clearTimeout(button._reset); button._reset = setTimeout(() => button.classList.remove('is-copied'), 1600);
  });
  return button;
}
function modalities(labels) { return labels.map(kind => MODALITY_LABELS[kind] || kind).join(' '); }
// Only a visible plot needs scripts. Resolve both relative to this versioned entry point,
// not the iframe URL (which may also live below a Pages repository prefix).
const featureScript = new URL(document.currentScript.src);
let trendScripts;
function loadCatalogCharts() {
  const load = file => new Promise(resolve => {
    const src = new URL(file, featureScript);
    src.search = featureScript.search;
    const script = node('script', { src: src.href, onload: () => resolve(true), onerror: () => resolve(false) });
    document.head.append(script);
  });
  return trendScripts ||= Promise.all([window.Chart || load('chart.umd.js'),
    window.helperLatencyTrend || load('latency-trend.js')]).then(() => Boolean(window.Chart && window.helperLatencyTrend));
}

// A snapshot covers the whole site, not one group. Never join by an alias or guess a missing hour.
function catalogSamples(snapshot) {
  const samples = new Map();
  if (!Array.isArray(snapshot?.models) || typeof snapshot.updated_at !== 'string') return samples;
  for (const item of snapshot.models) {
    if (!Array.isArray(item?.hours)) continue;
    const { model, hours } = item;
    const metric = ['first_token', 'duration'].find(key => hours.every(hour => typeof hour?.label === 'string' && hour[key])
      && hours.some(hour => hour[key].p50 != null));
    if (metric) samples.set(model, { date: snapshot.date, hours, metric });
  }
  return samples;
}

function catalogTrends(groups, signal) {
  const plots = new Map();
  const tip = node('div', { id: 'fv-cat-tooltip', class: 'fv-cat-tooltip', role: 'tooltip', 'aria-live': 'polite', 'aria-atomic': 'true', hidden: true });
  let source, loading, ready = false;
  function hide() {
    source?.canvas?.parentElement?.removeAttribute('aria-describedby');
    tip.hidden = true; tip.replaceChildren(); source = null;
  }
  function clearCursor() {
    const chart = source;
    if (!chart?.canvas) return;
    hide();
    chart.setActiveElements([]);
    chart.tooltip.setActiveElements([], { x: 0, y: 0 });
    chart.draw();
  }
  function tooltip({ chart, tooltip }) {
    if (!tooltip.opacity || !tooltip.body.length) { if (source === chart) hide(); return; }
    // An on-canvas tooltip would be clipped to the sparkline or the table's scrolling container.
    if (source !== chart) clearCursor();
    source = chart;
    chart.canvas.parentElement.setAttribute('aria-describedby', tip.id);
    tip.replaceChildren(node('strong', {}, tooltip.title[0]),
      ...tooltip.body[0].lines.map(line => node('span', {}, line)));
    tip.hidden = false;
    position();
  }
  function position() {
    if (!source?.canvas) return;
    const box = source.canvas.getBoundingClientRect();
    const left = box.left + source.tooltip.caretX - tip.offsetWidth / 2;
    tip.style.left = `${Math.max(8, Math.min(left, innerWidth - tip.offsetWidth - 8))}px`;
    const top = box.top >= tip.offsetHeight + 12 ? box.top - tip.offsetHeight - 6 : box.bottom + 6;
    tip.style.top = `${Math.max(6, Math.min(top, innerHeight - tip.offsetHeight - 6))}px`;
  }
  function unmount(plot, row) {
    if (!row.chart) return;
    if (source === row.chart) hide();
    plot.onkeydown = plot.onfocus = plot.onblur = null;
    plot.onpointerdown = plot.onpointermove = plot.onpointerleave = plot.onpointercancel = null;
    row.chart.destroy(); row.chart = null;
    plot.replaceChildren();
  }
  function sync() {
    for (const [plot, row] of plots) {
      if (!plot.isConnected || !row.visible || plot.closest('[hidden]')) {
        unmount(plot, row);
        if (!plot.isConnected) { viewport.unobserve(plot); plots.delete(plot); }
      } else if (ready && !row.chart) {
        const canvas = node('canvas', { 'aria-hidden': 'true' });
        plot.append(canvas);
        row.chart = helperLatencyTrend.trend(canvas, row.date, row.hours, row.metric, tooltip, plot);
      }
    }
  }
  const viewport = new IntersectionObserver(entries => {
    for (const entry of entries) {
      const row = plots.get(entry.target);
      if (!row) continue;
      row.visible = entry.isIntersecting;
      if (row.visible && !loading) {
        loading = loadCatalogCharts().then(ok => {
          ready = ok;
          groups.classList.toggle('fv-cat-data-only', !ok);
          sync(); // a filter, full response or access change may have removed the row
        });
      }
    }
    sync();
  });
  const theme = new MutationObserver(() => {
    for (const [plot, row] of plots) unmount(plot, row);
    sync();
  });
  function dismiss(event) {
    if (event.key === 'Escape' || (event.type === 'pointerdown' && !source?.canvas?.parentElement?.contains(event.target))) clearCursor();
  }
  function destroy() {
    viewport.disconnect(); theme.disconnect();
    for (const [plot, row] of plots) unmount(plot, row);
    plots.clear(); tip.remove();
    window.removeEventListener('scroll', clearCursor, true);
    window.removeEventListener('resize', position);
    document.removeEventListener('pointerdown', dismiss, true);
    document.removeEventListener('keydown', dismiss);
  }
  signal.addEventListener('abort', destroy, { once: true });
  window.addEventListener('scroll', clearCursor, true);
  window.addEventListener('resize', position);
  document.addEventListener('pointerdown', dismiss, true);
  document.addEventListener('keydown', dismiss);
  theme.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'data-accent'] });
  document.body.append(tip);

  function cell(name, sample) {
    if (!sample) return null;
    const label = sample.metric === 'first_token' ? '首字延迟' : '总耗时';
    const plot = node('span', { class: 'fv-cat-plot', role: 'img', tabindex: '0',
      'aria-label': `${name} · 今日${label}中位数，左右方向键查看各小时的中位数与 P95` });
    plots.set(plot, { ...sample });
    viewport.observe(plot);
    return plot;
  }
  return { cell, sync, destroy };
}
function catalogCells(model, data, sample) {
  const known = model.known === true;
  const name = node('code', {}, model.name);
  const mode = MODE_LABELS[model.mode] ? node('span', { class: 'badge badge-gray fv-cat-mode' }, MODE_LABELS[model.mode]) : null;
  const inputs = model.input_modalities?.length ? modalities(model.input_modalities) : null;
  const outputs = model.output_modalities?.length ? modalities(model.output_modalities) : null;
  const reasoning = model.reasoning;
  // The published levels never include none, whichever source states them; a default that is gone goes with it.
  const efforts = (Array.isArray(reasoning?.efforts) ? reasoning.efforts : []).filter(level => level !== 'none');
  const defaultLevel = efforts.includes(reasoning?.default) ? reasoning.default : null;
  // Facts the administrator supplemented (the API marks them in `provenance`) read as entered
  // reference values, never as the verified public catalog's word.
  const prov = model.provenance && typeof model.provenance === 'object' ? model.provenance : {};
  const supClass = keys => (keys.some(key => prov[key]) || !known) ? 'fv-muted' : '';
  const cells = {
    model: node('td', { class: 'fv-cat-model' }, node('div', { class: 'fv-cat-model-cell' },
      node('div', { class: 'fv-cat-name' }, name, mode), copyButton(model.name, data.live, model.name, name))),
    modalities: node('td', { class: 'fv-cat-modal', 'data-label': '输入 → 输出' },
      inputs || outputs ? [node('span', { class: supClass(['input_modalities']), title: prov.input_modalities ? '管理员补录，非公开模型库数据' : '' }, inputs || '—'),
        node('span', { 'aria-hidden': 'true' }, ' → '),
        node('span', { class: supClass(['output_modalities']), title: prov.output_modalities ? '管理员补录，非公开模型库数据' : '' }, outputs || '—')] : null),
    reasoning: node('td', { class: 'fv-cat-reasoning', 'data-label': '思考强度' },
      efforts.length ? node('span', { class: 'fv-cat-efforts' }, efforts.map(level => effortButton(level, level === defaultLevel, data.live)),
        prov.efforts ? node('span', { class: 'fv-muted fv-cat-supplement', title: '档位为管理员补录，非公开模型库数据' }, '（补录）') : null)
        : reasoning?.supported ? node('span', { class: 'fv-cat-thinking', title: '公开模型库未公布具体档位' }, '支持思考') : null),
    tokens: node('td', { class: 'fv-cat-tokens', 'data-label': '上下文 / 最大输出' },
      model.context_tokens || model.max_output_tokens
        ? [node('span', { title: prov.context_tokens ? '管理员补录，非公开模型库数据' : '' }, model.context_tokens ? compact(model.context_tokens) : '—'),
          node('span', { class: 'fv-cat-sep' }, ' / '),
          node('span', { title: prov.max_output_tokens ? '管理员补录，非公开模型库数据' : '' }, model.max_output_tokens ? compact(model.max_output_tokens) : '—')] : null),
    latency: node('td', { class: 'fv-cat-latency', 'data-label': '今日性能' }, data.trends?.cell(model.name, sample)),
    price: node('td', { class: 'fv-cat-price', 'data-label': '参考价' }, priceCell(model, data)),
  };
  // A missing fact reads as "not stated", never as a blank or an invented value.
  for (const cell of Object.values(cells)) if (!cell.firstChild) cell.append('—');
  return cells;
}
// A public price needs no mark. A supplied one says where it comes from, and while the public catalog is
// unreachable a model without a supplied price is simply unknown, not "not in the catalog".
function priceCell(model, data) {
  const price = model.price;
  if (!price) return data.catalog ? node('span', { class: 'fv-muted' }, '未收录参考价') : null;
  const cache = [['cache_read', '缓存读'], ['cache_write', '缓存写']].filter(([key]) => price[key] !== null && price[key] !== undefined);
  return node('span', { class: 'fv-cat-prices' },
    node('span', {}, node('span', { class: 'fv-muted' }, '输入 '), unitPrice(price.input), node('span', { class: 'fv-cat-sep' }, ' · '),
      node('span', { class: 'fv-muted' }, '输出 '), unitPrice(price.output)),
    cache.length ? node('span', { class: 'fv-cat-cache' }, cache.flatMap(([key, label], index) =>
      [index ? node('span', { class: 'fv-cat-sep' }, ' · ') : null, node('span', { class: 'fv-muted' }, `${label} `), unitPrice(price[key])])) : null,
    model.price_source === 'custom' ? node('span', { class: 'pill amber fv-cat-source', title: '管理员补录 · 未核验为官方价' }, '管理员补录 · 参考价') : null);
}
// Column, header, and a header tooltip saying where the fact comes from: the verified public
// catalog by default, the administrator's supplement where a cell says so.
const CATALOG_COLUMNS = [['model', '模型'], ['modalities', '输入 → 输出', '输入与输出模态：优先为公开模型库数据；标「管理员补录」的为管理员补录，未核验'],
  ['reasoning', '思考强度', 'reasoning_effort 的取值：网关另有说明时以网关为准，否则为公开模型库公布的档位；标「补录」的为管理员补录。点击档位可复制'],
  ['tokens', '上下文 / 最大输出', 'Token 上限：优先为公开模型库数据；标「管理员补录」的为管理员补录，未核验'],
  ['latency', '今日性能', '每小时首字延迟中位数；未记录首字时显示总耗时。空白表示无样本，悬停可查看中位数和 P95'],
  ['price', '参考价', '优先为公开模型库的厂商公开价；标「管理员补录」的为管理员补录的参考价，未核验为官方价。USD / 百万 Token，不是本站售价', 'right']];
// The price column needs the administrator's switch and at least one price to show, public or supplied.
const catalogHasPrice = data => data.prices && (data.catalog || data.groups?.some(item => item.models?.some(model => model.price)));
// Capability columns appear with the public catalog, or without it when a listed model carries
// that fact anyway — the only source then is the administrator's supplement, marked per cell.
const catalogHasCapability = data => data.catalog || data.groups?.some(item => item.models?.some(model =>
  model.input_modalities?.length || model.output_modalities?.length || model.reasoning || model.context_tokens || model.max_output_tokens));
function catalogGroup(item, data, samples) {
  const performance = samples.some(Boolean);
  const columns = CATALOG_COLUMNS.filter(([key]) => key === 'latency' ? performance
    : key === 'model' || (key === 'price' ? catalogHasPrice(data) : catalogHasCapability(data)));
  const rows = item.models.map((model, index) => {
    const cells = catalogCells(model, data, samples[index]);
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
  const pending = item.status === 'pending';
  // An unreadable listing has no count: "0 个模型" would read as an empty group.
  const count = node('span', { class: 'fv-muted fv-cat-count' }, !listed ? '' : item.status === 'empty' ? '当前未公布可用模型' : `${rows.length} 个模型`);
  // Why a listing is stale or missing is sent to administrators only.
  const card = node('article', { class: 'card fv-cat-group' },
    node('header', { class: 'fv-cat-head' }, groupBadge(item), count,
      performance ? node('span', { class: 'fv-muted fv-cat-legend', title: `${data.latency.date} · ${data.latency.timezone}` },
        `今日性能 · 全站 · 更新于 ${data.latency.updated_at.slice(11, 16)}`) : null,
      listed && rows.length ? copyAll : null),
    item.stale ? node('p', { class: 'fv-muted fv-cat-stale' }, '暂时无法更新，以下为上次读取的清单', item.note ? `：${item.note}` : null) : null,
    pending ? node('p', { class: 'fv-muted fv-cat-state', role: 'status' }, node('span', { class: 'spinner', 'aria-hidden': 'true' }), '正在读取该分组…')
      : listed ? null : node('p', { class: 'fv-muted fv-cat-state' }, '暂时无法读取该分组的模型清单，请稍后再试', item.note ? node('span', { class: 'fv-cat-note' }, item.note) : null),
    rows.length ? node('div', { class: 'table-wrap' }, node('table', { class: 'table fv-table fv-cat-table' },
      node('thead', {}, node('tr', {}, columns.map(([key, label, hint, align]) => node('th', { class: `fv-cat-th${align === 'right' ? ' fv-num' : ''}${key === 'latency' ? ' fv-cat-latency' : ''}`, scope: 'col', title: hint }, label)))),
      node('tbody', {}, rows.map(row => row.element)))) : null);
  return { id: String(item.id), name: String(item.name || '').toLowerCase(), element: card, rows, count, total: rows.length };
}
const localTime = value => { try { return new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(value)); } catch (_) { return ''; } };
async function catalog() {
  const live = node('p', { class: 'fv-sr-only', role: 'status', 'aria-live': 'polite' });
  const search = node('input', { type: 'search', class: 'fv-input fv-cat-search', placeholder: '搜索模型或分组', 'aria-label': '搜索模型或分组', autocomplete: 'off' });
  const summary = node('span', { class: 'fv-muted' });
  const groups = node('div', { class: 'fv-cat-groups' });
  const none = node('div', { class: 'fv-muted fv-cat-none', hidden: true }, '没有匹配的模型或分组');
  const toolbar = node('div', { class: 'fv-toolbar fv-cat-toolbar', hidden: true }, search, summary);
  const progress = loadingStatus(openingLabels.catalog);
  const report = node('div', { class: 'feature-context', hidden: true });
  const foot = node('p', { class: 'fv-muted fv-foot fv-cat-foot' });
  featureMain.replaceChildren(node('section', { class: 'fv fv-cat' }, toolbar, live, progress, report, groups, none, foot));
  foot.hidden = true;
  let cards = [], inFlight = false, pending = false, trends;
  const snapshots = new Map();
  // Expire in the site's time zone, even if this iframe slept through midnight.
  // Drop only the performance column; do not refresh the model directory or usage.
  let expiryTimer, expiresAt;
  function expire() {
    clearTimeout(expiryTimer);
    if (!expiresAt) return;
    const remaining = expiresAt - Date.now();
    if (remaining > 0) {
      expiryTimer = setTimeout(expire, Math.min(remaining, 86400000));
      return;
    }
    expiresAt = null;
    trends?.destroy(); trends = null;
    groups.querySelectorAll('.fv-cat-legend, .fv-cat-latency').forEach(el => el.remove());
    for (const entry of snapshots.values()) entry.key = null;
  }
  document.addEventListener('visibilitychange', expire, { signal: lifetime.signal });
  lifetime.signal.addEventListener('abort', () => clearTimeout(expiryTimer), { once: true });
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
    none.hidden = !toolbar.hidden && !pending ? !(query && visible === 0) : true;
    trends?.sync();
  };
  search.addEventListener('input', filter);
  function paint(data, complete) {
    if (!Array.isArray(data?.groups) || data.groups.some(item => !item || !Array.isArray(item.models) ||
        item.models.some(model => !model || typeof model.name !== 'string')) ||
        (complete ? data.groups.some(item => item.status === 'pending')
                  : Boolean(data.pending) !== data.groups.some(item => item.status === 'pending'))) {
      throw portalError('可用模型响应格式不完整，请重试。');
    }
    pending = data.groups.some(item => item.status === 'pending');
    const display = [catalogHasPrice(data), catalogHasCapability(data)];
    expiresAt = Date.parse(data.latency?.expires_at);
    const samples = !window.IntersectionObserver || expiresAt <= Date.now() ? new Map() : catalogSamples(data.latency);
    if (samples.size) trends ||= catalogTrends(groups, lifetime.signal);
    data.trends = trends;
    data.live = live;
    const retained = new Set();
    cards = data.groups.map(item => {
      const id = String(item.id);
      retained.add(id);
      const hourly = item.models.map(model => samples.get(model.name));
      const key = JSON.stringify([display, item, hourly.some(Boolean) && [data.latency.updated_at, data.latency.timezone, hourly]]);
      let entry = snapshots.get(id);
      if (!entry || entry.key !== key) {
        entry?.card.element.remove();
        snapshots.set(id, entry = { key, card: catalogGroup(item, data, hourly) });
      }
      return entry.card;
    });
    for (const [id, entry] of snapshots) if (!retained.has(id)) { entry.card.element.remove(); snapshots.delete(id); }
    cards.forEach((card, index) => {
      if (groups.children[index] !== card.element) groups.insertBefore(card.element, groups.children[index] || null);
    });
    toolbar.hidden = false;
    progress.hidden = true;
    const total = cards.reduce((sum, card) => sum + card.total, 0);
    summary.textContent = `${cards.length} 个分组 · ${total} 个模型` + (data.updated_at ? ` · 更新于 ${localTime(data.updated_at)}` : '');
    const notes = ['清单为各分组网关当前公布的模型，不保证每个模型此刻都可调用。'];
    // A disabled price switch must not even name a price source.
    const hasSupplementedFacts = data.groups.some(item => item.models.some(model => model.provenance && typeof model.provenance === 'object' && Object.keys(model.provenance).length));
    notes.push(data.catalog
      ? (hasSupplementedFacts
        ? '输入/输出模态、思考强度与 Token 上限优先来自公开模型库；标「补录」的为管理员补录，仅供参考。'
        : '输入/输出模态与思考强度来自公开模型库，仅供参考。')
      : (catalogHasCapability(data)
        ? '公开模型库暂不可用：模型能力仅展示管理员补录的信息（未核验），公开参考价暂无法展示。'
        : '公开模型库暂不可用，暂无法展示模型能力与公开参考价。'));
    if (data.catalog_bundled) notes.push(`使用${data.prices ? '内置参考价' : '内置模型目录'} · 公开目录快照 ${stamp(data.catalog_verified_at)} UTC（非实时）。`);
    else if (data.catalog_stale && data.catalog_verified_at) notes.push(`当前使用公开模型库缓存，上次核验于 ${stamp(data.catalog_verified_at)} UTC。`);
    if (data.prices && data.catalog) notes.push('参考价优先为公开模型库的厂商公开价（USD / 百万 Token）；标「管理员补录」的为管理员补录的参考价，未核验为官方价。均不是本站售价。');
    else if (catalogHasPrice(data)) notes.push('标「管理员补录」的参考价为管理员补录，未核验为官方价，不是本站售价。');
    foot.textContent = notes.join(' ');
    foot.hidden = false;
    filter();
    expire();
  }
  async function load() {
    if (inFlight) return;
    inFlight = true;
    const signal = lifetime.signal;
    report.hidden = true;
    report.replaceChildren();
    if (!cards.length) progress.hidden = false;
    try {
      const data = await request('/catalog?view=quick');
      if (signal.aborted) return;
      paint(data, false);
      if (pending) {
        const full = await request('/catalog');
        if (!signal.aborted) paint(full, true);
      }
    } catch (error) {
      if (signal.aborted) return;
      const denied = accessStopped(error);
      if (denied) {
        trends?.destroy();
        cards = []; snapshots.clear(); groups.replaceChildren();
        toolbar.hidden = none.hidden = foot.hidden = true;
      } else {
        // A partial success stays usable; mark only the unfinished groups as failed.
        for (const card of cards) {
          const state = card.element.querySelector('.fv-cat-state[role="status"]');
          if (state) {
            state.removeAttribute('role');
            state.textContent = '暂时无法读取该分组的模型清单';
            // The same pending response on retry must restore this group's spinner.
            snapshots.get(card.id).key = null;
          }
        }
      }
      progress.hidden = true;
      showReadError(report, error, denied ? null : load);
    } finally { inFlight = false; }
  }
  await load();
}
async function benchmark(role) {
  const gallery = node('div'); featureMain.append(gallery);
  const controller = helperGallery(gallery, { request, settingsUrl: role === 'admin' ? '/_helper/setup#analytics' : undefined });
  await controller.ready;
}
function showReadError(container, error, retry) {
  container.replaceChildren(node('p', { role: 'alert' }, error.message || '暂时无法读取，请稍后再试。'),
    retry ? node('button', { type: 'button', class: 'btn btn-secondary btn-sm', onclick: retry }, '重新加载') : null);
  container.hidden = false;
}
async function initialize() {
  document.title = `${titles[feature] || '用户工具'} · sub2api Helper`;
  featureMain.setAttribute('aria-label', titles[feature] || '用户工具');
  const signal = lifetime.signal;
  featureMain.replaceChildren(loadingStatus(openingLabels[feature] || '正在加载…'));
  try {
    if (!titles[feature]) throw new Error('此功能页面不存在。');
    if (!portalSession) {
      if (!loginToken) throw portalError('请从 sub2api 的自定义菜单进入此页面，以验证你的登录身份。', 401);
      const session = await request('/session', 'POST', { token: loginToken });
      if (signal.aborted) return;
      loginToken = '';
      portalSession = session?.session;
      portalRole = session?.role;
      if (!portalSession) throw portalError('登录身份验证失败，请从 sub2api 菜单重新打开。', 401);
    }
    // These endpoints gate the module themselves. A redundant /modules call costs two more upstream reads.
    if (feature === 'benchmark') { featureMain.replaceChildren(); await benchmark(portalRole); return; }
    if (feature === 'catalog') { await catalog(); return; }
    if (feature === 'guide') {
      // /guide checks the module, its placement and the visitor itself; a /modules round trip first only delays it.
      const handbook = await request('/guide');
      if (signal.aborted) return;
      featureMain.replaceChildren(helperOnboarding.render(handbook, request));
      return;
    }
    if (feature === 'polls') {
      await helperPolls.portal(featureMain, request, focusPoll());
      return;
    }
    if (feature === 'operations') {
      const container = node('div'); featureMain.replaceChildren(container);
      await helperOperationsView(container, { request: query => request(`/operations?${query}`), publicPage: true }).ready;
    } else if (feature === 'pricing') await pricing(); else await ranking();
  } catch (err) {
    if (signal.aborted) return;
    const retry = quickerFeature && !accessStopped(err) && portalSession ? initialize : null;
    loginToken = '';
    const failure = node('div', { class: 'feature-context' });
    showReadError(failure, err, retry);
    featureMain.replaceChildren(failure);
  }
}
if (quickerFeature) {
  window.addEventListener('pagehide', () => {
    lifetime.abort();
    loginToken = '';
    featureMain.replaceChildren();
  });
  window.addEventListener('pageshow', event => {
    if (!event.persisted) return;
    lifetime = new AbortController();
    initialize();
  });
}
initialize();
