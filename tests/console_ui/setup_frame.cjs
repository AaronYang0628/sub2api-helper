/* The administration page can run inside CustomPageView.vue. /console is a
 * different entry: it hides its navigation and cannot exercise this layout. */
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const { chromium } = createRequire(path.join(root, 'ui/package.json'))(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');
const origin = 'https://console.example.test';
const setup = '/_helper/setup?ui_mode=embedded&token=unused-portal-marker';
const admin = '/_helper/api/admin/';
const templates = ['长期未使用提醒', '服务维护通知'].map((name, i) => ({
  id: `builtin:${i ? 'maintenance' : 'inactive'}`, name, subject: name, body: '您好 {username}，请查看站点公告。',
  color: i ? 'gray' : 'yellow', builtin: true,
}));

// Reproduce the host's padding, layered backgrounds and floating opener. The
// parent controls are deliberately not available to a cross-origin child.
function shell({ native = true, open = true, child = origin, frame = setup, dark = false }) {
  return `<!doctype html><html lang="zh-CN" class="${dark ? 'dark' : ''}"><head><meta charset="utf-8">
    <style>*{box-sizing:border-box}body{margin:0}header{height:65px}main{padding:32px}
    .card{background:white;border:1px solid #eee;border-radius:16px;box-shadow:0 1px 2px #ddd;overflow:hidden}
    .custom-embed-shell{position:relative;background:linear-gradient(#fafafa,white);border-radius:16px;overflow:hidden}
    .custom-open-fab{position:absolute;right:12px;top:12px;z-index:10;height:36px;width:130px}
    iframe{display:block;width:100%;border:0;height:calc(100vh - 129px)}@media(max-width:767px){main{padding:16px}}
    </style>${native ? '<link rel="stylesheet" href="/_helper/static/native.css">' : ''}</head>
    <body><div id="app"><div class="min-h-screen"><aside class="sidebar"></aside><div class="relative min-h-screen">
    <header class="glass sticky top-0">原站标题</header><main><div class="custom-page-layout"><div class="card flex-1 min-h-0 overflow-hidden">
    <div class="custom-embed-shell">${open ? '<a class="custom-open-fab" target="_blank" rel="noopener noreferrer">新窗口打开</a>' : ''}
    <iframe class="custom-embed-frame" src="${child}${frame}&theme=${dark ? 'dark' : 'light'}#rules"></iframe></div></div></div></main>
    </div></div></div></body></html>`;
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', args: ['--no-sandbox'] });
  try {
    const ctx = await browser.newContext({ viewport: { width: 1330, height: 850 }, offline: true, serviceWorkers: 'block' });
    const errors = [], writes = [];
    let options = {}, signedIn = true, bound = true, failStatus = false;
    ctx.setDefaultTimeout(6500);
    ctx.on('page', p => p.on('pageerror', e => errors.push(e.message)));
    await ctx.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url()), key = url.pathname;
      if (![origin, 'https://other.example.test'].includes(url.origin)) { errors.push('off-site request'); return route.abort(); }
      if (key === '/custom/fixture') return route.fulfill({ contentType: 'text/html', body: shell(options) });
      if (key === '/other') return route.fulfill({ contentType: 'text/html', body: '<p>other menu</p>' });
      if (key === '/_helper/setup' || /^\/_helper\/static\/[a-z0-9.-]+\.(js|css)$/.test(key)) {
        return route.fulfill({ path: path.join(root, 'helper/static', key === '/_helper/setup' ? 'index.html' : path.basename(key)) });
      }
      if (key.startsWith(admin)) {
        const name = key.slice(admin.length);
        if (req.headers().authorization?.includes('unused-portal-marker') || url.search.includes('unused-portal-marker')) errors.push('forwarded portal credential');
        if (req.method() !== 'GET') {
          writes.push(name);
          if (req.headers()['x-helper-ui'] !== '1') errors.push('missing UI header');
          if (name === 'connection/disconnect') { signedIn = false; return route.fulfill({ json: { ok: true } }); }
          if (name === 'connection') { signedIn = bound = true; return route.fulfill({ json: { session: 'fixture-session', upstream_url: origin } }); }
          errors.push('unexpected mutation'); return route.abort();
        }
        if (name === 'connection') return route.fulfill({ json: { configured: bound, upstream_url: bound ? origin : '' } });
        if (!signedIn || failStatus) return route.fulfill({ status: 401, json: { detail: '请重新登录' } });
        const data = { status: { upstream_url: origin, mail_configured: false, mail_problem_text: '尚未配置 SMTP', engine: {} },
          'email-templates': templates, 'mail-history': { items: [], total: 0, page: 1, page_size: 20, max_id: null },
          accounts: [], automations: [], rules: [], schedules: [], 'smtp-settings': { configured: false },
          compatibility: {checks: []}, audit: [], 'gallery/logs': {items:[], total:0}, 'group-ops/campaigns': {campaigns:[]},
          'group-ops': { native_ui: true, campaigns: [], timezone: 'Asia/Shanghai', groups: [
            { id: 1, platform: 'openai', name: '测试分组', status: 'active', subscription_type: 'standard', rate_multiplier: '1.2' }] },
          gallery: { groups: [{ config_id: 1, group_id: 1, key_id: 1, model: 'model-test', name: '主力', api_format: 'chat' }] },
          'gallery/options': { groups: [{ id: 1, name: '主力', platform: 'openai' }], keys: [{ id: 1, group_id: 1, name: '测评' }] },
          'gallery/comparison': { config: null, round: null }, settlements: [],
          fingerprints: { native_ui: false, site_origin: '', items: [{ account_id: 42, account_name: '备用账号', enabled: true, status: 'active', schedulable: true, actions: [] }] },
          'subscription-exchange': { enabled: false, groups: [], offers: [] },
          'subscription-exchange/orders': { orders: [] },
          'analytics/ranking': { ranking: [{ username: '测试用户', requests: 12, tokens: 200, actual_cost: 1 }] } };
        if (Object.hasOwn(data, name)) return route.fulfill({ json: data[name] });
      }
      errors.push(`unexpected read: ${key}`); return route.abort();
    });
    const p = await ctx.newPage(), frame = p.frameLocator('iframe');
    const load = async (opts, width = 1330) => {
      options = opts;
      await p.setViewportSize({ width, height: 850 });
      await p.goto(origin + '/custom/fixture');
      await frame.locator('#rules-users .mail-template').last().waitFor();
    };
    const fab = p.locator('.custom-open-fab'), open = frame.getByRole('link', { name: '新窗口打开' });
    const verify = async width => {
      const nav = await frame.locator('.settings-tabs-shell').boundingBox();
      const card = await frame.locator('#rules-users .card').boundingBox();
      assert.equal(nav.y, 65 + (width >= 768 ? 32 : 16));
      assert.equal(nav.height, 54);
      assert.equal(card.y - nav.y - nav.height, 24, 'first card follows the primary navigation directly');
      assert.equal(await frame.locator('.connection-card').isVisible(), false);
      assert.equal(await frame.locator('.helper-subnav,.helper-subtab,[data-gallery-tab]').count(), 0);
      await frame.locator('#system-mail').waitFor();
      await frame.locator('#rules-automations').waitFor();
      assert.deepEqual(await frame.locator('#main > [data-block]').evaluateAll(nodes => nodes.map(n => n.dataset.block)),
        ['rules', 'mail-history', 'automations', 'smtp']);
      assert.equal(await frame.locator('#rules-users .card-body > .mail-setup').count(), 1);
      assert.equal(await frame.locator('body').evaluate(n => n.scrollWidth <= innerWidth), true);
      assert.equal(await frame.locator('body').evaluate(n => getComputedStyle(n, '::before').display), 'none');
      const items = frame.locator('.mail-template');
      const a = await items.first().boundingBox(), b = await items.last().boundingBox();
      if (width === 1330) {
        assert.equal(nav.width, 1152); assert.equal(card.width, nav.width); assert.equal(card.x, nav.x);
        assert.equal(a.y, b.y); assert.equal(b.x - a.x - a.width, 24); assert.equal(a.width, b.width);
        assert(a.y + a.height < 650, 'both built-ins fit before the fold');
      } else {
        assert(b.y > a.y && b.x === a.x);
        const lines = await items.evaluateAll(nodes => nodes.map(node =>
          node.querySelector('.mail-template-head > :last-child').getBoundingClientRect().top - node.getBoundingClientRect().top));
        assert(lines[0] > 0 && lines[0] === lines[1], 'mobile actions align below the name for both templates');
        await frame.locator('body').evaluate(() => window.scrollTo({ top: 300, behavior: 'instant' }));
        assert.equal((await frame.locator('.settings-tabs-shell').boundingBox()).y, nav.y);
      }
      assert(!await fab.isVisible());
      assert.equal(await open.getAttribute('href'), '/_helper/setup#rules');
      assert.equal(await open.getAttribute('rel'), 'noopener noreferrer');
      await frame.locator('#navigation a[href="#system"]').scrollIntoViewIfNeeded();
      const link = await open.boundingBox(), right = await frame.locator('#navigation a[href="#system"]').boundingBox();
      assert(right.x + right.width <= link.x + 1, 'the opener never covers the last tab');
    };
    // The mock accepts the existing browser session with no sessionStorage token.
    await load({}); await verify(1330);
    assert.equal(await p.locator('.card').evaluate(n => getComputedStyle(n).backgroundColor), 'rgba(0, 0, 0, 0)');
    assert.equal(await frame.locator('body').evaluate(() => location.search), '');
    const menu = await frame.locator('.settings-tabs-shell').boundingBox();
    // All related blocks exist simultaneously. Width stays the same as the
    // menu even when a table has more columns than fit inside its card.
    for (const [hash, ready, selectors] of [
      ['analytics', '[data-gallery-config-id]', ['#gallery-configs .card', '#gallery-comparison', '#gallery-preview', '#gallery-logs', '#fingerprint-admin']],
      ['rewards', '.metric-ranking', ['[data-block=rewards] > .card', '#rewards-settlements .card']],
      ['schedules', '[name=source_id]', ['#rules-schedules .card', '[data-group-mode=campaign] > .card', '[data-group-mode=sync] > .card', '#schedules-subscription-exchange']],
      ['rules', '.mail-templates', ['#rules-users .card', '#mail-history-card', '#rules-automations .card', '#system-mail .card']],
    ]) {
      await frame.locator(`#navigation a[href="#${hash}"]`).click();
      await frame.locator(ready).first().waitFor();
      if (hash === 'analytics') {
        const panel = frame.locator('#fingerprint-admin');
        await panel.getByText('增强已关闭', { exact: true }).waitFor();
        assert.match(await panel.locator('.card-header').innerText(), /验证已启用 0/);
        assert.equal(await panel.locator('a').count(), 0, 'no account handoff when native UI is disabled');
      }
      let previous = menu.y + menu.height;
      for (const selector of selectors) {
        const panel = frame.locator(selector).first();
        await panel.waitFor();
        const section = await panel.boundingBox();
        assert.deepEqual([section.x, section.width], [menu.x, menu.width], `${hash} shares the menu edges`);
        assert(section.y > previous, `${selector} appears below the previous panel`);
        previous = section.y + section.height;
      }
      assert.equal(await frame.locator('.helper-subnav, .helper-subtab, [data-gallery-tab]').count(), 0);
    }
    await frame.locator('.mail-setup a').click();
    await frame.locator('.settings-open[href="/_helper/setup#smtp"]').waitFor();
    // Check the actual upstream stops, not just equality of two classes which
    // could both inherit the same accidental override. Hover never submits.
    const save = frame.getByRole('button', { name: '保存并测试连接' });
    const gradient = node => getComputedStyle(node).backgroundImage;
    const original = await save.evaluate(node => {
      const ref = document.createElement('button'); ref.className = 'btn btn-primary';
      node.after(ref); const style = getComputedStyle(ref).backgroundImage; ref.remove(); return style;
    });
    assert.equal(await save.evaluate(gradient), original);
    assert.match(original, /rgb\(20, 184, 166\).*rgb\(13, 148, 136\)/);
    await save.hover();
    assert.match(await save.evaluate(gradient), /rgb\(13, 148, 136\).*rgb\(15, 118, 110\)/);
    assert.equal(await open.getAttribute('href'), '/_helper/setup#smtp');
    const popupPromise = p.waitForEvent('popup'); await open.click(); const popup = await popupPromise;
    await popup.locator('#system-mail').waitFor(); assert.equal(popup.url(), origin + '/_helper/setup#smtp');
    assert.equal(await popup.evaluate(() => window.opener), null); await popup.close();
    // Vue can keep the iframe element and navigate its document to an unrelated menu.
    await p.locator('iframe').evaluate(n => { n.src = '/other'; }); await frame.getByText('other menu').waitFor();
    assert.equal(await p.locator('iframe[data-helper-setup]').count(), 0); assert(await fab.isVisible());
    assert.equal(await p.locator('.card').evaluate(n => getComputedStyle(n).borderWidth), '1px');
    for (const width of [320, 390]) { await load({ dark: true }, width); await verify(width); }
    await load({ open: false }); assert.equal(await open.count(), 0, 'honour the host hide_open_button option');
    for (const opts of [{ native: false }, { child: 'https://other.example.test' }]) {
      await load(opts, 390);
      assert(await fab.isVisible()); assert.equal(await open.count(), 0);
      assert((await fab.boundingBox()).y + (await fab.boundingBox()).height <= (await frame.locator('.settings-tabs-shell').boundingBox()).y);
      assert.equal(await p.locator('iframe[data-helper-setup]').count(), 0);
    }
    await load({}); await frame.locator('#navigation a[href="#system"]').click();
    await frame.locator('.detail-grid').waitFor();
    const toggle = frame.locator('#toggle-connection-form'), key = frame.locator('#connection-key');
    assert(await toggle.isVisible()); assert(!await key.isVisible(), 'cookie restoration never expands the key form');
    assert.equal(await frame.getByRole('button', { name: '退出当前会话' }).count(), 1);
    await toggle.click(); await key.fill('discard'); await toggle.click(); assert.equal(await key.inputValue(), '');
    await toggle.click(); await key.fill('discard'); p.once('dialog', d => d.accept());
    await frame.locator('a[href="#rules"]').click(); await frame.locator('#rules-users').waitFor();
    assert.equal(await key.inputValue(), ''); assert(!await toggle.isVisible());
    assert.deepEqual(writes, []);
    await frame.locator('a[href="#system"]').click(); await frame.locator('#disconnect-summary').click(); await key.waitFor();
    assert.deepEqual(writes, ['connection/disconnect']); assert.equal(await frame.locator('.detail-grid').count(), 0);
    assert(await frame.locator('#connection-url').evaluate(n => n.readOnly));
    await key.fill('local-fixture'); await frame.locator('#connect').click(); await frame.locator('.detail-grid').waitFor();
    assert.equal(await key.inputValue(), ''); assert(!await key.isVisible());
    failStatus = true; await frame.locator('a[href="#rules"]').click(); await key.waitFor();
    assert.equal(await frame.locator('#main').innerText(), ''); assert(!await toggle.isVisible());
    bound = signedIn = failStatus = false; await p.goto(origin + '/_helper/setup'); await p.locator('#connection-key').waitFor();
    assert.equal(await p.locator('#connection-url').evaluate(n => n.readOnly), false);
    assert.deepEqual(errors, []); assert.deepEqual(writes, ['connection/disconnect', 'connection']);
    console.log('Settings frame: official spacing, mobile/dark, no overlay, menu reuse, safe opener, session recovery and logout passed');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
