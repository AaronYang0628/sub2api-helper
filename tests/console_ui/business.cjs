/* Read-only console regression. Every request, including the HTML, is fulfilled locally. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const { chromium } = createRequire(path.join(root, 'ui/package.json'))(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');
const origin = 'https://console.example.invalid';
const api = '/_helper/api/admin';
const timezone = 'Asia/Shanghai';
const groups = [{ id: 7, name: '日常按量组' }, { id: 9, name: '备用按量组' }, { id: 11, name: '<img src=x>超长名称'.repeat(10) }];
const book = {
  period: '2027-01', timezone, total: 35, items: [{ amount: '1.00', note: '不展示流水备注' }],
  summary: { income: '1270.01', expense: '1350.02', net: '-80.01', actual_expense: '1070.00', actual_net: '200.01' },
  annual_summary: { income: '99999.00' }, sync: { state: 'never' },
};
const paid = {
  source: 'paid', base_monthly_cny: '250.00', overhead: { total_cny: '150.00', group_count: 3, share_cny: '50.00',
    categories: [{ name: '服务器', entries: 1, amount_cny: '150.00' }] },
  cost_breakdown: [{ name: '订阅 A', annual: true, entries: 1, paid_cny: '6000.00', monthly_cny: '500.00',
    allocations: [{ current: true, group_id: 7, group_name: groups[0].name, percent: '50', amount_cny: '250.00' },
      { current: false, group_id: 9, group_name: groups[1].name, percent: '50', amount_cny: '250.00' }] }],
  monthly_cny: '300.00', credits_per_cny: '10', standard_credits: '6000', actual_credits: '3600', actual_cny: '360.00',
  effective_multiplier: '0.6', break_even_multiplier: '0.5', suggested_multiplier: '0.5',
  status: 'profit', difference_cny: '60.00', coverage_percent: '120.00', reason: '',
};
const fixed = {
  source: 'fixed', monthly_cny: '300.00', credits_per_cny: '10', standard_credits: '5999.999999',
  actual_credits: '2999.90', actual_cny: '299.99', effective_multiplier: '0.499983',
  break_even_multiplier: '0.5', suggested_multiplier: '0.501', status: 'loss',
  difference_cny: '-0.01', coverage_percent: '99.9967', reason: '',
};
const incomplete = { reason: '上游统计不完整或日期不符，无法估算回本倍率' };

(async () => {
  const shots = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-business-'));
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium',
    headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 880 }, locale: 'zh-CN', timezoneId: 'America/Los_Angeles', serviceWorkers: 'block' });
    page.setDefaultTimeout(6000);
    // The browser is still in December. The Helper ledger is already in January.
    await page.clock.setFixedTime(new Date('2026-12-31T16:01:00Z'));
    // Use a local-only marker to exercise the normal collapsed connection summary.
    await page.addInitScript(() => sessionStorage.setItem('helper_setup_session', 'offline-fixture'));
    const errors = [], queries = [], periods = [];
    let ledger = book, unavailable = false, pending, expired = false, empty = false, signedOut = false;
    const estimates = { 7: paid, 9: fixed, 11: incomplete };
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url()), key = url.pathname;
      if (url.origin === origin && req.method() === 'GET') {
        if (key === '/_helper/setup' || /^\/_helper\/static\/[\w.-]+\.(js|css)$/.test(key)) {
          const file = key === '/_helper/setup' ? 'index.html' : path.basename(key);
          return route.fulfill({ path: path.join(root, 'helper/static', file) });
        }
        if (key === `${api}/connection`) return route.fulfill({ json: { configured: true, upstream_url: origin } });
        if (key === `${api}/status`) return route.fulfill({ json: { timezone, upstream_url: origin } });
        if (key === `${api}/group-costs`) return route.fulfill({ json: { groups: [], items: [], subscriptions: [], allocations: [], start_date: '2026-12-03', end_date: '2027-01-01' } });
        if (key === `${api}/operations/cost-items`) return route.fulfill({ json: { items: [] } });
        if (key === `${api}/price-comparison` || key === `${api}/pricing-settings`) return route.fulfill({ json: {} });
        if (key === `${api}/operations`) {
          periods.push(Object.fromEntries(url.searchParams));
          return route.fulfill({ json: ledger });
        }
        if (key === `${api}/analytics/models`) {
          const id = url.searchParams.get('group_id');
          queries.push({ id, locale: req.headers()['x-locale'] });
          if (signedOut) return route.fulfill({ status: 401, json: { detail: '管理员会话已过期' } });
          if (id === '9' && expired) return route.fulfill({ status: 403, json: { detail: '该分组不可用于价格统计' } });
          if (unavailable) return route.fulfill({ status: 503, json: { detail: '未公开的错误详情' } });
          const group_id = empty ? null : Number(id || 7);
          const json = { groups: empty ? [] : expired ? [groups[0]] : groups, group_id, start_date: '2026-12-03', end_date: '2027-01-01',
            models: [{ model: '只在比价页展示' }], group_estimate: estimates[group_id], comparison: { official: { reference_cny: '98765.43' } } };
          if (pending?.id === id) {
            pending.release = () => route.fulfill({ json });
            pending.seen();
            return;
          }
          return route.fulfill({ json });
        }
      }
      errors.push(`${req.method()} ${key}`);
      return route.abort();
    });
    const cash = page.locator('#business-cash'), group = page.locator('#business-group');
    const picker = group.getByRole('combobox', { name: '回本估算分组' });
    const open = () => page.goto(`${origin}/_helper/setup?lang=en#business`);
    const ids = () => queries.map(row => row.id);
    async function fits() {
      const overflow = await page.evaluate(() => [document.documentElement, ...document.querySelectorAll('.business-panel, .business-tiles, .business-tiles > div, .business-panel dd')]
        .filter(node => node.scrollWidth > node.clientWidth + 1).map(node => node.tagName + '.' + node.className));
      assert.deepEqual(overflow, []);
    }
    await open();
    await group.getByText('建议设置 0.5×').waitFor();
    await cash.getByText('折后净现金流 +¥200.01').waitFor();
    assert.deepEqual(queries, [{ id: null, locale: 'en' }]);
    assert.deepEqual(periods, [{ period: '2027-01', page: '1', page_size: '20' }]);
    const totals = await cash.innerText();
    for (const text of ['2027-01-01 至 2027-01-31', '¥1,270.01', '¥1,350.02', '−¥80.01', '折后实付 ¥1,070.00', '订单尚未同步', '不代表利润']) assert(totals.includes(text), text);
    assert.doesNotMatch(totals, /99999|99,999|流水备注/);
    const overview = await group.innerText();
    for (const text of ['2026-12-03 至 2027-01-01', '3600 额度 ÷ 10 额度/元', '原价 ¥6000.00 ÷ 12 × 50%', '¥250.00 + ¥50.00', '¥150.00 ÷ 3 个公开按量组',
      '¥360.00 ÷ ¥300.00 × 100%', '120.00%', '¥360.00 − ¥300.00', '+¥60.00']) assert(overview.includes(text), text);
    assert.doesNotMatch(overview, /98765|只在比价页展示|在盈利啦|在亏钱啦/);
    assert.equal(await group.locator('table, img, math, button').count(), 0);
    assert.equal(await cash.getByRole('link').getAttribute('href'), '#operations');
    assert.equal(await group.getByRole('link', { name: '成本与定价' }).getAttribute('href'), '#costs');
    assert.equal(await picker.inputValue(), '7');
    await fits();
    await page.screenshot({ path: path.join(shots, 'business.png'), fullPage: true });
    const accent = () => group.locator('.business-icon').evaluate(node => getComputedStyle(node).color);
    const original = await accent();
    await page.evaluate(() => { document.documentElement.dataset.accent = 'indigo'; });
    assert.notEqual(await accent(), original);
    await page.evaluate(() => document.documentElement.classList.add('dark'));
    await page.screenshot({ path: path.join(shots, 'business-dark.png'), fullPage: true, animations: 'disabled' });
    for (const width of [390, 320]) {
      await page.setViewportSize({ width, height: 880 });
      await fits();
      await page.screenshot({ path: path.join(shots, `business-${width}.png`), fullPage: true });
    }
    assert.deepEqual(ids(), [null], 'no scans on theme changes or resize');
    // Keep one group response pending until a newer selection has completed.
    const delayed = new Promise(seen => { pending = { id: '9', seen }; });
    await picker.selectOption('9');
    await delayed;
    assert.doesNotMatch(await group.innerText(), /120\.00%/);
    await picker.selectOption('11');
    await group.getByText(incomplete.reason).waitFor();
    await fits();
    const late = page.waitForResponse(response => response.url().endsWith('group_id=9'));
    await pending.release();
    await (await late).finished();
    pending = null;
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await picker.inputValue(), '11');
    assert.doesNotMatch(await group.innerText(), /0\.501×|99\.9967%/);
    await picker.selectOption('9');
    await group.getByText('建议设置 0.501×').waitFor();
    assert.match(await group.innerText(), /99\.9967%/);
    assert.match(await group.innerText(), /−¥0\.01/);
    assert.match(await group.innerText(), /固定月费/);
    assert.match(await group.innerText(), /无分摊/);
    assert.deepEqual(ids(), [null, '9', '11', '9']);
    assert.equal(periods.length, 1, 'group changes never reload cash');
    await group.getByRole('link', { name: '查看完整计算' }).click();
    await page.locator('.gc-sum-detail summary').click();
    assert.match(await page.locator('.gc-sum-detail').innerText(), /300\.00 × 10 ÷ 5999\.999999 按 0\.001 向上取整，得到 0\.501×/);
    assert.deepEqual(ids().slice(4), [], 'jumping to the already visible report issues no duplicate read');
    await page.locator('#navigation a[href="#business"]').click();
    await picker.selectOption('7'); await group.getByText('建议设置 0.5×').waitFor();
    expired = true;
    await picker.selectOption('9'); await page.waitForFunction(() => document.querySelector('.business-picker')?.options.length === 1);
    await group.getByText('建议设置 0.5×').waitFor();
    assert.deepEqual(ids().slice(4), ['7', '9', null], 'an ineligible selection falls back once to the server default');
    assert.equal(await picker.inputValue(), '7');
    expired = false;
    estimates[7] = { ...paid, credits_per_cny: null, actual_cny: null, reason: '未设置每元额度换算基准' };
    ledger = { ...book, summary: { ...book.summary, net: '-80.02' } };
    await page.reload();
    await group.getByText('未设置每元额度换算基准').waitFor();
    await cash.getByText(/汇总不完整/).waitFor();
    assert.doesNotMatch(await group.innerText(), /建议设置|120\.00%|\+¥60\.00/);
    assert.equal(await cash.locator('dd').count(), 0);
    ledger = { ...book, summary: { income: '0.00', expense: '0.01', net: '-0.01', actual_expense: '0.00', actual_net: '0.00' } };
    unavailable = true;
    await page.reload();
    await group.getByText(/暂时无法读取/).waitFor();
    await cash.getByText('折后净现金流 ¥0.00').waitFor();
    assert.doesNotMatch(await group.innerText(), /未公开的错误详情/);
    unavailable = false;
    empty = true;
    await page.reload();
    await group.getByText(/暂无可用于价格统计的公开按量分组/).waitFor();
    assert.equal(await picker.count(), 0);
    // The group can have a known overhead share but no base cost. It is not a
    // zero-cost group and overhead alone cannot support a recommendation.
    empty = false;
    estimates[7] = { ...paid, source: null, base_monthly_cny: null, monthly_cny: null, reason: '未配置该分组的月费' };
    await page.reload();
    await group.getByText('未配置该分组的月费').waitFor();
    assert.doesNotMatch(await group.innerText(), /建议设置|120\.00%|\+¥60\.00|仅含基础月费/);
    await cash.getByText('折后净现金流 ¥0.00').waitFor();
    signedOut = true;
    await picker.selectOption('9');
    await page.locator('.connection-card #connection-key').waitFor();
    assert.equal(await page.locator('#connection-summary').isVisible(), false);
    assert.equal(await page.locator('.business-panel').count(), 0, 'expired sessions remove both cards');
    assert.deepEqual(errors, []);
    console.log(`Business overview passed. Screenshots: ${shots}`);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
