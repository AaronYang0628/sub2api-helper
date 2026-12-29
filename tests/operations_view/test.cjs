/* Offline browser regression for the operations ledger view (helper/static/operations-view.js): the
 * three-column cash-flow SVG, its legend, the period filter and the ledger list. The server sends the
 * production Content-Security-Policy with the real stylesheets, so an inline style or injected markup
 * would be refused and reported. The last part opens the page sub2api embeds (helper/static/feature.html)
 * and feeds it the public projection the real server code produces for an in-memory book. No service,
 * model, payment or mail is touched.
 *
 *   HELPER_PLAYWRIGHT_PATH=/path/to/playwright-core HELPER_CHROMIUM_PATH=/usr/bin/chromium \
 *     HELPER_PYTHON_PATH=.venv/bin/python node tests/operations_view/test.cjs
 */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { createRequire } = require('node:module');
const { spawnSync } = require('node:child_process');
const root = path.resolve(__dirname, '../..');
const { chromium } = createRequire(path.join(root, 'ui/package.json'))(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');
const CSP = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'";
// The embedded ledger names no one: who paid is a column of the management console alone.
const PUBLIC_COLUMNS = ['日期与时间', '分类', '金额', '支付方式', '备注'];
const PAGE = '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,"><title>operations view fixture</title>'
  + '<script src="/_helper/static/icons.js" defer></script><script src="/_helper/static/payment-icons.js" defer></script><script src="/_helper/static/subscription-platform.js" defer></script><script src="/_helper/static/operations-view.js" defer></script>'
  + '<link rel="stylesheet" href="/_helper/static/style.css"><link rel="stylesheet" href="/_helper/static/operations-view.css"></head>'
  + '<body class="feature-body"><div class="feature-shell"><main id="feature-main" class="feature-main"></main></div></body></html>';
// Fixtures are built inside the page (functions cannot cross the bridge). A category key and a note carry
// markup: both must reach the document as text.
const FIXTURES = String.raw`
  window.__xss = '<img src=x onerror=window.PWNED=1>';
  const row = (date, direction, category, amount, extra) => ({ date, direction, category, amount, person: '用户', ...extra });
  // ¥300 received, ¥500 paid: a −¥200 net cash flow, whatever a price comparison says.
  window.__balanced = {
    period: '2026-11', timezone: 'Asia/Shanghai', currency: 'CNY', page: 1, page_size: 20, total: 3,
    summary: { income: '300.00', expense: '500.00', net: '-200.00' },
    annual_summary: { year: 2026, income: '1300.00', expense: '1500.01', net: '-200.01', count: 8 },
    categories: { income: [{ category: 'recharge', amount: '300.00' }], expense: [{ category: 'subscription', amount: '500.00' }] },
    items: [row('2026-11-03', 'income', 'recharge', '300.00'), row('2026-11-05', 'expense', 'subscription', '500.00'), row('2026-11-06', 'expense', 'refund', '0.00')],
    sync: { state: 'never', last_complete_at: null, review_count: 0 },
  };
  window.__rows = Array.from({ length: 25 }, (_, index) => row('2026-11-' + String(index % 28 + 1).padStart(2, '0'), index % 3 ? 'income' : 'expense', index % 3 ? 'recharge' : 'servers', index % 3 ? '12.00' : '7.50'));
  // Exactness: amounts beyond what a float can add, an unknown expense category, and two private rows.
  // A full month: every expense category, a sync that failed, and a funding gap.
  window.__many = {
    period: '2026', timezone: 'Asia/Shanghai', currency: 'CNY', page: 1, page_size: 20, total: 0,
    summary: { income: '8000.00', expense: '9501.00', net: '-1501.00' },
    category_labels: { custom_backup: '异地备份', custom_certificate: '证书托管' },
    categories: {
      income: [{ category: 'recharge', amount: '7999.00' }, { category: 'other_income', amount: '1.00' }],
      expense: [{ category: 'subscription', amount: '3000.00' }, { category: 'servers', amount: '2500.00' }, { category: 'network', amount: '1200.00' }, { category: 'electricity', amount: '800.00' }, { category: 'maintenance', amount: '2000.00' }, { category: 'refund', amount: '0.50' }, { category: 'fees', amount: '0.10' }, { category: 'custom_backup', amount: '0.12' }, { category: 'custom_certificate', amount: '0.28' }],
    },
    items: [row('2026-11-01', 'expense', 'custom_backup', '0.12', { source: 'recurring_cost', note: 'private backup invoice' })], sync: { state: 'failed', last_complete_at: '2026-09-30T16:00:00Z', review_count: 3, error: 'timeout', error_text: '读取订单超时，已保留上次完整快照', last_attempt_at: '2026-10-31T04:00:00Z' },
  };
  window.__rich = {
    period: '2026', timezone: 'Asia/Shanghai', currency: 'CNY', page: 1, page_size: 20, total: 2,
    summary: { income: '90071992547410.03', expense: '1251.35', net: '90071992546158.68' },
    category_labels: { custom_text: window.__xss },
    categories: {
      income: [{ category: 'recharge', amount: '90071992547409.93' }, { category: 'other_income', amount: '0.10' }],
      expense: [{ category: 'fees', amount: '0.10' }, { category: 'other_expense', amount: '0.07' }, { category: 'custom_text', amount: '1.00' }, { category: 'servers', amount: '1200.18' }, { category: 'maintenance', amount: '50.00' }],
    },
    items: [
      row('2026-01-02', 'income', 'recharge', '90071992547409.93', { id: 7, revision: 2, source: 'order', payment_icon: 'alipay', payment_method: '支付宝（公司账户）', note: window.__xss, reference: 'INV-1' }),
      row('2026-02-03', 'expense', 'maintenance', '50.00', { source: 'manual', payment_icon: 'unknown-mark', payment_method: '', note: '', reference: '' }),
      row('2026-02-09', 'expense', 'servers', '9.90', { id: 9, revision: 3, source: 'manual', payment_icon: '', payment_method: '', note: '重复登记', reference: '', voided: true }),
    ],
    sync: { state: 'ok', last_complete_at: '2026-10-31T04:00:00Z', review_count: 2, error: '', error_text: '', last_attempt_at: '2026-10-31T04:00:00Z' },
    unresolved: [
      { order_id: 501, status: 'PAID', review: 'currency', review_text: '订单币种不是人民币或缺失，未自动入账', amount: '12.50', currency: 'USD', paid_date: '2026-01-04', entry_id: null, payment_type: 'stripe', updated_at: '2026-10-31T04:00:00Z' },
      { order_id: 502, status: 'REFUNDED', review: 'refunded', review_text: '订单已发生退款，请按实际人民币金额登记退款支出', amount: null, currency: 'CNY', paid_date: '2026-01-05', entry_id: 7, payment_type: 'alipay', updated_at: '2026-10-31T04:00:00Z' },
      { order_id: 503, status: 'PAID', review: 'amount', review_text: '订单实收金额或付款时间无法确认，未自动入账', amount: '30.00', currency: '', paid_date: '', entry_id: null, payment_type: '', updated_at: '2026-10-31T04:00:00Z' },
    ],
  };
  // The embedded module's projection: the same ledger without any management field, even for an administrator.
  window.__portal = { ...window.__rich, items: window.__rich.items.filter(item => !item.voided).map(({ id, revision, source, person, payment_icon, payment_method, reference, ...public }) => public) };
  delete window.__portal.unresolved;
  window.__portal.sync = { state: window.__rich.sync.state, last_complete_at: window.__rich.sync.last_complete_at, review_count: 2 };
`;
const MOUNT = async options => {
  const request = async query => {
    const key = String(query);
    window.requests.push({ query: key, search: query instanceof URLSearchParams });
    // A test that needs a response to arrive late sets window.__hold to a promise it resolves itself.
    if (window.__hold) await window.__hold;
    if (options.data === 'fail-september') { if (key.includes('period=2026-09')) throw new Error(''); return structuredClone(window.__balanced); }
    if (options.data === 'paginate') {
      const params = new URLSearchParams(query), page = Number(params.get('page')), size = Number(params.get('page_size'));
      return structuredClone({ ...window.__balanced, total: 25, page, page_size: size, items: window.__rows.slice((page - 1) * size, page * size) });
    }
    const fixture = { balanced: window.__balanced, rich: window.__rich, many: window.__many, portal: window.__portal }[options.data];
    return structuredClone(fixture || options.data);
  };
  const actions = {};
  for (const name of ['create', 'sync', 'edit', 'void', 'review', 'console']) {
    if (!(options.actions || []).includes(name)) continue;
    actions[name] = async (...args) => { window.actionLog.push({ name, args }); return options.fail === name ? Promise.reject(new Error('fixture: refused')) : 'done'; };
  }
  if (options.consoleUrl) actions.console = options.consoleUrl;
  window.requests = []; window.actionLog = [];
  window.controller = helperOperationsView(document.getElementById('feature-main'), { request, admin: !!options.admin, publicPage: options.publicPage ?? (!options.admin || !!options.consoleUrl), actions, period: options.period, timezone: 'Asia/Shanghai' });
  await window.controller.ready;
};
// Drive the production setup page, not a synthetic editor. Only its HTTP responses are fixtures.
async function checkRefundForm(page, origin) {
  const order = { order_id: 502, entry_id: 1, status: 'PARTIALLY_REFUNDED', review: 'refund_partial', review_text: '已登记部分退款', paid_date: '2026-12-01' };
  const rows = [
    { id: 1, source: 'order', direction: 'income', category: 'recharge', amount: '100.00', reference: '' },
    { id: 2, source: 'manual', direction: 'expense', category: 'refund', amount: '10.00', reference: 'R-502-A', actual_amount: '10.00', discounted_original_amount: null },
  ].map(row => ({ ...row, order_id: order.order_id, date: order.paid_date, revision: 1 }));
  const writes = [], costWrites = [], edits = [];
  const legacy = { name: '旧机房', period: 'month', amount: '840.00', paid_at: null, payment_method: '公司微信', payment_icon: 'wechat' };
  const settings = { cost_items: [legacy], model_prices: {} };
  let delayCosts, failAfterCostCommit = true, lastPeriod, overviewPeriod;
  await page.route('**/_helper/api/admin/**', async route => {
    const path = new URL(route.request().url()).pathname.split('/admin/')[1];
    if (path === 'group-costs') return route.fulfill({ json: { groups: [], items: [], subscriptions: [], allocations: [], start_date: '2026-12-01', end_date: '2026-12-30' } });
    if (path === 'price-comparison') return route.fulfill({ json: {} });
    if (path === 'analytics/models') return route.fulfill({ json: { groups: [], models: [] } });
    if (path === 'connection') return route.fulfill({ json: { configured: true } });
    if (path === 'status') return route.fulfill({ json: { timezone: 'Asia/Shanghai' } });
    if (path === 'operations/categories') return route.fulfill({ json: { items: [{ id: 'servers', name: '服务器', active: true }, { id: 'network', name: '网络', active: true }], subscription_platforms: [{ id: 'openai', name: 'OpenAI' }] } });
    if (path === 'operations/cost-items/preview-schedule') {
      const { cost_id, billing_day } = route.request().postDataJSON();
      assert.equal(cost_id, 'legacy-server-handle');
      return route.fulfill({ json: { next_due: `2026-12-${String(billing_day).padStart(2, '0')}` } });
    }
    if (path === 'operations/cost-items') {
      if (delayCosts) await delayCosts;
      return route.fulfill({ json: { items: settings.cost_items.map((row, index) => ({ ...row, index, cost_id: row.cost_id || 'legacy-server-handle' })) } });
    }
    if (path === 'pricing-settings') {
      if (route.request().method() === 'PUT') {
        assert.equal(route.request().headers()['if-match'], '"costs"');
        const body = route.request().postDataJSON(); costWrites.push(body);
        const row = body.cost_items.find(item => item.cost_id === 'legacy-server-handle');
        settings.cost_items = body.cost_items.map(item => item === row ? { ...row, entry_id: 11, entry_state: 'valid', amount: '490.00', cny_amount: '49.00' } : item);
        const entry = { id: 11, source: 'cost_item', direction: 'expense', category: row.category, amount: '49.00', actual_amount: '49.00', discounted_original_amount: null, date: row.paid_at, paid_time: row.paid_time, note: row.name };
        if (rows.some(r => r.id === entry.id)) Object.assign(rows.find(r => r.id === entry.id), entry); else rows.push(entry);
        if (failAfterCostCommit) { failAfterCostCommit = false; return route.fulfill({ status: 503, json: { detail: '响应中断' } }); }
      }
      return route.fulfill({ headers: { ETag: '"costs"' }, json: settings });
    }
    if (path === 'operations') {
      const query = new URL(route.request().url()).searchParams, period = query.get('period');
      if (query.get('page_size') === '1') overviewPeriod = period;
      else lastPeriod = period;
      // The server contract: an expense without a stored discount counts at its own nominal amount.
      const actualOf = row => row.actual_amount ?? row.amount;
      const total = side => rows.filter(row => row.direction === side).reduce((sum, row) => sum + Number(row.amount), 0);
      const actualExpense = rows.filter(row => row.direction === 'expense').reduce((sum, row) => sum + Number(actualOf(row)), 0);
      const income = total('income'), expense = total('expense');
      const categories = Object.fromEntries(['income', 'expense'].map(side => [side, rows.filter(r => r.direction === side).map(row => side === 'expense'
        ? { category: row.category, amount: row.amount, actual_amount: actualOf(row) }
        : { category: row.category, amount: row.amount })]));
      return route.fulfill({ json: { period, timezone: 'Asia/Shanghai', total: rows.length, items: rows, unresolved: [order],
        summary: { income: income.toFixed(2), expense: expense.toFixed(2), net: (income - expense).toFixed(2), actual_expense: actualExpense.toFixed(2), actual_net: (income - actualExpense).toFixed(2) }, categories, sync: { state: 'ok', review_count: 1 } } });
    }
    if (path === 'operations/entries/11/void' && route.request().method() === 'POST') {
      assert.equal(route.request().postDataJSON().reason, '核对后撤销');
      settings.cost_items.find(row => row.entry_id === 11).entry_state = 'voided'; rows.splice(rows.findIndex(row => row.id === 11), 1);
      return route.fulfill({ json: {} });
    }
    if (path.startsWith('operations/entries/') && route.request().method() === 'PUT') {
      edits.push(route.request().postDataJSON()); return route.fulfill({ json: {} });
    }
    if (path === 'operations/entries' && route.request().method() === 'POST') {
      const body = route.request().postDataJSON();
      writes.push({ body, key: route.request().headers()['idempotency-key'] });
      if (body.order_id != null && rows.some(row => row.order_id === body.order_id && row.reference === body.reference)) {
        return route.fulfill({ status: 409, json: { detail: '该订单下的退款凭证已登记' } });
      }
      const rate = 7;
      const stored = body.currency === 'USD' ? (Number(body.amount) * rate).toFixed(2) : body.amount;
      const discountedOriginal = body.direction === 'expense' && typeof body.discounted_amount === 'string' && body.discounted_amount ? body.discounted_amount : null;
      const storedActual = discountedOriginal === null ? stored
        : (body.currency === 'USD' ? (Number(discountedOriginal) * rate).toFixed(2) : Number(discountedOriginal).toFixed(2));
      const { discounted_amount, ...publicFields } = body;
      rows.push({ ...publicFields, amount: stored, actual_amount: body.direction === 'expense' ? storedActual : undefined,
        discounted_original_amount: body.direction === 'expense' ? discountedOriginal : undefined,
        original_amount: body.amount, cny_per_usd: body.currency === 'USD' ? String(rate) : undefined,
        id: rows.length + 1, source: 'manual', revision: 1 });
      return route.fulfill({ json: rows.at(-1) });
    }
    throw new Error(`Unexpected admin request: ${path}`);
  });
  await page.goto(origin + '/_helper/setup#operations');
  await page.getByRole('button', { name: /查看待核对/ }).click();
  const editor = page.locator('#editor[open]');
  await editor.getByRole('button', { name: '登记实际退款' }).click();
  const field = name => editor.locator(`[name="${name}"]`);
  const save = editor.getByRole('button', { name: '保存' });
  const evidence = editor.getByLabel(/凭证编号（仅管理端）/);
  await editor.getByText(/关联订单 #502.*每笔填写各自的退款流水号/).waitFor();
  await field('amount').fill('10.00'); await field('date').fill('2026-12-03');
  await field('paid_time').fill('09:03');
  assert.match(await editor.textContent(), /备注（公开）/);
  await field('note').fill('第二笔部分退款');
  await save.click();
  assert.ok(await evidence.evaluate(node => node.validity.valueMissing));
  await evidence.fill('   '); await save.click();
  assert.ok(await evidence.evaluate(node => !node.validity.valid));
  assert.equal(writes.length, 0, 'blank evidence cannot submit a linked refund');
  await evidence.fill('R-502-A'); await save.click();
  await editor.getByRole('alert').getByText('该订单下的退款凭证已登记').waitFor();
  assert.deepEqual(await Promise.all(['amount', 'date', 'note', 'reference'].map(name => field(name).inputValue())), ['10.00', '2026-12-03', '第二笔部分退款', 'R-502-A']);
  await evidence.fill('R-502-B'); await save.click(); await editor.waitFor({ state: 'hidden' });
  assert.equal(writes.length, 2);
  assert.match(writes[0].key, /^[a-f0-9]{32}$/); assert.equal(writes[1].key, writes[0].key);
  assert.deepEqual(writes[1].body, { ...writes[0].body, reference: 'R-502-B' });
  assert.equal(writes[1].body.paid_time, '09:03');
  assert.equal(writes[1].body.order_id, order.order_id); assert.equal(writes[1].body.category, 'refund');
  const refunds = page.locator('.ov-list-card tr').filter({ hasText: '退款' });
  assert.deepEqual(await refunds.locator('.ov-reference').allTextContents(), ['R-502-A', 'R-502-B']);
  assert.deepEqual(await refunds.locator('.ov-num').allTextContents(), ['¥10.00（¥10.00）', '¥10.00（¥10.00）'], 'un-discounted expenses annotate their own amount');
  assert.equal(await refunds.getByText('订单 #502', { exact: true }).count(), 2);
  assert.equal(await refunds.nth(1).locator('td').first().textContent(), '2026-12-03 09:03');
  await refunds.nth(1).getByRole('button', { name: '编辑' }).click();
  assert.equal(await field('paid_time').inputValue(), '09:03');
  assert.equal(await evidence.inputValue(), 'R-502-B');
  await field('reason').fill('更正凭证'); await evidence.fill(''); await save.click();
  assert.ok(await evidence.evaluate(node => node.validity.valueMissing));
  assert.equal(await field('note').inputValue(), '第二笔部分退款');
  await editor.getByRole('button', { name: '取消' }).click();
  await page.getByRole('button', { name: '记一笔' }).click();
  assert.equal(await evidence.evaluate(node => node.required), false, 'unlinked records still have optional evidence');
  assert.equal(await field('person').count(), 0); assert.equal(await field('currency').inputValue(), 'CNY');
  await field('currency').selectOption('USD'); await field('amount').fill('12.50');
  await field('paid_time').fill('00:00');
  await editor.getByRole('combobox', { name: '支付方式' }).selectOption('支付宝'); await field('note').fill('美元实收');
  await save.click(); await editor.waitFor({ state: 'hidden' });
  assert.equal(writes.at(-1).body.currency, 'USD'); assert.equal(writes.at(-1).body.amount, '12.50'); assert.equal('person' in writes.at(-1).body, false);
  const ledger = page.locator('.ov-list-card');
  const dollars = ledger.locator('tr').filter({ hasText: '美元实收' });
  await dollars.getByRole('button', { name: '编辑' }).click();
  assert.equal(await field('currency').inputValue(), 'USD'); assert.equal(await field('amount').inputValue(), '12.50', 'not the converted 87.50 CNY');
  assert.equal(await field('paid_time').inputValue(), '00:00');
  await field('paid_time').fill('');
  await field('reason').fill('更新凭证'); await save.click(); await editor.waitFor({ state: 'hidden' });
  assert.equal(edits[0].paid_time, null);
  assert.equal(edits[0].amount, '12.50'); assert.equal(edits[0].payment_icon, 'alipay'); assert.equal('person' in edits[0], false);

  const month = page.getByRole('combobox', { name: '月', exact: true });
  await month.selectOption('11');
  const costs = page.locator('.card').filter({ has: page.getByRole('heading', { name: '成本项', exact: true }) });
  await costs.getByRole('button', { name: /新增成本项/ }).click();
  assert.ok(await field('recurring').isDisabled(), 'a budget without a monetary amount cannot start a schedule');
  await field('original_amount').fill('1.234'); assert.ok(await field('recurring').isDisabled());
  await field('original_amount').fill('10.00'); await field('paid_at').fill('2026-12-23');
  await page.route('**/operations/cost-items/preview-schedule', route => {
    assert.deepEqual(route.request().postDataJSON(), { billing_day: 23 });
    return route.fulfill({ json: { next_due: '2026-12-23' } });
  }, { times: 1 });
  await field('recurring').check(); await editor.getByText('下次记账：2026-12-23 · ¥10.00').waitFor();
  await field('original_amount').fill(''); assert.ok(await field('recurring').isChecked());
  await field('recurring').uncheck(); assert.ok(await field('recurring').isDisabled());
  await editor.getByRole('button', { name: '取消' }).click();
  await costs.getByText('待补原币金额').waitFor(); await costs.getByText('待选分类').waitFor(); await costs.getByRole('button', { name: '编辑' }).click();
  await editor.getByText(/旧记录只有 840.00 站点额度/).waitFor();
  assert.equal(await field('original_amount').inputValue(), '', 'never reuse legacy credits as yuan');
  assert.equal(await field('payment_method').inputValue(), '公司微信'); assert.equal(await field('payment_icon').inputValue(), 'wechat');
  await field('period').selectOption('day'); await field('currency').selectOption('USD'); await field('original_amount').fill('7.00');
  await save.click(); assert.ok(await field('paid_at').evaluate(node => node.validity.valueMissing));
  await field('paid_at').fill('2026-11-07'); await field('paid_time').fill('18:06');
  assert.match(await editor.textContent(), /名称.*备注.*站点收支公开/);
  await save.click(); assert.ok(await field('category').evaluate(node => node.validity.valueMissing));
  await field('category').selectOption('servers');
  settings.cost_items.unshift({ name: '独立预算', period: 'year', amount: '50', category: 'subscription', subscription_platform: 'openai' }); // another editor inserts before this row
  const before = writes.length;
  await save.click(); await editor.getByText('响应中断').waitFor();
  await save.click(); await editor.waitFor({ state: 'hidden' });
  assert.equal(costWrites.length, 1, 'ambiguous save already booked; retry does not POST or PUT again');
  assert.deepEqual(costWrites[0].cost_items, [settings.cost_items[0], { cost_id: 'legacy-server-handle', name: '旧机房', currency: 'USD', original_amount: '7.00',
    category: 'servers', period: 'day', payment_method: '公司微信', payment_icon: 'wechat', paid_at: '2026-11-07', paid_time: '18:06' }]);
  assert.equal(writes.length, before); assert.equal(lastPeriod, '2026-11'); assert.equal(await month.inputValue(), '11');
  await page.waitForLoadState('networkidle');
  assert.equal(overviewPeriod, '2026-12', 'refreshing this month’s overview does not reset the November ledger');
  const costBadge = costs.locator('tr').filter({ hasText: '独立预算' }).locator('.ov-platform-badge');
  assert.equal(await costBadge.innerText(), 'OpenAI');
  assert.equal(await costBadge.locator('svg[aria-hidden="true"] path').count(), 1);
  const linked = ledger.locator('tr').filter({ hasText: '旧机房' }); assert.equal(await linked.count(), 1);
  await linked.getByRole('button', { name: '编辑' }).click();
  assert.equal(await linked.locator('td').first().textContent(), '2026-11-07 18:06');
  assert.equal(await field('paid_time').inputValue(), '18:06');
  await field('paid_time').fill('18:09');
  assert.equal(await field('name').inputValue(), '旧机房'); assert.equal(await field('original_amount').inputValue(), '7.00');
  const beforeCorrection = { count: rows.length, id: rows.at(-1).id, amount: rows.at(-1).amount };
  await field('category').selectOption('network'); await save.click(); await editor.waitFor({ state: 'hidden' });
  await linked.getByText('网络', { exact: true }).waitFor(); await costs.getByText('网络', { exact: true }).waitFor();
  assert.deepEqual({ count: rows.length, id: rows.at(-1).id, amount: rows.at(-1).amount }, beforeCorrection);
  assert.deepEqual(costWrites.at(-1).cost_items[1], { ...costWrites[0].cost_items[1], paid_time: '18:09', category: 'network' });
  assert.equal(writes.length, before, 'correction updates the same cost ID, never POSTs a manual entry');
  await costs.locator('tr').filter({ hasText: '旧机房' }).getByRole('button', { name: '编辑' }).click();
  await field('period').selectOption('month'); assert.equal(await field('recurring').isChecked(), false);
  await field('recurring').check(); await editor.getByText('下次记账：2026-12-07 · US$7.00').waitFor();
  assert.equal(await field('paid_at').isDisabled(), true);
  assert.equal(await field('paid_time').isDisabled(), true);
  let releasePreview;
  const gate = new Promise(resolve => { releasePreview = resolve; });
  await page.route('**/operations/cost-items/preview-schedule', async route => {
    await gate; await route.fulfill({ json: { next_due: '2026-12-01' } });
  }, { times: 1 });
  const firstPreview = page.waitForRequest(req => req.url().endsWith('/preview-schedule') && req.postDataJSON().billing_day === 1);
  await field('billing_day').selectOption('1'); await firstPreview;
  await field('billing_day').selectOption('15'); await editor.getByText('下次记账：2026-12-15 · US$7.00').waitFor();
  const oldResponse = page.waitForResponse(res => res.url().endsWith('/preview-schedule') && res.request().postDataJSON().billing_day === 1);
  releasePreview(); await (await oldResponse).finished();
  await editor.getByText('下次记账：2026-12-15 · US$7.00').waitFor();
  await save.click(); await editor.waitFor({ state: 'hidden' });
  assert.deepEqual(costWrites.at(-1).cost_items[1], { ...costWrites[0].cost_items[1], paid_time: '18:09', category: 'network', period: 'month', recurring: true, billing_day: 15 });
  assert.deepEqual({ count: rows.length, id: rows.at(-1).id, amount: rows.at(-1).amount }, beforeCorrection);
  await linked.getByRole('button', { name: '编辑' }).click(); await editor.getByText(/编辑模板不会更正这笔流水/).waitFor();
  assert.equal(await editor.getByRole('button', { name: '保存' }).count(), 0); await editor.getByRole('button', { name: '关闭' }).click();
  let release; delayCosts = new Promise(resolve => { release = resolve; });
  await linked.getByRole('button', { name: '编辑' }).click(); await editor.getByText('正在读取关联成本项…').waitFor();
  await editor.getByRole('button', { name: '关闭' }).click(); await page.getByRole('button', { name: '记一笔' }).click();
  await field('amount').fill('8.88');
  const loaded = page.waitForResponse(response => response.url().endsWith('/operations/cost-items')); release(); await (await loaded).finished();
  assert.equal(await field('amount').inputValue(), '8.88', 'late cost lookup cannot overwrite another payment form');
  await editor.getByRole('button', { name: '取消' }).click();
  await linked.getByRole('button', { name: '作废' }).click(); await field('reason').fill('核对后撤销');
  await editor.getByRole('button', { name: '确认作废' }).click(); await costs.getByText('付款已作废').waitFor();
  assert.equal(await linked.count(), 0); assert.equal(await month.inputValue(), '11');
  assert.equal((await page.locator('.ov-stats .ov-stat-value').nth(1).textContent()).replace(/\s+/g, ''), '¥20.00（¥20.00）', 'un-discounted expense totals annotate the same amount');

  // Discounted expenses: the editor keeps nominal and discounted original amounts apart, and the
  // ledger shows the actual CNY next to the nominal one. blank means null; income omits the key.
  const writesBeforeDiscount = writes.length;
  await page.getByRole('button', { name: '记一笔' }).click();
  assert.equal(await field('discounted_amount').evaluate(node => node.closest('.field').hidden && node.disabled), true, 'income hides the discounted amount');
  await field('direction').selectOption('expense');
  assert.equal(await field('discounted_amount').evaluate(node => !node.closest('.field').hidden && !node.disabled), true, 'expense shows it');
  await field('category').selectOption('servers');
  await field('currency').selectOption('USD'); await field('amount').fill('20.00'); await field('discounted_amount').fill('15.00');
  await field('note').fill('折扣订阅');
  await save.click(); await editor.waitFor({ state: 'hidden' });
  assert.equal(writes.at(-1).body.discounted_amount, '15.00');
  const advisorRow = ledger.locator('tr').filter({ hasText: '折扣订阅' });
  assert.equal((await advisorRow.locator('.ov-num.ov-strong').textContent()).replace(/\s+/g, ''), '¥140.00（¥105.00）US$20.00（US$15.00）', 'the ledger pairs nominal and discounted amounts in both currencies');
  await advisorRow.getByRole('button', { name: '编辑' }).click();
  assert.equal(await field('discounted_amount').inputValue(), '15.00', 'editing prefills the stored discounted original amount');
  await field('discounted_amount').fill('0.00');
  await field('reason').fill('改为全额减免');
  await save.click(); await editor.waitFor({ state: 'hidden' });
  assert.equal(edits.at(-1).discounted_amount, '0.00', 'a zero discount is sent as written, not as blank');
  await advisorRow.getByRole('button', { name: '编辑' }).click();
  await field('discounted_amount').fill('');
  await field('reason').fill('清除折扣');
  await save.click(); await editor.waitFor({ state: 'hidden' });
  assert.equal(edits.at(-1).discounted_amount, null, 'clearing the field sends null');
  assert.equal(Object.hasOwn(edits.at(-1), 'discounted_amount'), true);
  await advisorRow.getByRole('button', { name: '编辑' }).click();
  await field('direction').selectOption('income');
  assert.equal(await field('discounted_amount').evaluate(node => node.closest('.field').hidden && node.disabled && node.value === ''), true, 'switching an edit to income hides, disables and clears the field');
  await field('reason').fill('更正方向');
  await save.click(); await editor.waitFor({ state: 'hidden' });
  assert.equal(Object.hasOwn(edits.at(-1), 'discounted_amount'), false, 'income edits omit the key entirely');
  assert.equal(writes.length, writesBeforeDiscount + 1, 'edits never post a new entry');
}

// The page sub2api embeds: helper/static/feature.html with its own scripts in its own order, behind the
// production CSP and bootstrapped by feature.js. Only the session and operations requests are answered here. The
// ledger body is not written by hand: the real helper/operations.py prints its public projection for an
// in-memory book in an offline Python run, so the page is checked against what the server sends.
const PROJECTION = `
import asyncio, json, sys
from decimal import Decimal
sys.path.insert(0, sys.argv[1])
from helper.operations import Cashbook, Entry
from helper.store import Store
private = json.loads(sys.argv[2])

class Orders:
    async def payment_enabled(self): return True
    async def payment_orders(self):
        return [{'id': 501, 'status': 'COMPLETED', 'order_type': 'balance', 'currency': 'CNY', 'pay_amount': Decimal('72.00'),
                 'paid_at': '2026-11-07T02:00:00Z', 'refund_at': None, 'payment_type': 'wxpay_direct', 'provider_key': 'wxpay',
                 'user_name': private['user']}]

async def main():
    store = Store(':memory:')
    store.set_setting('price_basis', {'cny_per_usd': '7.20'})
    book = Cashbook(store, lambda: 'https://site.invalid', lambda: 'Asia/Shanghai')
    rows = [
        ('mark', '2026-11-06', 'income', 'recharge', '300.00', dict(payment_icon='alipay', payment_method=private['wording'], person=private['person'], note=sys.argv[3], paid_time='00:03', reference='V-9')),
        # The advisor case: US$20 discounted to US$15, and a CNY expense discounted to zero. Both
        # discounted figures are management-only; the public projection must not carry them.
        ('dollars', '2026-11-05', 'expense', 'subscription', '20.00', dict(currency='USD', subscription_platform='openai', payment_icon='card', payment_method=private['wording'], person=private['person'], discounted_amount='15.00')),
        ('cash', '2026-11-04', 'expense', 'electricity', '30.00', dict(payment_icon='cash', discounted_amount='0.00')),
        ('bank', '2026-11-03', 'expense', 'network', '12.00', dict(payment_icon='bank', payment_method=private['wording'])),
        ('words', '2026-11-02', 'expense', 'servers', '3.00', dict(payment_method=private['wording'], person=private['person'])),
        ('odd', '2026-11-01', 'expense', 'fees', '1.00', dict(payment_icon='wechat', payment_method=private['wording'])),
    ]
    for key, date, direction, category, amount, fields in rows:
        await book.create(Entry(date=date, direction=direction, category=category, amount=amount, **fields), key)
    # An old payment has no known time; new manual payments default to the site clock.
    store._db.execute("UPDATE cashbook_entries SET paid_time=NULL WHERE request_key='dollars'")
    store._db.execute("UPDATE cashbook_entries SET payment_icon='WeChat' WHERE id=(SELECT id FROM cashbook_entries WHERE request_key='odd')")
    await book.sync(Orders())
    print(json.dumps(await book.view('2026-11', public=True), ensure_ascii=False))
asyncio.run(main())
`;
// The advisor case as the real cashbook projects it: US$20 discounted to US$15 at 7.20 books ¥144.00
// with an actual of ¥108.00. One book answers both views, so the management figures and their absence
// from the public projection are checked against the same rows: an un-discounted expense, a fully
// discounted one (¥0.00 is real data), and a voided un-discounted USD expense that must leave every
// total and never reach the public items.
const MANAGEMENT_PROJECTION = `
import asyncio, json, sys
sys.path.insert(0, sys.argv[1])
from helper.operations import Cashbook, Entry, EntryVoid
from helper.store import Store

async def main():
    store = Store(':memory:')
    store.set_setting('price_basis', {'cny_per_usd': '7.20'})
    book = Cashbook(store, lambda: 'https://site.invalid', lambda: 'Asia/Shanghai')
    entries = [
        ('income', Entry(date='2026-11-06', direction='income', category='recharge', amount='500.00', person='管理员', payment_icon='alipay', payment_method='支付宝')),
        ('advisor', Entry(date='2026-11-05', direction='expense', category='subscription', amount='20.00', currency='USD', subscription_platform='openai', discounted_amount='15.00', payment_icon='card', payment_method='企业卡')),
        ('plain', Entry(date='2026-11-03', direction='expense', category='network', amount='100.00', payment_icon='bank')),
        ('zero', Entry(date='2026-11-04', direction='expense', category='electricity', amount='30.00', discounted_amount='0.00', payment_icon='cash')),
        ('servers', Entry(date='2026-11-02', direction='expense', category='servers', amount='45.00', discounted_amount='40.00')),
        ('voided-usd', Entry(date='2026-11-01', direction='expense', category='maintenance', amount='25.00', currency='USD', payment_icon='stripe')),
        ('voided-discount', Entry(date='2026-11-01', direction='expense', category='maintenance', amount='10.00', currency='USD', discounted_amount='5.00', payment_icon='card')),
    ]
    ids = {}
    for key, entry in entries:
        created = await book.create(entry, key)
        ids[key] = created['id']
    await book.void(ids['voided-usd'], EntryVoid(revision=1, reason='重复登记'))
    await book.void(ids['voided-discount'], EntryVoid(revision=1, reason='重复登记'))
    print(json.dumps({'admin': await book.view('2026-11', include_voided=True), 'public': await book.view('2026-11', public=True)}, ensure_ascii=False))
asyncio.run(main())
`;
async function checkFeaturePage(browser, origin, directory, check) {
  const private_ = { wording: '公司账户 V-9 私有文案', person: 'Alice Example', user: 'upstream-username' };
  const note = '<img src=x onerror=window.PWNED=1> ' + 'x'.repeat(100);
  const secrets = [...Object.values(private_), 'V-9'];
  const cells = ['微信支付', '支付宝', '银行卡/信用卡', '现金', '银行转账', '—', '—'];
  const run = spawnSync(process.env.HELPER_PYTHON_PATH || 'python3', ['-c', PROJECTION, root, JSON.stringify(private_), note], { encoding: 'utf8', env: { ...process.env, PYTHONIOENCODING: 'utf-8' } });
  assert.equal(run.status, 0, `the public projection did not run: ${run.stderr}`);
  const projection = JSON.parse(run.stdout);
  // What the server sends a reader of the embedded page, whoever they are: no name, no saved wording,
  // no management field, and a payment only as the canonical mark and label of a stored icon.
  assert.ok(projection.items.every(item => !['person', 'payment_method', 'reference', 'source', 'order_id', 'id'].some(key => key in item)), 'the public projection has no name, wording or management field');
  assert.ok(projection.items.every(item => !['discounted_original_amount', 'actual_amount', 'discounted_amount'].some(key => key in item)), 'the public projection never carries a discounted or actual figure');
  assert.ok(!run.stdout.includes('actual_expense') && !run.stdout.includes('actual_net') && !run.stdout.includes('discounted'), 'and neither do its totals');
  assert.ok(secrets.every(secret => !run.stdout.includes(secret)), 'and no private text');
  assert.equal(projection.items[1].note, note);
  assert.deepEqual(projection.items.slice(0, 3).map(item => item.paid_time), ['10:00', '00:03', null]);
  for (const item of projection.items.slice(3)) assert.match(item.paid_time, /^(?:[01]\d|2[0-3]):[0-5]\d$/);
  assert.deepEqual(projection.items.map(item => [item.date, item.amount, item.payment_label || '—', item.original_usd_amount || null]), [
    ['2026-11-07', '72.00', '微信支付', null], ['2026-11-06', '300.00', '支付宝', null], ['2026-11-05', '144.00', '银行卡/信用卡', '20.00'], ['2026-11-04', '30.00', '现金', null],
    ['2026-11-03', '12.00', '银行转账', null], ['2026-11-02', '3.00', '—', null], ['2026-11-01', '1.00', '—', null]]);

  const page = await browser.newPage({ viewport: { width: 1280, height: 1000 }, locale: 'zh-CN' });
  const errors = [], queries = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', value => { if (['error', 'warning'].includes(value.type()) && !/Failed to load resource/.test(value.text())) errors.push(value.text()); });
  let role = 'user', body = projection;
  await page.route('**/_helper/api/portal/**', async route => {
    const endpoint = new URL(route.request().url()).pathname.split('/portal/')[1];
    if (endpoint === 'session') return route.fulfill({ json: { session: 'fixture-session', role } });
    if (endpoint === 'operations') { queries.push(route.request().url()); return route.fulfill({ json: body }); }
    throw new Error(`Unexpected portal request: ${endpoint}`);
  });
  const open = async () => {
    await page.goto(`${origin}/_helper/features/operations?token=fixture-jwt`);
    await page.locator('.ov-list-card .ov-table tbody tr').nth(cells.length - 1).waitFor();
  };
  // Nothing private in what the page built, markup included.
  const leaked = () => page.evaluate(list => { const html = document.querySelector('.helper-ops').outerHTML; return list.filter(secret => html.includes(secret)); }, secrets);
  // Right edges of what is read: the heading's text, each CNY figure and each dollar line under it,
  // taken from the text itself (a DOM Range), not from the boxes that hold it.
  const alignment = () => page.evaluate(() => {
    const textRight = node => { const range = document.createRange(); range.selectNodeContents(node); return Math.max(...[...range.getClientRects()].map(rect => rect.right)); };
    const table = document.querySelector('.ov-list-card .ov-table'), heading = table.querySelector('th.ov-num');
    const edge = cell => cell.getBoundingClientRect().right - parseFloat(getComputedStyle(cell).paddingRight);
    return { heading: { align: getComputedStyle(heading).textAlign, text: textRight(heading), edge: edge(heading) },
      rows: [...table.querySelectorAll('tbody tr')].map(tr => {
        const cell = tr.children[2];
        return { edge: edge(cell), cny: textRight(cell.querySelector(':scope > span:not(.secondary):not(.pill)')), dollars: [...cell.querySelectorAll(':scope > .secondary')].map(textRight) };
      }) };
  });
  const near = (a, b) => Math.abs(a - b) <= 1;
  const setDark = async on => { await page.evaluate(on => document.documentElement.classList.toggle('dark', on), on); await page.waitForTimeout(450); };
  try {
    await open();
    assert.match(queries[0], /\/_helper\/api\/portal\/operations\?period=\d{4}-\d{2}&page=1&page_size=20$/, 'the embedded page asks the portal for the first page of the current month');
    const scripts = await page.evaluate(() => [...document.scripts].map(script => new URL(script.getAttribute('src'), location.href).pathname.split('/').pop()));
    const order = ['icons.js', 'payment-icons.js', 'operations-view.js'].map(name => scripts.indexOf(name));
    check('the page sub2api embeds loads icons.js, then payment-icons.js, then operations-view.js', order.every(index => index >= 0) && order[0] < order[1] && order[1] < order[2]);
    check('so the marks are functions on that page', await page.evaluate(() => ['paymentIcon', 'paymentMethod', 'helperIcon'].every(name => typeof window[name] === 'function')));
    assert.deepEqual(await page.locator('.ov-list-card .ov-table th').allTextContents(), PUBLIC_COLUMNS);
    assert.deepEqual(await page.locator('.ov-list-card .ov-payment').allTextContents(), cells);
    assert.deepEqual(await leaked(), []);
    check('a member on the embedded page gets the public columns and none of the names or wording the book holds',
      await page.locator('.ov-person, .ov-reference, .helper-ops .btn, .helper-ops a').count() === 0);

    const notes = page.locator('.ov-list-card .ov-note');
    assert.deepEqual(await notes.allTextContents(), ['—', note, '—', '—', '—', '—', '—']);
    assert.equal(await notes.locator('*').count(), 0);
    assert.deepEqual((await page.locator('.ov-list-card tbody td:first-child').allTextContents()).slice(0, 3),
      ['2026-11-07 10:00', '2026-11-06 00:03', '2026-11-05']);
    for (const width of [1280, 640, 390, 320]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      const shape = await alignment();
      check(`${width}px: a long unbroken note wraps within its cell`, await notes.nth(1).evaluate(node => {
        const range = document.createRange(); range.selectNodeContents(node);
        return node.scrollWidth <= node.clientWidth && range.getClientRects().length > 1 && document.documentElement.scrollWidth <= innerWidth;
      }));
      check(`${width}px: the amount heading, every CNY figure and every dollar line under it end at the same right edge`,
        shape.heading.align === 'right' && near(shape.heading.text, shape.heading.edge) && shape.rows.some(row => row.dollars.length)
        && shape.rows.every(row => near(row.edge, shape.heading.edge) && near(row.cny, row.edge) && row.dollars.every(right => near(right, row.edge))));
    }
    await page.setViewportSize({ width: 1280, height: 900 });
    // Marks as the embedded page computes them, with the upstream card outline icons.js holds there.
    const { marks, card } = await page.evaluate(() => ({ card: upstreamIconPaths.creditCard,
      marks: [...document.querySelectorAll('.ov-list-card .ov-payment-badge')].map(badge => {
        const id = PAYMENT_METHODS.find(method => method.label === badge.textContent).id;
        const svg = badge.querySelector('svg'), mark = svg.firstElementChild, box = svg.getBoundingClientRect();
        return { id, own: svg.outerHTML === paymentIcon(id).outerHTML, size: [getComputedStyle(svg).width, getComputedStyle(svg).height], box: [Math.round(box.width), Math.round(box.height)],
          hidden: svg.getAttribute('aria-hidden'), stroke: getComputedStyle(mark).stroke, fill: getComputedStyle(mark).fill, ink: getComputedStyle(badge).color,
          area: [Math.round(mark.getBBox().width), Math.round(mark.getBBox().height)], drawn: mark.getAttribute('d') };
      }) }));
    assert.deepEqual(marks.map(mark => mark.id), ['wechat', 'alipay', 'card', 'cash', 'bank']);
    check('each payment cell draws its own mark: 20px square and hidden from assistive technology', marks.every(mark => mark.own && mark.size.join() === '20px,20px' && mark.box.join() === '20,20' && mark.hidden === 'true'));
    const byId = Object.fromEntries(marks.map(mark => [mark.id, mark]));
    check('the cash note is the local outline: stroked in the ink of its cell and covering the face of the note', byId.cash.stroke === byId.cash.ink && byId.cash.area[0] >= 19 && byId.cash.area[1] >= 14);
    check('the cash note is not a copy of the card: it has a seal of its own', byId.cash.area[0] >= byId.bank.area[0] && byId.cash.drawn !== card);
    check('the bank mark is the upstream card outline, in the same ink', byId.bank.drawn === card && byId.bank.stroke === byId.bank.ink);
    check('brand marks keep their own colours', byId.alipay.fill === 'rgb(2, 169, 241)' && byId.wechat.fill === 'rgb(9, 187, 7)');
    await page.screenshot({ path: path.join(directory, 'feature-public-desktop-light.png'), fullPage: true });
    const lightInk = byId.cash.ink;
    await setDark(true);
    const dark = await page.locator('.ov-payment-badge svg[stroke] path').first().evaluate(node => [getComputedStyle(node).stroke, getComputedStyle(node.parentElement.parentElement).color, getComputedStyle(node).fill]);
    check('the outline follows its cell into dark mode', dark[0] === dark[1] && dark[0] !== lightInk && dark[2] === 'none');
    await page.screenshot({ path: path.join(directory, 'feature-public-desktop-dark.png'), fullPage: true });
    await setDark(false);

    // An administrator opening the embedded page is an ordinary reader of it.
    role = 'admin'; body = projection; await open();
    assert.deepEqual(await page.locator('.ov-list-card .ov-table th').allTextContents(), PUBLIC_COLUMNS);
    assert.deepEqual(await page.locator('.ov-list-card .ov-payment').allTextContents(), cells);
    assert.deepEqual(await leaked(), []);
    check('administrators also see the current note but no link or management actions',
      await notes.nth(1).textContent() === note && await page.locator('.helper-ops a, .ov-actions button, .ov-unresolved-card').count() === 0);
    // The embedded page never switches to the private columns, whatever a response carries: not a
    // management-shaped item, not unresolved orders, not the sync's reason.
    body = { ...structuredClone(projection), unresolved: [{ order_id: 501, status: 'PAID', review: 'currency', review_text: '订单币种不是人民币或缺失，未自动入账', amount: '12.50', currency: 'USD', paid_date: '2026-11-01', entry_id: null, payment_type: 'stripe', updated_at: '' }],
      summary: { ...projection.summary, actual_expense: '1.00', actual_net: '371.00' },
      annual_summary: projection.annual_summary ? { ...projection.annual_summary, actual_expense: '1.00', actual_net: '371.00' } : projection.annual_summary,
      categories: { income: projection.categories.income, expense: projection.categories.expense.map(row => ({ ...row, actual_amount: '0.01' })) },
      sync: { ...projection.sync, error: 'timeout', error_text: '读取订单超时，已保留上次完整快照', last_attempt_at: null },
      items: projection.items.map((item, index) => ({ ...item, id: index + 1, revision: 1, source: 'manual', person: private_.person, payment_method: private_.wording, reference: 'V-9',
        currency: 'USD', original_amount: '20.00', cny_per_usd: '7.2', discounted_original_amount: '15.00', actual_amount: '0.01' })) };
    await open();
    assert.deepEqual(await page.locator('.ov-list-card .ov-table th').allTextContents(), PUBLIC_COLUMNS);
    assert.deepEqual(await page.locator('.ov-list-card .ov-payment').allTextContents(), cells);
    assert.deepEqual(await leaked(), []);
    const management = await page.locator('.helper-ops').textContent();
    check('a management-shaped response on the embedded page still draws the public ledger only',
      await page.locator('.ov-person, .ov-reference, .ov-unresolved-card, .helper-ops tbody button, .helper-ops tbody a').count() === 0 && !/未自动入账|读取订单超时/.test(management));
    check('injected discounted and actual figures are invisible on the embedded page, text and diagram included',
      await page.locator('.ov-actual, .ov-svg-actual').count() === 0 && !/（(?:¥|\+¥|−¥|折后)/.test(management) && !/（(?:¥|\+¥|−¥|折后)/.test(await page.locator('.ov-hit').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label')).join(' '))) && !/US\$20\.00（/.test(management));
    // payment-icons.js stands on its own. With icons.js not delivered, the ledger and every mark still
    // draw, the bank card included: no page that loads this file can lose its figures to a script order.
    role = 'user'; body = projection;
    const blocked = route => route.abort();
    await page.route('**/_helper/static/icons.js', blocked);
    await open();
    const bank = await page.evaluate(() => [...document.querySelectorAll('.ov-payment-badge')].find(badge => badge.textContent === '银行转账')?.querySelector('path')?.getAttribute('d'));
    check('payment-icons.js needs no icons.js: without it every mark still draws, the bank card from the path it keeps itself',
      await page.evaluate(() => typeof helperIcon === 'undefined') && await page.locator('.ov-list-card .ov-payment svg').count() === cells.filter(label => label !== '—').length && bank === card);
    await page.unroute('**/_helper/static/icons.js', blocked);
    assert.deepEqual(errors, [], `browser errors: ${errors.join(' | ')}`);
    return 'the real feature page: scripts in order, public columns and canonical marks, header/CNY/USD text right-aligned at 320-1280px, no private column whatever the response carries, marks that need no other script';
  } finally { await page.close(); }
}
(async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-operations-view-'));
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (url.pathname === '/favicon.ico') { res.writeHead(204); res.end(); return; }
    const content = url.pathname === '/view' ? PAGE : await fs.readFile(path.join(root, 'helper/static',
      url.pathname.startsWith('/_helper/features/') ? 'feature.html' : url.pathname === '/_helper/setup' ? 'index.html' : path.basename(url.pathname)));
    res.writeHead(200, { 'Content-Type': url.pathname.endsWith('.js') ? 'text/javascript' : url.pathname.endsWith('.css') ? 'text/css' : 'text/html', 'Content-Security-Policy': CSP });
    res.end(content);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  const checks = [];
  const check = (name, condition) => { assert.ok(condition, name); checks.push(name); };
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 }, locale: 'zh-CN' }), errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', value => { if (['error', 'warning'].includes(value.type()) && !/Failed to load resource/.test(value.text())) errors.push(value.text()); });
    // Just before December in UTC, already December in the site's Asia/Shanghai zone.
    await page.clock.setFixedTime(new Date('2026-11-30T16:15:00Z'));
    await page.goto(origin + '/view'); await page.waitForFunction(() => typeof helperOperationsView === 'function');
    await page.evaluate(new Function(FIXTURES));
    const mount = options => page.evaluate(MOUNT, options);
    const settle = () => page.waitForFunction(() => document.querySelector('.ov-body') && !document.querySelector('.ov-body').classList.contains('is-loading'));
    const requests = () => page.evaluate(() => window.requests.map(item => item.query));
    const count = () => page.evaluate(() => window.requests.length);
    const dom = () => page.evaluate(() => ({
      inline: document.querySelectorAll('.helper-ops [style], .helper-ops style').length,
      injected: document.querySelectorAll('.helper-ops script, .helper-ops iframe, .helper-ops img, .helper-ops object, .helper-ops embed, .helper-ops a[href^="javascript"]').length,
      pwned: window.PWNED, text: document.querySelector('.helper-ops').textContent,
    }));
    const geometry = () => page.evaluate(() => {
      const nodes = [...document.querySelectorAll('.ov-node')].map(node => ({ cls: node.getAttribute('class'), x: Number(node.getAttribute('x')), y: Number(node.getAttribute('y')), h: Number(node.getAttribute('height')) }));
      const pool = nodes.find(node => node.cls.includes('ov-pool'));
      const span = list => list.length ? Math.max(...list.map(node => node.y + node.h)) - Math.min(...list.map(node => node.y)) : null;
      return { pool, left: nodes.filter(node => node.x < pool.x), right: nodes.filter(node => node.x > pool.x), leftSpan: span(nodes.filter(node => node.x < pool.x)), rightSpan: span(nodes.filter(node => node.x > pool.x)),
        svg: Number(document.querySelector('.ov-svg').getAttribute('width')), frame: document.querySelector('.ov-chart').getBoundingClientRect().width,
        labels: [...document.querySelectorAll('.ov-svg text')].map(node => ({ text: node.textContent, box: node.getBoundingClientRect().toJSON() })) };
    });
    const overlaps = labels => labels.some((a, i) => labels.slice(i + 1).some(b => a.box.left < b.box.right && b.box.left < a.box.right && a.box.top < b.box.bottom && b.box.top < a.box.bottom));
    // The legend is the table view: every flow with its exact amount, in the order it is drawn.
    const legend = () => page.evaluate(() => [...document.querySelectorAll('.ov-breakdown')].map(table => ({ title: table.querySelector('caption').textContent,
      rows: [...table.querySelectorAll('tbody tr')].map(tr => ({ name: tr.querySelector('.ov-breakdown-name').textContent, detail: tr.querySelector('.ov-breakdown-detail')?.textContent || '', amount: tr.querySelector('.ov-num').textContent })) })));
    const entry = (name, amount, detail = '') => ({ name, detail, amount });
    // Each ledger row's amount cell: its CNY figure, then every secondary line under it with its title.
    const amountCells = page => page.locator('.ov-list-card .ov-table tbody tr > td:nth-child(3)').evaluateAll(nodes => nodes.map(node => [
      [...node.children].filter(child => !child.classList.contains('secondary')).map(child => child.textContent).join(''),
      [...node.querySelectorAll(':scope > .secondary')].map(child => `${child.textContent}|${child.getAttribute('title') || ''}`),
    ]));
    const settleRequest = total => page.waitForFunction(expected => window.requests.length === expected, total).then(settle);
    // Upstream cards fade to their dark surface; a screenshot or a colour read waits for the fade.
    const setDark = async on => { await page.evaluate(on => document.documentElement.classList.toggle('dark', on), on); await page.waitForTimeout(450); };

    // Public view: the acceptance example and the request contract.
    await mount({ data: 'paginate' });
    assert.deepEqual(await requests(), ['period=2026-12&page=1&page_size=20'], 'the first period is the current month in the site zone');
    check('the query is a URLSearchParams of period, page and page_size', await page.evaluate(() => window.requests[0].search));
    await settle();
    let state = await dom();
    check('no inline style and no injected markup; untrusted text never executes', state.inline === 0 && state.injected === 0 && state.pwned === undefined);
    assert.deepEqual(await page.locator('.ov-stats .ov-stat-value').allTextContents(), ['¥300.00', '¥500.00', '−¥200.00']);
    checks.push('figures: ¥300.00 in, ¥500.00 out, −¥200.00 net');
    assert.deepEqual(await legend(), [{ title: '收入', rows: [entry('充值', '¥300.00'), entry('资金缺口', '¥200.00')] }, { title: '支出', rows: [entry('官方订阅', '¥500.00')] }]);
    checks.push('the gap balances the diagram on the left: 资金缺口 ¥200.00 and no 盈余');
    check('public statement, period and basis are stated', state.text.includes('本站以覆盖运行成本为目标') && state.text.includes('资金缺口') && state.text.includes('¥200.01') && state.text.includes('统计期间 2026 年 11 月') && state.text.includes('手工录入'));
    assert.deepEqual(await page.locator('.ov-list-card .ov-table th').allTextContents(), PUBLIC_COLUMNS);
    checks.push('the public list has only date/time, category, amount, payment and note: no person');
    let shape = await geometry();
    check('both columns are as tall as the pool: each side conserves the same total', shape.leftSpan === shape.pool.h && shape.rightSpan === shape.pool.h);
    check('a ¥300 flow takes 60% of a ¥500 column', Math.abs(shape.left.find(node => node.cls.includes('ov-slot-1')).h / shape.pool.h - 0.6) < 0.02);
    check('no two diagram labels overlap', !overlaps(shape.labels));
    check('diagram text uses the page font, so canvas measurements match what is drawn', await page.locator('.ov-svg .ov-text').first().evaluate(node => getComputedStyle(node).fontFamily.includes('system-ui') || getComputedStyle(node).fontFamily.includes('PingFang')));

    // Keyboard and hover show the same tooltip with the exact amount.
    await page.locator('.ov-hit').first().focus();
    check('focus shows the tooltip with the exact amount and share', await page.locator('.ov-tip').isVisible() && (await page.locator('.ov-tip').textContent()).replace(/\s+/g, '').includes('¥300.00充值·收入占期间收入100%'));
    assert.equal(await page.locator('.ov-hit').first().getAttribute('aria-label'), '¥300.00，充值 · 收入，占期间收入 100%');
    checks.push('the focusable mark is named for assistive technology');
    check('the focused ribbon carries a focus stroke', await page.locator('.ov-ribbon.is-focused').count() === 1);
    await page.keyboard.press('Escape');
    check('Escape hides the tooltip and keeps focus', !(await page.locator('.ov-tip').isVisible()) && await page.evaluate(() => document.activeElement.classList.contains('ov-hit')));
    await page.locator('.ov-hit').first().blur();
    check('blur hides the tooltip and the stroke', !(await page.locator('.ov-tip').isVisible()) && await page.locator('.ov-ribbon.is-focused').count() === 0);
    const hover = async locator => { const box = await locator.boundingBox(); await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2); };
    const gapMark = page.locator('.ov-hit[aria-label*="资金缺口"]');
    await gapMark.focus();
    assert.equal(await page.locator('.ov-tip-deficit').evaluate(node => getComputedStyle(node).fontWeight), '700');
    await gapMark.blur();
    await hover(gapMark);
    assert.equal(await page.locator('.ov-tip-deficit').evaluate(node => getComputedStyle(node).fill), 'rgb(252, 165, 165)');
    check('hover lifts the ribbon and explains the balancing flow', await page.locator('.ov-ribbon.is-active').count() === 1 && (await page.locator('.ov-tip').textContent()).includes('不计入收入或支出'));
    await page.mouse.move(2, 2);
    check('leaving the mark hides the tooltip', !(await page.locator('.ov-tip').isVisible()));
    await hover(page.locator('.ov-hit[aria-label*="期间现金池"]'));
    check('the pool reads the cash that passed through it', (await page.locator('.ov-tip').textContent()).includes('¥500.00'));
    await page.mouse.move(2, 2);
    await page.screenshot({ path: path.join(directory, 'public-desktop-light.png'), fullPage: true });

    // The period filter and pagination only read; the diagram never follows the list page. (A shorter
    // page can drop the scrollbar and re-layout the width, so the flows are compared by what they show.)
    const flowSignature = () => page.evaluate(() => JSON.stringify([...document.querySelectorAll('.ov-node')].map(node => [node.getAttribute('class'), node.getAttribute('height')])) + document.querySelector('.ov-legend').textContent + document.querySelector('.ov-stats').textContent);
    const chartBefore = await flowSignature();
    await page.getByRole('button', { name: '下一页', exact: true }).click(); await settleRequest(2);
    assert.deepEqual(await requests(), ['period=2026-12&page=1&page_size=20', 'period=2026-11&page=2&page_size=20']);
    checks.push('the next page requests page 2 of the period the server confirmed');
    check('the diagram does not change with the list page', await flowSignature() === chartBefore && (await page.locator('.ov-list-card .ov-table tbody tr').count()) === 5);
    check('the page bar shows the second range of 25 rows', (await page.locator('.ov-page-summary').textContent()).includes('第 21 到 25 条，共 25 条'));
    await page.getByLabel('每页条数', { exact: true }).selectOption('10'); await settleRequest(3);
    check('a new page size starts again from the first page', (await requests())[2] === 'period=2026-11&page=1&page_size=10');
    await page.getByLabel('月', { exact: true }).selectOption('12'); await settleRequest(4);
    check('choosing a month requests that month from the first page', (await requests())[3] === 'period=2026-12&page=1&page_size=10');
    await page.getByLabel('月', { exact: true }).selectOption(''); await settleRequest(5);
    check('choosing 全年 requests the year', (await requests())[4] === 'period=2026&page=1&page_size=10');
    await page.getByLabel('年', { exact: true }).selectOption('2027'); await settleRequest(6);
    check('choosing a year keeps the month the server confirmed', (await requests())[5] === 'period=2027-11&page=1&page_size=10');
    await page.evaluate(() => window.controller.refresh()); await settleRequest(7);
    check('refresh reloads the confirmed period and page', (await requests())[6] === 'period=2026-11&page=1&page_size=10');

    // A public platform describes only a subscription row, not the category total. Notes are never a platform fallback.
    const subscriptions = await page.evaluate(() => ({ ...window.__balanced, items: [
      { ...window.__balanced.items[1], amount: '300.00', subscription_platform: 'openai', subscription_platform_label: 'OpenAI', note: '订阅备注 A' },
      { ...window.__balanced.items[1], amount: '200.00', note: '订阅备注 B' },
      { ...window.__balanced.items[0], subscription_platform: 'openai', subscription_platform_label: 'unrelated platform label' },
      { ...window.__balanced.items[1], subscription_platform: '__proto__', subscription_platform_label: '待识别平台' },
    ], unresolved: [] }));
    const categoryCells = page.locator('.ov-list-card .ov-category');
    for (const admin of [false, true]) {
      await mount({ data: subscriptions, admin });
      assert.deepEqual(await categoryCells.allTextContents(), ['官方订阅 · OpenAI', '官方订阅 · 平台未记录', '充值', '官方订阅 · 待识别平台']);
      assert.equal(await categoryCells.locator('svg').count(), 1);
      assert.equal(await categoryCells.first().locator('svg[aria-hidden="true"][focusable="false"] path').count(), 1);
      assert.deepEqual((await legend())[1].rows, [entry('官方订阅', '¥500.00')]);
      assert.deepEqual(await page.locator('.ov-list-card .ov-note').allTextContents(), ['订阅备注 A', '订阅备注 B', '—', '—']);
      // A response that names no dollars leaves it at that: each subscription row says so in its amount
      // cell and nothing is derived from the CNY figure. Management has no such line.
      assert.deepEqual((await amountCells(page)).map(([, lines]) => lines.join()), admin ? ['', '', '', ''] : ['美元原额未提供|', '美元原额未提供|', '', '美元原额未提供|']);
    }
    const providers = ['anthropic', 'openai', 'gemini', 'antigravity', 'grok', 'kimi', 'zhipu', 'deepseek', 'minimax', 'opencode_go', 'typesafe', 'command_code', 'cline', 'ollama_cloud', 'ollama', 'devin', 'opendesign', 'openscale'];
    await mount({ data: { ...subscriptions, total: providers.length, items: providers.map(id => ({
      ...subscriptions.items[0], subscription_platform: id,
      subscription_platform_label: { opendesign: 'OpenDesign', openscale: 'OpenScale' }[id] || id })) } });
    const shapes = await categoryCells.locator('.ov-platform-badge svg').evaluateAll(nodes => nodes.map(node => node.outerHTML));
    assert.equal(new Set(shapes).size, providers.length);
    assert.equal(await categoryCells.nth(providers.indexOf('command_code')).locator('g[transform] path').count(), 6);
    assert.equal(await categoryCells.nth(providers.indexOf('cline')).locator('rect').count(), 2);
    // The helper additions draw their own generic single-path marks and print their server labels.
    assert.deepEqual(await categoryCells.nth(providers.indexOf('opendesign')).locator('svg').evaluate(node => [node.getAttribute('viewBox'), node.querySelectorAll('path').length]), ['0 0 24 24', 1]);
    assert.deepEqual(await categoryCells.nth(providers.indexOf('openscale')).locator('svg').evaluate(node => [node.getAttribute('viewBox'), node.querySelectorAll('path').length]), ['0 0 24 24', 1]);
    assert.equal(await categoryCells.nth(providers.indexOf('opendesign')).textContent(), '官方订阅 · OpenDesign');
    assert.equal(await categoryCells.nth(providers.indexOf('openscale')).textContent(), '官方订阅 · OpenScale');
    for (const width of [320, 390]) {
      await page.setViewportSize({ width, height: 800 });
      await mount({ data: subscriptions });
      const label = categoryCells.first().getByText('OpenAI');
      assert.ok(await label.isVisible());
      assert.ok(await label.evaluate(node => node.getBoundingClientRect().right <= innerWidth && document.documentElement.scrollWidth <= innerWidth));
      for (const dark of [false, true]) {
        await setDark(dark);
        const [income, expense, deficit] = dark ? ['rgb(134, 239, 172)', 'rgb(252, 211, 77)', 'rgb(252, 165, 165)'] : ['rgb(22, 101, 52)', 'rgb(133, 77, 14)', 'rgb(185, 28, 28)'];
        for (const block of ['.ov-annual', '.ov-stats']) {
          const tiles = page.locator(block + ' .ov-stat-value');
          assert.deepEqual(await tiles.evaluateAll(nodes => nodes.map(node => getComputedStyle(node).color)), [income, expense, deficit]);
          assert.equal(await tiles.nth(2).evaluate(node => getComputedStyle(node).fontWeight), '700');
        }
        assert.equal(await categoryCells.first().locator('svg').evaluate(node => node.getBoundingClientRect().width), 16);
        assert.equal(await page.locator('.ov-list-card .ov-income').evaluate(node => getComputedStyle(node).color), income);
        assert.equal(await page.locator('.ov-list-card .ov-expense').first().evaluate(node => getComputedStyle(node).color), expense);
        assert.equal(await page.locator('.ov-legend .ov-deficit').evaluate(node => getComputedStyle(node).color), deficit);
        assert.equal(await page.locator('.ov-chart-deficit').evaluate(node => getComputedStyle(node).fill), deficit);
      }
      await setDark(false);
    }
    await page.setViewportSize({ width: 1280, height: 1000 });
    checks.push('public and private lists show recorded subscription platforms or an explicit legacy fallback, without changing totals or inferring a platform from notes; labels fit 320/390px');

    // Official subscriptions carry the dollars the book stored, in the same cell as their CNY amount.
    // Only the stored category key and the direction make a row a subscription: a display label, a
    // platform, a note, a field on another row or the CNY figure itself never does.
    const dollars = await page.evaluate(() => {
      const row = (date, direction, category, amount, extra = {}) => ({ date, direction, category, amount, person: '用户', ...extra });
      const subscription = extra => row('2026-11-05', 'expense', 'subscription', '144.00', { subscription_platform: 'openai', subscription_platform_label: 'OpenAI', ...extra });
      const items = [
        subscription({ original_usd_amount: '20.00' }),
        subscription({ date: '2026-11-04', amount: '36.00', planned: true, original_usd_amount: '5.00', subscription_platform: 'anthropic', subscription_platform_label: 'Anthropic' }),
        subscription({ date: '2026-11-03', amount: '500.00', subscription_platform: 'zhipu', subscription_platform_label: '智谱 GLM' }),
        subscription({ date: '2026-11-02', amount: '300.00', subscription_platform: undefined, subscription_platform_label: undefined }),
        row('2026-11-06', 'expense', 'servers', '72.00', { original_usd_amount: '10.00', currency: 'USD', original_amount: '10.00', cny_per_usd: '7.2' }),
        row('2026-11-07', 'income', 'recharge', '300.00', { original_usd_amount: '41.67' }),
      ];
      return { period: '2026-11', timezone: 'Asia/Shanghai', currency: 'CNY', page: 1, page_size: 20, total: items.length,
        summary: { income: '300.00', expense: '1052.00', net: '-752.00' }, annual_summary: { year: 2026, income: '1300.00', expense: '2052.00', net: '-752.00', count: 9 },
        categories: { income: [{ category: 'recharge', amount: '300.00' }], expense: [{ category: 'subscription', amount: '980.00' }, { category: 'servers', amount: '72.00' }] },
        items, sync: { state: 'never', last_complete_at: null, review_count: 0 } };
    });
    const shown = [
      ['¥144.00', ['美元原额 US$20.00|']], ['¥36.00', ['美元原额 US$5.00|']], ['¥500.00', ['美元原额未提供|']], ['¥300.00', ['美元原额未提供|']], ['¥72.00', []], ['¥300.00', []],
    ];
    await mount({ data: dollars }); await settle();
    assert.deepEqual(await amountCells(page), shown);
    checks.push('a member sees the dollars an official subscription stored under its CNY amount, in the same cell; one without them says so and nothing is derived');
    assert.deepEqual(await page.locator('.ov-stats .ov-stat-value').allTextContents(), ['¥300.00', '¥1,052.00', '−¥752.00']);
    assert.deepEqual((await legend()).map(side => side.rows), [[entry('充值', '¥300.00'), entry('资金缺口', '¥752.00')], [entry('官方订阅', '¥980.00'), entry('服务器', '¥72.00')]]);
    assert.deepEqual(await page.locator('.ov-list-card .ov-table th').allTextContents(), PUBLIC_COLUMNS);
    state = await dom();
    check('the dollars are a second line of the same entry: no new column, no rate, no payment claim, and no second amount in any total',
      (state.text.match(/US\$/g) || []).length === 2 && !/实付|已付|已扣款|记账汇率|元\/美元/.test(state.text) && state.inline === 0 && state.injected === 0);
    check('a planned subscription keeps its unverified marker beside its dollars', (await page.locator('.ov-list-card .ov-table tbody tr').nth(1).locator('.ov-category').textContent()).includes('按计划登记，未核实扣款'));
    await page.screenshot({ path: path.join(directory, 'public-usd-desktop-light.png'), fullPage: true });
    await mount({ data: dollars, admin: true, consoleUrl: '/_helper/setup#operations' }); await settle();
    assert.deepEqual(await amountCells(page), shown);
    assert.equal(await page.locator('.ov-list-card .ov-table th').count(), PUBLIC_COLUMNS.length);
    checks.push('an administrator on the embedded page sees the same public amounts and no more');

    // The public ledger names a payment by the marks payment-icons.js knows: the id selects the preset
    // and the preset's own label is printed. An id it does not know, or none, gets a dash and never the
    // card mark. Nothing else of the response reaches the cell: the saved wording, a name and any label
    // a response may carry are neither read nor echoed, not even as text.
    const MARKS = ['alipay', 'wechat', 'card', 'stripe', 'paypal', 'visa', 'mastercard', 'unionpay', 'usdt', 'bank', 'cash'];
    const UNREAD = { person: 'Alice Example', payment_method: '支付宝（公司账户 V-9）', payment_label: '自有文案 <img src=x onerror=window.PWNED=1>' };
    const payments = await page.evaluate(({ ids, unread }) => {
      const row = (date, extra) => ({ date, direction: 'income', category: 'recharge', amount: '1.00', ...unread, ...extra });
      const items = [...ids.map(id => row('2026-11-20', { payment_icon: id })), row('2026-11-04', { payment_icon: 'not-a-mark' }), row('2026-11-02')];
      return { labels: ids.map(id => PAYMENT_METHODS.find(method => method.id === id).label), data: { period: '2026-11', timezone: 'Asia/Shanghai', currency: 'CNY', page: 1, page_size: 20, total: items.length,
        summary: { income: '13.00', expense: '0.00', net: '13.00' }, annual_summary: { year: 2026, income: '13.00', expense: '0.00', net: '13.00', count: items.length },
        categories: { income: [{ category: 'recharge', amount: '13.00' }], expense: [] }, items, sync: { state: 'never', last_complete_at: null, review_count: 0 } } };
    }, { ids: MARKS, unread: UNREAD });
    await mount({ data: payments.data }); await settle();
    const cells = page.locator('.ov-list-card .ov-payment');
    assert.deepEqual(await cells.allTextContents(), [...payments.labels, '—', '—']);
    assert.equal(await cells.locator('svg').count(), MARKS.length, 'an unknown id draws no mark, and a row without an id draws none');
    const drawn = await cells.evaluateAll((nodes, ids) => nodes.slice(0, ids.length).map((node, index) => {
      const svg = node.querySelector('svg'), mark = svg.firstElementChild, box = svg.getBoundingClientRect();
      // The cash note is an outline like the bank card, and its path covers the face of the note.
      return { own: svg.outerHTML === paymentIcon(ids[index]).outerHTML, size: [Math.round(box.width), Math.round(box.height)], hidden: svg.getAttribute('aria-hidden'),
        ...(ids[index] === 'cash' || ids[index] === 'bank' ? { stroke: getComputedStyle(mark).stroke, ink: getComputedStyle(node).color, area: [Math.round(mark.getBBox().width), Math.round(mark.getBBox().height)] } : {}) };
    }), MARKS);
    check('every mark the page can name is its own, 20px and hidden from assistive technology', drawn.every(mark => mark.own && mark.size.join() === '20,20' && mark.hidden === 'true'));
    for (const id of ['cash', 'bank']) {
      const outline = drawn[MARKS.indexOf(id)];
      check(`${id} is an outline in the ink of its cell, covering the face of the mark`, outline.stroke === outline.ink && outline.area[0] >= 19 && outline.area[1] >= 14);
    }
    state = await dom();
    assert.deepEqual(await page.locator('.ov-list-card .ov-table th').allTextContents(), PUBLIC_COLUMNS);
    check('the saved wording, a name and any label a response carries never reach the public ledger, not even as text',
      [...Object.values(UNREAD), '自有文案'].every(value => !state.text.includes(value)) && await page.locator('.ov-person').count() === 0
      && state.pwned === undefined && state.injected === 0 && state.inline === 0);
    await page.screenshot({ path: path.join(directory, 'public-payment-desktop-light.png'), fullPage: true });
    checks.push('the public ledger shows the canonical payment mark and label in place of the person column');
    // Management keeps the line it already had: the original currency of any USD entry, with its rate.
    const usdRows = { 1: ['20.00', '7.2'], 2: ['5.00', '7.2'], 5: ['10.00', '7.2'] };
    const management = { ...structuredClone(dollars), items: dollars.items.map((item, index) => ({ ...item, id: index + 1, revision: 1, source: item.planned ? 'recurring_cost' : 'manual',
      currency: 'CNY', original_amount: item.amount, cny_per_usd: null, ...(usdRows[index + 1] ? { currency: 'USD', original_amount: usdRows[index + 1][0], cny_per_usd: usdRows[index + 1][1] } : {}) })) };
    await mount({ data: management, admin: true }); await settle();
    assert.deepEqual(await amountCells(page), [
      ['¥144.00', ['US$20.00|记账汇率：7.2 元/美元']], ['¥36.00', ['US$5.00|记账汇率：7.2 元/美元']], ['¥500.00', []], ['¥300.00', []], ['¥72.00', ['US$10.00|记账汇率：7.2 元/美元']], ['¥300.00', []],
    ]);
    checks.push('the management list keeps its own original-currency line with the rate for every USD entry');
    const traps = await page.evaluate(() => ({ period: '2026-11', timezone: 'Asia/Shanghai', currency: 'CNY', page: 1, page_size: 20, total: 4,
      category_labels: { custom_lookalike: '官方订阅', unclassified: '待选分类' }, summary: { income: '20.00', expense: '358.00', net: '-338.00' },
      categories: { income: [{ category: 'subscription', amount: '20.00' }], expense: [{ category: 'subscription', amount: '300.00' }, { category: 'custom_lookalike', amount: '50.00' }, { category: 'unclassified', amount: '8.00' }] },
      items: [
        { date: '2026-11-09', direction: 'income', category: 'subscription', amount: '20.00', person: '用户', original_usd_amount: '20.00' },
        { date: '2026-11-08', direction: 'expense', category: 'custom_lookalike', amount: '50.00', person: '用户', original_usd_amount: '9.00' },
        { date: '2026-11-07', direction: 'expense', category: 'unclassified', amount: '8.00', person: '用户', original_usd_amount: '9.00', subscription_platform: 'openai', subscription_platform_label: 'OpenAI' },
        { date: '2026-11-06', direction: 'expense', category: 'subscription', amount: '300.00', person: '用户', note: '订阅备注: US$99', source: 'cost_item' },
      ], sync: { state: 'never', last_complete_at: null, review_count: 0 } }));
    await mount({ data: traps }); await settle();
    assert.deepEqual(await amountCells(page), [['¥20.00', []], ['¥50.00', []], ['¥8.00', []], ['¥300.00', ['美元原额未提供|']]]);
    checks.push('neither a label that reads 官方订阅, another category, another direction nor a note earns a dollar line');
    // The dollars are shown as the exact string the server sent, or not at all.
    const unreadable = [20, 20.5, '20', '20.0', ' 20.00', '20.00 ', '20.00\n', '1,200.00', '$20.00', '-20.00', '+20.00', '2e1', '', null, true, {}, [], '<img src=x onerror=window.PWNED=1>'];
    const exact = ['1000000000.00', '0.05', '1234.56'];
    const values = [...unreadable, ...exact];
    await mount({ data: { ...structuredClone(dollars), total: values.length, summary: { income: '0.00', expense: '19.00', net: '-19.00' }, categories: { income: [], expense: [{ category: 'subscription', amount: '19.00' }] },
      items: await page.evaluate(list => list.map(value => ({ date: '2026-11-01', direction: 'expense', category: 'subscription', amount: '1.00', person: '用户', original_usd_amount: value })), values) } });
    assert.deepEqual(await amountCells(page), [...unreadable.map(() => ['¥1.00', ['美元原额未提供|']]), ...exact.map(value => ['¥1.00', [`美元原额 US$${value}|`]])]);
    state = await dom();
    check('only an exact two-decimal string is a dollar figure; anything else is no number to show and never markup', state.pwned === undefined && state.injected === 0 && state.inline === 0);

    // Phones: the table alone scrolls sideways, and the caption folds in two so the amount column stays
    // as narrow as its CNY figures. A planned subscription is the widest ordinary row; its dollars are
    // booked at 7.2, so no figure is wider than the CNY one above it.
    const folded = [
      ['¥144.00', ['美元原额|', 'US$20.00|']], ['¥36.00', ['美元原额|', 'US$5.00|']], ['¥500.00', ['美元原额|', '未提供|']], ['¥300.00', ['美元原额|', '未提供|']], ['¥72.00', []], ['¥300.00', []],
    ];
    const monthly = await page.evaluate(() => {
      const subscription = (date, extra) => ({ date, direction: 'expense', category: 'subscription', amount: '144.00', person: '用户', subscription_platform: 'openai', subscription_platform_label: 'OpenAI', planned: true, ...extra });
      const items = [subscription('2026-11-06'), subscription('2026-11-05', { original_usd_amount: '20.00' }), subscription('2026-11-04', { amount: '72.00', original_usd_amount: '10.00' })];
      return { period: '2026-11', timezone: 'Asia/Shanghai', currency: 'CNY', page: 1, page_size: 20, total: items.length, summary: { income: '0.00', expense: '360.00', net: '-360.00' },
        annual_summary: { year: 2026, income: '0.00', expense: '360.00', net: '-360.00', count: 3 }, categories: { income: [], expense: [{ category: 'subscription', amount: '360.00' }] },
        items, sync: { state: 'never', last_complete_at: null, review_count: 0 } };
    });
    const layout = () => page.evaluate(() => {
      const wrap = document.querySelector('.ov-list-card .table-wrap'), box = wrap.getBoundingClientRect();
      const cells = [...document.querySelectorAll('.ov-list-card .ov-table tbody tr > td:nth-child(3)')];
      const lines = cells.flatMap(cell => [...cell.querySelectorAll(':scope > .secondary')]);
      // Narrower fallback fonts can fit the entire table. When it does overflow,
      // verify the last column can actually be reached by scrolling the wrapper.
      const end = wrap.scrollWidth - wrap.clientWidth, start = wrap.scrollLeft;
      wrap.scrollLeft = end;
      const contained = ['auto', 'scroll'].includes(getComputedStyle(wrap).overflowX) && Math.abs(wrap.scrollLeft - end) <= 1;
      wrap.scrollLeft = start;
      return { screen: innerWidth, scroll: document.documentElement.scrollWidth, contained,
        single: lines.length > 0 && lines.every(line => line.getClientRects().length === 1 && line.getBoundingClientRect().height <= 17),
        unclipped: cells.every(cell => cell.scrollWidth <= cell.clientWidth + 1),
        // How far the amount column runs past what the card shows before any swipe.
        beyond: Math.round(Math.max(...cells.map(cell => cell.getBoundingClientRect().right - box.right))) };
    });
    for (const width of [320, 360, 375, 390]) {
      await page.setViewportSize({ width, height: 800 });
      await mount({ data: dollars }); await settle();
      assert.deepEqual(await amountCells(page), folded);
      let fit = await layout();
      check(`${width}px: the caption folds, every line stays whole inside its cell, and only the table scrolls sideways`, fit.scroll <= fit.screen && fit.contained && fit.single && fit.unclipped);
      await mount({ data: monthly }); await settle();
      fit = await layout();
      assert.deepEqual((await amountCells(page)).map(([, lines]) => lines), [['美元原额|', '未提供|'], ['美元原额|', 'US$20.00|'], ['美元原额|', 'US$10.00|']]);
      check(`${width}px: a planned subscription folds the same way and its amounts take the width they always took`, fit.single && fit.unclipped && (width < 375 || fit.beyond <= 0));
      await mount({ data: dollars }); await settle();
      for (const dark of [false, true]) {
        await setDark(dark);
        assert.deepEqual(await page.locator('.ov-list-card .ov-table tbody tr > td:nth-child(3) > .secondary').first().evaluate(node => { const style = getComputedStyle(node); return [style.color, style.fontWeight, style.fontSize]; }),
          [dark ? 'rgb(148, 163, 184)' : 'rgb(107, 114, 128)', '400', '12px'], 'the caption is muted text in both themes');
      }
      await setDark(false);
      if (width !== 360) await page.screenshot({ path: path.join(directory, `public-usd-${width}-light.png`), fullPage: true });
    }
    // Crossing the boundary folds or joins what is already loaded; nothing is requested again. The
    // stylesheet's phone boundary is 639px: 640 is already the joined line.
    const firstCaption = text => page.waitForFunction(expected => document.querySelector('.ov-list-card .ov-table tbody tr > td:nth-child(3) > .secondary')?.textContent === expected, text, { timeout: 5000 });
    await page.setViewportSize({ width: 1280, height: 1000 });
    await mount({ data: dollars }); await settle();
    assert.deepEqual(await amountCells(page), shown);
    const before = await count();
    await page.setViewportSize({ width: 390, height: 800 }); await firstCaption('美元原额');
    assert.deepEqual(await amountCells(page), folded);
    await page.setViewportSize({ width: 640, height: 800 }); await firstCaption('美元原额 US$20.00');
    assert.deepEqual(await amountCells(page), shown);
    await page.setViewportSize({ width: 1280, height: 1000 });
    check('a phone and a wider window each fold the caption their way, and crossing the boundary redraws the list without a request', await count() === before);
    // A boundary crossed while a period is loading leaves the loaded list alone: the pending response
    // draws with the new boundary, and the period the member chose is not put back. (The first request
    // is the current month; the fixture then confirms November.)
    await page.evaluate(() => { window.__hold = new Promise(resolve => { window.__release = resolve; }); });
    await page.getByLabel('月', { exact: true }).selectOption('10');
    await page.waitForFunction(() => document.querySelector('.ov-body').classList.contains('is-loading'));
    await page.setViewportSize({ width: 390, height: 800 });
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.deepEqual(await amountCells(page), shown);
    assert.equal(await page.getByLabel('月', { exact: true }).inputValue(), '10');
    await page.evaluate(() => { window.__hold = null; window.__release(); });
    await settle();
    assert.deepEqual(await amountCells(page), folded);
    assert.deepEqual(await requests(), ['period=2026-12&page=1&page_size=20', 'period=2026-10&page=1&page_size=20']);
    checks.push('the caption fits 320-390px phones without widening the amount column, as a muted line in both themes');
    await page.setViewportSize({ width: 1280, height: 1000 });
    // Exact integer sums, long amounts, an untrusted category key, and the data-quality line.
    await mount({ data: 'rich' }); await settle();
    state = await dom();
    check('an untrusted category key and note stay text', state.pwned === undefined && state.injected === 0 && state.inline === 0);
    assert.deepEqual(await page.locator('.ov-list-card .ov-note').allTextContents(), ['<img src=x onerror=window.PWNED=1>', '—'], 'no voided row or its note');
    assert.deepEqual(await page.locator('.ov-stats .ov-stat-value').allTextContents(), ['¥90,071,992,547,410.03', '¥1,251.35', '+¥90,071,992,546,158.68']);
    checks.push('grouped figures with two decimals from integer fen');
    assert.deepEqual(await legend(), [
      { title: '收入', rows: [entry('充值', '¥90,071,992,547,409.93'), entry('其他收入', '¥0.10')] },
      { title: '支出', rows: [entry('服务器', '¥1,200.18'), entry('运维', '¥50.00'), entry('手续费', '¥0.10'), entry('其他支出', '¥0.07'), entry('<img src=x onerror=window.PWNED=1>', '¥1.00'), entry('盈余', '¥90,071,992,546,158.68')] },
    ]);
    checks.push('each neutral category keeps its own name and fen; surplus is income minus expenses, exactly');
    shape = await geometry();
    check('the pool states the BigInt total of the income column, not a float sum', shape.labels.some(label => label.text === '¥90,071,992,547,410.03'));
    check('the surplus takes every pixel left after the visible minimum of the five tiny flows', shape.right.length === 6 && shape.right.slice(0, 5).every(node => node.h === 3) && shape.right[5].h + 5 * (3 + 2) === shape.pool.h);
    check('year period, synced basis with cutoff, and pending review are stated', state.text.includes('统计期间 2026 年') && state.text.includes('手工录入 + 已同步订单（截至 2026-10-31 12:00）') && state.text.includes('待核对 2 笔'));
    check('a period reaching past the last complete sync says so', state.text.includes('该期间的订单可能尚未同步'));
    check('a member has no write shortcuts and never sees private fields or unresolved orders', await page.locator('.helper-ops .btn, .helper-ops a').count() === 0 && !state.text.includes('INV-1') && !state.text.includes('支付宝（公司账户）') && !state.text.includes('未自动入账') && await page.locator('.ov-unresolved-card').count() === 0);
    check('a wide card shows every amount in full; a 3px flow gets no label of its own and nothing overlaps', shape.labels.length === 6 && shape.labels.every(label => !label.text.endsWith('…')) && !overlaps(shape.labels));
    await page.screenshot({ path: path.join(directory, 'public-rich-desktop-light.png'), fullPage: true });

    // Dark mode selects the palette's own dark steps.
    await setDark(true);
    check('dark mode swaps slot 1 to its dark step', await page.locator('.ov-ribbon.ov-slot-1').evaluate(node => getComputedStyle(node).fill) === 'rgb(51, 140, 237)');
    check('dark mode swaps the neutral 其他 as well', await page.locator('.ov-node.ov-other').first().evaluate(node => getComputedStyle(node).fill) === 'rgb(78, 90, 116)');
    check('income follows the theme: light green on the dark card surface', await page.locator('.ov-stat-value').first().evaluate(node => getComputedStyle(node).color) === 'rgb(134, 239, 172)' && await page.locator('.card').first().evaluate(node => getComputedStyle(node).backgroundColor) === 'rgba(30, 41, 59, 0.5)');
    await page.screenshot({ path: path.join(directory, 'public-rich-desktop-dark.png'), fullPage: true });
    await setDark(false);

    // Every category at once: the documented slot order is a safe arrangement, fees join 其他, and a failed
    // sync with a funding gap is stated in fixed words.
    await mount({ data: 'many' }); await settle();
    assert.deepEqual(await legend(), [
      { title: '收入', rows: [entry('充值', '¥7,999.00'), entry('其他收入', '¥1.00'), entry('资金缺口', '¥1,501.00')] },
      { title: '支出', rows: [entry('官方订阅', '¥3,000.00'), entry('服务器', '¥2,500.00'), entry('网络', '¥1,200.00'), entry('电费', '¥800.00'), entry('运维', '¥2,000.00'), entry('退款', '¥0.50'), entry('更多分类（3）', '¥0.50')] },
    ]);
    const more = page.locator('.ov-more');
    await more.locator('summary').focus(); await page.keyboard.press('Enter');
    assert.deepEqual(await more.locator('dl > div').allTextContents(), ['手续费¥0.10', '异地备份¥0.12', '证书托管¥0.28']);
    check('overflow details expose exact amounts by keyboard without changing category names', await more.locator('dl').isVisible());
    await page.keyboard.press('Space'); assert.equal(await more.locator('dl').isVisible(), false);
    check('the public ledger shows the cost name as a note, separately from the category and without the source', await page.locator('.ov-category').textContent() === '异地备份' && await page.locator('.ov-note').textContent() === 'private backup invoice' && !(await dom()).text.includes('定期成本'));
    shape = await geometry();
    check('seven flows on the right keep the whole column balanced and their labels apart', shape.right.length === 7 && shape.rightSpan === shape.pool.h && shape.leftSpan === shape.pool.h && !overlaps(shape.labels));
    check('a failed sync keeps the last complete cutoff in fixed words, without the administrator reason', (await page.locator('.ov-basis').textContent()).includes('订单同步失败，合计沿用截至 2026-10-01 00:00 的订单') && (await page.locator('.ov-basis').textContent()).includes('待核对 3 笔') && !(await page.locator('.ov-basis').textContent()).includes('读取订单超时'));
    await page.screenshot({ path: path.join(directory, 'public-many-desktop-light.png'), fullPage: true });
    await setDark(true);
    await page.screenshot({ path: path.join(directory, 'public-many-desktop-dark.png'), fullPage: true });
    await setDark(false);

    // Only validated pairs touch: when no safe arrangement exists the smaller category joins 其他.
    const merge = { ...JSON.parse(JSON.stringify(await page.evaluate(() => window.__balanced))), period: '2026-10' };
    merge.summary = { income: '300.00', expense: '520.00', net: '-220.00' };
    merge.categories.expense = [{ category: 'subscription', amount: '500.00' }, { category: 'refund', amount: '20.00' }];
    merge.sync = { state: 'complete', last_complete_at: '2026-11-15T04:00:00Z', review_count: 0 };
    await mount({ data: merge }); await settle();
    assert.deepEqual(await legend(), [{ title: '收入', rows: [entry('充值', '¥300.00'), entry('资金缺口', '¥220.00')] }, { title: '支出', rows: [entry('官方订阅', '¥500.00'), entry('退款', '¥20.00')] }]);
    checks.push('官方订阅 and 退款 cannot share adjacent hues: the ¥20 refund keeps its name on a neutral ribbon');
    check('a period that ended before the last complete sync raises no pending warning', !(await page.locator('.ov-basis').textContent()).includes('尚未同步'));
    merge.categories.expense.push({ category: 'maintenance', amount: '5.00' });
    await mount({ data: merge }); await settle();
    assert.equal(await page.evaluate(() => [...document.querySelectorAll('.ov-node[class*="ov-slot"]')].map(node => node.getAttribute('class')).join(',')), 'ov-node ov-slot-1,ov-node ov-slot-3,ov-node ov-slot-7,ov-node ov-slot-8');
    checks.push('with 维护 present the documented order 官方订阅 → 维护 → 退款 is safe and nothing merges');

    // Insufficient data is said, not drawn as zero.
    const broken = { ...merge, categories: { income: [{ category: 'recharge', amount: '3OO.00' }], expense: [] }, summary: { income: '300.00', expense: '0.00', net: '300.00' } };
    await mount({ data: broken }); await settle();
    check('an unreadable amount states the recorded net and names the gap instead of drawing', (await page.locator('.ov-fallback').textContent()).includes('已记账净现金流 +¥300.00') && (await page.locator('.ov-fallback').textContent()).includes('金额无法识别') && await page.locator('.ov-svg').count() === 0);
    await mount({ data: { ...broken, categories: { income: [], expense: [] }, summary: { income: '0.00', expense: '0.00', net: '0.00' }, items: [], total: 0 } }); await settle();
    check('an empty period has an empty state in both the figure and the list', (await page.locator('.ov-fallback').textContent()).includes('该期间暂无收支记录') && (await page.locator('.ov-list-card .ov-table').textContent()).includes('该期间暂无收支记录') && await page.locator('.ov-svg').count() === 0);
    assert.equal(await page.locator('.ov-stats .ov-income,.ov-stats .ov-expense,.ov-stats .ov-deficit').count(), 0);
    state = await dom();
    check('an empty list has no page bar and no stray text', await page.locator('.ov-pagination').count() === 0 && !state.text.includes('null'));
    await mount({ data: { ...broken, categories: { income: [{ category: 'recharge', amount: '100.00' }], expense: [{ category: 'servers', amount: '40.00' }] }, summary: { income: '120.00', expense: '40.00', net: '80.00' } } }); await settle();
    check('a summary that disagrees with its categories is flagged; the diagram follows the categories', (await page.locator('.ov-basis').textContent()).includes('分类合计与总计不一致，图按分类合计绘制') && (await legend())[1].rows.at(-1).amount === '¥60.00');

    const yearFixture = { ...broken, period: '2026', total: 0, items: [], categories: { income: [], expense: [] } };
    for (const [annual, expected] of [[undefined, '全年汇总暂不可用'],
      [{ year: 2026, count: 0, income: '0.00', expense: '0.00' }, '本年度暂无已记账流水'],
      [{ year: 2026, count: 2, income: '1.01', expense: '1.01' }, '收支平衡']]) {
      await mount({ data: { ...yearFixture, annual_summary: annual } });
      await page.locator('.ov-annual').getByText(expected, { exact: true }).waitFor();
      if (annual) assert.equal(await page.locator('.ov-stats').count(), 0, 'a year is not shown twice');
    }
    await mount({ data: { ...yearFixture, period: '2026-02', annual_summary: merge.annual_summary } });
    await page.locator('.ov-list-card').getByText('该期间暂无收支记录').waitFor();
    assert.match(await page.locator('.ov-annual').innerText(), /¥200\.01/);
    checks.push('the selected calendar year remains visible in an empty month; no records, unavailable and balanced are distinct');

    // Narrow screens: laid out again in real pixels, nothing scrolls the page sideways, light and dark.
    for (const width of [320, 390]) {
      await page.setViewportSize({ width, height: 800 });
      const longLabel = 'A'.repeat(40);
      const many = await page.evaluate(() => structuredClone(window.__many)); many.category_labels.custom_backup = longLabel;
      await mount({ data: many }); await page.locator('.ov-more summary').click();
      assert.ok(await page.locator('.ov-more').getByText(longLabel, { exact: true }).isVisible());
      const fit = await page.evaluate(() => ({ screen: window.innerWidth, scroll: document.documentElement.scrollWidth,
        amounts: [...document.querySelectorAll('.ov-more dd')].map(dd => dd.getBoundingClientRect().right) }));
      check(`${width}px: expanded concrete categories and exact amounts stay inside the screen`, fit.scroll <= fit.screen && fit.amounts.length === 3 && fit.amounts.every(right => right <= fit.screen));
      await mount({ data: 'rich' });
      await page.waitForFunction(() => document.querySelector('.ov-svg'));
      shape = await geometry();
      const scroll = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
      check(`${width}px: the page does not scroll sideways and the diagram fits its card`, scroll[0] <= scroll[1] && shape.svg <= Math.ceil(shape.frame) + 1);
      check(`${width}px: diagram labels neither overlap nor leave the diagram`, !overlaps(shape.labels) && shape.labels.every(label => label.box.left >= 0 && label.box.right <= width));
      check(`${width}px: a long amount is shortened with an ellipsis, and the legend keeps it whole`, shape.labels.some(label => label.text.endsWith('…')) && (await legend())[0].rows[0].amount === '¥90,071,992,547,409.93');
      await page.screenshot({ path: path.join(directory, `public-rich-${width}-light.png`), fullPage: true });
      await setDark(true);
      await page.screenshot({ path: path.join(directory, `public-rich-${width}-dark.png`), fullPage: true });
      await setDark(false);
    }
    await page.setViewportSize({ width: 1280, height: 1000 });
    await page.waitForFunction(() => Number(document.querySelector('.ov-svg').getAttribute('width')) === 960);
    assert.ok(shape.svg < 960, 'the narrow diagram was narrower than the cap');
    checks.push('a resize lays the diagram out again; a wide card stops at the 60rem cap');

    // Administrator: private columns, and write shortcuts that belong to the host.
    await mount({ data: 'rich', admin: true, publicPage: false, actions: ['create', 'sync', 'edit', 'void', 'review'], consoleUrl: '/_helper/setup#operations' }); await settle();
    state = await dom();
    assert.deepEqual(await page.locator('.ov-list-card .ov-table th').allTextContents(), ['日期与时间', '分类', '金额', '用户', '来源', '支付方式', '备注', '凭证', '操作']);
    checks.push('admin columns include source, payment, note, reference and actions');
    check('admin sees private fields as text only', ['INV-1', '支付宝（公司账户）', '订单同步', '手工录入'].every(value => state.text.includes(value)) && state.pwned === undefined && state.inline === 0 && state.injected === 0);
    check('a payment mark is shown with its saved label; an icon without a label shows a dash', await page.locator('.ov-payment svg').count() === 1 && (await page.locator('.ov-payment').first().textContent()) === '支付宝（公司账户）' && (await page.locator('.ov-payment').nth(1).textContent()) === '—');
    const shortcuts = (await page.locator('.ov-actions').textContent()).replace(/\s+/g, ' ');
    check('the console keeps its write shortcuts', ['记一笔', '同步订单', '查看待核对 2 笔'].every(label => shortcuts.includes(label)) && await page.locator('.ov-actions a').count() === 0);
    let total = await count();
    await page.getByRole('button', { name: '编辑', exact: true }).click(); await settleRequest(total + 1);
    const logged = await page.evaluate(() => ({ name: window.actionLog[0].name, same: window.actionLog[0].args[0] === window.actionLog[0].args[1].items[0], row: window.actionLog[0].args[0] }));
    check('edit receives its row and the loaded result, then the view refreshes', logged.name === 'edit' && logged.same && logged.row.id === 7 && logged.row.revision === 2 && (await requests())[total] === 'period=2026&page=1&page_size=20');
    await page.getByRole('button', { name: '作废', exact: true }).click(); await settleRequest(total + 2);
    await page.getByRole('button', { name: '同步订单', exact: true }).click(); await settleRequest(total + 3);
    await page.getByRole('button', { name: '查看待核对 2 笔', exact: true }).click(); await settleRequest(total + 4);
    check('void, sync and review receive the row, the result, and the period with its count', await page.evaluate(() => window.actionLog.length === 4 && window.actionLog[1].name === 'void' && window.actionLog[1].args[0].id === 7
      && window.actionLog[2].args[0].period === '2026' && window.actionLog[3].args[0].period === '2026' && window.actionLog[3].args[0].count === 2 && window.actionLog[3].args[1].period === '2026'));
    check('a row without an id has no row actions', await page.locator('.ov-list-card .ov-table tbody tr').nth(1).locator('.btn').count() === 0);
    check('a voided record is marked, struck through and has no row actions', (await page.locator('.ov-list-card .ov-table tbody tr').nth(2).textContent()).includes('已作废') && (await page.locator('.ov-list-card .ov-table tbody tr.is-voided').count()) === 1 && await page.locator('.ov-list-card .ov-table tbody tr').nth(2).locator('.btn').count() === 0);
    const unresolved = (await page.locator('.ov-unresolved-card').textContent()).replace(/\s+/g, ' ');
    check('unresolved orders are listed for the administrator with their fixed reasons', unresolved.includes('待核对订单 3') && unresolved.includes('订单币种不是人民币或缺失，未自动入账') && unresolved.includes('12.50 USD') && unresolved.includes('30.00 币种未知') && !unresolved.includes('¥12.50') && !unresolved.includes('¥30.00') && unresolved.includes('订单已发生退款，请按实际人民币金额登记退款支出') && (await page.locator('.ov-unresolved-card tbody tr').nth(1).locator('td').nth(1).textContent()) === '—');
    check('a review count does not claim every order is outside the totals: a refund review sits on a booked receipt', !unresolved.includes('未计入合计') && !(await page.locator('.ov-basis').textContent()).includes('未计入合计'));
    await page.screenshot({ path: path.join(directory, 'admin-desktop-light.png'), fullPage: true });
    await mount({ data: 'balanced', admin: true, actions: ['create'], fail: 'create' }); await settle();
    await page.getByRole('button', { name: '记一笔', exact: true }).click(); await page.waitForFunction(() => !document.querySelector('.ov-feedback').hidden);
    check('a refused shortcut shows its message and does not reload', (await page.locator('.ov-feedback').textContent()).includes('fixture: refused') && await count() === 1);
    await mount({ data: 'balanced', admin: true, actions: [] }); await settle();
    check('an administrator without host actions gets no shortcuts', await page.locator('.helper-ops .btn, .helper-ops a').count() === 0);
    check('no unresolved orders, no card', await page.locator('.ov-unresolved-card').count() === 0);
    await mount({ data: 'many', admin: true, actions: [] }); await settle();
    check('an administrator sees the server\'s fixed reason for a failed sync', (await page.locator('.ov-basis').textContent()).includes('读取订单超时，已保留上次完整快照'));

    // Discounted expenses, management only, from the real cashbook projection of one in-memory book:
    // US$20 discounted to US$15 at ¥7.20 books ¥144.00 with an actual of ¥108.00, one expense is fully
    // discounted (¥0.00 is real data), and a voided un-discounted USD expense leaves every total.
    const noSpace = text => text.replace(/\s+/g, '');
    const managementRun = spawnSync(process.env.HELPER_PYTHON_PATH || 'python3', ['-c', MANAGEMENT_PROJECTION, root], { encoding: 'utf8', env: { ...process.env, PYTHONIOENCODING: 'utf-8' } });
    assert.equal(managementRun.status, 0, `the management projection did not run: ${managementRun.stderr}`);
    const book = JSON.parse(managementRun.stdout);
    assert.equal(book.admin.summary.expense, '319.00', 'the voided USD expenses are outside the nominal expense');
    assert.equal(book.admin.summary.actual_expense, '248.00', 'and outside the actual expense');
    assert.equal(book.admin.summary.actual_net, '252.00', 'actual net reflects discounted expenses only');
    assert.equal(book.admin.annual_summary.actual_net, '252.00', 'annual actual net matches');
    assert.equal(book.admin.total, 7, 'management still lists the voided records themselves');
    assert.equal(book.public.total, 5, 'the public projection drops the voided records entirely');
    assert.ok(book.public.items.every(item => !['discounted_original_amount', 'actual_amount'].some(key => key in item)), 'public items never carry an actual figure');
    assert.ok(!('actual_expense' in book.public.summary) && !('actual_net' in book.public.summary) && !('actual_net' in book.public.annual_summary) && !book.public.categories.expense.some(row => 'actual_amount' in row), 'and neither do the public totals');
    await mount({ data: book.admin, admin: true, publicPage: false, actions: ['create'] }); await settle();
    assert.deepEqual((await page.locator('.ov-annual .ov-stat-value').allTextContents()).map(noSpace), ['¥500.00', '¥319.00（¥248.00）', '¥181.00（¥252.00）'], 'annual tiles: nominal figures paired with actual expense and actual balance');
    assert.deepEqual((await page.locator('.ov-stats .ov-stat-value').allTextContents()).map(noSpace), ['¥500.00', '¥319.00（¥248.00）', '+¥181.00（+¥252.00）'], 'period tiles: nominal figures paired with actual expense and actual net');
    assert.equal(await page.locator('.ov-annual .ov-actual').count(), 2, 'expense and balance tiles carry actual annotations; income carries none');
    assert.equal(await page.locator('.ov-annual .ov-stat').first().locator('.ov-actual').count(), 0, 'income tile carries no actual annotation');
    const expenseLegend = page.locator('.ov-breakdown').nth(1);
    for (const [name, row] of [['官方订阅', '¥144.00（¥108.00）'], ['服务器', '¥45.00（¥40.00）'], ['网络', '¥100.00（¥100.00）'], ['电费', '¥30.00（¥0.00）'], ['盈余', '¥181.00（¥252.00）']]) {
      assert.equal(noSpace(await expenseLegend.locator('tbody tr').filter({ hasText: name }).locator('.ov-num').first().textContent()), row, `legend ${name}`);
    }
    const surplusRow = expenseLegend.locator('tbody tr').filter({ hasText: '盈余' });
    assert.equal(await surplusRow.locator('.ov-actual').count(), 1, 'the balancing flow carries its actual balance annotation');
    const svgText = await page.locator('.ov-svg').textContent();
    assert(svgText.includes('¥144.00（¥108.00）'), 'diagram labels pair the advisor expense with its actual');
    assert(svgText.includes('¥181.00（¥252.00）'), 'diagram labels pair surplus with its actual balance');
    assert((await page.locator('.ov-svg-actual').count()) >= 4, 'small-ink suffixes are drawn for expense and balance labels');
    const poolTip = await page.locator('.ov-hit[aria-label*="期间现金池"]').first().getAttribute('aria-label');
    assert(poolTip.includes('收入 ¥500.00 · 支出 ¥319.00（¥248.00）'), `pool tooltip pairs the actual expense: ${poolTip}`);
    const subscriptionTip = await page.locator('.ov-hit[aria-label*="官方订阅"]').first().getAttribute('aria-label');
    assert(subscriptionTip.startsWith('¥144.00（¥108.00）'), `expense tooltip pairs the actual: ${subscriptionTip}`);
    const surplusTip = await page.locator('.ov-hit[aria-label*="盈余"]').first().getAttribute('aria-label');
    assert(surplusTip.startsWith('¥181.00（¥252.00）'), `surplus tooltip pairs the actual balance: ${surplusTip}`);
    assert(!svgText.includes('null'), 'no diagram label renders a null suffix');
    const rowAmount = text => page.locator('.ov-list-card tbody tr').filter({ hasText: text }).first().locator('.ov-num.ov-strong');
    assert.equal(noSpace(await rowAmount('US$20.00').textContent()), '¥144.00（¥108.00）US$20.00（US$15.00）', 'the advisor row pairs both currencies');
    assert.equal(noSpace(await rowAmount('US$25.00').textContent()), '¥180.00（¥180.00）US$25.00（US$25.00）', 'an un-discounted USD expense falls back to the original dollars');
    assert.equal(noSpace(await rowAmount('US$10.00').textContent()), '¥72.00（¥36.00）US$10.00（US$5.00）', 'a voided discounted expense keeps its pair as a trace without touching any total');
    assert.deepEqual((await page.locator('.ov-list-card tbody tr.is-voided').allTextContents()).map(text => noSpace(text).includes('已作废')), [true, true], 'both voided records are struck-through management traces');
    assert.equal(noSpace(await rowAmount('网络').textContent()), '¥100.00（¥100.00）', 'an un-discounted expense annotates its own amount');
    assert.equal(noSpace(await rowAmount('电费').textContent()), '¥30.00（¥0.00）', 'a fully discounted expense annotates ¥0.00 instead of dropping it');
    assert.equal(await page.locator('.ov-list-card tbody tr').first().locator('.ov-actual').count(), 0, 'an income row never carries the annotation');
    await page.screenshot({ path: path.join(directory, 'admin-discounted-desktop-light.png'), fullPage: true });
    // A narrow card squeezes the labels: the nominal amount wins, the suffix drops out when it would
    // not fit, and no label escapes the diagram. The full pair stays in the legend and the tooltips.
    await page.setViewportSize({ width: 320, height: 800 });
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    shape = await geometry();
    assert(!overlaps(shape.labels) && shape.labels.every(label => label.box.left >= -0.5 && label.box.right <= 320.5), '320px: diagram labels neither overlap nor leave the screen');
    assert(shape.labels.some(label => label.text === '¥500.00'), `320px: right-side suffixes never squeeze the left nominal amount into an ellipsis: ${JSON.stringify(shape.labels.map(l => l.text))}`);
    assert(!svgText.includes('null'), '320px: still no null suffix');
    const narrowPair = await page.locator('.ov-hit[aria-label*="官方订阅"]').first().getAttribute('aria-label');
    assert(narrowPair.startsWith('¥144.00（¥108.00）'), '320px: the tooltip keeps the full pair');
    assert.equal(noSpace(await expenseLegend.locator('tbody tr').filter({ hasText: '官方订阅' }).locator('.ov-num').first().textContent()), '¥144.00（¥108.00）', '320px: the legend keeps the full pair');
    await page.screenshot({ path: path.join(directory, 'admin-discounted-320-light.png'), fullPage: true });
    // Compressed one-line mode (chart width ~560-600px with a max-length 40-char custom category):
    // every label's rendered ink stays strictly inside the SVG canvas without clipping.
    const longCustomName = '超长自定义基础设施与线路采购支出分类名称用于测试单行压缩截断边界条件四十个字';
    const compressed = {
      period: '2026-11', timezone: 'Asia/Shanghai', currency: 'CNY', page: 1, page_size: 20, total: 2,
      category_labels: { custom_0123456789abcdef0123456789abcdef: longCustomName },
      summary: { income: '12345678.90', expense: '9876543.21', net: '2469135.69', actual_expense: '8765432.10' },
      categories: {
        income: [{ category: 'recharge', amount: '12345678.90' }],
        expense: [{ category: 'custom_0123456789abcdef0123456789abcdef', amount: '9876543.21', actual_amount: '8765432.10' }],
      },
      items: [
        { date: '2026-11-05', direction: 'income', category: 'recharge', amount: '12345678.90', id: 1, revision: 1, source: 'manual' },
        { date: '2026-11-04', direction: 'expense', category: 'custom_0123456789abcdef0123456789abcdef', amount: '9876543.21', actual_amount: '8765432.10', id: 2, revision: 1, source: 'manual' },
      ],
      sync: { state: 'never', last_complete_at: null, review_count: 0 },
    };
    await mount({ data: compressed, admin: true }); await settle();
    for (const vw of [660, 680, 720]) {
      await page.setViewportSize({ width: vw, height: 800 });
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      const oneLine = await page.evaluate(() => {
        const canvas = document.querySelector('.ov-svg').getBoundingClientRect();
        const labels = [...document.querySelectorAll('.ov-paint text')].map(node => {
          const box = node.getBoundingClientRect();
          return { text: node.textContent, left: box.left - canvas.left, right: box.right - canvas.right };
        });
        return { width: canvas.width, labels };
      });
      assert(oneLine.width >= 560 && oneLine.labels.every(item => item.left >= -0.5 && item.right <= 0.5),
        `one-line compressed (${vw}px, chart=${oneLine.width}px) labels must not clip outside canvas: ${JSON.stringify(oneLine.labels)}`);
    }
    await page.setViewportSize({ width: 1280, height: 1000 });
    checks.push('discounted expenses: every management surface pairs the nominal figure with the actual one; voided rows are traces outside the totals, and nominal totals/ribbons stay unchanged');

    // Deficit transitions (management only): deficit flipping to surplus, smaller deficit, exact zero,
    // and fallback mode. Nominal ribbon proportions stay strictly nominal; suffixes never clip.
    const deficitFlip = {
      period: '2026-11', timezone: 'Asia/Shanghai', currency: 'CNY', page: 1, page_size: 20, total: 2,
      summary: { income: '100.00', expense: '144.00', net: '-44.00', actual_expense: '80.00', actual_net: '20.00' },
      annual_summary: { year: 2026, income: '100.00', expense: '144.00', net: '-44.00', count: 2, actual_expense: '80.00', actual_net: '20.00' },
      categories: {
        income: [{ category: 'recharge', amount: '100.00' }],
        expense: [{ category: 'subscription', amount: '144.00', actual_amount: '80.00' }],
      },
      items: [
        { date: '2026-11-05', direction: 'income', category: 'recharge', amount: '100.00', id: 1, revision: 1, source: 'manual' },
        { date: '2026-11-04', direction: 'expense', category: 'subscription', amount: '144.00', actual_amount: '80.00', discounted_original_amount: '80.00', id: 2, revision: 1, source: 'manual', subscription_platform: 'openai', subscription_platform_label: 'OpenAI' },
      ],
      sync: { state: 'never', last_complete_at: null, review_count: 0 },
    };
    await mount({ data: deficitFlip, admin: true, publicPage: false }); await settle();
    assert.deepEqual((await page.locator('.ov-annual .ov-stat-value').allTextContents()).map(noSpace), ['¥100.00', '¥144.00（¥80.00）', '¥44.00（折后结余¥20.00）'], 'annual deficit flipped to surplus');
    assert.equal(await page.locator('.ov-annual .ov-stat').nth(2).locator('.ov-actual').getAttribute('title'), '折后实际结余：¥20.00');
    assert.deepEqual((await page.locator('.ov-stats .ov-stat-value').allTextContents()).map(noSpace), ['¥100.00', '¥144.00（¥80.00）', '−¥44.00（折后结余+¥20.00）'], 'period net flipped to surplus');
    assert.equal(await page.locator('.ov-stats .ov-stat').nth(2).locator('.ov-actual').getAttribute('title'), '折后实际净现金流：+¥20.00');
    assert.equal(noSpace((await legend())[0].rows[1].amount), '¥44.00（折后结余¥20.00）', 'legend deficit row pairs flipped surplus');
    const flipSvg = await page.locator('.ov-svg').textContent();
    assert(noSpace(flipSvg).includes('¥44.00（折后结余¥20.00）'), `SVG deficit label pairs flipped surplus: ${flipSvg}`);
    const flipGapTip = await page.locator('.ov-hit[aria-label*="资金缺口"]').first().getAttribute('aria-label');
    assert(noSpace(flipGapTip).startsWith('¥44.00（折后结余¥20.00）'), `SVG deficit tooltip pairs flipped surplus: ${flipGapTip}`);
    shape = await geometry();
    assert.equal(shape.left.length, 2, 'nominal deficit ribbon stays on the left even when discounted balance flips positive');
    assert(!overlaps(shape.labels), 'deficit-flip labels do not overlap');
    // Narrow 320px and compressed one-line 660px stay inside bounds without squeezing nominal amounts.
    for (const vw of [320, 660]) {
      await page.setViewportSize({ width: vw, height: 800 });
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      const bounds = await page.evaluate(() => {
        const canvas = document.querySelector('.ov-svg').getBoundingClientRect();
        return [...document.querySelectorAll('.ov-paint text')].map(node => {
          const box = node.getBoundingClientRect();
          return { text: node.textContent, left: box.left - canvas.left, right: box.right - canvas.right };
        });
      });
      assert(bounds.every(item => item.left >= -0.5 && item.right <= 0.5), `${vw}px deficit-flip labels must not clip: ${JSON.stringify(bounds)}`);
    }
    await page.setViewportSize({ width: 1280, height: 1000 });

    // Deficit -> smaller deficit (e.g. ¥12,390.45 reduced to ¥8,000.00).
    const smallerDeficit = {
      ...structuredClone(deficitFlip),
      summary: { income: '10000.00', expense: '22390.45', net: '-12390.45', actual_expense: '18000.00', actual_net: '-8000.00' },
      annual_summary: { year: 2026, income: '10000.00', expense: '22390.45', net: '-12390.45', count: 2, actual_expense: '18000.00', actual_net: '-8000.00' },
      categories: {
        income: [{ category: 'recharge', amount: '10000.00' }],
        expense: [{ category: 'subscription', amount: '22390.45', actual_amount: '18000.00' }],
      },
    };
    await mount({ data: smallerDeficit, admin: true, publicPage: false }); await settle();
    assert.deepEqual((await page.locator('.ov-annual .ov-stat-value').allTextContents()).map(noSpace), ['¥10,000.00', '¥22,390.45（¥18,000.00）', '¥12,390.45（¥8,000.00）'], 'annual smaller deficit');
    assert.deepEqual((await page.locator('.ov-stats .ov-stat-value').allTextContents()).map(noSpace), ['¥10,000.00', '¥22,390.45（¥18,000.00）', '−¥12,390.45（−¥8,000.00）'], 'period smaller deficit');
    assert.equal(noSpace((await legend())[0].rows[1].amount), '¥12,390.45（¥8,000.00）', 'legend smaller deficit');
    assert(noSpace(await page.locator('.ov-svg').textContent()).includes('¥12,390.45（¥8,000.00）'), 'SVG smaller deficit');
    assert(noSpace(await page.locator('.ov-hit[aria-label*="资金缺口"]').first().getAttribute('aria-label')).startsWith('¥12,390.45（¥8,000.00）'), 'tooltip smaller deficit');

    // Deficit -> exact zero.
    const zeroDeficit = {
      ...structuredClone(deficitFlip),
      summary: { income: '100.00', expense: '144.00', net: '-44.00', actual_expense: '100.00', actual_net: '0.00' },
      annual_summary: { year: 2026, income: '100.00', expense: '144.00', net: '-44.00', count: 2, actual_expense: '100.00', actual_net: '0.00' },
      categories: {
        income: [{ category: 'recharge', amount: '100.00' }],
        expense: [{ category: 'subscription', amount: '144.00', actual_amount: '100.00' }],
      },
    };
    await mount({ data: zeroDeficit, admin: true, publicPage: false }); await settle();
    assert.equal(noSpace(await page.locator('.ov-annual .ov-stat-value').nth(2).textContent()), '¥44.00（折后持平）', 'annual deficit -> exact zero');
    assert.equal(noSpace(await page.locator('.ov-stats .ov-stat-value').nth(2).textContent()), '−¥44.00（折后持平¥0.00）', 'period net -> exact zero');
    assert.equal(noSpace((await legend())[0].rows[1].amount), '¥44.00（折后持平）', 'legend deficit -> exact zero');
    assert(noSpace(await page.locator('.ov-svg').textContent()).includes('¥44.00（折后持平）'), 'SVG deficit -> exact zero');
    assert(noSpace(await page.locator('.ov-hit[aria-label*="资金缺口"]').first().getAttribute('aria-label')).startsWith('¥44.00（折后持平）'), 'tooltip deficit -> exact zero');

    // Fallback mode also annotates discounted actual net for administrators only.
    const fallbackDeficit = {
      ...structuredClone(deficitFlip),
      categories: { income: [{ category: 'recharge', amount: '1OO.00' }], expense: [] },
    };
    await mount({ data: fallbackDeficit, admin: true, publicPage: false }); await settle();
    assert.equal(noSpace(await page.locator('.ov-fallback-net').textContent()), '已记账净现金流−¥44.00（折后结余+¥20.00）', 'fallback net carries discounted annotation for admin');
    await mount({ data: fallbackDeficit }); await settle();
    assert.equal(noSpace(await page.locator('.ov-fallback-net').textContent()), '已记账净现金流−¥44.00', 'fallback net hides actual annotation on public page');
    checks.push('deficit transitions (smaller deficit, exact zero, flip to surplus, fallback) pair exact actual figures for management only');

    // The same book's public projection: none of the actual figures anywhere, however the page is opened.
    await mount({ data: book.public }); await settle();
    state = await dom();
    assert.equal(await page.locator('.ov-actual, .ov-svg-actual').count(), 0, 'the public projection draws no actual annotation');
    assert(!state.text.includes('（¥'), 'the public page text has no parenthesized actual figure');
    assert(!(await page.locator('.ov-hit').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label')).join(' '))).includes('（¥'), 'nor do the diagram names');
    assert.deepEqual((await page.locator('.ov-stats .ov-stat-value').allTextContents()).map(noSpace), ['¥500.00', '¥319.00', '+¥181.00'], 'the public tiles keep the plain nominal figures');
    assert.equal(await page.locator('.ov-list-card tbody tr').count(), 5, 'the public ledger never lists the voided record');
    assert((await legend()).at(-1).rows.at(-1).amount === '¥181.00', 'the public surplus is the plain nominal difference');
    checks.push('the same book on the public page: plain nominal figures, no actual annotation, no voided record');

    // A zero discount is real data at the totals level as well: ¥0.00 must be annotated, not dropped as falsy.
    const zeroData = {
      period: '2026-11', timezone: 'Asia/Shanghai', currency: 'CNY', page: 1, page_size: 20, total: 1,
      summary: { income: '0.00', expense: '100.00', net: '-100.00', actual_expense: '0.00' },
      categories: { income: [], expense: [{ category: 'network', amount: '100.00', actual_amount: '0.00' }] },
      items: [{ date: '2026-11-03', direction: 'expense', category: 'network', amount: '100.00', id: 103, revision: 1, source: 'manual', actual_amount: '0.00', discounted_original_amount: '0.00' }],
      sync: { state: 'never', last_complete_at: null, review_count: 0 },
    };
    await mount({ data: zeroData, admin: true, publicPage: false }); await settle();
    assert(noSpace(await page.locator('.ov-stats .ov-stat-value').nth(1).textContent()).includes('（¥0.00）'), 'a fully discounted period annotates ¥0.00');
    assert(noSpace((await legend())[1].rows[0].amount).includes('（¥0.00）'), 'the legend annotates ¥0.00');
    checks.push('a zero actual expense renders （¥0.00） instead of vanishing');

    // Grouped 更多分类: the group states one actual sum only when every member carries its own.
    const custom = key => ({ category: key, amount: '10.00', actual_amount: '8.00' });
    const groupedData = {
      period: '2026-11', timezone: 'Asia/Shanghai', currency: 'CNY', page: 1, page_size: 20, total: 0,
      summary: { income: '0.00', expense: '601.00', net: '-601.00', actual_expense: '485.00' },
      category_labels: { custom_aa: '异地托管', custom_bb: '归档存储', custom_cc: '专线带宽', custom_dd: '备用机房', custom_ee: '证书代管' },
      categories: {
        income: [],
        expense: [{ category: 'subscription', amount: '300.00', actual_amount: '210.00' }, { category: 'servers', amount: '200.00', actual_amount: '170.00' },
          { category: 'fees', amount: '11.00', actual_amount: '10.00' }, custom('custom_aa'), custom('custom_bb'), custom('custom_cc'), custom('custom_dd'), custom('custom_ee'),
          { category: 'other_expense', amount: '20.00', actual_amount: '15.00' }],
      },
      items: [], sync: { state: 'never', last_complete_at: null, review_count: 0 },
    };
    await mount({ data: groupedData, admin: true, publicPage: false }); await settle();
    const groupedMore = page.locator('.ov-more');
    assert.equal(noSpace(await groupedMore.locator('summary .ov-num').textContent()), '¥40.00（¥31.00）', 'the grouped row sums its members: 10+10+20 discounted 8+8+15');
    await groupedMore.locator('summary').click();
    assert.deepEqual((await groupedMore.locator('dl dd').allTextContents()).map(noSpace), ['¥10.00（¥8.00）', '¥10.00（¥8.00）', '¥20.00（¥15.00）'], 'each member keeps its own pair inside the group');
    checks.push('grouped categories annotate the member sum and each member, never changing the nominal totals');

    // The public page never renders an actual figure, even when a response injects the fields.
    const injected = structuredClone(await page.evaluate(() => window.__rich));
    injected.summary.actual_expense = '1.00';
    injected.summary.actual_net = '90071992547409.03';
    if (injected.annual_summary) { injected.annual_summary.actual_expense = '1.00'; injected.annual_summary.actual_net = '90071992547409.03'; }
    for (const row of injected.categories.expense) row.actual_amount = '0.01';
    injected.items = injected.items.map((item, index) => ({ ...item, actual_amount: '0.01', discounted_original_amount: '0.02',
      ...(index === 0 ? { currency: 'USD', original_amount: '50.00', cny_per_usd: '7.2' } : {}) }));
    for (const config of [{ data: injected }, { data: injected, admin: true, consoleUrl: '/_helper/setup#operations' },
      { data: deficitFlip }, { data: deficitFlip, admin: true, consoleUrl: '/_helper/setup#operations' }]) {
      await mount(config); await settle();
      state = await dom();
      assert.equal(await page.locator('.ov-actual, .ov-svg-actual').count(), 0, 'no actual annotation is drawn');
      assert(!/（(?:¥|\+¥|−¥|折后)/.test(state.text) && !state.text.includes('US$50.00（'), 'the public text has no parenthesized actual figure');
      const hitLabels = await page.locator('.ov-hit').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label')).join(' '));
      assert(!/（(?:¥|\+¥|−¥|折后)/.test(hitLabels), 'the diagram tooltips and names have no actual figure either');
      assert(!state.text.includes('（¥0.01）'), 'injected penny amounts never surface');
    }
    checks.push('the embedded page ignores injected actual_expense, actual_net, actual_amount and discounted_original_amount for members and administrators alike');

    // Even a stale host supplying shortcuts cannot add writes or a management link to the embedded page.
    await mount({ data: 'portal', admin: true, actions: ['create', 'sync', 'review'], consoleUrl: '/_helper/setup#operations' }); await settle();
    state = await dom();
    assert.deepEqual(await page.locator('.ov-list-card .ov-table th').allTextContents(), PUBLIC_COLUMNS);
    checks.push('an administrator on the embedded page sees the public columns only');
    check('the embedded page has no bookkeeping controls or unresolved orders', await page.locator('.ov-actions a, .ov-actions button').count() === 0 && await page.locator('.ov-unresolved-card').count() === 0 && !state.text.includes('未自动入账'));
    await setDark(true);
    await page.screenshot({ path: path.join(directory, 'admin-balanced-desktop-dark.png'), fullPage: true });
    await setDark(false);

    // Failures and teardown.
    await mount({ data: 'fail-september' }); await settle();
    await page.getByLabel('月', { exact: true }).selectOption('09');
    await page.waitForFunction(() => { const alert = document.querySelector('[role="alert"]'); return alert && !alert.hidden; });
    check('a failed load clears the period and reports with role=alert', (await page.locator('[role="alert"]').textContent()).includes('收支数据读取失败') && await page.locator('.ov-svg').count() === 0 && await page.locator('.ov-list-card .ov-table').count() === 0);
    await page.getByLabel('月', { exact: true }).selectOption('10');
    await page.waitForFunction(() => document.querySelector('.ov-svg'));
    check('choosing another period recovers', (await page.locator('.ov-stats .ov-stat-value').allTextContents())[2] === '−¥200.00');
    total = await count();
    await page.evaluate(() => { window.controller.destroy(); return window.controller.refresh(); });
    await page.waitForTimeout(150);
    check('after destroy a refresh does nothing', await count() === total);
    await mount({ data: 'balanced' });
    await page.evaluate(() => window.controller.destroy());
    await require('./import-form.cjs')(browser, origin);
    await checkRefundForm(page, origin);
    checks.push('the real private editor requires per-refund evidence on create and edit; a rejected duplicate retains all inputs and two equal partial refunds remain distinct');
    checks.push(await checkFeaturePage(browser, origin, directory, check));
    assert.deepEqual(errors, [], `browser errors: ${errors.join(' | ')}`);
    checks.push('no console error or warning: the production CSP refused nothing');
    console.log(JSON.stringify({ passed: true, screenshots: directory, checks }, null, 2));
  } finally { await browser.close(); await new Promise(resolve => server.close(resolve)); }
})().catch(error => { console.error(error); process.exitCode = 1; });
