/* Offline AppLayout.vue / AppHeader.vue fixture. Run with node tests/native_ui/campaigns.cjs. */
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs/promises');
const os = require('node:os');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const requireDependency = createRequire(path.join(root, 'ui/package.json'));
const { chromium } = requireDependency(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');

const origin = 'https://native.test';
const endpoint = '/_helper/api/native/campaigns';
const header = `<header class="glass sticky top-0 z-30 border-b border-gray-200/50 dark:border-dark-700/50">
  <div class="flex h-16 items-center justify-between gap-2 px-2 sm:px-4 md:px-6">
    <div class="flex shrink-0 items-center gap-2 sm:gap-4"><button aria-label="菜单">菜单</button><h1>概览</h1></div>
    <div class="flex min-w-0 items-center gap-1 sm:gap-3"><button>通知</button>
      <div class="relative"><button class="flex items-center gap-2 rounded-xl" aria-label="用户菜单">账户</button></div>
    </div>
  </div>
</header>`;
const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,">
<link rel="stylesheet" href="/_helper/style.css">
<style>
  h1 { font-size:18px; font-weight:600 } header { border-bottom:1px solid #8883 }
  .sticky { position:sticky } .top-0 { top:0 } .z-30 { z-index:30 } .min-h-screen { min-height:100vh }
  .flex { display:flex; gap:1rem } .items-center { align-items:center } .justify-between { justify-content:space-between }
  .h-16 { height:4rem; padding:0 1rem } .relative { position:relative } main { padding:1rem } main.long { min-height:240vh }
  .transition-all.duration-300 { transition:all .3s } .sidebar { width:16rem; transition:none } .sidebar-nav { padding:1rem 1.5rem; line-height:2.5rem }
  .sidebar.collapsed { width:72px } .sidebar.collapsed > * { visibility:hidden }
  .table-page-layout, .custom-page-layout { height:calc(100vh - 64px - 4rem); }
  .fixed.inset-0 { position:fixed; inset:0; background:#0008 }
  @media (min-width:1024px) { aside.sidebar ~ div.relative { margin-left:16rem } aside.sidebar.collapsed ~ div.relative { margin-left:72px } main.p-4 { padding:2rem } }
  @media (max-width:1023px) { .sidebar:not(.open) { transform:translateX(-100%) } }
</style>
<link rel="stylesheet" href="/_helper/native.css"><script src="/_helper/native.js" defer></script></head>
<body><div id="app"><div class="min-h-screen bg-gray-50 dark:bg-dark-950">
<aside class="sidebar"><div class="sidebar-header"><strong>用量中心</strong></div><nav class="sidebar-nav">概览<br>密钥管理<br>使用记录</nav></aside>
<div class="relative min-h-screen transition-all duration-300 lg:ml-64">${header}
<main class="p-4 md:p-6 lg:p-8">概览</main></div></div></div></body></html>`;

(async () => {
  const shots = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-campaigns-'));
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ offline: true, locale: 'zh-CN', viewport: { width: 1280, height: 760 } });
    page.setDefaultTimeout(5000);
    const calls = [], errors = [];
    page.on('pageerror', error => errors.push(error.message));
    // Deliberately disagree with the browser clock: only the server's interval counts.
    await page.clock.install({ time: new Date('2036-01-01T00:00:00Z') });
    const now = '2025-03-01T00:00:00Z';
    const text = '周末体验场加开 <script>window.injected=true</script> SpringWorkshopEarlyAccessRegistration';
    let items = [{ text, end_at: '2025-03-01T00:00:20Z' }];
    await page.route('**/*', route => {
      const request = route.request(), url = request.url();
      if (url === origin + endpoint) {
        calls.push([request.method(), request.headers().authorization]);
        return route.fulfill({ json: { now, items } });
      }
      if (url === origin + '/_helper/api/native/fingerprint-resources' && request.method() === 'GET') return route.fulfill({ json: { items: [] } });
      if (url === origin + '/_helper/api/native/rewards/pending') return route.fulfill({ json: { claims: [], claim_ttl_days: 7 } });
      if (url === origin + '/_helper/api/session/revoke' && request.method() === 'POST') return route.fulfill({ status: 204 });
      if (url === origin + '/dashboard') return route.fulfill({ contentType: 'text/html', body: html });
      for (const name of ['native.js', 'native.css', 'style.css']) {
        if (url === origin + '/_helper/' + name) return route.fulfill({ path: path.join(root, 'helper/static', name) });
      }
      errors.push(`Unexpected request: ${url}`);
      return route.abort();
    });
    const banner = page.locator('.helper-campaign-banner'), time = banner.locator('time');
    const frames = () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    const navigate = async (pathname, role) => {
      await page.evaluate(([path, role]) => {
        if (role) localStorage.setItem('auth_token', `fixture-${role}-jwt`);
        if (role === '') localStorage.removeItem('auth_token');
        history.pushState({}, '', path);
        document.querySelector('main').textContent = path;
      }, [pathname, role]);
      await frames();
    };
    const logout = () => navigate('/login', ''); // Keep the header mounted so removal is the bridge's job.

    await page.goto(origin + '/dashboard');
    await frames();
    assert.deepEqual(calls, [], 'no token, even with the original header');
    assert.equal(await banner.count(), 0);
    await page.evaluate(async () => {
      document.querySelector('header').remove();
      localStorage.setItem('auth_token', 'fixture-user-jwt');
      const frame = document.createElement('iframe');
      frame.src = '/dashboard';
      const loaded = new Promise(resolve => { frame.onload = resolve; });
      document.querySelector('main').append(frame);
      await loaded;
    });
    await frames();
    assert.equal(await page.frameLocator('iframe').locator('header.glass').count(), 1);
    assert.deepEqual(calls, [], 'neither a headerless parent nor a signed-in child frame reads campaigns');
    assert.equal(await page.frameLocator('iframe').locator('.helper-campaign-banner').count(), 0);

    await page.reload();
    await time.waitFor();
    assert.deepEqual(calls, [['GET', 'Bearer fixture-user-jwt']]);
    assert.ok((await banner.innerText()).includes(text), 'the configured copy is displayed literally');
    const close = banner.locator(':scope > button.helper-campaign-close[type="button"][aria-label="关闭活动提示"]');
    const onlyClose = async () => {
      assert.equal(await banner.locator('button').count(), 1);
      assert.equal(await close.count(), 1);
      assert.equal(await banner.locator('a, [role="link"], [role="button"], img, script, iframe').count(), 0);
      assert.equal(await banner.locator(':scope > span button').count(), 0);
    };
    await onlyClose();
    assert.equal(await page.evaluate(() => window.injected), undefined);
    const seconds = async () => Number(await time.locator('b').last().innerText());
    assert.equal(await time.locator('b').count(), 3);
    assert.equal(await time.locator('span').innerText(), '限时');
    const palette = () => banner.evaluate(node => [node.dataset.bannerTheme, getComputedStyle(node).backgroundColor,
      getComputedStyle(node.querySelector('time span')).color, getComputedStyle(node.querySelector('b')).backgroundColor]);
    const violet = ['violet', 'rgb(4, 2, 19)', 'rgb(212, 188, 255)', 'rgb(181, 140, 255)'];
    assert.deepEqual(await palette(), violet, 'legacy campaigns retain the original purple');
    const initial = await seconds();
    await page.evaluate(() => {
      window.mutations = 0;
      new MutationObserver(() => window.mutations++).observe(document.body, {
        subtree: true, childList: true, attributes: true, attributeFilter: ['data-row-id', 'hidden', 'aria-hidden'],
      });
    });
    await page.clock.runFor(2100);
    assert.ok(initial <= 20 && await seconds() < initial, 'the visible countdown advances on server time');
    assert.equal(await page.evaluate(() => window.mutations), 0, 'ticking does not wake the native row scanner');
    const first = await banner.elementHandle();
    for (const pathname of ['/keys', '/usage', '/dashboard', '/keys']) {
      await navigate(pathname);
      assert.equal(await banner.count(), 1);
      assert.ok(await first.evaluate(node => node.isConnected), 'SPA scans reuse the original banner');
    }
    await page.evaluate(markup => { document.querySelector('header').outerHTML = markup; }, header);
    await frames();
    assert.equal(await page.locator('body > .helper-campaign-banner').count(), 1);
    assert.equal(calls.length, 1, 'replacing the whole header does not start another fetch loop');
    await page.setViewportSize({ width: 1024, height: 760 });
    for (const layout of ['table-page-layout', 'custom-page-layout', 'nested-table']) {
      await page.evaluate(layout => {
        const box = document.createElement('div');
        box.className = layout;
        if (layout === 'nested-table') {
          box.className = 'w-full min-w-0';
          box.innerHTML = '<div class="table-page-layout"></div>';
        }
        document.querySelector('main').replaceChildren(box);
      }, layout);
      await frames();
      assert.deepEqual(await page.evaluate(() => [innerHeight - document.querySelector('main > div').getBoundingClientRect().bottom,
        document.documentElement.scrollHeight - innerHeight]), [32, 0], `the ${layout} footer and bottom padding fit the viewport`);
    }
    await page.evaluate(() => {
      document.querySelector('main').classList.add('long');
      document.querySelector('main').textContent = '可滚动正文';
      scrollTo({ top: 500, behavior: 'instant' });
    });
    for (const width of [1280, 1024, 390, 320]) {
      await page.setViewportSize({ width, height: 700 });
      await page.evaluate(width => document.querySelector('aside').classList.toggle('collapsed', width === 1024), width);
      await frames();
      await page.evaluate(() => Promise.all(document.querySelector('header').parentElement.getAnimations().map(a => a.finished)));
      const geometry = await banner.evaluate(node => {
        const bar = node.getBoundingClientRect(), nav = document.querySelector('header').getBoundingClientRect();
        const side = document.querySelector('aside').getBoundingClientRect(), timer = node.querySelector('time').getBoundingClientRect();
        const dismiss = node.querySelector('button').getBoundingClientRect(), copy = node.querySelector(':scope > span').getBoundingClientRect();
        return { scrollY, bar, nav, side, timer, dismiss, copy, scrollWidth: document.documentElement.scrollWidth };
      });
      const { scrollY, bar, nav, side, timer, dismiss, copy, scrollWidth } = geometry;
      assert.ok(dismiss.top >= bar.top && dismiss.bottom <= bar.bottom && dismiss.right <= bar.right &&
        dismiss.left >= Math.max(copy.right, timer.right) && dismiss.width > 0 && dismiss.height > 0,
      `dismiss button has its own space at ${width}px: ${JSON.stringify(geometry)}`);
      assert.ok(scrollY > 0 && bar.top === 0 && bar.left === 0 && bar.right === width && bar.height >= 44 &&
        bar.bottom === side.top && side.bottom === 700 && nav.top === bar.bottom && nav.left === side.right &&
        timer.bottom <= bar.bottom && timer.left >= 0 && timer.right <= width && scrollWidth <= width,
      `full-width banner fits above both native columns at ${width}px: ${JSON.stringify(geometry)}`);
    }
    await page.evaluate(() => {
      const side = document.querySelector('aside'), overlay = document.createElement('div'), modal = document.createElement('div');
      side.classList.add('open');
      overlay.className = 'fixed inset-0 z-30';
      side.after(overlay);
      modal.className = 'modal-overlay';
      modal.innerHTML = '<header class="glass sticky top-0"></header><main><div class="custom-page-layout"></div></main>';
      document.body.append(modal);
    });
    await frames();
    assert(await banner.evaluate(node => {
      const bottom = node.getBoundingClientRect().bottom, modal = document.querySelector('.modal-overlay');
      return document.elementFromPoint(5, 5) === modal && getComputedStyle(modal.querySelector('header')).top === '0px' &&
        modal.querySelector('.custom-page-layout').offsetHeight === innerHeight - 128 &&
        document.querySelector('aside').getBoundingClientRect().left === 0 && document.querySelector('aside + .fixed').getBoundingClientRect().top === bottom;
    }), 'mobile drawer starts below the banner; a modal covers it without receiving any insets');
    await page.evaluate(() => {
      document.querySelector('.modal-overlay').remove();
      document.querySelector('aside + .fixed').remove();
      document.querySelector('aside').classList.remove('open');
      document.querySelector('main').classList.remove('long');
      scrollTo(0, 0);
    });
    await page.clock.runFor(21000);
    await banner.waitFor({ state: 'detached' });
    assert.equal(calls.length, 1, 'expiry does not wait for another poll');
    const clean = async () => assert(await page.evaluate(() => !document.querySelector('[data-helper-campaign], .helper-campaign-banner, [style*="--helper-campaign-height"]') &&
      document.querySelector('header').getBoundingClientRect().top === 0 && document.querySelector('aside').getBoundingClientRect().top === 0 &&
      document.documentElement.scrollHeight === innerHeight));
    await clean();
    await page.evaluate(() => Promise.all(document.querySelector('header').parentElement.getAnimations().map(a => a.finished)));
    await clean();
    await logout();

    items = [{ text: '体验组 1.35× → 1.25×，常用组 0.3001× → 0.2001× · 倍率直降 0.1×',
      banner_template: 'compare', end_at: '2025-03-03T09:35:49Z', banner_theme: 'teal' },
      { text: '社区问答夜开放报名', end_at: '2025-03-01T02:00:00Z', banner_theme: 'amber' },
      { text: '社区问答夜开放报名', end_at: '2025-03-01T02:00:00Z', banner_theme: 'red; color: orange' }];
    await navigate('/admin/dashboard', 'admin');
    await time.waitFor();
    await page.evaluate(() => { document.querySelector('main').innerHTML = '<section class="card"><div class="card-body">活动期间，所选分组自动按优惠倍率计费。</div></section>'; });
    assert.match(await time.textContent(), /2 天09:35:/);
    const glow = () => banner.evaluate(node => getComputedStyle(node, '::before').animationName);
    assert.notEqual(await glow(), 'none');
    assert(await banner.evaluate(node => getComputedStyle(node).animationName === 'none'));
    assert.deepEqual(await palette(), ['teal', 'rgb(2, 24, 21)', 'rgb(2, 24, 21)', 'rgb(94, 234, 212)']);
    assert.equal(await time.locator('span').textContent(), '限时特惠');
    assert.deepEqual(await banner.locator('s').allTextContents(), ['1.35×', '0.3001×']);
    assert.deepEqual(await banner.locator('strong').allTextContents(), ['1.25×', '0.2001×', '0.1×']);
    assert.equal(await banner.locator('strong').last().evaluate(node => getComputedStyle(node).color), 'rgb(94, 234, 212)');
    await page.evaluate(() => { window.mutations = 0; });
    await page.clock.runFor(1100);
    assert.equal(await page.evaluate(() => window.mutations), 0, 'styled copy stays mounted through timer ticks');
    for (const width of [1280, 390, 320]) {
      await page.setViewportSize({ width, height: 760 });
      await page.evaluate(width => document.documentElement.classList.toggle('dark', width === 390), width);
      await frames();
      assert.equal(await banner.locator(':scope > span').textContent(), items[0].text);
      await page.evaluate(() => Promise.all(document.querySelector('header').parentElement.getAnimations().map(a => a.finished)));
      assert(await banner.evaluate(node => node.getBoundingClientRect().bottom === document.querySelector('header').getBoundingClientRect().top &&
        document.querySelector('main').getBoundingClientRect().top === document.querySelector('header').getBoundingClientRect().bottom &&
        document.querySelector('main').getBoundingClientRect().left === document.querySelector('aside').getBoundingClientRect().right));
      await page.screenshot({ path: path.join(shots, `banner-${width}.png`), animations: 'disabled' });
    }
    await page.emulateMedia({ reducedMotion: 'reduce' });
    assert.equal(await glow(), 'none');
    await page.clock.runFor(6200);
    await navigate('/admin/groups');
    assert.ok((await banner.innerText()).includes(items[1].text), 'rotation retains the server deadline for each campaign');
    assert.equal(await time.locator('span').textContent(), '限时');
    assert.equal(await banner.locator('strong, s').count(), 0);
    assert.deepEqual(await palette(), ['amber', 'rgb(27, 12, 1)', 'rgb(253, 227, 162)', 'rgb(252, 196, 83)']);
    await page.clock.runFor(6200);
    assert.deepEqual(await palette(), violet, 'invalid themes revert to violet even when the copy is identical');
    assert.deepEqual(calls.slice(1), [['GET', 'Bearer fixture-admin-jwt']]);
    await logout();
    await clean();

    items = [];
    const empty = page.waitForResponse(origin + endpoint);
    await navigate('/dashboard', 'user');
    await (await empty).finished(); await frames();
    assert.equal(await banner.count(), 0, 'an empty list leaves no strip');
    await logout();

    // Delay an already-read body so cancellation alone cannot prevent a stale render.
    items = [{ text: '上一会话的活动', end_at: '2025-03-01T01:00:00Z' }];
    await page.evaluate(() => {
      const json = Response.prototype.json;
      Response.prototype.json = async function () {
        const data = await json.call(this);
        if (Array.isArray(data?.items)) await new Promise(resolve => { window.release = resolve; });
        return data;
      };
    });
    await navigate('/profile', 'user');
    await page.waitForFunction(() => !!window.release);
    await logout();
    await page.evaluate(() => window.release()); await frames();
    assert.equal(await banner.count(), 0, 'a late response cannot restore a signed-out banner');
    await page.clock.runFor(31000); await frames();
    assert.deepEqual(calls.slice(2), [['GET', 'Bearer fixture-user-jwt'], ['GET', 'Bearer fixture-user-jwt']], 'no polling after logout');
    await page.goto(origin + '/dashboard');
    await navigate('/dashboard', 'user');
    await time.waitFor();
    const poll = page.waitForResponse(origin + endpoint);
    items = [];
    await page.clock.fastForward(31000);
    await (await poll).finished(); await frames();
    await clean();
    items = [{ text: '体验 <img src=x onerror=alert(1)> · 倍率直降 0.01×', banner_template: 'drop', end_at: '2025-03-01T02:00:00Z' }];
    await navigate('/dashboard', 'admin');
    await time.waitFor();
    assert.equal(await banner.locator(':scope > span').textContent(), items[0].text);
    assert.equal(await banner.locator('strong').textContent(), '0.01×');
    await onlyClose();
    await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
    await frames(); await clean();
    items.push({ id: 42, text: '第二条活动', end_at: items[0].end_at });
    await page.evaluate(() => window.dispatchEvent(new Event('pageshow')));
    await time.waitFor();
    const refresh = async action => {
      const response = page.waitForResponse(origin + endpoint);
      await action(); await (await response).finished(); await frames();
    };
    const nextPoll = () => refresh(() => page.clock.fastForward(31000));
    await close.click(); await clean();
    const stored = () => page.evaluate(() => Object.entries(localStorage).filter(([key]) => key.startsWith('helper:campaign-dismissed:')));
    const [[key, value]] = await stored();
    assert.match(key, /^helper:campaign-dismissed:t_[0-9a-f]{8}$/);
    assert.equal(Object.keys(JSON.parse(value)).length, 2, 'one close dismisses the full active rotation, not only the visible item');
    assert.ok(!value.includes('admin-jwt'));
    await nextPoll(); await clean();
    await navigate('/keys'); await navigate('/dashboard'); await clean();
    await refresh(() => page.reload()); await clean();
    await refresh(() => page.evaluate(() => {
      Object.defineProperty(document, 'hidden', { configurable: true, value: true });
      document.dispatchEvent(new Event('visibilitychange'));
      delete document.hidden;
      document.dispatchEvent(new Event('visibilitychange'));
    }));
    await clean();
    items[1].text = '更新后的活动';
    await nextPoll(); await time.waitFor();
    assert.equal(await banner.locator(':scope > span').textContent(), items[1].text, 'an edit to the same campaign is visible');
    await close.click(); await clean();
    items[1].id++;
    await nextPoll(); await time.waitFor();
    await close.click(); await clean();
    await navigate('/dashboard', 'user'); await time.waitFor();
    assert.equal(await banner.locator(':scope > span').textContent(), items[0].text, 'a different account sees all active campaigns');
    const switchUser = (id, suffix) => refresh(() => page.evaluate(jwt => {
      localStorage.setItem('auth_token', jwt);
      window.dispatchEvent(new StorageEvent('storage', { key: 'auth_token' }));
    }, `header.${Buffer.from(JSON.stringify({ user_id: id, exp: suffix })).toString('base64url')}.signature`));
    await switchUser(147, 1); await close.click(); await clean();
    assert.ok((await stored()).some(([key]) => /^helper:campaign-dismissed:u_[0-9a-f]{8}$/.test(key)));
    await switchUser(147, 2); await clean(); // Refreshed JWT, same account.
    await switchUser(148, 1); await time.waitFor();
    await page.evaluate(() => document.querySelector('aside').remove());
    await frames();
    assert.equal(await banner.count(), 0, 'a lone sticky header is not an authenticated app layout');
    const total = calls.length;
    await page.clock.fastForward(31000);
    assert.equal(calls.length, total, 'unmount stops the campaign poll');
    assert.deepEqual(errors, []);
    console.log('Native campaign banner regression passed', shots);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
