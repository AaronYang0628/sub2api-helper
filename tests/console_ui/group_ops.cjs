/* Offline #groups regression: serve the real console and allow only the next expected write. */
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const { chromium } = createRequire(path.join(root, 'ui/package.json'))(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');
const origin = 'https://console.example.invalid';
const admin = '/_helper/api/admin';
const api = `${admin}/group-ops`;
const now = '2026-12-23T00:00:00.000Z';
const timezone = 'Asia/Shanghai';
const groups = [11, 12, 13, 21].map(id => ({
  id, name: `测试组 ${id}`, platform: id === 21 ? 'gemini' : 'openai', status: 'active',
  subscription_type: id === 12 ? 'subscription' : 'standard', rate_multiplier: '1.35', is_exclusive: id === 13, model_count: 2,
}));

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium',
    headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ locale: 'zh-CN', timezoneId: timezone, serviceWorkers: 'block' });
    page.setDefaultTimeout(8000);
    await page.clock.install({ time: new Date(now) });
    await page.addInitScript(() => sessionStorage.setItem('helper_setup_session', 'fixture-only'));
    const errors = [], dialogs = [];
    let pending, campaigns = [], expired = false;
    page.on('pageerror', error => errors.push(error.message));
    page.on('dialog', dialog => { dialogs.push(dialog.type()); return dialog.accept(); });
    await page.route('**/*', async route => {
      const request = route.request(), url = new URL(request.url()), key = url.pathname;
      if (url.origin === origin && request.method() === 'GET') {
        if (key === '/_helper/setup' || /^\/_helper\/static\/[\w.-]+\.(js|css)$/.test(key)) {
          const file = key === '/_helper/setup' ? 'index.html' : path.basename(key);
          return route.fulfill({ path: path.join(root, 'helper/static', file) });
        }
        if (key === `${admin}/connection`) return route.fulfill({ json: { configured: true, upstream_url: origin } });
        if (key === `${admin}/status`) return route.fulfill({ json: { timezone, upstream_url: origin, engine: { running: true } } });
        if (key === api) return route.fulfill({ json: { native_ui: true, groups, timezone, now, campaigns } });
        if (key === `${api}/campaigns`) return route.fulfill(expired ? { status: 401, json: { detail: '登录过期' } } : { json: { campaigns } });
      }
      if (url.origin === origin && request.method() === 'POST' && key === pending?.key) {
        const { json } = pending;
        pending = null;
        if (json.campaign) {
          campaigns = [json.campaign, ...campaigns.filter(row => row.id !== json.campaign.id)];
          groups[1].rate_multiplier = json.campaign.status === 'running' ? '1.25' : '1.35';
        }
        return route.fulfill({ json });
      }
      errors.push(`Unexpected ${request.method()} ${url.pathname}`);
      return route.abort();
    });

    const ops = page.locator('#main .group-ops');
    const field = name => ops.locator(`[name="${name}"]`);
    const button = (name, scope = ops) => scope.getByRole('button', { name, exact: true });
    const target = id => ops.locator(`input[name=group_ids][value="${id}"]`);
    const selected = () => ops.locator('input[name=group_ids]:checked').evaluateAll(nodes => nodes.map(n => Number(n.value)).sort((a, b) => a - b));
    async function post(action, endpoint, expected, json) {
      const key = api + endpoint;
      pending = { key, json };
      const [response] = await Promise.all([page.waitForResponse(origin + key), action.click()]);
      assert.equal(response.status(), 200);
      const request = response.request(), body = request.postDataJSON();
      assert.equal(request.headers().authorization, 'Bearer fixture-only');
      if (expected.start_at) {
        assert.match(body.start_at, /(?:Z|[+-]\d\d:\d\d)$/);
        body.start_at = new Date(body.start_at).toISOString();
      }
      assert.deepEqual(body, expected, endpoint);
    }
    async function unavailable(name) {
      const control = button(name);
      assert(!await control.isVisible() || await control.isDisabled(), `${name} must not be actionable`);
    }
    await page.goto(`${origin}/_helper/setup#groups`);
    await page.locator('#navigation a[href="#groups"][aria-current=page]').waitFor();
    await button('预览活动').waitFor();
    assert.equal(await field('reduction').inputValue(), '0.1');
    assert.equal(await field('duration_minutes').inputValue(), '60');
    assert.equal(await field('start_mode').inputValue(), 'now');
    assert.equal(await field('banner_text').getAttribute('maxlength'), '100');
    await field('platform').selectOption('openai');
    await button('全选').click();
    assert.deepEqual(await selected(), [11, 12, 13]);
    await button('清空').click();
    assert.deepEqual(await selected(), []);
    await button('全选订阅').click();
    assert.deepEqual(await selected(), [12]);
    await button('清空').click();
    await button('全选按量').click();
    assert.deepEqual(await selected(), [11, 13]);
    await button('清空').click();

    for (const scheduled of [false, true]) {
      const name = scheduled ? '晚间特惠' : '午间特惠', banner_text = `${name} · 体验组 & 常用组`;
      const id = (scheduled ? 'b' : 'a').repeat(32), start_at = scheduled ? '2026-12-23T12:30:00.000Z' : now;
      const draft = { platform: 'openai', group_ids: [12], name, banner_text, reduction: '0.1',
        duration_minutes: 60, start_at: scheduled ? start_at : null };
      const group = { id: 12, name: groups[1].name, original: '1.35', discounted: '1.25', status: 'pending', message: '' };
      const preview = { id, name, banner_text, platform: 'openai', start_at, end_at: new Date(Date.parse(start_at) + 3600000).toISOString(),
        reduction: '0.1', status: 'scheduled', groups: [group] };
      const token = `preview-${id}`;
      await field('platform').selectOption('openai');
      await target(12).check();
      await field('name').fill(name);
      await field('banner_text').fill(banner_text);
      if (scheduled) {
        await field('start_mode').selectOption('scheduled');
        await field('start_at').fill('2026-12-23T20:30');
      }
      await post(button('预览活动'), '/campaigns/preview', draft, { token, preview });
      await ops.getByText(/1\.25/).first().waitFor();
      const banner = ops.locator('.go-banner-preview');
      assert.equal(await banner.locator('span').innerText(), banner_text);
      assert.equal(await banner.locator('time').innerText(), '剩余 01:00:00');
      assert.equal(await banner.locator('a,button').count(), 0);
      if (scheduled) {
        await page.setViewportSize({ width: 360, height: 760 });
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        await page.setViewportSize({ width: 1280, height: 800 });
      }
      const campaign = scheduled ? preview : { ...preview, status: 'running', groups: [{ ...group, status: 'active' }] };
      await post(button('确认创建'), '/campaigns/confirm', { token }, { campaign });
      const row = ops.locator(`[data-campaign-id="${id}"]`);
      const stop = button(scheduled ? '取消预约' : '提前结束', row);
      await stop.waitFor();
      assert((await row.innerText()).includes(name));
      await ops.locator('.go-choices').getByText(scheduled ? '1.35×' : '1.25×', { exact: true }).first().waitFor();
      const before = dialogs.length;
      await post(stop, `/campaigns/${id}/stop`, {}, { campaign: { ...campaign, status: scheduled ? 'cancelled' : 'ended',
        groups: [{ ...group, status: scheduled ? 'cancelled' : 'restored' }] } });
      assert.deepEqual(dialogs.slice(before), ['confirm']);
      await stop.waitFor({ state: 'hidden' });
      await ops.locator('[data-go-id="12"]').filter({ hasText: '1.35×' }).waitFor();
    }

    await button('分组同步').click();
    await field('platform').selectOption('openai');
    assert.equal(await field('source_id').inputValue(), '');
    assert.deepEqual(await selected(), []);
    const source = { id: 11, name: groups[0].name };
    const targetInfo = { id: 12, name: groups[1].name, added: ['model-new'], updated: ['model-revised'], removed: [],
      changes: [{ model: 'model-revised', before: '输入 1', after: '输入 2' }], description_change: null, status: 'ready', message: '' };
    const merge = { platform: 'openai', source_id: 11, group_ids: [12], mode: 'merge', include_description: false };
    // Switching to a different eligible source must also drop the still-eligible target and old preview.
    for (const change of ['source', 'platform', 'feature']) {
      await field('platform').selectOption('openai');
      await field('source_id').selectOption('11');
      await field('mode').selectOption('merge');
      await field('include_description').uncheck();
      await target(12).check();
      await post(button('预览同步'), '/sync/preview', merge, { token: `old-${change}`, source, targets: [targetInfo] });
      await ops.getByText('model-new').first().waitFor();
      if (change === 'source') await field('source_id').selectOption('13');
      if (change === 'platform') await field('platform').selectOption('gemini');
      if (change === 'feature') {
        await button('营销活动').click();
        await button('预览活动').waitFor();
        assert.deepEqual(await selected(), []);
        await button('分组同步').click();
      }
      await field('source_id').waitFor();
      assert.deepEqual(await selected(), [], change);
      assert.equal(await ops.getByText('model-new').first().isVisible(), false, change);
      await unavailable('确认同步');
    }
    await field('platform').selectOption('openai');
    await field('source_id').selectOption('11');
    await button('全选').click();
    assert.deepEqual(await selected(), [12, 13], 'the source cannot be a sync target');
    await target(13).uncheck();
    await field('mode').selectOption('mirror');
    await field('include_description').check();
    const mirror = { ...targetInfo, removed: ['model-old'], description_change: { before: '旧说明', after: '新说明' } };
    await post(button('预览同步'), '/sync/preview', { ...merge, mode: 'mirror', include_description: true },
      { token: 'mirror-token', source, targets: [mirror] });
    await field('confirm_removals').waitFor();
    assert.equal(await field('confirm_removals').isChecked(), false);
    assert((await ops.innerText()).includes('model-old'));
    await unavailable('确认同步');
    await field('confirm_removals').check();
    const result = { id: 12, name: groups[1].name, status: 'updated', message: '已完成测试组变更' };
    await post(button('确认同步'), '/sync/confirm', { token: 'mirror-token', confirm_removals: true }, { results: [result] });
    await ops.getByText(result.message).first().waitFor();
    expired = true;
    await page.clock.fastForward(16000);
    await ops.waitFor({ state: 'detached' });
    assert.equal(await page.locator('[data-campaign-id]').count(), 0, 'expired sessions leave no activity details');
    assert.deepEqual(errors, []);
    console.log('Console group operations regression passed');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
