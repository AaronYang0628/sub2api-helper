// After node site/build.mjs: the real production scripts must work below a Pages repository prefix.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');
const root = path.resolve(__dirname, '../../_site');
const base = 'https://example.invalid/sub2api-helper/';

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH });
  try {
    const context = await browser.newContext({ viewport: { width: 1360, height: 960 } });
    context.setDefaultTimeout(8000);
    const errors = [], requested = new Set();
    context.on('page', page => page.on('pageerror', error => errors.push(error.message)));
    await context.route('**/*', async route => {
      const url = new URL(route.request().url());
      const file = path.resolve(root, url.pathname.slice(new URL(base).pathname.length) + (url.pathname.endsWith('/') ? 'index.html' : ''));
      if (url.href.startsWith(base) && file.startsWith(root + path.sep)) {
        try { await route.fulfill({ path: file }); requested.add(url.pathname); return; } catch (_) { /* report below */ }
      }
      errors.push('Unexpected external request or missing asset: ' + url.pathname);
      await route.abort();
    });
    // Chrome may initialize the same navigator again for a new tab or iframe.
    await context.addInitScript(() => {
      Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
        writeText: async text => { window.copied = text; },
      } });
    });
    const page = await context.newPage();
    await page.goto(base + 'custom/guide/');
    const reader = page.frameLocator('iframe');
    await reader.getByRole('tab', { name: /创建 API 密钥/ }).waitFor();
    for (const chapter of ['创建 API 密钥', '充值与兑换', '查看站点状态', '请求报错', '查找可用模型']) {
      await reader.getByRole('tab', { name: new RegExp(chapter) }).click();
      const images = await reader.locator('.onb-panel:visible img').all();
      assert(images.length, `No illustration in ${chapter}`);
      for (const image of images) {
        await image.scrollIntoViewIfNeeded();
        await image.evaluate(el => el.decode());
        assert((await image.getAttribute('src')).startsWith(base + 'assets/guides/'));
      }
    }
    assert.equal([...requested].filter(file => file.endsWith('.webp')).length, 7);
    const [catalogPage] = await Promise.all([context.waitForEvent('page'), reader.getByRole('link', { name: '可用模型' }).click()]);
    const catalog = catalogPage.frameLocator('iframe');
    const search = catalog.getByRole('searchbox');
    await search.fill('团队');
    const team = catalog.locator('.fv-cat-group').filter({ hasText: '团队分组' });
    const spark = team.locator('tr').filter({ hasText: 'gpt-5.2' }).locator('canvas');
    await spark.scrollIntoViewIfNeeded();
    await spark.evaluate(canvas => new Promise((resolve, reject) => {
      const until = performance.now() + 5000;
      function check() {
        if (window.Chart?.getChart(canvas)) return resolve();
        if (performance.now() >= until) return reject(new Error('No catalog trend'));
        requestAnimationFrame(check);
      }
      check();
    }));
    assert.deepEqual(await spark.evaluate(canvas => {
      const chart = Chart.getChart(canvas);
      return [chart.config.type, chart.height, parseFloat(getComputedStyle(canvas.parentElement).fontSize), chart.data.datasets[0].data[9], canvas.closest('td').textContent];
    }), ['bar', 13, 13, 1.24, '']);
    const bubble = catalog.getByRole('tooltip');
    await spark.hover({ position: await spark.evaluate(canvas => ({ x: Chart.getChart(canvas).scales.x.getPixelForValue(9), y: 6 })) });
    await bubble.waitFor();
    assert.match(await bubble.textContent(), /09:00.*首字延迟.*中位数: 1.24s.*P95: 2.108s/);
    await catalogPage.keyboard.press('Escape');
    await bubble.waitFor({ state: 'hidden' });
    assert.equal(await team.locator('.fv-cat-latency :is(details,summary,table)').count(), 0);
    assert.equal(await team.locator('tr').filter({ hasText: 'gpt-5-mini' }).locator('canvas').count(), 0);
    assert(requested.has('/sub2api-helper/assets/chart.umd.js'));
    await team.getByRole('button', { name: '复制 gpt-5.2', exact: true }).click();
    assert.equal(await search.evaluate(() => window.copied), 'gpt-5.2');
    for (const width of [390, 320]) {
      await catalogPage.setViewportSize({ width, height: 844 });
      assert(await catalogPage.locator('iframe').evaluate(frame => frame.clientHeight >= 0.65 * innerHeight),
        'mobile demo must fill the embed card, not clip the catalog to a 150px viewport');
      await spark.waitFor();
      assert(await spark.evaluate(canvas => canvas.getBoundingClientRect().bottom <= innerHeight));
    }
    await catalogPage.setViewportSize({ width: 1360, height: 960 });
    await catalogPage.locator('a[data-route="keys"]').click();
    await catalogPage.locator('tr[data-row-id="3"]').getByText('使用密钥', { exact: true }).click();
    await catalogPage.locator('[data-helper-guide-tab]').click();
    const guide = catalogPage.locator('[data-helper-guide-content]');
    await guide.locator('[data-helper-guide-key-hint="filled"]').waitFor();
    const image = guide.locator('img').first();
    await image.scrollIntoViewIfNeeded();
    await image.evaluate(el => el.decode());
    assert.equal(await image.getAttribute('src'), base + 'assets/guides/codex.webp');
    await image.click();
    await catalogPage.getByRole('dialog', { name: '查看大图' }).waitFor();
    await catalogPage.keyboard.press('Escape');
    await catalogPage.getByRole('dialog', { name: '查看大图' }).waitFor({ state: 'hidden' });
    assert(await guide.isVisible(), 'enlarging an image must not detach the guide from the official dialog');
    await guide.locator('.helper-guide-copy').first().click();
    assert.match(await catalogPage.evaluate(() => window.copied), /sk-demo_0003-/);
    assert.match(await guide.innerText(), /gpt-5\.2/);
    const official = catalogPage.locator('nav[aria-label="Client"] button').first();
    await official.click();
    assert.equal(await guide.textContent(), '', 'switching back removes even hidden plaintext');
    await catalogPage.locator('[data-helper-guide-tab]').click();
    await guide.locator('[data-helper-guide-key-hint="filled"]').waitFor();
    await catalogPage.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true })));
    assert.equal(await guide.count(), 0, 'the back-forward cache must not retain an open, filled guide');
    await catalogPage.keyboard.press('Escape');
    assert(!(await catalogPage.locator('body').innerText()).includes('sk-demo_0003-'));

    await page.goto(base + 'admin/accounts/');
    const oauthMark = page.locator('tr[data-row-id="3"] .helper-native-plan-fingerprint');
    await oauthMark.waitFor();
    assert(await oauthMark.evaluate(node => node.previousElementSibling.matches('span.font-medium')));
    const heartbeat = page.locator('tr[data-row-id="3"] .helper-native-plan-heartbeat');
    await heartbeat.waitFor();
    assert(await heartbeat.evaluate(node => node.previousElementSibling.matches('.helper-native-plan-fingerprint')));
    await heartbeat.hover();
    await page.getByRole('tooltip').getByText('原站定时测试已启用').waitFor();
    await page.getByRole('tooltip').getByText(/已启用 1 个计划.*claude-sonnet-5\.6/).waitFor();
    assert.equal(await page.locator('tr[data-row-id="2"] .helper-native-plan-heartbeat').count(), 1);
    await oauthMark.click();
    const fingerprint = page.locator('.helper-native-fingerprint');
    await fingerprint.getByText(/连续异常 1\/3，尚未隔离。下次复测/).waitFor();
    assert.equal(await fingerprint.getByLabel('隔离策略').inputValue(), 'optimistic');
    assert.equal(await fingerprint.getByLabel('置信度阈值').inputValue(), '90');
    await page.getByRole('button', { name: '检查测试资源' }).click();
    await page.getByText(/示例测试组和专用 Key 绑定正常/).waitFor();
    await fingerprint.getByLabel('置信度阈值').fill('82');
    await fingerprint.getByRole('button', { name: '立即验证' }).click();
    await fingerprint.getByText(/静态演示不创建测试资源，也不会调用模型/).waitFor();
    await fingerprint.locator('summary').click();
    assert.match(await fingerprint.locator('summary').innerText(), /连续异常 1\/3.*待复测/);
    await page.keyboard.press('Escape');
    await page.locator('tr[data-row-id="1"] .helper-native-plan-fingerprint').click();
    await page.getByRole('button', { name: '立即验证' }).click();
    await page.getByText(/95% 自动停调阈值.*本次未发起指纹检测/).waitFor();
    await page.goto(base + 'custom/pricing/');
    const pricing = page.frameLocator('iframe');
    const estimate = pricing.locator('.helper-gc-summary');
    await estimate.getByText('这个分组设置什么倍率才能回本？', { exact: true }).waitFor();
    await estimate.getByText('建议设置 0.419×', { exact: true }).waitFor();
    await estimate.locator('.gc-status-label').filter({ hasText: '在盈利啦' }).waitFor();
    const figures = estimate.locator('.gc-sum-grid');
    for (const value of ['近 30 天平均收费倍率', '0.571981×', '本组总月费', '¥330.00', '折算差额', '+¥120.85', '月费覆盖率', '136.62%']) {
      await figures.getByText(value, { exact: true }).waitFor();
    }
    assert.match(await estimate.innerText(), /7,882\.25 额度/);
    const comparison = pricing.locator('.fv-compare');
    await comparison.getByText('站内扣费 3,758.5 额度').waitFor();
    assert.match(await comparison.locator('.fv-cmp-scope').innerText(), /全站用户的余额扣费/);
    await comparison.getByText('站内扣费 600 额度').waitFor();
    await comparison.getByText('共扣 150 额度，折合 ¥15.00').waitFor();
    assert.match(await estimate.locator('.gc-deduction').innerText(), /4,508\.5 额度 ÷ 10 额度\/元 ≈ ¥450\.85\s*> 本组总月费 ¥330\.00/);
    assert.equal(await estimate.locator('.gc-meter,.gc-scale').count(), 0, 'no configurable range gauge');
    const detail = estimate.locator('.gc-sum-detail'), breakdown = estimate.locator('.gc-cost-breakdown');
    const compact = async locator => (await locator.innerText()).replace(/[\s,]/g, '');
    await detail.locator('summary').click();
    await breakdown.waitFor();
    const annual = breakdown.locator('.gc-cost-platform').filter({ hasText: /^OpenAI/ });
    const monthly = breakdown.locator('.gc-cost-platform').filter({ hasText: /^Gemini/ });
    assert.match(await compact(annual), /¥4800\.00÷12≈¥400\.00/);
    assert.match(await compact(monthly), /2笔.*¥80\.00/);
    assert.match(await compact(annual.locator('.gc-cost-current')), /团队分组.*¥400\.00×60%≈¥240\.00/);
    assert.match(await compact(monthly.locator('.gc-cost-current')), /团队分组.*¥80\.00×75%≈¥60\.00/);
    assert.match(await compact(breakdown.locator('.gc-cost-total')), /¥240\.00\+¥60\.00≈¥300\.00/);
    const expenses = await compact(estimate.locator('.gc-overhead'));
    assert.match(expenses, /¥60\.00÷2≈¥30\.00/);
    assert.match(expenses, /¥300\.00\+¥30\.00≈¥330\.00/);
    const calculation = await compact(detail);
    assert.match(calculation, /\(4800\.00÷12×60%\+80\.00×75%\+60\.00÷2\)×10÷7882\.25.*0\.419×/);
    assert.match(calculation, /0\.418662×/, 'the derivation preserves the theoretical rate');
    assert.match(calculation, /¥450\.85−¥330\.00≈\+¥120\.85/);
    assert.match(calculation, /¥450\.85÷¥330\.00×100%≈136\.62%/);
    await pricing.getByRole('combobox', { name: '按量分组' }).selectOption('5');
    await estimate.getByText('建议设置 0.406×', { exact: true }).waitFor();
    for (const value of ['0.5×', '¥210.00', '+¥49.00', '123.33%']) await figures.getByText(value, { exact: true }).waitFor();
    assert.doesNotMatch(await estimate.textContent(), /0\.419×|136\.62%/);
    assert.doesNotMatch(await comparison.innerText(), /未计入比价|共扣 150 额度/);
    assert.match(await estimate.locator('.gc-deduction').innerText(), /2,590 额度 ÷ 10 额度\/元 ≈ ¥259\.00/);
    await detail.locator('summary').click();
    assert.match(await compact(annual.locator('.gc-cost-current')), /Gemini按量分组.*¥400\.00×40%≈¥160\.00/);
    assert.match(await compact(monthly.locator('.gc-cost-current')), /Gemini按量分组.*¥80\.00×25%≈¥20\.00/);
    assert.match(await compact(breakdown.locator('.gc-cost-total')), /¥160\.00\+¥20\.00≈¥180\.00/);
    assert.match(await compact(detail), /¥259\.00÷¥210\.00×100%≈123\.33%/);
    await pricing.getByRole('combobox', { name: '时间段' }).selectOption('7');
    await comparison.waitFor();
    assert.equal(await estimate.count(), 0);
    assert.doesNotMatch(await pricing.locator('#feature-main').textContent(), /123\.33%|136\.62%|4800\.00|运维费合计/);
    await page.goto(base + 'custom/benchmark/');
    const galleryFrame = page.frameLocator('iframe');
    const gallery = galleryFrame.locator('.helper-gallery');
    const firstWork = gallery.locator('.helper-gallery-work').first();
    await firstWork.waitFor();
    assert.doesNotMatch(await gallery.innerText(), /独立创作|independent-fixture/);
    await firstWork.locator('.helper-gallery-thumb-primary').scrollIntoViewIfNeeded();
    await firstWork.locator('.helper-gallery-thumb-primary iframe').waitFor();
    const galleryCalls = () => gallery.evaluate(() => window.__DEMO_REQUESTS__.filter(call => call.path.includes('/gallery/')));
    let galleryReads = await galleryCalls();
    assert.equal(galleryReads.filter(call => call.path.endsWith('/gallery/feed?view=summary')).length, 1);
    assert(galleryReads.some(call => call.method === 'POST' && call.path.endsWith('/gallery/previews')));
    assert(!galleryReads.some(call => call.path.includes('/works/')), 'the offline preview still avoids fetching work details');
    await firstWork.getByRole('button', { name: /^查看作品：/ }).click();
    await galleryFrame.getByText('生成提示词', { exact: true }).waitFor();
    galleryReads = await galleryCalls();
    assert.equal(galleryReads.filter(call => call.path.includes('/works/')).length, 1);
    await galleryFrame.getByRole('button', { name: '关闭', exact: true }).click();

    await page.goto(base + 'admin/users/');
    const user = id => page.locator(`tr[data-row-id="${id}"]`);
    const green = id => page.locator(`tr[data-row-id="${id}"][data-helper-tone="green"]`);
    await green(102).waitFor();
    for (const [id, amount] of [[102, '$2.35'], [103, '$0.40']]) {
      const title = await green(id).locator('[data-helper-native-action="users"]').getAttribute('title');
      assert(title.includes(`今日总消耗（含订阅） ${amount}`));
    }
    await user(102).getByText('更多', { exact: true }).click();
    const clear = page.getByRole('button', { name: '清除余额标记', exact: true });
    await clear.waitFor();
    assert.equal(await page.locator('[data-helper-native-menu="clear-marks"]').count(), 0);
    await page.getByRole('button', { name: '充值', exact: true }).click();
    await page.getByLabel('充值金额', { exact: true }).fill('2');
    await page.getByRole('button', { name: '确认', exact: true }).click();
    await green(102).waitFor({ state: 'detached' });
    await green(103).getByText('更多', { exact: true }).click();
    await clear.click();
    await page.locator('tr[data-row-id="103"][data-helper-tone="yellow"]').waitFor();
    assert.deepEqual(errors, []);
    console.log('Pages: five chapters, seven local images, model and key copy, recharge and independent balance dismissal passed.');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
