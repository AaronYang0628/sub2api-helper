/* Offline #groups / #group-sync regression: serve the real console and allow only the next expected write. */
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs/promises');
const os = require('node:os');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const { chromium } = createRequire(path.join(root, 'ui/package.json'))(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');
const origin = 'https://console.example.invalid';
const admin = '/_helper/api/admin';
const api = `${admin}/group-ops`;
const now = '2026-12-23T00:00:00.000Z';
const timezone = 'Asia/Shanghai';
const groups = [11, 12, 13, 21, 22, 23, 24].map(id => ({
  id, name: `测试组 ${id}`, platform: id >= 21 ? 'gemini' : 'openai', status: 'active',
  subscription_type: id === 12 ? 'subscription' : 'standard', rate_multiplier: '1.35', is_exclusive: id === 13, model_count: 2,
}));
Object.assign(groups[4], { name: '体验 <b>组</b>', rate_multiplier: '0.3001' });
groups[5].name = '特长名称'.repeat(25);
delete groups[6].is_exclusive;

(async () => {
  const shots = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-group-ops-'));
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium',
    headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ locale: 'zh-CN', timezoneId: timezone, serviceWorkers: 'block' });
    page.setDefaultTimeout(8000);
    await page.clock.install({ time: new Date(now) });
    await page.addInitScript(() => sessionStorage.setItem('helper_setup_session', 'fixture-only'));
    const errors = [], dialogs = [];
    let pending, campaigns = [], expired = false, dismiss = false, campaignReads = 0, directoryDown = false;
    page.on('pageerror', error => errors.push(error.message));
    page.on('dialog', dialog => { dialogs.push(dialog.type()); return dismiss ? dialog.dismiss() : dialog.accept(); });
    await page.route('**/*', async route => {
      const request = route.request(), url = new URL(request.url()), key = url.pathname;
      if (url.origin === origin && request.method() === 'GET') {
        if (key === '/_helper/setup' || /^\/_helper\/static\/[\w.-]+\.(js|css)$/.test(key)) {
          const file = key === '/_helper/setup' ? 'index.html' : path.basename(key);
          return route.fulfill({ path: path.join(root, 'helper/static', file) });
        }
        if (key === `${admin}/connection`) return route.fulfill({ json: { configured: true, upstream_url: origin } });
        if (key === `${admin}/status`) return route.fulfill({ json: { timezone, upstream_url: origin, engine: { running: true } } });
        if (key === api) return route.fulfill(directoryDown ? { status: 503, json: { detail: '暂时不可用' } }
          : { json: { native_ui: true, groups, timezone, now, campaigns } });
        if (key === `${api}/campaigns`) {
          campaignReads++;
          return route.fulfill(expired ? { status: 401, json: { detail: '登录过期' } } : { json: { campaigns } });
        }
      }
      if (url.origin === origin && request.method() === 'DELETE' && key === pending?.key && pending.remove) {
        const { remove, conflict } = pending;
        pending = null;
        if (conflict) return route.fulfill({ status: 409, json: { detail: '仍有分组待恢复' } });
        campaigns = campaigns.filter(row => row.id !== remove);
        return route.fulfill({ json: { ok: true } });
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
    const tab = hash => page.locator(`a[href="#${hash}"]`);
    async function expectPage(hash) {
      const sync = hash === 'group-sync';
      await page.waitForURL(`${origin}/_helper/setup#${hash}`);
      await button(sync ? '预览同步' : '预览活动').waitFor();
      assert.equal((await page.locator('#navigation a[aria-current=page]').innerText()).trim(), '账号与分组');
      assert.equal((await tab('groups').innerText()).trim(), '营销活动');
      assert.equal((await tab('group-sync').innerText()).trim(), '分组同步');
      assert.equal(await ops.getAttribute('aria-label'), sync ? '分组同步' : '营销活动');
      assert.equal(await ops.locator('.tabs-nav, .nav-item').count(), 0, 'no nested mode switch');
      assert.equal(await ops.locator('.go-log').count(), sync ? 0 : 1);
      assert.equal(await ops.getByText('活动列表', { exact: true }).count(), sync ? 0 : 1);
      assert.equal(await field(sync ? 'reduction' : 'source_id').count(), 0);
    }
    async function cancelLeave(from, to) {
      const before = dialogs.length;
      dismiss = true;
      await Promise.all([page.waitForEvent('dialog'), tab(to).click()]);
      await expectPage(from);
      dismiss = false;
      assert.deepEqual(dialogs.slice(before), ['confirm']);
    }
    await page.goto(`${origin}/_helper/setup#groups`);
    await expectPage('groups');
    assert.equal(await field('reduction').inputValue(), '0.1');
    const duration = field('duration_minutes');
    assert.equal(await duration.inputValue(), '720');
    assert.deepEqual(await duration.evaluate(node => Array.from(node.options, o => [Number(o.value), o.text])),
      [[720, '半天'], [1440, '1 天'], [4320, '3 天'], [10080, '1 周'], [20160, '2 周'], [43200, '1 个月（30 天）']]);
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

    const banner = ops.locator('.go-banner-preview');
    const template = field('banner_template'), copy = banner.locator(':scope > span');
    assert.equal(await template.inputValue(), 'custom');
    assert.equal(await banner.count(), 0);
    await field('platform').selectOption('gemini');
    await template.selectOption('drop');
    assert.equal(await banner.count(), 0);
    await target(21).check();
    assert.equal(await copy.textContent(), '测试组 21 · 倍率直降 0.1×');
    assert.equal(await banner.locator('time span').textContent(), '限时特惠');
    await target(22).check();
    assert.equal(await copy.textContent(), '测试组 21、体验 <b>组</b> · 倍率直降 0.1×');
    await template.selectOption('compare');
    assert.equal(await copy.textContent(), '测试组 21 1.35× → 1.25×，体验 <b>组</b> 0.3001× → 0.2001× · 倍率直降 0.1×');
    assert.equal(await copy.locator('b, a, button').count(), 0);
    assert.deepEqual(await copy.locator('s').allTextContents(), ['1.35×', '0.3001×']);
    assert.deepEqual(await copy.locator('strong').allTextContents(), ['1.25×', '0.2001×', '0.1×']);
    for (const width of [1280, 320]) {
      await page.setViewportSize({ width, height: 800 });
      await template.evaluate(node => node.scrollIntoView({ behavior: 'instant', block: 'center' }));
      assert(await banner.evaluate(node => node.scrollWidth <= node.clientWidth && document.documentElement.scrollWidth <= innerWidth));
      await page.screenshot({ path: path.join(shots, `template-${width}.png`), animations: 'disabled' });
    }
    await page.setViewportSize({ width: 1280, height: 800 });
    await field('reduction').fill('0.3001');
    assert.equal(await banner.count(), 0, 'never show a zero or negative advertised rate');
    await field('reduction').fill('0.3000');
    assert.match(await copy.textContent(), /0\.3001× → 0\.0001× · 倍率直降 0\.3×$/);
    for (const id of [23, 24]) {
      await target(id).check();
      assert.equal(await copy.textContent(), '3 个分组 · 倍率直降 0.3×');
      await target(id).uncheck();
    }
    await target(21).uncheck();
    const body = { platform: 'gemini', group_ids: [22], name: '', reduction: '0.3000', duration_minutes: 720, start_at: null,
      banner_template: 'compare', banner_theme: 'violet' };
    const official = '新名称 0.4× → 0.1× · 倍率直降 0.3×';
    await post(button('预览活动'), '/campaigns/preview', body, { token: 'template-plan',
      preview: { ...body, banner_text: official, groups: [{ id: 22, name: '新名称', original: '0.4', discounted: '0.1', status: 'pending' }],
        start_at: now, end_at: '2026-12-23T12:00:00.000Z', name: '限时优惠' } });
    await button('确认创建').waitFor();
    assert.equal(await copy.textContent(), official, 'the server preview supersedes stale local figures and names');
    await button('转为自定义').click();
    await unavailable('确认创建');
    assert.equal(await template.inputValue(), 'custom');
    assert.equal(await field('banner_text').inputValue(), official);
    await field('banner_text').fill('我的手写文案');
    await field('platform').selectOption('openai');
    await field('reduction').fill('0.1');
    await target(11).check();
    assert.equal(await copy.textContent(), '我的手写文案');
    await template.selectOption('drop');
    for (const id of [12, 13]) {
      await target(id).check();
      assert.equal(await copy.textContent(), '2 个分组 · 倍率直降 0.1×');
      await target(id).uncheck();
    }
    await button('恢复自定义草稿').click();
    assert.equal(await field('banner_text').inputValue(), '我的手写文案');
    await button('清空').click();
    const themes = ops.getByRole('group', { name: '横幅主题色' });
    const radio = name => themes.getByRole('radio', { name, exact: true });
    assert.deepEqual(await field('banner_theme').evaluateAll(nodes => nodes.map(n => n.value)), ['violet', 'blue', 'teal', 'amber', 'rose']);
    assert(await radio('紫色').isChecked());
    await field('banner_text').fill('   ');
    assert.equal(await banner.count(), 0);
    await field('banner_text').fill('周末限时优惠');
    await cancelLeave('groups', 'group-sync');
    assert.equal(await field('banner_text').inputValue(), '周末限时优惠', 'even an incomplete draft survives cancelled navigation');
    await unavailable('预览活动');
    const palette = () => banner.evaluate(node => [getComputedStyle(node).backgroundColor,
      getComputedStyle(node, '::before').backgroundImage, getComputedStyle(node.querySelector('time span')).color,
      getComputedStyle(node.querySelector('b')).backgroundColor]);
    const colors = [await palette()];
    await radio('紫色').focus();
    for (const name of ['蓝色', '青绿', '琥珀', '玫红', '紫色']) {
      await page.keyboard.press('ArrowRight');
      const choice = radio(name);
      assert(await choice.isChecked());
      assert(await choice.evaluate(n => n.matches(':focus-visible') && getComputedStyle(n.parentElement).outlineStyle !== 'none'));
      assert.equal(await banner.getAttribute('data-banner-theme'), await choice.inputValue());
      if (name !== '紫色') colors.push(await palette());
    }
    for (const index of colors[0].keys()) assert.equal(new Set(colors.map(c => c[index])).size, 5);
    await field('banner_text').fill('');
    assert.equal(await banner.count(), 0);
    assert(await ops.evaluate(node => node.canLeave()));
    assert.deepEqual(dialogs, ['confirm'], 'reverting edits restores a clean draft');

    for (const scheduled of [false, true]) {
      const name = scheduled ? '晚间特惠' : '午间特惠', banner_text = `${name} · 体验组 & 常用组`;
      const id = (scheduled ? 'b' : 'a').repeat(32), start_at = scheduled ? '2026-12-23T12:30:00.000Z' : now;
      const banner_theme = scheduled ? 'teal' : 'violet';
      const draft = { platform: 'openai', group_ids: [12], name, banner_text, banner_theme, reduction: '0.1',
        duration_minutes: scheduled ? 43200 : 720, start_at: scheduled ? start_at : null };
      const group = { id: 12, name: groups[1].name, original: '1.35', discounted: '1.25', status: 'pending', message: '' };
      const preview = { id, name, banner_text, banner_theme, platform: 'openai', start_at, end_at: new Date(Date.parse(start_at) + draft.duration_minutes * 60000).toISOString(),
        reduction: '0.1', status: 'scheduled', groups: [group] };
      const token = `preview-${id}`;
      await field('platform').selectOption('openai');
      await target(12).check();
      await field('name').fill(name);
      await field('banner_text').fill(banner_text);
      if (scheduled) {
        await field('start_mode').selectOption('scheduled');
        await field('start_at').fill('2026-12-23T20:30');
        const old = { ...preview, end_at: '2026-12-24T00:30:00.000Z', banner_theme: undefined };
        await post(button('预览活动'), '/campaigns/preview', { ...draft, duration_minutes: 720, banner_theme: 'violet' },
          { token: 'outdated-theme', preview: old });
        await button('确认创建').waitFor();
        assert.deepEqual(await palette(), colors[0], 'legacy previews default to violet');
        await radio('青绿').check();
        await unavailable('确认创建');
        assert.deepEqual(await palette(), colors[2]);
        await post(button('预览活动'), '/campaigns/preview', { ...draft, duration_minutes: 720 },
          { token: 'outdated-duration', preview: { ...old, banner_theme } });
        await button('确认创建').waitFor();
        await duration.selectOption('43200');
        await unavailable('确认创建');
        assert.equal(await banner.locator('time').textContent(), '限时30 天00:00:00');
        for (const width of [1280, 320]) {
          await page.setViewportSize({ width, height: 800 });
          await themes.evaluate(node => node.scrollIntoView({ behavior: 'instant', block: 'center' }));
          assert(await themes.evaluate(node => node.scrollWidth <= node.clientWidth && document.documentElement.scrollWidth <= innerWidth));
          await page.screenshot({ path: path.join(shots, `theme-${width}.png`), animations: 'disabled' });
        }
      }
      await post(button('预览活动'), '/campaigns/preview', draft, { token, preview });
      await ops.getByText(/1\.25/).first().waitFor();
      assert.equal(await banner.count(), 1, 'formal preview replaces the live banner');
      assert.equal(await ops.locator('.go-output .go-banner-preview').getAttribute('data-banner-theme'), banner_theme);
      assert.deepEqual(await palette(), colors[scheduled ? 2 : 0]);
      assert.equal(await banner.locator(':scope > span').innerText(), banner_text);
      assert.equal(await banner.locator('time').textContent(), scheduled ? '限时30 天00:00:00' : '限时12:00:00');
      assert.equal(await banner.locator('time b').count(), 3);
      assert.equal(await banner.locator('a,button').count(), 0);
      assert.match(await ops.locator('.go-output').innerText(), scheduled ? /开始：.*20:30:00.*结束：.*2027.*20:30:00/ : /开始：.*08:00:00.*结束：.*20:00:00/);
      if (scheduled) {
        const glow = () => banner.evaluate(node => getComputedStyle(node, '::before').animationName);
        assert.notEqual(await glow(), 'none');
        for (const width of [1280, 390, 320]) {
          await page.setViewportSize({ width, height: 760 });
          await page.evaluate(width => document.documentElement.classList.toggle('dark', width === 390), width);
          await banner.evaluate(node => node.scrollIntoView({ behavior: 'instant', block: 'center' }));
          assert(await banner.evaluate(node => document.documentElement.scrollWidth <= innerWidth && node.scrollWidth <= node.clientWidth));
          await page.screenshot({ path: path.join(shots, `console-${width}.png`), animations: 'disabled' });
        }
        await page.emulateMedia({ reducedMotion: 'reduce' });
        assert.equal(await glow(), 'none');
        await page.setViewportSize({ width: 1280, height: 800 });
      }
      const campaign = scheduled ? preview : { ...preview, status: 'running', groups: [{ ...group, status: 'active' }] };
      await post(button('确认创建'), '/campaigns/confirm', { token }, { campaign });
      const row = ops.locator(`[data-campaign-id="${id}"]`);
      const stop = button(scheduled ? '取消预约' : '提前结束', row);
      await stop.waitFor();
      assert.equal(await button('删除', row).count(), 0, 'scheduled and active records cannot be deleted');
      assert((await row.innerText()).includes(name));
      assert((await row.innerText()).includes(scheduled ? '青绿' : '紫色'));
      assert(await radio('紫色').isChecked());
      assert.equal(await banner.count(), 0);
      await ops.locator('.go-choices').getByText(scheduled ? '1.35×' : '1.25×', { exact: true }).first().waitFor();
      const before = dialogs.length;
      await post(stop, `/campaigns/${id}/stop`, {}, { campaign: { ...campaign, status: scheduled ? 'cancelled' : 'ended',
        groups: [{ ...group, status: scheduled ? 'cancelled' : 'restored' }] } });
      assert.deepEqual(dialogs.slice(before), ['confirm']);
      await stop.waitFor({ state: 'hidden' });
      await ops.locator('[data-go-id="12"]').filter({ hasText: '1.35×' }).waitFor();
    }

    // A poll which has received JSON before deletion, but completes afterwards,
    // must never repaint the removed row, even if abort cannot interrupt it.
    const ended = campaigns.find(c => c.status === 'ended');
    const row = ops.locator(`[data-campaign-id="${ended.id}"]`), remove = button('删除', row);
    assert.equal(await button('删除').count(), 1, 'a cancelled record has no delete action');
    if (await row.evaluate(node => node.open)) await row.locator('summary').click();
    await remove.waitFor();
    const beforeDelete = dialogs.length;
    dismiss = true;
    await remove.click();
    dismiss = false;
    assert.equal(await row.evaluate(node => node.open), false);
    const key = `${api}/campaigns/${ended.id}`;
    pending = { key, remove: ended.id, conflict: true };
    await remove.click();
    await page.getByText('仍有分组待恢复', { exact: true }).waitFor();
    assert(await remove.isEnabled(), 'a refused deletion preserves the record and releases the controls');
    await page.evaluate(endpoint => {
      const json = Response.prototype.json;
      Response.prototype.json = async function () {
        const data = await json.call(this);
        if (this.url === endpoint) {
          Response.prototype.json = json;
          await new Promise(resolve => { window.releasePoll = resolve; });
        }
        return data;
      };
    }, origin + api + '/campaigns');
    await page.clock.fastForward(16000);
    await page.waitForFunction(() => !!window.releasePoll);
    pending = { key, remove: ended.id };
    const [deleted] = await Promise.all([page.waitForResponse(origin + key), remove.click()]);
    assert.equal(deleted.request().method(), 'DELETE');
    assert.equal(deleted.request().headers().authorization, 'Bearer fixture-only');
    assert.equal(deleted.request().postData(), null);
    assert.deepEqual(dialogs.slice(beforeDelete), ['confirm', 'confirm', 'confirm']);
    await row.waitFor({ state: 'detached' });
    await page.evaluate(() => window.releasePoll());
    await page.clock.runFor(100);
    assert.equal(await row.count(), 0, 'late poll discarded');
    assert.equal(await ops.locator('[data-campaign-id]').count(), 1);

    const savedCampaign = dialogs.length, reads = campaignReads;
    await tab('group-sync').click();
    await expectPage('group-sync');
    assert.equal(dialogs.length, savedCampaign, 'a saved campaign needs no discard confirmation');
    await page.clock.fastForward(31000);
    assert.equal(campaignReads, reads, 'no activity polls on group sync');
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
        await cancelLeave('group-sync', 'groups');
        assert.deepEqual(await selected(), [12]);
        assert(await button('确认同步').isEnabled(), 'cancelling navigation preserves the current preview');
        const beforeLeave = dialogs.length;
        await tab('groups').click();
        await expectPage('groups');
        assert.deepEqual(await selected(), []);
        await tab('group-sync').click();
        await expectPage('group-sync');
        assert.deepEqual(dialogs.slice(beforeLeave), ['confirm'], 'discard once, no prompt on the untouched campaign form');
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
    const savedSync = dialogs.length;
    await tab('groups').click();
    await expectPage('groups');
    assert.equal(dialogs.length, savedSync, 'a confirmed sync needs no discard confirmation');
    // Only the campaign page may fall back to the local activity log if the directory is down.
    const readsBeforeFailure = campaignReads;
    directoryDown = true;
    await tab('group-sync').click();
    await ops.getByText(/分组目录暂时无法读取/).waitFor();
    assert.equal(await ops.locator('.go-log').count(), 0);
    assert.equal(campaignReads, readsBeforeFailure);
    await tab('groups').click();
    await ops.getByText(/仍可查看和停止已有活动/).waitFor();
    assert.equal(await ops.locator('[data-campaign-id]').count(), 1);
    assert.equal(campaignReads, readsBeforeFailure + 1);
    await page.clock.runFor(100); // Mount this campaign page's poll before jumping across its first interval.
    expired = true;
    await page.clock.fastForward(16000);
    await ops.waitFor({ state: 'detached' });
    assert.equal(await page.locator('[data-campaign-id]').count(), 0, 'expired sessions leave no activity details');
    assert.deepEqual(errors, []);
    console.log('Console group operations regression passed', shots);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
