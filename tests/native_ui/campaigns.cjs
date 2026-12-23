/* Offline AppLayout.vue / AppHeader.vue fixture. Run with node tests/native_ui/campaigns.cjs. */
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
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
<style>
  * { box-sizing:border-box } body,h1 { margin:0 } h1 { font-size:18px }
  .sticky { position:sticky } .top-0 { top:0 } .z-30 { z-index:30 } .glass { background:white }
  .flex { display:flex } .items-center { align-items:center } .justify-between { justify-content:space-between }
  .h-16 { height:4rem } .relative { position:relative } main { min-height:240vh; padding:1rem }
  .table-page-layout, .custom-page-layout { height:calc(100vh - 64px - 4rem); }
  @media (min-width:1024px) { aside.sidebar + div { margin-left:16rem } main { padding:2rem } }
</style>
<link rel="stylesheet" href="/_helper/native.css"><script src="/_helper/native.js" defer></script></head>
<body><div id="app"><div class="min-h-screen bg-gray-50 dark:bg-dark-950"><aside class="sidebar"></aside>
<div class="relative min-h-screen transition-all duration-300 lg:ml-64">${header}
<main class="p-4 md:p-6 lg:p-8">概览</main></div></div></div></body></html>`;

(async () => {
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
      if (url === origin + '/_helper/api/session/revoke' && request.method() === 'POST') return route.fulfill({ status: 204 });
      if (url === origin + '/dashboard') return route.fulfill({ contentType: 'text/html', body: html });
      for (const name of ['native.js', 'native.css']) {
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
    assert.equal(await banner.locator('a, button, [role="link"], [role="button"], script, iframe').count(), 0);
    assert.equal(await page.evaluate(() => window.injected), undefined);
    const seconds = async () => Number((await time.innerText()).match(/00:00:(\d\d)/)?.[1]);
    const initial = await seconds();
    await page.clock.runFor(2100);
    assert.ok(initial <= 20 && await seconds() < initial, 'the visible countdown advances on server time');
    const first = await banner.elementHandle();
    for (const pathname of ['/keys', '/usage', '/dashboard', '/keys']) {
      await navigate(pathname);
      assert.equal(await banner.count(), 1);
      assert.ok(await first.evaluate(node => node.isConnected), 'SPA scans reuse the original banner');
    }
    await page.evaluate(markup => { document.querySelector('header').outerHTML = markup; }, header);
    await page.locator('header .helper-campaign-banner').waitFor();
    assert.equal(await banner.count(), 1);
    assert.equal(calls.length, 1, 'replacing the whole header does not start another fetch loop');
    await page.setViewportSize({ width: 1024, height: 760 });
    for (const layout of ['table-page-layout', 'custom-page-layout']) {
      await page.evaluate(layout => {
        const box = document.createElement('div');
        box.className = layout;
        document.querySelector('main').replaceChildren(box);
      }, layout);
      await frames();
      assert(await page.evaluate(() => document.querySelector('main > div').getBoundingClientRect().bottom <= innerHeight),
        `wrapping banners leave the ${layout} footer in the viewport`);
    }
    await page.evaluate(() => scrollTo(0, 500));
    for (const width of [1280, 320]) {
      await page.setViewportSize({ width, height: 700 });
      await frames();
      assert.ok(await banner.evaluate(node => {
        const bar = node.getBoundingClientRect(), nav = document.querySelector('header .h-16').getBoundingClientRect();
        const timer = node.querySelector('time').getBoundingClientRect();
        return scrollY > 0 && Math.abs(bar.top) < 1 && bar.bottom <= nav.top && timer.bottom <= bar.bottom &&
          timer.left >= 0 && timer.right <= innerWidth && document.documentElement.scrollWidth <= innerWidth;
      }), `sticky banner fits above the native controls at ${width}px`);
    }
    await page.clock.runFor(21000);
    await banner.waitFor({ state: 'detached' });
    assert.equal(calls.length, 1, 'expiry does not wait for another poll');
    assert.equal(await page.evaluate(() => document.documentElement.style.getPropertyValue('--helper-campaign-height')), '');
    await logout();

    items = [{ text: '社区问答夜开放报名', end_at: '2025-03-01T02:00:00Z' }];
    await navigate('/admin/dashboard', 'admin');
    await time.waitFor();
    await navigate('/admin/groups');
    assert.ok((await banner.innerText()).includes(items[0].text));
    assert.deepEqual(calls.slice(1), [['GET', 'Bearer fixture-admin-jwt']]);
    await logout();
    assert.equal(await banner.count(), 0, 'logout removes a live banner');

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
        await new Promise(resolve => { window.release = resolve; });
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
    assert.deepEqual(errors, []);
    console.log('Native campaign banner regression passed');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
