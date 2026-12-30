/* Offline browser regression for the real read-only gallery and portal. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { spawnSync, spawn } = require('node:child_process');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const guideTestAdmin = require('node:crypto').randomUUID();
const { chromium } = createRequire(path.join(root, 'ui/package.json'))(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');

async function startRealFeatureBackend(directory, parentOrigin) {
  const script = path.join(directory, 'real-feature-backend.py');
  await fs.writeFile(script, String.raw`
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path
import socket
import sys
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, str(Path(sys.argv[1]) / 'tests'))
import uvicorn
import helper.app as app_module
from helper.config import Config
from helper.store import Store
from helper.upstream import UpstreamError
from test_app import FakeMailer, FakeUpstream

class FixtureUpstream(FakeUpstream):
    async def request(self, method, path, *, params):
        assert (method, path) == ('GET', '/api/v1/admin/usage')
        return {'items': [{'id': 1, 'model': 'gpt-sample', 'created_at': params['start_date'] + 'T00:00:00+08:00',
                           'first_token_ms': 875, 'duration_ms': 1250}], 'total': 1}

    async def standard_user_mode(self, token, owner_id):
        return token == 'real-feature-user-jwt' and owner_id == 7

    async def profile(self, token):
        actors = {'real-feature-user-jwt': 7, 'real-feature-empty-jwt': 7, 'real-feature-admin-jwt': 99}
        if token not in actors:
            raise UpstreamError('Fixture browser login is invalid', 401)
        return await self.get_user(actors[token])

    async def available_groups(self, token):
        return {3} if token == 'real-feature-user-jwt' else set()

    async def available_group_rows(self, token, accept_language=None):
        self.group_language = accept_language
        # Like sub2api's user API: names come back in the interface language that was asked for.
        name = 'OpenAI 主力' + (f'（{accept_language}）' if accept_language else '')
        return [{'id': gid, 'name': name, 'platform': 'openai', 'status': 'active', 'is_exclusive': False,
                 'subscription_type': 'standard'} for gid in await self.available_groups(token)]

    async def benchmark_key(self, key_id, group_id):
        return 'fixture-model-key-never-rendered'

    async def list_groups(self):
        # Group four has no administrator model key: only an administrator's catalog says why.
        rows = await super().list_groups()
        rows[0] = {**rows[0], 'i18n': {'zh-CN': {'name': '中文主力分组'}}}  # a translated name the admin API returns unlocalised
        return rows + [{'id': 4, 'name': '禁止泄露分组', 'platform': 'anthropic', 'status': 'active'}]

    async def admin_model_keys(self):
        return [{'id': 3, 'group_id': 3, 'key': 'fixture-model-key-never-rendered'}]

    async def list_models(self, api_key):
        assert api_key == 'fixture-model-key-never-rendered'
        return [{'name': 'fixture-loopback-model'}, {'name': 'gpt-sample', 'efforts': ['low', 'high'], 'default': 'high'}]

    async def list_users(self):
        # Extra ordinary users keep the ranking fixture independent of the data in tests/test_app.py.
        return await super().list_users() + [
            {"id": 10, "username": "Carol", "email": "carol@example.test", "role": "user", "status": "active"},
            {"id": 11, "username": "Dave", "email": "dave@example.test", "role": "user", "status": "active"},
            {"id": 12, "username": "Erin", "email": "erin@example.test", "role": "user", "status": "disabled"},
            {"id": 13, "username": "Frank", "email": "frank@example.test", "role": "user", "status": "active"},
        ]

    async def user_breakdown(self, start_date, end_date, timezone=None):
        # user_id, requests, input, output, cache, total, actual_cost; deliberately unsorted.
        # Admin (99) leads on spend and tokens; Bob (8) uses more tokens than Alice (7) but spends less.
        # Erin (disabled) and the removed id must never appear.
        usage = [
            (8, 6400, 31000000, 2000000, 1000000, 34000000, 180.24),
            (12, 9900, 90000000, 9000000, 0, 99000000, 999.99),
            (7, 8200, 18345000, 4210000, 123456, 22555000, 245.8),
            (99, 5000, 50000000, 5000000, 0, 55000000, 500.0),
            (77, 100, 700000, 0, 0, 700000, 66.0),
            (13, 120, 300000, 20000, 0, 320000, 12.5),
            (10, 4100, 5120000, 1000000, 80000, 6200000, 128.6),
            (11, 900, 1500000, 250000, 0, 1750000, 77.25),
        ]
        return [{"user_id": user_id, "email": "user%d@example.test" % user_id, "requests": requests, "input_tokens": input_tokens,
                 "output_tokens": output_tokens, "cache_tokens": cache_tokens, "total_tokens": total_tokens, "actual_cost": cost,
                 "cost": cost * 2, "account_cost": cost / 10}
                for user_id, requests, input_tokens, output_tokens, cache_tokens, total_tokens, cost in usage]

async def generate(config, selection):
    return {'kind': 'html', 'content': '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 80"><circle id="real-fixture-art" cx="60" cy="40" r="30" fill="#14b8a6"/></svg>', 'mime': 'text/html'}

app_module.generate_artwork = generate
store = Store(str(Path(__file__).with_name('real-feature.db')))
config = Config(sub2api_url='http://127.0.0.1:9', sub2api_public_url=sys.argv[2],
                sub2api_admin_key='fixture-bound-admin-key', admin_token='${guideTestAdmin}',
                native_ui=False, db_path=str(Path(__file__).with_name('real-feature.db')))
from helper.pricing_catalog import PriceCatalog
# A loaded catalog with a URL: ensure() reports it available without fetching anything.
catalog = PriceCatalog('https://prices.example.test/models.json')
catalog.models = {'gpt-sample': {'input_cost_per_token': 1e-06, 'output_cost_per_token': 4e-06, 'cache_read_input_token_cost': 1e-07}}
catalog.loaded_at = 0.0
catalog.ttl = float('inf')
fixture_upstream = FixtureUpstream()
fixture_upstream.settings_data.update(allow_user_view_error_requests=True, channel_monitor_enabled=True,
    custom_menu_items=[{'id':'sub2api-helper-catalog', 'visibility':'user'}])
app = app_module.create_app(config, store=store, upstream=fixture_upstream, mailer=FakeMailer(), background=False, price_catalog=catalog)
store.set_setting('modules', {'benchmark': True, 'pricing': True, 'ranking': True, 'catalog': True, 'guide': True,
                              'operations': True, 'visibility': {'operations': 'user'}})
# An enabled reward rule gives the portal ranking its 预计奖励 column and statistics cutoff.
store.create('automations', {'name': 'Fixture monthly rewards', 'type': 'monthly_rewards', 'enabled': True, 'timezone': 'Asia/Shanghai', 'mode': 'automatic',
                             'rewards': [{'rank': 1, 'amount': 30}, {'rank': 2, 'amount': 20}, {'rank': 3, 'amount': 10}]})
config_runs = []
for group_id, name, model, effort, runs in [(3, '可见配置 A', 'fixture-loopback-model', 'high', 2),
                                            (3, '可见配置 B', 'fixture-peer-model', 'low', 3),
                                            (4, '禁止泄露分组', 'restricted-model', 'default', 1)]:
    created = app.state.gallery.create(group_id, {'name': name, 'model': model, 'key_id': group_id,
                                                  'api_format': 'chat',
                                                  'enabled': False, 'interval_minutes': 30, 'reasoning_effort': effort})
    config_runs.extend([created['group']['config_id']] * runs)
original_lifespan = app.router.lifespan_context

@asynccontextmanager
async def ready_lifespan(application):
    async with original_lifespan(application):
        for config_id in config_runs:
            await application.state.gallery.start(config_id)
            await asyncio.gather(*list(application.state.gallery._tasks.values()))
        yield

app.router.lifespan_context = ready_lifespan
sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sock.bind(('127.0.0.1', 0))
sock.listen(128)
print('PORT=' + str(sock.getsockname()[1]), flush=True)
uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', log_level='error', access_log=False, proxy_headers=False)).run(sockets=[sock])
`);
  let stderr = '';
  const child = spawn(process.env.HELPER_PYTHON_PATH || 'python3', [script, root, parentOrigin], { stdio: ['ignore', 'pipe', 'pipe'] });
  child.stderr.on('data', bytes => { stderr += bytes.toString(); });
  const port = await new Promise((resolve, reject) => {
    let stdout = '';
    const timeout = setTimeout(() => reject(new Error('Real feature fixture did not announce its port: ' + stderr)), 10000);
    child.stdout.on('data', bytes => { stdout += bytes.toString(); const match = stdout.match(/PORT=(\d+)/); if (match) { clearTimeout(timeout); resolve(Number(match[1])); } });
    child.once('error', error => { clearTimeout(timeout); reject(error); });
    child.once('exit', code => { clearTimeout(timeout); reject(new Error(`Real feature fixture exited ${code}: ${stderr}`)); });
  });
  const origin = `http://127.0.0.1:${port}`;
  const deadline = Date.now() + 10000;
  while (Date.now() < deadline) {
    try { const result = await fetch(origin + '/_helper/healthz'); if (result.ok) return { child, origin }; } catch (_) {}
    await new Promise(resolve => setTimeout(resolve, 30));
  }
  child.kill('SIGTERM');
  throw new Error('Real feature fixture failed startup: ' + stderr);
}

// Use a fresh browser context for the standalone reader. Keep admin requests outside it.
// A second visit by the same browser: unchanged text is revalidated to a 304, and neither the built-in
// pictures, the uploaded picture nor the scripts cross the network again. Page routes would switch the
// HTTP cache off in Chromium, so this uses a route-free page in its own context.
async function checkGuideCaching(browser, pageURL, apiURL, imageURL) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, serviceWorkers: 'block' });
  try {
    async function visit() {
      const page = await context.newPage();
      const client = await context.newCDPSession(page);
      await client.send('Network.enable');
      const urls = new Map(), cached = new Set(), statuses = new Map(), sizes = new Map();
      client.on('Network.requestWillBeSent', event => { if (/^https?:/.test(event.request.url)) urls.set(event.requestId, event.request.url); });
      client.on('Network.requestServedFromCache', event => cached.add(event.requestId));
      client.on('Network.responseReceived', event => statuses.set(event.requestId, event.response.status));
      client.on('Network.loadingFinished', event => sizes.set(event.requestId, event.encodedDataLength));
      await page.goto(pageURL);
      const reader = page.locator('[data-onb="reader"]');
      await reader.locator('[data-onb-chapter="keys"] [data-gh-step="reader"]').first().waitFor();
      await reader.locator('[data-onb-chapter="keys"] img').first().evaluate(image => image.decode());
      await reader.getByRole('tab', { name: /查找可用模型/ }).click();
      await reader.locator('[data-guide-zoom] img').last().evaluate(image => image.decode());
      await page.waitForTimeout(300);
      const entries = [...urls].map(([id, url]) => ({ url, cached: cached.has(id), status: statuses.get(id), bytes: sizes.get(id) || 0 }));
      await page.close();
      return entries;
    }
    const first = await visit();
    assert(first.some(entry => entry.url === imageURL && entry.status === 200), 'the first visit downloads the uploaded picture');
    const second = await visit();
    const network = entry => !entry.cached && entry.bytes > 0 && entry.status !== undefined;
    const fetched = second.filter(entry => network(entry) && entry.url !== pageURL && entry.url !== apiURL);
    assert.deepEqual(fetched.map(entry => `${entry.status} ${new URL(entry.url).pathname}`), [], 'scripts, styles and pictures come from the cache on a repeat visit');
    const text = second.find(entry => entry.url === apiURL);
    // Chromium reports a revalidated entry under its stored status, so the proof is the bytes on the wire.
    assert(text.bytes < 1000 && first.find(entry => entry.url === apiURL).bytes > 5000, `an unchanged guide is revalidated, not downloaded again (${text.bytes} bytes)`);
    assert(!second.some(entry => entry.url === imageURL && network(entry)), 'the uploaded picture is not downloaded again');
    assert(second.filter(entry => /\/guides\/[a-z-]+\.webp\?v=[0-9a-f]{12}$/.test(entry.url)).length >= 1, 'built-in pictures use the versioned address');
  } finally {
    await context.close();
  }
}

// The keys chapter's second step carries Markdown the administrator saved verbatim. Every reader
// (public, signed-in, phone, dark) must render the same safe subset: paired markers become
// bold/italic/code/list nodes, everything else stays text, never a script, an image or an anchor.
async function assertMarkdownStep(step, label) {
  await step.locator('.onb-md').waitFor();
  assert.deepEqual(await step.locator('strong').allTextContents(), ['名称', '遮住'], `${label}: paired ** renders bold, inside paragraphs and list items alike`);
  assert.deepEqual(await step.locator('em').allTextContents(), ['分组'], `${label}: paired single asterisks render italic`);
  assert.deepEqual(await step.locator('code').allTextContents(), ['sk-demo', '*'], `${label}: backticks render inline code, asterisks inside stay literal`);
  assert.deepEqual(await step.locator('ul.onb-md-list li').allTextContents(), ['遮住密钥', '命令 * 原样'], `${label}: dash lines become one unordered list`);
  assert.deepEqual(await step.locator('ol.onb-md-list li').allTextContents(), ['第一步', '第二步'], `${label}: numbered lines become one ordered list`);
  assert.equal(await step.locator('script').count(), 0, `${label}: raw HTML never becomes an element`);
  assert.equal(await step.locator('img').count(), 0, `${label}: image syntax never builds a request`);
  assert.equal(await step.locator('a').count(), 0, `${label}: link syntax never builds an anchor`);
  const text = await step.textContent();
  for (const verbatim of ['<script>alert("x")</script>', '![图](https://evil.example.test/x.png)', '[链接](https://evil.example.test)', '未闭合 **标记', '2 * 3 * 4', '***三星***', '跨行 **标记\n换行后** 保持原文']) {
    assert(text.includes(verbatim), `${label}: unsupported or unclosed syntax stays verbatim: ${verbatim}`);
  }
}

async function checkPublicGuide(browser, backendOrigin, siteOrigin, guideAuth, handbookDoc, uploadId) {
  const pageURL = backendOrigin + '/_helper/guide';
  const apiURL = backendOrigin + '/_helper/api/public/guide';
  const imageURL = `${apiURL}/images/${uploadId}`;
  const loginURL = siteOrigin + '/login';
  const modulesURL = backendOrigin + '/_helper/api/admin/modules';
  async function readModules() {
    const response = await fetch(modulesURL, { headers: guideAuth });
    assert.equal(response.status, 200);
    return response.json();
  }
  const initial = await readModules();
  assert.equal(initial.guide, true);
  assert.equal(initial.guide_public, false, 'enabling the guide menu alone must not publish it');
  async function toggle(enabled) {
    const headers = { ...guideAuth, 'Content-Type': 'application/json' };
    if (enabled) {
      const draft = await fetch(backendOrigin + '/_helper/api/admin/guide', { headers: guideAuth });
      headers['If-Match'] = draft.headers.get('etag');
      assert.deepEqual((await draft.json()).document, handbookDoc);
    }
    const result = await fetch(modulesURL, { method: 'PUT', headers, body: JSON.stringify({ guide_public: enabled }) });
    assert.equal(result.status, 200);
    assert.deepEqual(await readModules(), { ...initial, guide_public: enabled }, 'the dedicated switch preserves all menu settings');
  }

  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, colorScheme: 'light', serviceWorkers: 'block' });
  try {
    const traffic = [], errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => { if (/^https?:/.test(request.url())) traffic.push(request); });
    await page.route(url => /^https?:$/.test(url.protocol) && url.origin !== backendOrigin, route => route.abort());
    async function assertClosed() {
      assert.equal((await page.goto(pageURL)).status(), 404, 'the standalone page is not published');
      for (const url of [apiURL, imageURL]) assert.equal((await page.request.get(url)).status(), 404, 'a saved public API link must also close');
    }
    await assertClosed();
    await toggle(true);
    for (const suffix of ['', `/images/${uploadId}`]) {
      const portal = await page.request.get(backendOrigin + '/_helper/api/portal/guide' + suffix);
      assert.equal(portal.status(), 401, 'publishing does not make the portal route anonymous');
    }
    const [guideResponse, navigation] = await Promise.all([page.waitForResponse(apiURL), page.goto(pageURL)]);
    assert.equal(navigation.status(), 200);
    assert.equal(guideResponse.status(), 200);
    const payload = await guideResponse.json();
    assert.deepEqual(payload.document, handbookDoc);
    assert.equal(payload.login_url, loginURL, 'the login destination is from the configured public site, not the request host');
    const reader = page.locator('[data-onb="reader"]');
    const firstTitle = reader.locator('[data-onb-chapter="keys"] .onb-panel-title');
    await firstTitle.waitFor();
    assert.equal(await page.title(), '使用前必读');
    await page.locator('header').getByRole('link').filter({ hasText: /登录/ }).waitFor();
    assert.deepEqual(await page.locator('a[href]').evaluateAll(nodes => nodes.map(node => node.href)), [loginURL], 'no personal shortcuts, including in hidden chapters');
    assert.equal(await reader.getByRole('tab').count(), 5);
    const lightTitleColor = await firstTitle.evaluate(node => getComputedStyle(node).color);
    await reader.locator('[data-onb-chapter="keys"] [data-gh-step="reader"]').first().waitFor();
    assert(!traffic.some(request => request.url() === imageURL), 'a referenced upload is not fetched on entry');
    const publicMarkdownStep = reader.locator('[data-onb-chapter="keys"] [data-gh-step="reader"]').nth(1);
    await assertMarkdownStep(publicMarkdownStep, 'public guide');
    assert(!traffic.some(request => /evil\.example\.test/.test(request.url())), 'verbatim URL syntax never reaches the network');
    assert.deepEqual(errors, [], 'malicious markdown text throws no script error');

    const [picture] = await Promise.all([page.waitForResponse(imageURL), reader.getByRole('tab', { name: /查找可用模型/ }).click()]);
    assert.equal(picture.status(), 200);
    const { src } = await picture.json();
    assert.ok(typeof src === 'string' && src.startsWith('data:image/webp;base64,'));
    const thumbnail = reader.locator(`[data-guide-zoom="${uploadId}"] img`);
    await thumbnail.scrollIntoViewIfNeeded();
    await thumbnail.evaluate(image => image.decode());
    assert.ok(await thumbnail.evaluate((image, src) => image.src === src && image.naturalWidth > 0, src));
    await thumbnail.click();
    const zoom = page.getByRole('dialog', { name: '查看大图' });
    await zoom.getByRole('img').evaluate(image => image.decode());
    await page.keyboard.press('Escape');
    await zoom.waitFor({ state: 'hidden' });

    await page.setViewportSize({ width: 390, height: 812 });
    await page.emulateMedia({ colorScheme: 'dark' });
    await page.reload();
    const picker = reader.getByRole('combobox', { name: '选择章节' });
    await picker.waitFor();
    assert.notEqual(await firstTitle.evaluate(node => getComputedStyle(node).color), lightTitleColor, 'the reader follows the OS dark preference without a theme URL');
    await assertMarkdownStep(reader.locator('[data-onb-chapter="keys"] [data-gh-step="reader"]').nth(1), 'public guide phone dark');
    await picker.selectOption('4');
    await reader.locator('[data-onb-chapter="errors"]').getByRole('heading', { name: /400 \/ 404/ }).waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'the standalone reader fits a phone');

    for (const request of traffic) {
      const url = new URL(request.url());
      assert.equal(url.origin, backendOrigin);
      assert(request.method() === 'GET' && (request.url() === pageURL || request.url() === apiURL || request.url() === imageURL ||
        url.pathname.startsWith('/_helper/static/') || url.pathname === '/favicon.ico'), 'only public guide reads and local assets are allowed: ' + url.pathname);
      assert(![...url.searchParams.keys()].some(key => /token|jwt|session|user_id/i.test(key)));
      const headers = await request.allHeaders();
      for (const key of ['authorization', 'x-portal-session', 'x-api-key', 'referer']) assert(!headers[key], `anonymous ${url.pathname} must not send ${key}`);
    }
    assert.deepEqual(errors, []);
    await checkGuideCaching(browser, pageURL, apiURL, imageURL);
    await toggle(false);
    await assertClosed();
  } finally {
    await page.close();
  }
}

(async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-gallery-ui-'));
  const cssInput = path.join(directory, 'input.css'), cssFile = path.join(directory, 'native.css');
  const sources = await Promise.all(['upstream.css', 'adapters.css', 'accents.css'].map(name => fs.readFile(path.join(root, 'ui', name), 'utf8')));
  await fs.writeFile(cssInput, sources.join('\n'));
  const compiled = spawnSync(process.execPath, [path.join(root, 'ui/node_modules/tailwindcss/lib/cli.js'), '-i', cssInput, '-c', path.join(root, 'ui/tailwind.config.js'), '-o', cssFile, '--minify'], { encoding: 'utf8' });
  assert.equal(compiled.status, 0, compiled.stderr);
  let empty = false, noWorks = false, fail = false, onlyFirst = false, rankingCutoff = 0, leaks = 0;
  const calls = [], callQueries = [], portalLocales = [], modelQueries = [], catalogViews = [], feedQueries = [], previewBatches = [], feedAnswers = [];
  let feedProblem = '', nextAt = null, taskStatus = 'queued', manyRows = false, newFirst = false;
  let quickCatalog = null;
  const feedPath = '/_helper/api/portal/gallery/feed';
  const revisionOf = data => require('node:crypto').createHash('sha256').update(JSON.stringify(data)).digest('hex');
  const positiveId = id => Number.isSafeInteger(id) && id > 0;
  const revisionOKQuery = value => typeof value === 'string' && /^[a-f0-9]{64}$/i.test(value);
  let realBackendOrigin = '', liveIngress = false, realBackend;
  const fixtureCreatedAt = Date.now();
  const configs = [
    { config_id: 1, group_id: 11, name: '白鹭单车', model: 'fixture-html', reasoning_effort: 'high' },
    { config_id: 2, group_id: 11, name: '月夜纸船', model: 'fixture-svg', reasoning_effort: 'low' },
    { config_id: 3, group_id: 12, name: '失败示例', model: 'fixture-failed', reasoning_effort: 'default' },
    { config_id: 4, group_id: 13, name: '等待参与', model: 'fixture-queued', reasoning_effort: 'medium' },
    ...Array.from({length: 32}, (_, i) => ({ config_id: 5 + i, group_id: 11, name: `屏外作品 ${i}`, model: `extra-${i}`, reasoning_effort: 'default' })),
  ];
  const sharedPrompt = '请用 HTML 或 SVG 生成一幅自然主题作品。\n<img src=x onerror=alert(1)> 仅为同轮提示词文本';
  const validInlineImage = 'data:image/gif;base64,' + Buffer.from('47494638396101000100800000000000ffffff21ff0b4e45545343415045322e30030100000021f904000a0000002c000000000100010000020244010021f904000a0000002c00000000010001000002024c01003b', 'hex').toString('base64');
  // This carries a PNG signature but is not decodable, exercising the actual
  // browser decoder rather than just a MIME/base64 check for historical HTML.
  const corruptInlineImage = 'data:image/png;base64,' + Buffer.from('89504e470d0a1a0a0000', 'hex').toString('base64');
  const html = '<style>@keyframes fly{from{transform:translateX(0)}to{transform:translateX(40px)}}body{background:#ecfeff}.scene{height:100vh;display:grid;place-items:center}#bird{width:70px;height:40px;background:#14b8a6;border-radius:50%;animation:fly .3s linear infinite alternate}</style><main class="scene"><div id="bird"></div></main><script>parent.PWNED=1;fetch("/leak")</script><img src="/leak" onerror="parent.PWNED=2"><img src="/old-asset.png" alt="旧图"><img src="' + corruptInlineImage + '" alt="损坏内嵌图"><picture><source srcset="/old-asset.png"><img id="valid-inline-image" src="' + validInlineImage + '" srcset="/old-asset.png 2x" alt="有效内嵌动图"></picture>';
  const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 240"><rect width="320" height="240" fill="#0f172a"/><circle id="moon" cx="230" cy="60" r="30" fill="#fef3c7"/><path id="boat" d="M60 155L155 120L225 155Z" fill="#14b8a6"/><text x="25" y="210" fill="white">月夜纸船</text></svg>';
  const oldEmptyArtwork = '<title>标题不是正文</title><style>main{width:200px;height:200px}</style><main></main>';
  function work(configId, n) {
    const { config_id, group_id, name, model, reasoning_effort } = configs[configId - 1];
    const failed = configId === 3;
    return { id: configId * 100 + n, config_id, group_id, round_id: 50 - n,
      title: failed ? '失败作品' : n === -1 ? '新完成的作品' : `${name} ${n + 1}`, model, reasoning_effort, status: failed ? 'failed' : 'success',
      created_at: new Date(fixtureCreatedAt - n * 60000).toISOString(), latency_ms: failed ? null : 1200 + n, kind: 'html', mime: 'text/html',
      ...(failed ? { error: 'Fixture generation failed.' } : { content: configId === 1 ? n === 0 ? html : n === 4 ? oldEmptyArtwork : '<style>body{background:#ccfbf1}</style><h2>静态作品</h2>' : svg }) };
  }
  function summaryWork(configId, n) {
    const {content, ...item} = work(configId, n);
    return {...item, has_preview: !!content};
  }
  const visibleConfigs = () => empty || noWorks ? [] : onlyFirst ? [1] : manyRows ? configs.map(c => c.config_id) : [1, 2, 3, 4];
  function visibleWork(configId, workId) {
    const n = workId - configId * 100;
    if (!visibleConfigs().includes(configId) || n < (configId === 1 && newFirst ? -1 : 0) || n > (configId === 1 ? 4 : configId === 2 ? 3 : 0) ||
        (configId === 4 && taskStatus !== 'success')) return null;
    return work(configId, n);
  }
  function feedItem(configId, summary = true) {
    const config = configs[configId - 1];
    const build = summary ? summaryWork : (cid, n) => {
      const full = work(cid, n);
      return { ...full, ...(full.content !== undefined ? { preview: full.content } : {}) };
    };
    const item = {
      ...config,
      status: configId === 4 ? taskStatus : configId === 3 ? 'failed' : 'success',
      created_at: new Date(fixtureCreatedAt).toISOString(), round_id: 50,
      group_name: ['OpenAI 主力', 'Gemini 备用', 'Antigravity'][config.group_id - 11],
      platform: ['openai', 'gemini', 'antigravity'][config.group_id - 11],
      history: configId === 1 ? Array.from({ length: 6 }, (_, n) => build(1, n + 1)) : configId === 2 ? Array.from({ length: 3 }, (_, n) => build(2, n + 1)) : [],
    };
    if (configId !== 4 || taskStatus === 'success') item.work = build(configId, configId === 1 && newFirst ? -1 : 0);
    if (configId === 1 && newFirst) item.history.unshift(build(configId, 0));
    // Even a malformed feed cannot splice a same-group sibling's work into this history.
    if (configId === 2) item.history.unshift(build(1, 1));
    return item;
  }
  // A feed summary states only metadata plus a preview flag; its revision covers exactly what a
  // reader may see, so identical snapshots keep it stable and hidden or changed rows move it.
  function feedPayload(summary) {
    const ids = visibleConfigs();
    const deadline = nextAt && Date.parse(nextAt) > Date.now() ? nextAt : null;
    const items = ids.map(id => feedItem(id, summary));
    const revision = revisionOf({ items, next_at: deadline });
    return { items, deadline, revision };
  }
  function summaryResponse() {
    const { items, deadline, revision } = feedPayload(true);
    return { body: { items, next_at: deadline, timezone: 'Asia/Shanghai', revision }, revision };
  }
  // The portal ranking contract: the current calendar month in the rule timezone. Rows 21-25 request
  // most but spend least, so a column sort has to happen over the whole list before the page is cut.
  const shanghaiNow = () => Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(new Date()).map(({ type, value }) => [type, value]));
  let rankingAdmins = true, pendingClaims = [], economical = { enabled: false };
  function rankingContract({ year, month, day }, noRows, mode, cutoff) {
    const last = new Date(Date.UTC(Number(year), Number(month), 0)).getUTCDate();
    return { start_date: `${year}-${month}-01`, end_date: `${year}-${month}-${day}`, timezone: 'Asia/Shanghai', truncated: Boolean(cutoff),
      ranking_admins: rankingAdmins, my_claims: pendingClaims, claim_ttl_days: 7, economical,
      ranking: noRows ? [] : Array.from({ length: cutoff || 25 }, (_, index) => { const rank = index + 1; return { rank, label: `${String.fromCharCode(97 + index)}a***@example.test`, is_me: rank === 7, requests: rank > 20 ? 9000 + rank : rank * 37,
        input_tokens: (25 - rank) * 1000000, output_tokens: (25 - rank) * 100000, cache_tokens: 0, total_tokens: (25 - rank) * 1100000, actual_cost: 1000 - rank * 10,
        unit_price: rank === 25 ? null : rank === 24 ? '0.000000' : ((24 - rank) * 0.5).toFixed(6),
        ...(rank === economical.leader?.rank ? { ...economical.leader, is_economical: true } : {}),
        reward: rank <= 3 && rank !== cutoff ? ['30.00', '20.00', '10.00'][index] : null, ...(rank === cutoff ? { tentative: true } : {}) }; }),
      rewards: mode ? { rewards: [{ rank: 1, amount: '30.00' }, { rank: 2, amount: '20.00' }, { rank: 3, amount: '10.00' }], timezone: 'Asia/Shanghai', mode,
        settlement_at: `${year}-${month}-${String(last).padStart(2, '0')}T23:59:59+08:00` } : null };
  }
  // The server's money text: up to eight decimals, trailing zeros dropped, never fewer than two.
  const moneyText = value => { const [whole, fraction] = Math.abs(value).toFixed(8).split('.'); const kept = fraction.replace(/0+$/, '').padEnd(2, '0'); return `${value < 0 ? '-' : ''}${whole}.${kept}`; };
  // One judged row under the test basis of 10 credits per ¥1 and ¥7.20 per US$1: 72 credits against a US$1.25
  // reference read 本站折算价 ¥7.20 ｜ 官方标准价 ¥9.00 ｜ 比官方便宜 ¥1.80（20%）. Amounts are strings, the share
  // is in percent with two decimals, and there is none against a zero reference.
  function judged(paid, usd, source = 'catalog') {
    const site = paid / 10, reference = usd * 7.2, difference = site - reference;
    return { source, status: 'ok', site_cny: moneyText(site), reference_usd: moneyText(usd), reference_cny: moneyText(reference), difference_cny: moneyText(difference),
      percent: reference ? (difference / reference * 100).toFixed(2) : null };
  }
  const unjudged = (status, source = null) => ({ source, status, site_cny: null, reference_usd: null, reference_cny: null, difference_cny: null, percent: null });
  // The 模型价格统计 contract: one row per model with the reference unit prices (public, or the administrator's
  // entered ones for a model the catalog lacks), the paid unit prices derived from the observed multiplier
  // (still sent by the server, shown nowhere), and the server's comparison of the same usage. The totals are
  // deliberately not the sum of the rows: the view
  // formats the server's numbers and never adds up the page on screen. Without a named standard group the server
  // judges nothing (scope), and a legacy answer carries no comparison at all.
  function pricingContract(count, mode = 'standard') {
    const price = (input, output, cacheRead = null, cacheWrite = null) => ({ input, output, cache_read: cacheRead, cache_write: cacheWrite });
    const paidPrice = (units, multiplier) => units && Number.isFinite(multiplier) ? Object.fromEntries(Object.entries(units).map(([key, value]) => [key, value === null ? null : Number((value * multiplier).toFixed(6))])) : null;
    const special = [
      { model: 'gpt-sample', paid: 72, usd: 1.25, units: price(2, 8, 0.2), multiplier: 0.5 },
      { model: 'fixture-model-01', paid: 125, usd: 1.25, units: price(2, 8, 0.2), multiplier: 1.5 },
      { model: 'fixture-model-02', paid: 90, usd: 1.25, units: price(2, 8, 0.2), multiplier: 1 },
      { model: 'fixture-model-03', paid: 20, usd: 0, units: price(0, 0, 0), multiplier: 0.5 },
      { model: 'custom-model', paid: 15, usd: 2 / 7.2, units: price(8, 8), multiplier: 0.75, source: 'custom' },
      { model: 'unpriced-model', status: 'unpriced', paid: 48, multiplier: 0.5 },
      // Cache writes were used but the reference states no cache-write price: excluded whole, never partly summed.
      { model: 'partial-model', status: 'incomplete', paid: 46, units: price(2, 8, 0.2), multiplier: 0.5, usage: { cache_write_tokens: 400000 } },
      { model: 'broken-model', status: 'invalid', paid: null, usd: 1.25, units: price(2, 8, 0.2) },
      { model: 'tiny-model', paid: 0.0022, usd: 0.000075, units: price(2, 8, 0.2), multiplier: 0.5 },
    ];
    const models = Array.from({ length: count }, (_, index) => {
      const item = index === count - 1 ? { model: 'private-finetune', status: 'unpriced', paid: 30 } : special[index]
        || { model: `fixture-model-${String(index).padStart(2, '0')}`, paid: 10 + index, usd: 1 + index / 10, units: price(2, 8, 0.2), multiplier: 0.25 + index * 0.05 };
      const { model, status = 'ok', source = item.units ? 'catalog' : null, multiplier = null, usage = {} } = item;
      // "scope": the request named no standard group, so the server judges nothing; "subscription" names a
      // subscription group, which it also judges nothing of; "no-basis" keeps the USD estimate only.
      const comparison = mode === 'scope' || mode === 'subscription' ? unjudged('scope', source)
        : status === 'ok' && item.usd !== undefined ? judged(item.paid, item.usd, source) : unjudged(status, source);
      if (comparison.status !== 'ok') {
        const mixed = comparison.status === 'scope';
        comparison.missing = {};
        if (mixed || item.paid == null) comparison.missing.site_cny = mixed ? (mode === 'scope' ? '请选择按量分组' : '订阅额度不可折算') : '扣费数据无效';
        else comparison.site_cny = moneyText(item.paid / 10);
        if (item.usd != null) Object.assign(comparison, { reference_usd: moneyText(item.usd), reference_cny: moneyText(item.usd * 7.2) });
        else comparison.missing.reference_cny = status === 'incomplete' ? '缺少已用 Token 类别的单价' : '未收录参考价';
      }
      const tokenUsage = { input_tokens: 1234567 - index * 1000, output_tokens: 234567, cache_read_tokens: 34567, cache_write_tokens: 0, ...usage };
      return { model, requests: 1000 - index * 10, ...tokenUsage, total_tokens: Object.values(tokenUsage).reduce((sum, value) => sum + value, 0),
        cost: item.units ? 100 : 0, actual_cost: item.paid, multiplier, official: source === 'custom' ? null : item.units, ...(source === 'custom' ? { custom: item.units } : {}),
        actual: paidPrice(item.units, multiplier), price_source: source, comparison };
    });
    if (mode === 'legacy') return models.map(({ comparison, ...row }) => row);
    const official = { rows: 20, actual_cost: '1000.00', reference_usd: '180.00', site_cny: '100.00', reference_cny: '1296.00', difference_cny: '-1196.00', percent: '-92.28' };
    const custom = { rows: 1, actual_cost: '15.00', reference_usd: '0.2778', site_cny: '1.50', reference_cny: '2.00', difference_cny: '-0.50', percent: '-25.00' };
    const scoped = mode === 'scope' || mode === 'subscription';
    // Totals exist only for the sources that have a judged row, as on the server.
    const comparison = { basis: { credits_per_cny: '10', cny_per_usd: '7.20', effective_at: '2026-12-01T08:00:00+08:00' }, reference_at: '2026-11-28T02:00:00+00:00',
      official: scoped ? null : official, custom: scoped || !models.some(row => row.comparison.source === 'custom') ? null : custom,
      excluded: scoped ? models.length : models.filter(row => row.comparison.status !== 'ok').length, scope: mode === 'subscription' ? 'subscription' : scoped ? 'mixed' : 'standard' };
    if (!scoped && count === 3) comparison.excluded_usage = { actual_cost: '30.00', site_cny: '3.00' };
    if (mode === 'no-basis') {
      comparison.basis = null;
      for (const { comparison: cmp } of models) {
        cmp.missing ??= {};
        if (cmp.status === 'ok') cmp.status = 'no_basis';
        if (cmp.site_cny != null) cmp.missing.site_cny = '未设额度兑换率';
        if (cmp.reference_usd != null) cmp.missing.reference_cny = '未设美元汇率';
        Object.assign(cmp, { site_cny: null, reference_cny: null, difference_cny: null, percent: null });
      }
      for (const totals of [comparison.official, comparison.custom].filter(Boolean)) Object.assign(totals, { site_cny: null, reference_cny: null, difference_cny: null, percent: null });
    }
    return { models, comparison, summary: pricingSummary(models, comparison) };
  }
  function pricingSummary(models, comparison) {
    return { rows: models.length, unpriced: models.filter(row => !row.price_source).length,
      estimated: models.filter(row => row.comparison.status === 'incomplete').length,
      actual_cost: moneyText(Number(comparison.official?.actual_cost || 0) + Number(comparison.custom?.actual_cost || 0)),
      net: null, coverage: 'ok' };
  }
  // Both sessions receive the same balance usage, original-price platform totals and group allocations.
  function allocationContract(group, rolling) {
    const full = group === '1';
    const models = full ? [{ model: 'group-sample', requests: 1200, input_tokens: 600000000, output_tokens: 0,
      cache_read_tokens: 0, cache_write_tokens: 0, total_tokens: 600000000, cost: 6000, actual_cost: 3100,
      multiplier: 0.516667, price_source: 'catalog', official: { input: 10 }, comparison: judged(3100, 6000) }] : [];
    const comparison = { basis: { credits_per_cny: '10', cny_per_usd: '7.20' }, scope: 'standard', excluded: 0,
      official: full ? { ...models[0].comparison, actual_cost: '3100.00', rows: 1 } : null, custom: null };
    const allocations = (first, second) => [
      { group_id: 1, group_name: 'OpenAI 主力', current: true, percent: first[0], amount_cny: first[1] },
      { group_id: 2, group_name: 'Claude 专线', current: false, percent: second[0], amount_cny: second[1] },
    ];
    const group_estimate = !rolling || !full ? null : { source: 'paid', credits_per_cny: '10', monthly_cny: '300.00',
      standard_credits: '6000.00', actual_credits: '3100.00', actual_cny: '310.00', break_even_multiplier: '0.5', suggested_multiplier: '0.5',
      effective_multiplier: '0.516667', lower_multiplier: null, upper_multiplier: null, fee_comparison: '>',
      difference_cny: '10.00', coverage_percent: '103.33', status: 'balanced', reason: '', cost_breakdown: [
        { platform: 'openai', name: 'OpenAI', annual: true, entries: 1, paid_cny: '4800.00', monthly_cny: '400.00',
          allocations: allocations(['60', '240.00'], ['40', '160.00']) },
        { platform: 'gemini', name: 'Gemini', annual: false, entries: 2, paid_cny: '80.00', monthly_cny: '80.00',
          allocations: allocations(['75', '60.00'], ['25', '20.00']) },
      ] };
    return { models, comparison, summary: pricingSummary(models, comparison), group_estimate };
  }
  // A smaller set of comparison edge cases, including a missing payment. No raw console diagnostics.
  function comparisonCases(group) {
    const price = input => ({ input, output: null, cache_read: null, cache_write: null });
    const base = { requests: 1200, input_tokens: 1000000, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0, total_tokens: 1000000 };
    const rows = [
      { model: 'catalog-model', ...base, cache_write_tokens: 500000, total_tokens: 1500000, cost: 2, actual_cost: 6, multiplier: 3, official: price(2), actual: price(6),
        price_source: 'catalog', comparison: unjudged('incomplete', 'catalog') },
      { model: 'custom-model', ...base, cost: 8, actual_cost: 6, multiplier: 0.75, official: null, custom: price(8), actual: price(6),
        price_source: 'custom', comparison: { source: 'custom', status: 'ok', site_cny: '0.60', reference_usd: '8.00', reference_cny: '57.60', difference_cny: '-57.00', percent: '-98.96' } },
      { model: 'break-even', ...base, cost: 1.5, actual_cost: 1.5, multiplier: 1, official: price(1.5), actual: price(1.5),
        price_source: 'catalog', comparison: { source: 'catalog', status: 'ok', site_cny: '0.15', reference_usd: '1.50', reference_cny: '10.80', difference_cny: '-10.65', percent: '-98.61' } },
      // A free reference still compares: dear by the whole site price, with no share against zero.
      { model: 'free-tier', ...base, cost: 1, actual_cost: 1, multiplier: 1, official: price(0), actual: price(0),
        price_source: 'catalog', comparison: { source: 'catalog', status: 'ok', site_cny: '0.10', reference_usd: '0.00', reference_cny: '0.00', difference_cny: '0.10', percent: null } },
      { model: 'unpriced', ...base, cost: 5, actual_cost: 0, multiplier: 0, official: null, actual: null, price_source: null, comparison: unjudged('unpriced') },
      // Upstream usage fields were missing: no verdict, and never a zero payment.
      { model: 'broken', ...base, cost: 3, actual_cost: null, multiplier: null, official: price(2), actual: null, price_source: 'catalog', comparison: unjudged('invalid', 'catalog') },
    ];
    const custom = { rows: 1, actual_cost: '6.00', reference_usd: '8.00', site_cny: '0.60', reference_cny: '57.60', difference_cny: '-57.00', percent: '-98.96' };
    rows[0].comparison = { ...rows[0].comparison, site_cny: '0.60', missing: { reference_cny: '缺少已用 Token 类别的单价' } };
    rows[4].comparison = { ...rows[4].comparison, site_cny: '0.00', missing: { reference_cny: '未收录参考价' } };
    rows[5].comparison = { ...rows[5].comparison, reference_usd: '2.00', reference_cny: '14.40', missing: { site_cny: '扣费数据无效' } };
    const full = group === '1', subset = group === '2';
    if (!group) for (const row of rows) {
      Object.assign(row, { actual: null, multiplier: null });
      Object.assign(row.comparison, { status: 'scope', site_cny: null, difference_cny: null, percent: null,
        missing: { ...row.comparison.missing, site_cny: '请选择按量分组' } });
    }
    const comparison = { basis: { credits_per_cny: '10', cny_per_usd: '7.20', effective_at: '2026-12-01T08:00:00+08:00' }, reference_at: '2026-11-28T02:00:00+00:00',
      official: full ? { rows: 2, actual_cost: '2.50', reference_usd: '1.50', site_cny: '0.25', reference_cny: '10.80', difference_cny: '-10.55', percent: '-97.69' } : null,
      custom: full ? custom : null, excluded: full ? 3 : subset ? 1 : rows.length, scope: group ? 'standard' : 'mixed' };
    const models = subset ? rows.slice(0, 1) : rows;
    return { models, comparison, summary: pricingSummary(models, comparison) };
  }
  // The 可用模型 contract: per-group gateway listings plus what the public catalog states, with the
  // administrator's entered price where the catalog has none. Never a site price. The first model's levels still
  // carry `none` and a default of `none`: the page must publish neither, whichever source states them.
  const catalogContract = (changes = {}) => ({ catalog: true, prices: true, updated_at: new Date().toISOString(), groups: [
    { id: 3, name: 'OpenAI 主力', platform: 'openai', status: 'ok', stale: false, models: [
      { name: 'gpt-5.2', known: true, mode: 'responses', input_modalities: ['text', 'image'], output_modalities: ['text'],
        reasoning: { supported: true, efforts: ['none', 'low', 'medium', 'high', 'xhigh'], default: 'high' }, context_tokens: 400000, max_output_tokens: 128000,
        price: { input: 1.25, output: 10, cache_read: 0.125, cache_write: null }, price_source: 'catalog' },
      { name: 'claude-opus-4-5', known: true, mode: 'chat', input_modalities: ['text', 'image'], output_modalities: [],
        reasoning: { supported: true, efforts: null, default: null }, context_tokens: 200000, max_output_tokens: 64000,
        price: { input: 5, output: 25, cache_read: 0.5, cache_write: 3.75 }, price_source: 'catalog' },
      // Entered by the administrator because the public catalog has no price: labelled, and no capability guessed.
      { name: 'enterprise-ft', known: false, mode: null, input_modalities: [], output_modalities: [], reasoning: null, context_tokens: null, max_output_tokens: null,
        price: { input: 3, output: 12, cache_read: null, cache_write: null }, price_source: 'custom' },
      { name: 'private-finetune', known: false, mode: null, input_modalities: [], output_modalities: [], reasoning: null, context_tokens: null, max_output_tokens: null,
        price: null, price_source: null },
    ] },
    { id: 5, name: 'Gemini 备用', platform: 'gemini', status: 'empty', stale: false, models: [] },
    { id: 4, name: 'Claude 专线', platform: 'anthropic', status: 'unavailable', stale: false, models: [] },
  ], ...changes });
  // The same groups while the public catalog cannot be read: no capability column, and only an entered price.
  const catalogOutage = (withCustom = true) => ({ catalog: false, prices: true, updated_at: null, groups: [
    { ...catalogContract().groups[0], models: catalogContract().groups[0].models.map(model => ({ ...model, known: false, mode: null, input_modalities: [], output_modalities: [], reasoning: null, context_tokens: null, max_output_tokens: null,
      price: model.price_source === 'custom' && withCustom ? model.price : null, price_source: model.price_source === 'custom' && withCustom ? 'custom' : null })) },
  ] });
  let catalogBody = catalogContract();
  let pricingMode = 'standard';
  const rankingRows = scope => scope.locator('tbody tr').evaluateAll(rows => rows.map(row => {
    const cells = [...row.querySelectorAll('td')].map(cell => cell.textContent.trim());
    return { rank: cells[0], user: cells[1], numbers: cells.slice(2, 8), unitPrice: cells[8], reward: cells[9] };
  }));
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (url.pathname === '/real-menu') {
      const childOrigin = url.searchParams.get('mode') === 'same' ? `http://${req.headers.host}` : realBackendOrigin;
      const token = ({ user: 'real-feature-user-jwt', empty: 'real-feature-empty-jwt', admin: 'real-feature-admin-jwt', invalid: 'forged-browser-jwt' })[url.searchParams.get('auth')] || '';
      const source = new URL('/_helper/features/' + (url.searchParams.get('feature') || 'benchmark'), childOrigin);
      if (token) source.searchParams.set('token', token);
      source.searchParams.set('user_id', '99');
      if (url.searchParams.get('lang')) source.searchParams.set('lang', url.searchParams.get('lang'));
      if (url.searchParams.get('theme') === 'dark') source.searchParams.set('theme', 'dark');
      const escaped = source.href.replaceAll('&', '&amp;').replaceAll('"', '&quot;');
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Content-Security-Policy': `default-src 'none'; frame-src 'self' ${realBackendOrigin}; style-src 'unsafe-inline'; img-src data:` });
      res.end(`<!doctype html><html><head><meta charset="UTF-8"><link rel="icon" href="data:,"></head><body><iframe id="feature-menu" title="真实菜单功能" src="${escaped}" style="width:100%;height:1000px;border:0"></iframe></body></html>`);
      return;
    }
    if (liveIngress && url.pathname.startsWith('/_helper/')) {
      const backend = new URL(realBackendOrigin);
      const proxied = http.request({ hostname: backend.hostname, port: backend.port, path: req.url, method: req.method,
        headers: { ...req.headers, host: backend.host } }, response => { res.writeHead(response.statusCode, response.headers); response.pipe(res); });
      proxied.on('error', error => { res.writeHead(502); res.end(error.message); }); req.pipe(proxied); return;
    }
    if (['/leak', '/old-asset.png'].includes(url.pathname)) { leaks++; res.writeHead(200); res.end('not allowed'); return; }
    if (url.pathname === '/favicon.ico') { res.writeHead(204); res.end(); return; }
    if (url.pathname.startsWith('/_helper/api/portal/')) {
      calls.push(url.pathname);
      callQueries.push(url.search);
      portalLocales.push([url.pathname, req.headers['x-locale']]);
      let body = ''; for await (const chunk of req) body += chunk; const input = body ? JSON.parse(body) : {};
      let value;
      if (url.pathname.endsWith('/session')) value = input.token === 'fixture-admin-jwt' ? { session: 'fixture-admin-session', role: 'admin' } : { session: 'fixture-session', role: 'user' };
      else if (url.pathname.endsWith('/modules')) value = { benchmark: true, ranking: true, catalog: true, pricing: true };
      else if (url.pathname === '/_helper/api/portal/catalog') {
        const view = url.searchParams.get('view'); catalogViews.push(view);
        value = view === 'quick' && quickCatalog ? quickCatalog : catalogBody;
        if (feedProblem === 'catalog-nonjson') { res.writeHead(200, { 'Content-Type': 'application/json' }); res.end('<p>not json</p>'); return; }
        if (feedProblem === 'catalog-truncated') { res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': '99999' }); res.end(JSON.stringify(value).slice(0, 20)); return; }
      }
      else if (url.pathname === '/_helper/api/portal/models') {
        modelQueries.push(url.search);
        const group = url.searchParams.get('group_id') ?? '1'; // The backend selects the first eligible group on initial load.
        const base = { start_date: url.searchParams.get('start_date') || '2026-11-01', end_date: url.searchParams.get('end_date') || '2026-11-30', group_id: Number(group), catalog: true,
          groups: [{ id: 1, name: 'OpenAI 主力', platform: 'openai', subscription_type: 'standard' }, { id: 2, name: 'Claude 专线', platform: 'anthropic', subscription_type: 'standard' }] };
        const rolling = !url.searchParams.has('start_date') && !url.searchParams.has('end_date');
        const contract = pricingMode === 'allocation' ? allocationContract(group, rolling)
          : pricingMode === 'cases' ? comparisonCases(group) : pricingContract(group === '2' ? 3 : 25, pricingMode);
        value = { ...base, group_estimate: null, ...(Array.isArray(contract) ? { models: contract } : contract) };
      }
      else if (url.pathname === '/_helper/api/portal/ranking') {
        if (fail) { res.writeHead(503, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ detail: '示例服务暂时不可用' })); return; }
        // empty: no usage and no reward rule; noWorks: usage table still empty under a rule.
        value = rankingContract(shanghaiNow(), empty || noWorks, empty ? null : 'approval', rankingCutoff);
      }
      else if (url.pathname === '/_helper/api/portal/gallery/feed') {
        if (fail) { res.writeHead(503, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ detail: '示例服务暂时不可用' })); return; }
        if (feedProblem === 'nonjson') { res.writeHead(200, { 'Content-Type': 'application/json' }); res.end('<p>upstream html error page</p>'); return; }
        if (feedProblem === 'truncated') {
          const { body } = summaryResponse();
          res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': String(2 * 1024 * 1024) });
          res.end(JSON.stringify(body).slice(0, 64)); return;
        }
        if (feedProblem === 'missing') {
          const { body } = summaryResponse();
          res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ revision: body.revision })); return;
        }
        const summary = url.searchParams.get('view') === 'summary';
        const want = url.searchParams.get('revision');
        feedQueries.push([url.searchParams.get('view'), want]);
        if (summary) {
          const { body, revision } = summaryResponse();
          // Unchanged is only ever an answer to a valid current revision, never to a stale or missing one.
          const same = revisionOKQuery(want) && want === revision;
          value = same ? { unchanged: true, revision } : body;
          feedAnswers.push(same ? 'unchanged' : 'full');
        } else {
          const { items, deadline } = feedPayload(false);
          value = { items, next_at: deadline, timezone: 'Asia/Shanghai' };
          feedAnswers.push('legacy');
        }
      }
      else if (url.pathname === '/_helper/api/portal/gallery/previews' && req.method === 'POST') {
        // The batch contract: positive numeric ids, at most sixteen entries, each work matched to the
        // configuration the summary listed it under. Hidden, revoked or unknown works are deferred,
        // never served by id alone.
        previewBatches.push(Array.isArray(input.works) ? input.works.map(entry => [entry?.config_id, entry?.work_id]) : input.works);
        const malformed = !Array.isArray(input.works) || input.works.length > 16
          || input.works.some(entry => !positiveId(entry?.config_id) || !positiveId(entry?.work_id));
        if (malformed) { res.writeHead(422, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ detail: '批量预览请求无效' })); return; }
        const items = [], deferred = [];
        const seen = new Set();
        for (const entry of input.works) {
          const key = `${entry.config_id}:${entry.work_id}`;
          if (seen.has(key)) continue;
          seen.add(key);
          const full = visibleWork(entry.config_id, entry.work_id);
          if (full && full.content !== undefined && full.content.length <= 128 * 1024) {
            items.push({ config_id: entry.config_id, group_id: full.group_id, id: full.id, kind: full.kind, mime: full.mime ?? null, preview: full.content });
          } else deferred.push({ config_id: entry.config_id, work_id: entry.work_id });
        }
        res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ items, deferred })); return;
      }
      else {
        const match = url.pathname.match(/\/gallery\/configs\/(\d+)\/works\/(\d+)$/), configId = Number(match?.[1]);
        const full = match && configs[configId - 1] ? visibleWork(configId, Number(match[2])) : null;
        if (!full) { res.writeHead(404); res.end(); return; }
        value = { ...full, prompt: sharedPrompt };
      }
      res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(value)); return;
    }
    const file = url.pathname === '/_helper/static/style.css' ? cssFile : path.join(root, url.pathname.startsWith('/_helper/static/') ? 'helper/static/' + path.basename(url.pathname) : 'helper/static/feature.html');
    const inlineStyles = url.pathname === '/_helper/features/ranking' ? '' : " 'unsafe-inline'";
    res.writeHead(200, { 'Content-Type': file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html', 'Content-Security-Policy': `default-src 'self'; script-src 'self'; style-src 'self'${inlineStyles}; img-src 'self' data:; frame-src 'self'; connect-src 'self'; object-src 'none'` }); res.end(await fs.readFile(file));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1100 }, locale: 'zh-CN' }), errors = [];
    // Older embedded browsers have AbortController but lack the static helpers.
    await page.addInitScript(() => {
      Object.defineProperties(AbortSignal, {
        any: { configurable: true, value: undefined },
        timeout: { configurable: true, value: undefined },
      });
    });
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', item => { if (item.type() === 'error' && !/Blocked script execution|Content Security Policy|Failed to load resource|Refused to|violates the following/.test(item.text())) errors.push(item.text()); });
    // Feed reads and preview batches, as observed by the fixture. ``calls`` records pathnames only.
    const feeds = () => calls.map((value, index) => [value, new URLSearchParams(callQueries[index] || '')]).filter(([value]) => value === feedPath);
    const previewRequests = () => previewBatches.filter(batch => Array.isArray(batch));
    const settle = async (steps = 3) => { for (let step = 0; step < steps; step++) { await page.waitForTimeout(90); await page.evaluate(() => new Promise(requestAnimationFrame)); } };
    // The browser-side mock clock is what the view's timers observe; the fixture server uses real
    // time. Deadline scenarios anchor the next run to the mock clock so both sides agree.
    const mockNow = () => page.evaluate(() => Date.now());
    await page.clock.install();
    // The first paint must show the loading state and never flash the empty gallery before data arrives.
    let releaseFirst;
    const firstHeld = new Promise(resolve => { releaseFirst = resolve; });
    await page.route(url => url.pathname === feedPath, async route => { await firstHeld; await route.continue(); }, { times: 1 });
    await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt&theme=light');
    await page.getByText('正在加载作品…', { exact: true }).waitFor();
    assert.equal(await page.locator('.helper-gallery-empty:visible').count(), 0, 'the loading state never flashes the empty gallery');
    assert.equal(await page.getByText('暂无参测结果', { exact: true }).isVisible(), false);
    releaseFirst();
    await page.getByRole('button', { name: '查看作品：白鹭单车 1', exact: true }).waitFor();
    assert.equal(await page.getByText('正在加载作品…', { exact: true }).count(), 0, 'the spinner ends with the first paint');
    assert.equal(await page.locator('#feature-main h1,.page-head,select,[role="tab"],[role="tablist"]').count(), 0, 'embedded feed has no duplicate title, source picker or tabs');
    assert.equal(await page.locator('.helper-gallery-stat,.helper-gallery-shared-prompt').count(), 0, 'the feed contains works and a next-run line, without summary blocks');
    assert.equal(await page.locator('.helper-gallery-work').count(), 4, 'compact feed renders one row per participant');
    assert.deepEqual(await page.locator('.helper-gallery-work').evaluateAll(nodes => nodes.map(node => [node.dataset.configId, node.dataset.groupId])), [['1', '11'], ['2', '11'], ['3', '12'], ['4', '13']], 'same-group configurations keep separate rows in feed order');
    assert.equal(await page.locator('.helper-gallery-work[data-config-id="1"] .helper-gallery-thumb-mini').count(), 4, 'history strip caps at 4 thumbnails per model row');
    assert.equal(await page.locator('.helper-gallery-work[data-config-id="2"] .helper-gallery-thumb-mini').count(), 3);
    assert.equal(await page.locator('.helper-gallery-verdict,[data-verdict]').count(), 0, 'no baseline or verdict badge exists');
    assert.equal(await page.getByRole('button', { name: '刷新', exact: true }).count(), 0, 'no manual refresh button');
    assert.equal(await page.getByText('暂无基线').count(), 0);
    const badge = page.locator('.helper-gallery-work[data-config-id="1"] .helper-group-badge');
    assert.equal((await badge.textContent()).trim(), 'OpenAI 主力', 'the official group name is shown');
    assert(await badge.evaluate(node => node.classList.contains('helper-group-openai')));
    assert.equal(await page.locator('.helper-gallery-work[data-config-id="2"] .helper-group-badge').textContent(), 'OpenAI 主力', 'two configurations share their upstream group badge');
    assert.notEqual(await badge.evaluate(node => getComputedStyle(node).backgroundColor), await page.locator('.helper-gallery-work[data-config-id="3"] .helper-group-badge').evaluate(node => getComputedStyle(node).backgroundColor), 'platforms use distinct official colors');
    // The model is the headline; its effort is quiet meta text beside the time and latency.
    const firstWork = page.locator('.helper-gallery-work[data-config-id="1"]').first();
    const headline = firstWork.locator('.helper-gallery-model'), effort = firstWork.locator('.helper-gallery-effort');
    assert.equal((await headline.textContent()).trim(), 'fixture-html', 'model heading carries the model name only');
    assert.equal(await headline.evaluate(node => getComputedStyle(node).fontWeight), '600', 'model heading stays the emphasised element');
    assert.equal((await effort.textContent()).trim(), '思考强度：high');
    const effortStyle = await effort.evaluate(node => ({ weight: getComputedStyle(node).fontWeight, size: getComputedStyle(node).fontSize, colour: getComputedStyle(node).color }));
    assert.equal(effortStyle.weight, '400', 'effort is not bold');
    assert.equal(effortStyle.size, '12px', 'effort uses the meta line size, below the 15px model heading');
    assert.equal(effortStyle.colour, await firstWork.locator('.helper-gallery-meta').evaluate(node => getComputedStyle(node).color), 'effort shares the muted meta colour');
    assert((await page.locator('.helper-gallery-work[data-config-id="3"]').textContent()).includes('失败'));
    assert((await page.locator('.helper-gallery-work[data-config-id="3"]').textContent()).includes('fixture-failed'));
    const queued = page.locator('.helper-gallery-work[data-config-id="4"]');
    assert.match(await queued.textContent(), /等待|排队/);
    assert.equal(await queued.locator('button').count(), 0, 'an intended participant without a work has no clickable thumb button');
    assert.equal(feeds().length, 1, 'initial gallery uses one aggregate feed request');
    assert.deepEqual(feeds().map(([, query]) => query.get('view')), ['summary'], 'the built-in reader asks for the summary view');
    assert.equal(feeds()[0][1].get('revision'), null, 'the first read has no revision to compare against');
    const initialWorks = previewRequests().flatMap(batch => batch.map(([, workId]) => workId));
    assert(previewRequests().length >= 1 && previewRequests().every(batch => batch.length <= 16), 'previews arrive in bounded batches');
    assert.equal(new Set(initialWorks).size, initialWorks.length, 'no work is requested twice');
    for (const id of [100, 101, 102, 103, 104, 200, 201, 202, 203]) assert(initialWorks.includes(id), `initial batch covers the displayed work ${id}`);
    assert(!initialWorks.includes(101 + 5) && !initialWorks.includes(101 + 6) && !initialWorks.includes(400), 'undisplayed history and queued placeholders are not requested');
    assert.equal(calls.filter(value => value.includes('/works/')).length, 0, 'previews do not prefetch private work details');
    assert.equal(calls.filter(value => value === '/_helper/api/portal/gallery' || value.endsWith('/gallery/comparison') || /\/gallery\/(?:configs\/)?\d+$/.test(value)).length, 0, 'flat feed does not fan out into per-config group/comparison reads');
    assert.equal(await page.locator('header,aside,.brand,.benchmark-form').count(), 0);
    assert.equal(new URL(page.url()).search, '');
    await page.screenshot({ path: path.join(directory, 'gallery-feed.png'), fullPage: true });

    const artwork = page.locator('.helper-gallery-work[data-config-id="1"] iframe').first();
    assert.equal(await artwork.getAttribute('sandbox'), ''); assert.equal(await artwork.getAttribute('inert'), ''); assert.equal(await artwork.getAttribute('allow'), null);
    const artworkHandle = await artwork.elementHandle();
    const frame = await artworkHandle.contentFrame(); await frame.locator('#bird').waitFor({ state: 'attached' });
    await frame.getByRole('note').filter({ hasText: '图片无法显示 · 旧图' }).waitFor({ state: 'attached' });
    await frame.getByRole('note').filter({ hasText: '图片无法显示 · 损坏内嵌图' }).waitFor({ state: 'attached' });
    await frame.waitForFunction(() => document.querySelector('#valid-inline-image')?.naturalWidth === 1);
    assert.equal(await frame.locator('img').count(), 1, 'historical invalid images become readable notes while valid inline images remain');
    assert.equal(await frame.locator('#valid-inline-image').getAttribute('srcset'), null);
    assert.equal(await frame.locator('picture source').count(), 0, 'external responsive-image candidates stay inert');
    assert.equal(await frame.locator('body').evaluate(node => getComputedStyle(node).backgroundColor), 'rgb(236, 254, 255)', 'inline model CSS renders under inherited CSP');
    const transforms = new Set(); for (let n = 0; n < 4; n++) { transforms.add(await frame.locator('#bird').evaluate(node => getComputedStyle(node).transform)); await page.waitForTimeout(75); } assert(transforms.size > 1, 'CSS animation remains active');
    assert.equal(await page.evaluate(() => window.PWNED), undefined); assert.equal(leaks, 0, 'model scripts/images cannot contact parent or network');
    const moonFrame = await page.locator('.helper-gallery-work[data-config-id="2"] iframe').first().elementHandle().then(handle => handle.contentFrame()); await moonFrame.locator('#moon').waitFor({ state: 'attached' }); assert.equal(await moonFrame.locator('#moon').evaluate(node => getComputedStyle(node).fill), 'rgb(254, 243, 199)');
    await page.getByRole('button', { name: '查看作品：月夜纸船 1', exact: true }).click();
    const workDialog = page.getByRole('dialog', { name: '作品详情', exact: true });
    await workDialog.waitFor();
    assert.equal(await workDialog.getByText('测试生成', { exact: true }).count(), 0, 'ordinary users get no test action');
    await page.getByText('生成提示词', { exact: true }).waitFor();
    assert.equal(await page.locator('.helper-gallery-switcher button').count(), 4, 'detail modal exposes latest plus history switcher');
    assert.equal(await page.locator('.helper-gallery-dialog .helper-gallery-prompt').textContent(), sharedPrompt);
    assert.equal(await page.locator('.helper-gallery-prompt img').count(), 0);
    assert.equal(calls.filter(value => value.endsWith('/gallery/configs/2/works/200')).length, 1);
    await page.locator('.helper-gallery-switcher button').nth(1).click();
    await page.waitForFunction(() => document.querySelector('.helper-gallery-dialog .modal-title')?.textContent?.includes('月夜纸船 2'));
    assert.equal(calls.filter(value => value.endsWith('/gallery/configs/2/works/201')).length, 1, 'history switcher loads previous work on demand');
    const box = await page.locator('.helper-gallery-dialog').boundingBox(); assert(box.width <= 1152 && box.height <= 1012 && box.y >= 0); await page.screenshot({ path: path.join(directory, 'gallery-detail.png'), fullPage: true }); await page.getByRole('button', { name: '关闭', exact: true }).click();
    const oldBlank = firstWork.locator('.helper-gallery-thumb-mini').nth(3);
    await oldBlank.getByText('该作品没有可安全展示的内容', {exact:true}).waitFor();
    assert.equal(await oldBlank.locator('iframe').count(), 0);
    await oldBlank.click();
    await page.getByRole('dialog').getByText('该作品没有可安全展示的内容', {exact:true}).waitFor();
    await page.getByRole('button', { name: '关闭', exact: true }).click();
    // No fixed polling: an unchanged summary answer carries only the revision, the live thumbnails
    // are not rebuilt, and nothing refetches previews while a queued task is still pending.
    const beforeRecheck = feeds().length, beforeBatches = previewRequests().length;
    // Step the clock in settled chunks: a poll armed from frozen time during a jump would sit
    // in the jump's past and never fire, which is a test artifact, not production behaviour.
    const recheckDeadline = Date.now() + 15000;
    while (feeds().length === beforeRecheck && Date.now() < recheckDeadline) {
      await page.clock.fastForward(15000); await settle(2);
    }
    assert(feeds().length > beforeRecheck, 'a visible queued task is rechecked within its backoff');
    assert(feedAnswers.slice(beforeRecheck).some(answer => answer === 'unchanged'), 'an identical snapshot answers unchanged instead of the full summary');
    assert.equal(await artworkHandle.evaluate(node => node.isConnected), true, 'an unchanged recheck preserves the live preview iframes');
    assert.equal(previewRequests().length, beforeBatches, 'an unchanged recheck never refetches previews');
    assert.equal(await page.locator('.helper-gallery-work').count(), 4);
    // The task finishes: the very next recheck notices, the placeholder becomes a work, and the
    // reader then goes idle. Five minutes of wall time without a task or a deadline cause no read.
    const beforeFlip = feeds().length;
    taskStatus = 'success';
    // Poll intervals chain in real time while the mock clock only moves in jumps: the backoff
    // timer a finished poll schedules counts from the frozen moment its response landed. Step
    // forward until one of the rechecks has actually observed the flip, never a fixed window.
    const flipDeadline = Date.now() + 15000;
    while (!(await page.getByRole('button', { name: '查看作品：等待参与 1', exact: true }).count()) && Date.now() < flipDeadline) {
      await page.clock.fastForward(15000); await settle(2);
    }
    await page.getByRole('button', { name: '查看作品：等待参与 1', exact: true }).waitFor();
    assert(feeds().length > beforeFlip, 'the completion is noticed without a manual reload');
    await page.clock.fastForward(5 * 60 * 1000 + 1000); await settle(2);
    const quiet = feeds().length, quietBatches = previewRequests().length, quietDetails = calls.filter(value => value.includes('/works/')).length;
    await page.clock.fastForward(5 * 60 * 1000); await settle(2);
    assert.equal(feeds().length - quiet, 0, 'a settled gallery does not poll while idle');
    assert.equal(previewRequests().length, quietBatches, 'idle time refetches no previews');
    assert.equal(calls.filter(value => value.includes('/works/')).length, quietDetails, 'idle time fetches no work details');
    // A page hidden in the background stops reading; coming back merges one recheck.
    const beforeHide = feeds().length;
    await page.evaluate(() => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => true }); document.dispatchEvent(new Event('visibilitychange')); });
    await page.clock.fastForward(5 * 60 * 1000); await settle(2);
    assert.equal(feeds().length, beforeHide, 'a hidden page makes no automatic reads');
    await page.evaluate(() => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => false }); document.dispatchEvent(new Event('visibilitychange')); });
    await settle(3);
    assert.equal(feeds().length - beforeHide, 1, 'returning to the tab merges exactly one recheck');
    assert(feedAnswers.slice(beforeHide).every(answer => answer === 'unchanged'), 'the merged recheck changed nothing');
    assert.equal(await artworkHandle.evaluate(node => node.isConnected), true, 'the merged unchanged recheck preserves the live preview');
    // A deadline is learned at load time; passing it triggers the due check, and at most two
    // supplementary reads when the scheduler has not started the task yet. Then: silence again.
    nextAt = new Date((await mockNow()) + 30000).toISOString();
    await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt&theme=light');
    await page.getByRole('button', { name: '查看作品：白鹭单车 1', exact: true }).waitFor();
    // A visible card only proves the summary arrived. Advancing 31s while its lazy
    // preview is loading also fires the preview's 30s request timeout. Keep the exact
    // mounted node so the later assertion cannot pass with a replacement iframe.
    const deadlinePreview = await firstWork.locator('iframe').first().elementHandle();
    const deadlineAt = feeds().length;
    await page.clock.fastForward(31000); await settle(3);
    assert(feeds().length > deadlineAt, 'passing the next-run time triggers the due check');
    nextAt = null;
    // The supplementary re-checks chain in real time while the mock clock only moves in jumps:
    // each retry is scheduled from the frozen time its predecessor finished processing. Step
    // forward so the chain is observed as it happens, count every extra read it makes, and only
    // then demand silence — the bound is two supplementary reads whatever their spacing.
    let supplementary = 0;
    for (let step = 0; step < 4; step++) {
      const beforeStep = feeds().length;
      await page.clock.fastForward(30000); await settle(2);
      supplementary += feeds().length - beforeStep;
    }
    assert(supplementary <= 2, `at most two supplementary checks while the scheduler has not started, saw ${supplementary}`);
    const dueQuiet = feeds().length;
    await page.clock.fastForward(60000); await settle(2);
    await page.clock.fastForward(60000); await settle(2);
    assert.equal(feeds().length, dueQuiet, 'the supplementary checks stop once nothing is running');
    assert.equal(await page.locator('.helper-gallery-work').count(), 4);
    assert.equal(await deadlinePreview.evaluate(node => node.isConnected), true, 'unchanged deadline answers keep the live previews');
    await page.setViewportSize({ width: 390, height: 844 }); await page.evaluate(() => document.documentElement.classList.add('dark')); await page.waitForTimeout(350);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'flat feed fits a narrow embedded page');
    await page.screenshot({ path: path.join(directory, 'gallery-mobile-dark.png'), fullPage: true });
    await page.getByRole('button', { name: '查看作品：月夜纸船 1', exact: true }).click(); await page.getByText('生成提示词', { exact: true }).waitFor();
    // An idle gallery does not poll, so access loss is noticed on the next deliberate or scheduled
    // read. The summary ACL decides per response: rows outside it vanish with their open detail.
    const revokedAt = feeds().length;
    onlyFirst = true;
    await page.clock.fastForward(60000); await settle(2);
    assert.equal(feeds().length, revokedAt, 'an idle gallery does not notice revocation by polling');
    // The open detail is a modal over the toolbar: the deliberate recheck is triggered
    // programmatically here, exactly what a click on 刷新作品 does.
    await page.getByRole('button', { name: '刷新作品', exact: true }).evaluate(node => node.click());
    await page.waitForFunction(() => document.querySelectorAll('.helper-gallery-work').length === 1);
    assert.equal(feeds().length, revokedAt + 1, 'one explicit recheck applies the current visibility');
    assert.equal(await page.locator('.helper-gallery-work[data-config-id="2"],.helper-gallery-work[data-config-id="3"],.helper-gallery-work[data-config-id="4"]').count(), 0);
    assert.equal(await page.locator('dialog').count(), 0, 'removing a configuration closes its detail even while a same-group sibling remains');
    assert.equal(await page.locator('.helper-gallery-work[data-config-id="1"] iframe').first().evaluate(node => node.isConnected), true, 'removing one configuration preserves the sibling preview');
    await firstWork.locator('.helper-gallery-thumb-mini').first().click();
    await page.getByText('生成提示词', { exact: true }).waitFor();
    assert.equal(calls.filter(value => value.endsWith('/gallery/configs/1/works/101')).length, 1, 'remaining sibling loads its own history');
    const beforeEmpty = feeds().length;
    empty = true;
    await page.getByRole('button', { name: '刷新作品', exact: true }).evaluate(node => node.click());
    await page.locator('.helper-gallery-empty', { hasText: '暂无参测结果' }).waitFor();
    assert.equal(feeds().length, beforeEmpty + 1, 'losing every group is applied by one recheck, never assumed');
    assert.equal(await page.locator('dialog,.helper-gallery-work').count(), 0, 'loss of group access removes the remaining row and its open detail');
    await page.evaluate(() => document.querySelector('.helper-gallery').parentElement.remove()); const afterDetach = calls.length; await page.clock.fastForward(60000); await page.waitForTimeout(80); assert.equal(calls.length, afterDetach, 'detached view stops timers/requests');

    empty = true; await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt');
    await page.locator('.helper-gallery-empty', { hasText: '暂无参测结果' }).waitFor();
    assert((await page.locator('.helper-gallery-empty').textContent()).trim());
    assert.equal(await page.locator('.helper-gallery-work,.helper-gallery-stat,select').count(), 0);
    assert((await page.locator('.helper-gallery-empty').boundingBox()).height <= 120, 'empty gallery stays compact inside its menu frame');
    assert.equal(await page.getByRole('link', { name: '配置参测来源', exact: true }).count(), 0, 'ordinary empty gallery must not show admin configuration');
    await page.goto(origin + '/_helper/features/benchmark?token=fixture-admin-jwt');
    await page.getByRole('link', { name: '配置参测来源', exact: true }).waitFor();
    assert.equal(await page.getByRole('link', { name: '配置参测来源', exact: true }).getAttribute('href'), '/_helper/setup#analytics', 'fresh admin can enter setup with a visible connection form');
    // A transient failure reads as a bounded error with a retry, never as an empty gallery, and
    // never floods the server by itself: recovery comes from the explicit retry.
    empty = false; fail = true; await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt');
    await page.getByRole('alert').waitFor();
    assert.equal(await page.locator('.helper-gallery-empty:visible').count(), 0, 'a failed load must not flash the empty state');
    assert.equal(await page.locator('.helper-gallery-empty:visible, .helper-gallery-work').count(), 0);
    const failedReads = feeds().length;
    await page.clock.fastForward(90000); await settle(2);
    assert.equal(feeds().length, failedReads, 'a refused load does not retry on its own');
    fail = false;
    await page.getByRole('button', { name: '重新加载', exact: true }).click();
    await page.getByRole('button', { name: '查看作品：白鹭单车 1', exact: true }).waitFor();
    assert.equal(await page.getByRole('alert').count(), 0, 'the explicit retry recovers without reloading the page');
    onlyFirst = false; noWorks = true; taskStatus = 'success'; await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt'); await page.locator('.helper-gallery-empty', { hasText: '暂无参测结果' }).waitFor();
    assert.equal(await page.locator('.helper-gallery-work,.helper-gallery-stat,select').count(), 0, 'configured sources without work do not become invented participants or metric blocks');
    assert((await page.locator('.helper-gallery-empty').boundingBox()).height <= 120);
    noWorks = false;
    // A held read meets its client-side deadline even though the server never answers: the view
    // reports it, does not retry in a loop, and the explicit retry recovers. Page time is mocked,
    // so the wait stays fast.
    await page.route(url => url.pathname === feedPath, () => new Promise(() => {}), { times: 1 });
    await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt&theme=light');
    await page.getByText('正在加载作品…', { exact: true }).waitFor();
    await page.clock.fastForward(32000); await settle(2);
    await page.getByRole('alert').waitFor();
    assert.equal(await page.locator('.helper-gallery-work').count(), 0, 'an unanswered read paints nothing');
    const heldReads = feeds().length;
    await page.clock.fastForward(60000); await settle(2);
    assert.equal(feeds().length, heldReads, 'a timed-out load does not retry by itself');
    await page.getByRole('button', { name: '重新加载', exact: true }).click();
    await page.getByRole('button', { name: '查看作品：白鹭单车 1', exact: true }).waitFor();
    // Malformed answers are rejected as a group: a non-JSON error page, a truncated body and a
    // structurally incomplete summary all surface one readable error, and none flashes empty rows.
    for (const problem of ['nonjson', 'truncated', 'missing']) {
      feedProblem = problem;
      await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt&theme=light');
      await page.getByRole('alert').waitFor();
      assert((await page.getByRole('alert').textContent()).trim(), `${problem}: the error is readable`);
      assert.equal(await page.locator('.helper-gallery-empty:visible,.helper-gallery-work').count(), 0, `${problem}: a malformed feed paints neither rows nor the empty state`);
    }
    // Transition directly from the malformed feed, which cannot have a preview batch
    // in flight. Count only this new reader's batches.
    feedProblem = '';
    manyRows = true;
    const lazyBatches = previewRequests().length, lazyDetails = calls.filter(value => value.includes('/works/')).length, lazyFeedCount = feeds().length;
    await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt&theme=light');
    await page.locator('.helper-gallery-work[data-config-id="36"]').waitFor();
    assert.equal(await page.locator('.helper-gallery-work').count(), 36, 'every configured row renders without waiting for previews');
    await settle(3);
    const lazyEntries = () => previewRequests().slice(lazyBatches).flatMap(batch => batch.map(([, workId]) => workId));
    const seenIds = () => [...new Set(lazyEntries())];
    assert(seenIds().length < 20, `the initial batches cover only visible rows, not ${seenIds().length} works`);
    assert(!seenIds().includes(3600), 'the last row is not prefetched offscreen');
    assert.equal(calls.filter(value => value.includes('/works/')).length, lazyDetails, 'the lazy reader never fans out into per-work detail reads');
    const shown = () => page.evaluate(() => document.querySelectorAll('.helper-gallery-work iframe').length);
    const beforeScroll = await shown(), initialIds = seenIds();
    await page.locator('.helper-gallery-work[data-config-id="36"]').scrollIntoViewIfNeeded();
    const deadline3600 = Date.now() + 4000;
    while (!seenIds().includes(3600) && Date.now() < deadline3600) await page.waitForTimeout(100);
    assert(seenIds().includes(3600), 'scrolling to a row fetches its preview');
    assert(seenIds().length > initialIds.length, 'new rows join the batches as they enter the viewport');
    await page.locator('.helper-gallery-work[data-config-id="36"] iframe').first().waitFor();
    assert(await shown() > beforeScroll, 'the newly visible rows render their previews');
    await page.locator('.helper-gallery-work[data-config-id="5"]').scrollIntoViewIfNeeded();
    await settle(2);
    const afterReturn = previewRequests().slice(lazyBatches).flatMap(batch => batch.map(([configId, workId]) => `${configId}:${workId}`));
    const counts = afterReturn.reduce((tally, pair) => tally.set(pair, (tally.get(pair) || 0) + 1), new Map());
    const repeated = [...counts].filter(([, times]) => times > 1);
    const lazyBatchLog = previewRequests().slice(lazyBatches).map(batch => batch.map(([c, w]) => `${c}:${w}`).join(','));
    assert.equal(repeated.length, 0, `no preview is fetched twice for the same work, repeated: ${JSON.stringify(repeated)}, batches: ${JSON.stringify(lazyBatchLog)}, feeds since lazy: ${feeds().length - lazyFeedCount}`);
    assert(!previewRequests().some(batch => batch.some(([configId, workId]) => configId !== 1 && workId === 101)), 'a work spliced into another configuration’s history is never requested');
    assert.equal(calls.filter(value => value.includes('/works/')).length, lazyDetails, 'lazy previews never turn into detail reads');
    await page.locator('.helper-gallery-work[data-config-id="5"] iframe').first().waitFor();
    await page.screenshot({ path: path.join(directory, 'gallery-many-rows.png'), fullPage: true });
    await firstWork.scrollIntoViewIfNeeded();
    await firstWork.locator('.helper-gallery-thumb-primary iframe').waitFor();
    const originalReads = () => lazyEntries().filter(id => id === 100).length;
    assert.equal(originalReads(), 1);
    newFirst = true;
    await page.getByRole('button', { name: '刷新作品', exact: true }).click();
    await firstWork.getByRole('button', { name: '查看历史作品：白鹭单车 1', exact: true }).locator('iframe').waitFor();
    await firstWork.getByRole('button', { name: '查看作品：新完成的作品', exact: true }).locator('iframe').waitFor();
    assert.equal(originalReads(), 1, 'moving a loaded primary into history does not download its preview again');
    await page.route(url => url.pathname === '/_helper/api/portal/gallery/previews', route => route.fulfill({ status: 404, json: {} }), { times: 1 });
    await page.locator('.helper-gallery-work[data-config-id="20"]').scrollIntoViewIfNeeded();
    await page.getByRole('alert').waitFor();
    assert.equal(await page.locator('.helper-gallery-work,dialog').count(), 0, 'the batch endpoint disappearing clears the gallery');
    newFirst = manyRows = false;
    // Ranking: the official podium stays fixed even when the usage table is sorted or paged.
    const rankingUrl = theme => origin + `/_helper/features/ranking?token=x&theme=${theme}`;
    const monthLabel = String(Number(shanghaiNow().month));
    const rankingCard = page.locator('#feature-main section.card');
    const rankingSubtitle = () => rankingCard.locator(':scope > div:first-child > p').textContent();
    const rankingCount = () => rankingCard.locator(':scope > div:first-child > div > span').textContent();
    const hall = rankingCard.locator('.fv-rk-hall');
    const ecoCard = hall.locator('.fv-rk-podium-eco');
    const ruleGuide = rankingCard.locator('details.fv-rk-guide');
    const checkPolicy = async (scope, enabled) => {
      const policy = enabled ? '管理员参与排名与获奖' : '管理员不参与排名与获奖';
      assert((await scope.locator('#feature-main section.card > div:first-child > p').textContent()).includes(policy), `subtitle states policy: ${policy}`);
      assert.equal(await scope.locator('.fv-rk-rules').count(), 0, 'no standalone extra policy pill row');
      assert.equal(await scope.locator('tbody, .fv-rk-hall').getByText(/管理员/).count(), 0, 'no participation badges identify individual administrators');
      assert.equal(await scope.locator('tbody [class*="admin"], tbody [data-admin], tbody [title*="管理员"]').count(), 0);
    };
    const checkHallWidth = async (width, columns) => {
      await page.setViewportSize({ width, height: 844 });
      assert.equal(await hall.evaluate(el => getComputedStyle(el).gridTemplateColumns.split(' ').length), columns);
      assert(await page.evaluate(() => document.documentElement.scrollWidth === innerWidth), `no page overflow at ${width}px`);
      assert(await hall.locator('article').evaluateAll(cards => cards.every(el => el.scrollWidth <= el.clientWidth)), `podiums fit at ${width}px`);
    };
    const rankingPager = rankingCard.locator('.fv-pagination');
    const pageSummary = () => rankingPager.locator('.fv-page-summary').textContent();
    const nextButton = () => page.getByRole('button', { name: '下一页', exact: true });
    // The sticky columns keep their place while a usage column moves, sit exactly beside each other, and
    // stay opaque and on top so the scrolled columns do not show through.
    const stickyColumns = async (card, selector, scrollName, stickyNames, extra) => {
      const scroller = card.locator(scrollName);
      await scroller.evaluate(el => el.scrollIntoView({ block: 'start', behavior: 'instant' }));
      const geometry = () => scroller.evaluate((el, names) => {
        const left = cell => Math.round(cell.getBoundingClientRect().left * 10) / 10;
        return { scroll: el.scrollLeft, width: el.clientWidth, content: el.scrollWidth, pinned: names.map(name => [...el.querySelectorAll(name)].slice(0, 3).map(left)), moving: left(el.querySelector('tbody td:nth-child(3)')) };
      }, stickyNames);
      const start = await geometry();
      assert(start.content > start.width, 'the table scrolls inside its card instead of the page');
      await scroller.evaluate(el => { el.scrollLeft = 300; });
      const scrolled = await geometry();
      assert(scrolled.scroll > 0 && scrolled.moving < start.moving, 'the usage columns scroll underneath');
      assert.deepEqual(scrolled.pinned, start.pinned, 'the sticky columns stay pinned');
      if (extra) assert(extra(start.pinned), 'the second sticky column sits exactly beside the first');
      const cover = await scroller.evaluate((el, names) => {
        const opaque = cell => { const parts = getComputedStyle(cell).backgroundColor.match(/[\d.]+/g).map(Number); return parts.length === 3 || parts[3] === 1; };
        const onTop = cell => { const box = cell.getBoundingClientRect(); return cell.contains(document.elementFromPoint(box.left + 3, box.top + box.height / 2)) && cell.contains(document.elementFromPoint(box.right - 3, box.top + box.height / 2)); };
        return names.flatMap(name => [el.querySelector(`thead ${name}`), ...[...el.querySelectorAll(`tbody ${name}`)].slice(0, name.startsWith('.fv-rk-') ? 3 : 1)]
          .map(cell => [opaque(cell), onTop(cell), getComputedStyle(cell).backgroundColor]));
      }, stickyNames);
      assert(cover.every(([opaque, onTop]) => opaque && onTop), 'the sticky cells are opaque and on top of the scrolled columns: ' + JSON.stringify(cover));
      return cover.map(entry => entry[2]);
    };
    // Normal, hover and left accent, in settlement order (the fourth entry is a plain row).
    const rankPalette = {
      light: [ ['rgb(255, 251, 235)', 'rgb(254, 243, 199)', 'rgb(245, 158, 11)'], ['rgb(243, 244, 246)', 'rgb(229, 231, 235)', 'rgb(107, 114, 128)'],
        ['rgb(255, 247, 237)', 'rgb(255, 237, 213)', 'rgb(249, 115, 22)'], ['rgb(255, 255, 255)', 'rgb(249, 250, 251)', null] ],
      dark: [ ['rgb(43, 39, 38)', 'rgb(64, 59, 51)', 'rgb(251, 191, 36)'], ['rgb(32, 39, 59)', 'rgb(50, 61, 77)', 'rgb(156, 163, 175)'],
        ['rgb(43, 34, 39)', 'rgb(64, 53, 52)', 'rgb(251, 146, 60)'], ['rgb(15, 23, 42)', 'rgb(30, 41, 59)', null] ],
    };
    const checkRankStyle = async (rank, [normal, hover, accent]) => {
      const row = rankingCard.locator('tbody tr').nth(rank - 1);
      assert.deepEqual(await row.evaluate(el => [...el.classList].filter(name => name.startsWith('fv-rk-top-'))), accent ? [`fv-rk-top-${rank}`] : []);
      for (const color of [normal, hover]) {
        if (color === normal) await page.mouse.move(0, 0);
        else await row.locator('.fv-rk-sticky-rank').hover();
        const cells = await row.locator('td').evaluateAll(nodes => nodes.map(node => {
          const style = getComputedStyle(node);
          return { bg: style.backgroundColor, shadow: style.boxShadow, gradient: style.backgroundImage.includes('linear-gradient') };
        }));
        assert.deepEqual(cells.map(cell => cell.bg), cells.map((_, i) => i < 2 || accent ? color : 'rgba(0, 0, 0, 0)'), `rank ${rank}: pinned and scrolling cell backgrounds`);
        assert(cells.every(cell => cell.gradient === Boolean(accent)), 'metal gradients only on the podium rows');
        assert.equal(cells[0].shadow, accent ? `${accent} 4px 0px 0px 0px inset` : 'none', `rank ${rank}: left accent`);
        assert(cells.slice(1).every(cell => !cell.shadow.includes(' 4px 0px')), 'only the pinned rank cell takes the accent');
      }
      await page.mouse.move(0, 0);
    };
    await page.setViewportSize({ width: 390, height: 844 });
    empty = true; await page.goto(rankingUrl('light')); await page.getByText('暂无数据', { exact: true }).waitFor();
    assert.equal(await page.locator('tbody tr').count(), 1, 'a month without usage shows the upstream empty row');
    assert.equal(await rankingSubtitle(), `${monthLabel} 月用量排行 · 管理员参与排名与获奖`, 'without a reward rule nothing promises a payout');
    assert.equal(await page.getByText('位用户').count(), 0, 'the user count stays hidden while empty');
    assert.equal(await rankingPager.count(), 0, 'an empty month has no page bar');
    assert.equal(await hall.count(), 0);
    await checkPolicy(page, true);
    assert.equal(await rankingCard.locator('tbody td').getAttribute('colspan'), '10');
    assert.equal(await ruleGuide.count(), 1);
    assert.equal(await ruleGuide.evaluate(el => el.open), false, 'rule guide starts collapsed');
    assert.equal(await rankingCard.getByText(/逾期自动作废/).count(), 0);
    fail = true; await page.goto(rankingUrl('light')); await page.getByRole('alert').waitFor();
    assert.equal(await page.locator('#feature-main section.card').count(), 0, 'a failed load leaves only the error');
    fail = false; empty = false; noWorks = true; await page.goto(rankingUrl('light')); await page.getByText('暂无数据', { exact: true }).waitFor();
    assert.match(await rankingSubtitle(), new RegExp(`^${monthLabel} 月用量排行 · 统计至 ${monthLabel}月\\d{1,2}日 23:59:59，审核后可领取 · 管理员参与排名与获奖$`), 'the cutoff is a statistics deadline and approval mode says so');
    await ruleGuide.locator('summary').click();
    assert.match(await ruleGuide.textContent(), /评奖范围：.*普通用户与管理员同等参与排名与获奖.*第 1 名 \$30\.00.*7 天内点击领奖弹窗存入余额，逾期自动作废/);
    noWorks = false; await page.goto(rankingUrl('light')); await page.locator('tbody tr td:nth-child(2)').first().waitFor();
    assert.equal(await rankingCount(), '共 25 位用户');
    assert.equal(await page.locator('select[aria-label="显示数量"]').count(), 0, 'the Top N picker is gone');
    assert.equal(await rankingPager.locator('select[aria-label="每页条数"]').inputValue(), '20');
    assert.deepEqual(await rankingPager.locator('select[aria-label="每页条数"] option').evaluateAll(nodes => nodes.map(node => node.textContent)), ['10 条/页', '20 条/页', '50 条/页', '100 条/页']);
    assert.deepEqual(await page.evaluate(() => [visiblePages(1, 2), visiblePages(1, 12), visiblePages(5, 12), visiblePages(11, 12), visiblePages(6, 7)]),
      [[1, 2], [1, 2, 3, '…', 12], [1, '…', 3, 4, 5, 6, 7, '…', 12], [1, '…', 9, 10, 11, 12], [1, 2, 3, 4, 5, 6, 7]], 'page buttons follow upstream: the first, the last and the pages around the current one');
    assert.equal(await pageSummary(), '显示第 1 到 20 条，共 25 条');
    assert.equal(await rankingPager.locator('[aria-current="page"]').textContent(), '1');
    assert.equal(await page.getByRole('button', { name: '上一页', exact: true }).isDisabled(), true);
    let ranked = await rankingRows(page);
    assert.equal(ranked.length, 20, 'the first page lists twenty users');
    assert.deepEqual(ranked.map(row => row.user.endsWith('我')), Array.from({ length: 20 }, (_, index) => index === 6), 'only the viewer’s own row is marked');
    assert.deepEqual(await page.locator('tbody .fv-rk-crown').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['1', '2', '3'], 'only the top three carry medal badges');
    assert.deepEqual(ranked.map(row => row.reward), ['$30.00', '$20.00', '$10.00', ...Array(17).fill('—')], 'reward badges belong to the official ranks');
    await checkPolicy(page, true);
    assert.equal(await rankingCard.getByRole('heading', { name: '🍽️ 本月干饭风云榜' }).count(), 1);
    assert.deepEqual(await hall.locator('h3').allTextContents(), ['🍖 头牌干饭王', '🍜 招牌常客', '🧋 快乐续杯党']);
    assert.deepEqual(await hall.locator('.fv-rk-name').allTextContents(), ranked.slice(0, 3).map(row => row.user));
    assert.deepEqual(await hall.locator('.fv-rk-chip').allTextContents(), ['💰 $30.00', '💰 $20.00', '💰 $10.00']);
    await checkHallWidth(1280, 3);
    await checkHallWidth(390, 1);
    // 3.75rem on a phone: the rank column is exactly that wide, so the user column follows it without a gap.
    const checkRankColumns = async theme => {
      await page.mouse.move(0, 0);
      const header = theme === 'dark' ? 'rgb(30, 41, 59)' : 'rgb(249, 250, 251)';
      const column = [header, ...rankPalette[theme].slice(0, 3).map(([rest]) => rest)];
      assert.deepEqual(await stickyColumns(rankingCard, '.fv-rk-sticky-user', '.overflow-x-auto', ['.fv-rk-sticky-rank', '.fv-rk-sticky-user'],
        pinned => pinned[1].every((x, i) => Math.abs(x - pinned[0][i] - 60) < 0.5)), [...column, ...column]);
      assert.deepEqual(await page.locator('tbody .fv-rk-crown').evaluateAll(crowns => crowns.map(el => {
        const box = el.closest('td').getBoundingClientRect(), svg = el.querySelector('svg[aria-hidden=true]').getBoundingClientRect();
        return [el.querySelector('span').textContent, svg.left >= box.left && svg.right <= box.right && svg.width > 0];
      })), [['1', true], ['2', true], ['3', true]]);
      for (const [i, colors] of rankPalette[theme].entries()) await checkRankStyle(i + 1, colors);
    };
    await checkRankColumns('light');
    await rankingCard.locator('.overflow-x-auto').evaluate(node => { node.scrollLeft = 0; });
    await page.screenshot({ path: path.join(directory, 'ranking-mobile.png'), fullPage: true });
    // The next page continues the official order with the users who request most but spend least.
    await nextButton().click();
    ranked = await rankingRows(page);
    assert.equal(await pageSummary(), '显示第 21 到 25 条，共 25 条');
    assert.equal(await rankingPager.locator('[aria-current="page"]').textContent(), '2');
    assert.deepEqual(ranked.map(row => Number(row.rank)), [21, 22, 23, 24, 25], 'the next page continues the official order');
    assert.equal(await nextButton().isDisabled(), true);
    // A column sort runs over all 25 rows first and starts again at page 1; ranks and rewards stay official.
    await page.getByRole('button', { name: '请求数', exact: true }).click();
    ranked = await rankingRows(page);
    assert.equal(await pageSummary(), '显示第 1 到 20 条，共 25 条', 'a new sort column starts at the first page');
    assert.deepEqual(ranked.map(row => Number(row.rank)), [25, 24, 23, 22, 21, ...Array.from({ length: 15 }, (_, index) => 20 - index)], 'rows are sorted by the column first and the page is cut afterwards');
    assert.equal(await page.locator('tbody .fv-rk-crown').count(), 0, 'no medal row remains on a page without the top three');
    await page.getByRole('button', { name: '请求数', exact: true }).click();
    assert.equal(Number((await rankingRows(page))[0].rank), 25, 'clicking the active column keeps the order');
    await page.getByRole('button', { name: '费用', exact: true }).focus(); await page.keyboard.press('Enter');
    assert.deepEqual((await rankingRows(page)).map(row => Number(row.rank)), Array.from({ length: 20 }, (_, index) => index + 1), 'Enter on a focused header sorts by cost');
    await nextButton().click();
    assert.equal(await pageSummary(), '显示第 21 到 25 条，共 25 条');
    await rankingPager.locator('select[aria-label="每页条数"]').selectOption('50');
    ranked = await rankingRows(page);
    assert.equal(ranked.length, 25, 'a larger page shows the whole list');
    assert.equal(await pageSummary(), '显示第 1 到 25 条，共 25 条', 'a new page size starts at the first page');
    assert.equal(await rankingPager.locator('.fv-page-number').count(), 1, 'a single page has one page button');
    assert.equal(await nextButton().isDisabled(), true);
    await page.getByRole('button', { name: '单价 (/1M)', exact: true }).click();
    assert.equal(await page.locator('th[aria-sort="ascending"]').textContent(), '单价 (/1M) ↑');
    const cheapest = await rankingRows(page);
    assert.deepEqual(cheapest, [...ranked.slice(0, 23).reverse(), ranked[23], ranked[24]], 'ascending numeric price, zero and unknown last, with official rewards intact');
    assert.deepEqual(cheapest.slice(-2).map(row => row.unitPrice), ['$0.000000', '—']);
    assert.deepEqual(await hall.locator('.fv-rk-name').allTextContents(), ranked.slice(0, 3).map(row => row.user), 'sorting does not reorder the podium');
    rankingCutoff = 25; await page.goto(rankingUrl('dark')); await page.locator('tbody tr td:nth-child(2)').first().waitFor();
    assert.equal(await rankingCount(), '已列出 25 位用户，榜单可能不完整', 'a capped list counts the listed rows and says the ranking may be incomplete');
    assert.equal(await page.locator('tbody .fv-rk-crown').count(), 3, 'rows above the cut keep their medals');
    await checkRankColumns('dark');
    await rankingCard.locator('.overflow-x-auto').evaluate(node => { node.scrollLeft = 0; });
    // The real API marks a row tied at the cut-off cost as tentative: no medal, and the reward cell says so.
    await nextButton().click();
    const lastRow = page.locator('tbody tr').last();
    assert.equal((await rankingRows(page)).at(-1).reward, '暂定', 'a tentative row says so instead of showing a prize');
    assert.equal(await lastRow.locator('.fv-rk-crown').count(), 0, 'a tentative row gets no rank crown');
    assert.equal(await lastRow.locator('td').first().locator('span').getAttribute('title'), '榜单可能不完整，该名次暂定');
    await page.screenshot({ path: path.join(directory, 'ranking-mobile-dark.png'), fullPage: true });
    rankingCutoff = 3;
    for (const theme of ['light', 'dark']) {
      await page.goto(rankingUrl(theme));
      await page.locator('tbody').getByText('暂定', { exact: true }).waitFor();
      assert.equal(await hall.locator('.fv-rk-podium-3 .fv-rk-chip').textContent(), '暂定');
      await checkRankStyle(3, rankPalette[theme][3]); // No bronze when the cut falls at rank 3.
    }
    rankingCutoff = 0;
    rankingAdmins = false;
    economical = { enabled: true, min_tokens: 1000000000, amount: '10.00', tentative: false, leader: null, me: null };
    noWorks = true;
    await page.goto(rankingUrl('dark')); await ecoCard.waitFor();
    assert.equal(await hall.getByText('虚位以待', { exact: true }).count(), 3);
    assert.match(await ecoCard.textContent(), /席位待开张/);
    noWorks = false;
    economical.leader = { label: 'ba***@example.test', rank: 2, total_tokens: 2000000000, unit_price: '0.490000', is_me: false, dual_honor: true };
    economical.me = { total_tokens: 425000000, qualified: false, is_leader: false, unit_price: '2.188235' };
    economical.tentative = true;
    await page.goto(rankingUrl('dark')); await ecoCard.waitFor();
    await checkPolicy(page, false);
    await ruleGuide.locator('summary').click();
    assert.match(await ruleGuide.textContent(), /仅普通用户参与排名与获奖，管理员不参与.*🧾 拼单省钱王（最省特别奖）：.*1\.0B.*奖金 \$10\.00.*自主二选一/);
    assert.match(await ecoCard.textContent(), /🧾 拼单省钱王.*💰 \$10.00.*👑×🧾 干饭省钱王.*\$0.490000\/1M.*2.0B Token/);
    assert.match(await ecoCard.getByText('暂定').getAttribute('title'), /200/);
    assert.equal(await rankingCard.locator('tbody .fv-rk-tag').textContent(), '👑🧾 干饭省钱王');
    assert.match(await ecoCard.textContent(), /我的干饭进度：425.0M \/ 1.0B \(42%\).*\$2.188235\/1M/);
    const progressWidth = () => ecoCard.getByRole('progressbar').evaluate(el => el.firstChild.getBoundingClientRect().width / el.getBoundingClientRect().width);
    assert(Math.abs(await progressWidth() - 0.425) < 0.001, 'the CSSOM progress fill is rendered under strict CSP');
    for (const [width, columns] of [[1366, 4], [800, 2], [390, 1], [320, 1]]) await checkHallWidth(width, columns);
    await checkRankColumns('dark');
    economical.me = { total_tokens: 1200000000, qualified: true, is_leader: false, unit_price: '0.775000', gap_to_leader: '0.285000' };
    await page.goto(rankingUrl('light')); await ecoCard.waitFor();
    assert.match(await ecoCard.textContent(), /已满 1B！当前 \$0.775000\/1M（距榜首差 \$0.285000\/1M）/);
    assert.equal(await progressWidth(), 1);
    await checkHallWidth(320, 1);
    await checkRankColumns('light');
    economical.leader = { ...economical.leader, rank: 7, label: 'ga***@example.test', is_me: true, dual_honor: false };
    economical.me = { ...economical.leader, qualified: true, is_leader: true };
    economical.tentative = false;
    await page.goto(rankingUrl('light')); await ecoCard.waitFor();
    assert.match(await ecoCard.textContent(), /已满 1B 且暂居省钱榜首！当前 \$0.490000\/1M/);
    assert.equal(await ecoCard.getByText('我', { exact: true }).count(), 1);
    assert.equal(await rankingCard.locator('tbody .fv-rk-tag').textContent(), '🧾 省钱王');

    // The month's two awards are a single irreversible choice, not two independent payouts.
    const claimPath = '/_helper/api/portal/ranking/claim';
    const claimBase = { month: '2026-10', choice_group: '2026-10:7', dual_honor: true, tokens: 2000000000, actual_cost: '980.00',
      claim_expires_at: new Date(await mockNow() + 49.5 * 3600000).toISOString() };
    const rankClaim = { ...claimBase, award_type: 'rank', award_id: 'rank-2', amount: '20.00', rank: 2 };
    const ecoClaim = { ...claimBase, award_type: 'economical', award_id: 'economical', amount: '10.00', unit_price: '0.490000', rank: null };
    pendingClaims = [ecoClaim, rankClaim];
    const claimDialog = page.locator('dialog.fv-claim-dialog[open]');
    const claimButton = page.getByRole('button', { name: '🎁 有奖励待领取', exact: true });
    const claimOptions = claimDialog.getByRole('radio');
    const claimNow = claimDialog.locator('.fv-claim-primary');
    await page.goto(rankingUrl('dark')); await claimDialog.waitFor();
    assert.match(await claimDialog.textContent(), /恭喜获得 2026年10月 月度奖励！.*干饭省钱王！.*现金奖励仅可二选一/);
    assert.equal(await claimDialog.locator('.fv-claim-clock').textContent(), '⏳ 剩余 2 天 1 小时失效，逾期作废');
    await page.clock.fastForward(3600000);
    assert.equal(await claimDialog.locator('.fv-claim-clock').textContent(), '⏳ 剩余 2 天 0 小时失效，逾期作废');
    assert.deepEqual(await claimDialog.evaluate(el => {
      const panel = el.querySelector('.fv-claim-panel').getBoundingClientRect();
      return [el, ...el.querySelectorAll('button, h2, p, time')].filter(node => {
        const box = node.getBoundingClientRect();
        return node.scrollWidth > node.clientWidth || (node !== el && box.width && (box.left < panel.left || box.right > panel.right));
      }).map(node => [node.className, node.scrollWidth, node.clientWidth]);
    }), [], 'claim text and controls fit at 320px (only the decorative aura extends beyond the panel)');
    await claimDialog.getByRole('button', { name: '稍后再领' }).click();
    await claimDialog.waitFor({ state: 'detached' });
    await claimButton.click();
    assert.equal(await claimOptions.count(), 2);
    assert.equal(await claimOptions.last().getAttribute('aria-checked'), 'true', 'higher amount selected even when listed second');
    await claimOptions.last().press('ArrowLeft');
    assert.equal(await claimOptions.first().getAttribute('aria-checked'), 'true');
    assert.equal(await claimNow.textContent(), '✨ 确认领取所选奖励（$10.00）');
    await claimOptions.last().click();
    assert.equal(await claimNow.textContent(), '✨ 确认领取所选奖励（$20.00）');
    await claimOptions.first().click(); // Deliberately submit the lower amount instead of the default.
    const posts = [];
    let releaseClaim;
    const heldClaim = new Promise(resolve => { releaseClaim = resolve; });
    await page.route(url => url.pathname === claimPath, async route => {
      posts.push([route.request().method(), route.request().postDataJSON()]);
      await heldClaim;
      pendingClaims = [];
      await route.fulfill({ json: { ok: true, ...ecoClaim, forfeited_award_id: 'rank-2' } });
    }, { times: 1 });
    await claimNow.click();
    await claimDialog.getByText('正在存入余额…').waitFor();
    assert(await claimNow.isDisabled() && await claimOptions.first().isDisabled());
    await page.keyboard.press('Escape');
    assert(await claimDialog.isVisible(), 'cannot dismiss a pending payout');
    releaseClaim();
    await claimDialog.locator('.fv-claim-burst').waitFor();
    assert.deepEqual(posts, [['POST', { month: '2026-10', award_id: 'economical' }]]);
    assert.equal(await claimDialog.evaluate(el => el.classList.contains('is-claimed')), true);
    assert.equal(await claimDialog.locator('.fv-claim-burst > span').count(), 24);
    assert.equal(await claimDialog.locator('[style], style').count(), 0);
    assert.match(await claimDialog.textContent(), /\+\$10.00.*已存入您的账户余额.*另一项奖励已自动放弃/);
    const rankingRefresh = () => page.waitForResponse(response => new URL(response.url()).pathname === '/_helper/api/portal/ranking');
    await Promise.all([rankingRefresh(), claimDialog.getByRole('button', { name: '🎊 开心收下' }).click()]);
    await claimDialog.waitFor({ state: 'detached' }); await ecoCard.waitFor();
    assert.equal(await claimButton.count(), 0, 'a fresh ranking read clears the pending CTA');

    // A failed single claim stays in the dialog. Closing re-reads rather than repeating the POST or auto-opening again.
    pendingClaims = [{ ...rankClaim, month: '2026-09', dual_honor: false, choice_group: null }, { ...ecoClaim, dual_honor: false, choice_group: null }];
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto(rankingUrl('light')); await claimDialog.waitFor();
    assert.equal(await claimOptions.count(), 0);
    assert.match(await claimDialog.textContent(), /2026年10月.*拼单省钱王特别奖.*2.0B Token.*立即领取 \$10.00/);
    assert.equal(await claimDialog.locator('.fv-claim-aura').evaluate(el => getComputedStyle(el).animationName), 'none');
    assert.equal(await hall.locator('.fv-rk-podium-1').evaluate(el => getComputedStyle(el, '::after').animationName), 'none');
    await page.route(url => url.pathname === claimPath, route => route.fulfill({ status: 502, json: { detail: '奖励入账结果不确定，已转为待人工核对，请勿重复点击' } }), { times: 1 });
    await claimNow.click();
    await claimDialog.getByRole('alert').waitFor();
    assert.match(await claimDialog.getByRole('alert').textContent(), /待人工核对/);
    assert.equal(await claimNow.isVisible(), false);
    pendingClaims.pop();
    pendingClaims[0].claim_expires_at = new Date(await mockNow() + 30000).toISOString();
    await Promise.all([rankingRefresh(), page.keyboard.press('Escape')]);
    await claimDialog.waitFor({ state: 'detached' });
    await claimButton.waitFor();
    assert.equal(await claimDialog.count(), 0);
    await claimButton.click();
    assert.match(await claimDialog.textContent(), /2026年9月.*月度消耗第 2 名.*立即领取 \$20.00/);
    await page.clock.fastForward(60000);
    assert.match(await claimDialog.getByRole('alert').textContent(), /已到期/);
    assert(await claimNow.isDisabled());
    pendingClaims = [];
    await Promise.all([rankingRefresh(), page.keyboard.press('Escape')]);
    await claimDialog.waitFor({ state: 'detached' });
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    rankingAdmins = true; economical = { enabled: false };
    await page.setViewportSize({ width: 390, height: 844 });
    // Pricing page: site-wide usage in the selected group, the credits it deducted and what they convert to here, how that
    // compares with the official prices, and those prices themselves. One merged wide table with a two-tier
    // header, a pinned model column and pagination; above it the conversion basis and a neutral summary that
    // only ever repeats the server's totals. The paid ("推算") unit prices have no column, trigger or word left.
    const text = async locator => (await locator.textContent()).replace(/\s+/g, ' ').trim();
    const pricingCard = page.locator('.fv-pricing-card');
    const pricingPager = pricingCard.locator('.fv-pagination');
    const pricingRows = page.locator('.fv-pricing-row');
    const compare = () => page.locator('.fv-compare');
    const basis = () => page.locator('.fv-basis');
    const groupSelect = () => page.locator('select[aria-label="按量分组"]');
    // The basis line as its parts read, without its hidden explanation; the summary blocks as they read; one row's cells.
    const basisText = () => basis().evaluate(node => [...node.childNodes].filter(child => !(child.nodeType === 1 && child.classList.contains('fv-help-anchor'))).map(child => child.textContent.trim()).join(' '));
    const readBlocks = () => compare().locator('.fv-cmp-grid > div').evaluateAll(nodes => nodes.map(node => [...node.children].map(p => p.textContent.replace(/\s+/g, ' ').trim())));
    const rowCells = row => row.locator('td').evaluateAll(nodes => nodes.map(node => node.textContent.replace(/\s+/g, ' ').trim()));
    const headRow = () => page.locator('.fv-pricing-table thead tr:first-child th').evaluateAll(nodes => nodes.map(node => [node.textContent.trim(), node.getAttribute('rowspan'), node.getAttribute('colspan')]));
    const headLabels = () => page.locator('.fv-pricing-table thead tr:nth-child(2) th').evaluateAll(nodes => nodes.map(node => node.textContent.trim()));
    const noteTitle = row => row.locator('.fv-cmp-result .fv-muted').getAttribute('title');
    // The portal never gets the console's upstream account-cost column, regardless of session role.
    const COL = { model: 0, requests: 1, tokens: 2, deduction: 3, site: 4, verdict: 5, units: [6, 7, 8, 9], standard: 10 };
    const PORTAL_COLUMNS = 11;
    const PORTAL_HEAD = [['模型名', '2', null], ['用量统计', null, '3'], ['本站折算价', '2', null], ['与官方比较', '2', null], ['官方定价（$ / 1M）', null, '4'], ['官方标准价', '2', null]];
    const SUB_HEAD = ['请求数', '总 Token', '站内扣费', '输入', '输出', '缓存读', '缓存写'];
    // The same header with or without a basis and for the administrator; every row exactly as wide as it, and
    // none of the retired names left in it.
    const checkHead = async () => {
      assert.deepEqual(await headRow(), PORTAL_HEAD, 'the first header row in the settled order');
      assert.deepEqual(await headLabels(), SUB_HEAD, 'the second header row: usage, then the four official unit prices');
      assert.equal(await page.locator('.fv-pricing-table thead tr').count(), 2);
      assert.equal(await page.locator('.fv-pricing-table thead th.fv-sticky-col').count(), 1, 'the model column is the pinned one');
      assert.deepEqual(await pricingRows.evaluateAll(rows => [...new Set(rows.map(row => row.cells.length))]), [PORTAL_COLUMNS], 'every row is as wide as the header');
      const labels = [...(await headRow()).map(([label]) => label), ...(await headLabels())];
      for (const retired of ['参考单价', '推算单价', '官方参考估算', '价格比较']) assert.equal(labels.some(label => label.includes(retired)), false, `the header no longer says ${retired}`);
    };
    // [本站折算价, 与官方比较, 官方标准价] of one row.
    const moneyCells = async row => { const cells = await rowCells(row); return [cells[COL.site], cells[COL.verdict], cells[COL.standard]]; };
    // The deducted credits of every row on screen: an amount in 额度 with at most the digits upstream sent,
    // never dollars, and a dash for an unknown one.
    const deductions = async () => {
      const values = await pricingRows.evaluateAll(rows => rows.map(row => row.cells[3].textContent.replace(/\s+/g, ' ').trim()));
      for (const value of values) assert.match(value, /^(?:[\d,]+(?:\.\d{1,8})? 额度|—)$/, `${value} is an amount of credits`);
      return values;
    };
    // The entered-price marks as painted text in the four unit-price cells and the final amount: the shortest
    // element that says 补录, whether it is really shown, and its title. Null where a cell carries none.
    const enteredMarks = row => row.evaluate((row, columns) => columns.map(index => {
      const mark = [...row.cells[index].querySelectorAll('*')].filter(node => /补录/.test(node.textContent)).sort((a, b) => a.textContent.length - b.textContent.length)[0];
      if (!mark) return null;
      const box = mark.getBoundingClientRect(), style = getComputedStyle(mark);
      return [mark.textContent.trim(), box.width > 0 && box.height > 0 && style.visibility === 'visible' && style.display !== 'none' && style.opacity !== '0', mark.getAttribute('title')];
    }), [...COL.units, COL.standard]);
    // The retired paid unit prices leave nothing behind, whichever state the page is in.
    const nothingPaid = async () => {
      assert.equal(await page.locator('[data-price-detail="effective"]').count(), 0, 'no paid-price explanation is attached');
      assert.deepEqual(await page.locator('[data-price-detail]').evaluateAll(nodes => [...new Set(nodes.map(node => node.dataset.priceDetail))].filter(kind => !['site', 'reference', 'difference', 'unit', 'total'].includes(kind))), [], 'only the surviving explanations attach');
      assert.doesNotMatch(await page.locator('#feature-main').innerText(), /推算单价/, 'the retired column name is nowhere on the page');
    };
    // The summary is read by meaning. The official block is named after the official prices and repeats the
    // server's amounts; the entered block keeps its warning, is summed apart and never yields an official verdict.
    const officialBlock = (block, { count, headline, site, standard }) => {
      const [label, ...lines] = block, joined = lines.join(' ');
      assert.match(label, new RegExp(`^(?:按)?官方(?:定价|标准价)[^·]* · ${count} 个模型$`), 'the block is named after the official prices');
      if (headline) assert.ok(joined.includes(headline), `${joined} carries ${headline}`);
      else assert.doesNotMatch(joined, /预计|持平|便宜|贵 /, 'no verdict without a basis');
      assert.ok(joined.includes(site), `${joined} carries the site total`);
      assert.ok(joined.includes(`官方标准价 ${standard}`), `${joined} names the official standard total`);
      assert.doesNotMatch(joined, /补录|参考估算|参考单价|推算单价/);
    };
    const literal = value => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const enteredBlock = (block, { count, site, standard, verdict }) => {
      const [label, ...lines] = block, joined = lines.join(' ');
      assert.equal(label, `管理员补录 · 未核验为官方价 · ${count} 个模型`, 'the entered block keeps its warning');
      assert.ok(joined.includes(site), `${joined} carries the site total`);
      assert.match(joined, new RegExp(`补录[^｜$¥]* ${literal(standard)}`), 'the entered total is labelled as entered');
      if (verdict) assert.match(joined, verdict);
      else assert.doesNotMatch(joined, /预计|便宜|贵 /, 'no verdict without a basis');
      assert.doesNotMatch(joined, /比官方|与官方|官方标准价|官方定价|预计/, 'entered prices are never compared with the official ones');
    };
    await page.setViewportSize({ width: 1280, height: 900 });
    await require('./price-details.cjs')(page, origin);
    await page.goto(origin + '/_helper/features/pricing?token=x&theme=light');
    await pricingRows.first().waitFor();
    assert.equal(await groupSelect().inputValue(), '1', 'first open picks the first permitted standard group');
    await compare().getByRole('heading', { name: '预计节省 ¥1,196.00（92.28%）', exact: true }).waitFor();
    assert.equal(modelQueries.length, 1, 'initial response already covers the selected group');
    assert.deepEqual(await groupSelect().locator('option').allTextContents(), ['OpenAI 主力', 'Claude 专线']);
    await page.getByRole('combobox', { name: '时间段' }).selectOption('7');
    await compare().getByRole('heading', { name: '预计节省 ¥1,196.00（92.28%）', exact: true }).waitFor();
    assert.equal(new URLSearchParams(modelQueries.at(-1)).get('group_id'), '1');
    assert.equal(await basisText(), '折算基准 每 ¥1 = 10 额度 · 每 US$1 = ¥7.20 · 生效 2026-12-01 08:00 折算估算，非个人实付', 'both rates and their effective date are shown');
    await page.waitForFunction(() => document.querySelector('.fv-pricing-row')?.textContent.includes('¥7.20'));
    await checkHead();
    await nothingPaid();
    assert.equal(await page.locator('.fv-pricing-stats,.grid > .card').count(), 0, 'no margin tiles for anyone');
    for (const word of ['净盈亏', '实际结余', '盈利', '亏损']) assert.equal(await page.locator('#feature-main').getByText(word, { exact: false }).count(), 0, `the old margin vocabulary (${word}) is gone`);
    // The acceptance example: 72 credits at 10 per ¥1 against a US$1.25 reference at ¥7.20, one row read from
    // the model to the official standard total. Usage keeps its full numbers in the titles.
    const first = await rowCells(pricingRows.nth(0));
    assert.deepEqual(first, ['gpt-sample', '1.0K', '1.5M', '72 额度', '¥7.20', '比官方便宜 ¥1.80（20%）', '$2', '$8', '$0.2', '—', '¥9.00'], 'the deduction reads as credits, never as dollars, and the official unit prices stay readable');
    assert.equal(await pricingRows.nth(0).locator('td').nth(COL.requests).getAttribute('title'), '1,000');
    assert.equal(await pricingRows.nth(0).locator('td').nth(COL.tokens).getAttribute('title'), '总 Token 1,503,701 · 输入 1,234,567 · 输出 234,567 · 缓存读 34,567 · 缓存写 0');
    assert.doesNotMatch(await pricingRows.nth(0).locator('td').nth(COL.deduction).getAttribute('title'), /\$/, 'the deduction is explained as credits');
    assert.deepEqual(await deductions(), ['72', '125', '90', '20', '15', '48', '46', '—', '0.0022', ...Array.from({ length: 11 }, (_, index) => String(19 + index))].map(value => value === '—' ? value : `${value} 额度`),
      'the deduction is what upstream recorded, with the digits it sent, and a dash when unknown');
    assert.deepEqual(await moneyCells(pricingRows.nth(1)), ['¥12.50', '比官方贵 ¥3.50（38.89%）', '¥9.00']);
    assert.deepEqual(await moneyCells(pricingRows.nth(2)), ['¥9.00', '与官方持平', '¥9.00']);
    assert.deepEqual(await moneyCells(pricingRows.nth(3)), ['¥2.00', '比官方贵 ¥2.00', '¥0.00'], 'no share against a zero reference');
    const free = await rowCells(pricingRows.nth(3));
    assert.deepEqual(COL.units.map(index => free[index]), ['$0', '$0', '$0', '—'], 'a free official price is a zero and a missing one a dash');
    // An entered price is labelled wherever it appears and is only compared with itself: a visible 「补录」 in
    // every unit-price cell that carries a price, the original warning beside the final amount, and a verdict
    // that names the entered price and never the official one.
    const customRow = pricingRows.nth(4), customCells = await rowCells(customRow);
    assert.equal(customCells[COL.model], 'custom-model补录参考价');
    assert.equal(await customRow.locator('.pill.amber').getAttribute('title'), '管理员补录 · 未核验为官方价');
    assert.deepEqual(customCells.slice(COL.site, COL.verdict + 1), ['¥1.50', '相对补录参考价便宜 ¥0.50（25%）']);
    assert.doesNotMatch(customCells[COL.verdict], /官方|预计/, 'an entered price gets no official verdict');
    assert.deepEqual(COL.units.map(index => customCells[index]), ['$8补录', '$8补录', '—', '—'], 'each entered unit price carries the visible short mark; a missing one stays a bare dash');
    assert.equal(customCells[COL.standard], '¥2.00管理员补录 · 未核验为官方价', 'the final amount keeps the original warning');
    assert.deepEqual(await enteredMarks(customRow), [['补录', true, null], ['补录', true, null], null, null, ['管理员补录 · 未核验为官方价', true, null]], 'the marks are painted text, not only a title');
    assert.deepEqual(await pricingRows.evaluateAll(rows => rows.slice(0, 5).map(r => r.className)),
      ['fv-pricing-row price-cheaper', 'fv-pricing-row price-dearer', 'fv-pricing-row', 'fv-pricing-row price-dearer', 'fv-pricing-row']);
    for (const dark of [false, true]) {
      await page.evaluate(d => document.documentElement.classList.toggle('dark', d), dark);
      for (const i of [0, 1]) {
        const target = pricingRows.nth(i), colors = async () => target.locator('td').evaluateAll(cells => [...new Set(cells.map(c => getComputedStyle(c).backgroundColor))]);
        await page.mouse.move(0, 0);
        assert.deepEqual(await colors(), [dark ? ['rgb(16, 51, 41)', 'rgb(59, 32, 40)'][i] : ['rgb(236, 253, 245)', 'rgb(254, 242, 242)'][i]]);
        await target.locator('td').first().hover();
        assert.deepEqual(await colors(), [dark ? ['rgb(22, 69, 54)', 'rgb(76, 40, 49)'][i] : ['rgb(209, 250, 229)', 'rgb(254, 226, 226)'][i]]);
      }
    }
    await page.evaluate(() => document.documentElement.classList.remove('dark'));
    await page.mouse.move(0, 0);
    assert.equal(await pricingRows.nth(0).locator('.fv-cmp-source').count(), 0, 'a public price needs no mark');
    assert.deepEqual(await enteredMarks(pricingRows.nth(0)), [null, null, null, null, null]);
    // Rows without a verdict keep their usage and the site's own amount, and say why; a missing price is never
    // read as zero.
    assert.equal((await rowCells(pricingRows.nth(5)))[COL.verdict], '未收录参考价');
    assert.equal(await pricingRows.nth(5).locator('.pill.gray').textContent(), '未收录参考价');
    assert.deepEqual(await moneyCells(pricingRows.nth(5)), ['¥4.80', '未收录参考价', '未收录参考价'], 'the deduction still converts; nothing stands in for a missing price');
    const partial = await rowCells(pricingRows.nth(6));
    assert.deepEqual([partial[COL.verdict], partial[COL.deduction], partial[COL.units[3]]], ['无法完整比较', '46 额度', '—'], 'the raw deduction stays and the missing cache-write price stays missing');
    assert.equal(await noteTitle(pricingRows.nth(6)), '有 Token 用量的类别缺少参考单价，不按 0 计，未计入汇总');
    const broken = await rowCells(pricingRows.nth(7));
    assert.deepEqual([broken[COL.verdict], broken[COL.deduction], broken[COL.site]], ['数据不全', '—', '扣费数据无效'], 'a missing payment is not a zero payment');
    assert.equal(await noteTitle(pricingRows.nth(7)), '上游返回的用量或费用字段缺失或无效，未计入汇总');
    assert.deepEqual(await moneyCells(pricingRows.nth(8)), ['¥0.00022', '比官方便宜 ¥0.00032（59.26%）', '¥0.00054'], 'a sub-cent amount keeps the digits that make it visible');
    assert.match(await text(compare().locator('.fv-cmp-scope')), /^比较范围：OpenAI 主力 · \d{4}-\d{2}-\d{2} 至 \d{4}-\d{2}-\d{2} · 全站用户的余额扣费 · [^·]*取价 2026-11-28 02:00$/);
    // Public and entered totals stay apart, next to the rows the server left out.
    const checkJudgedBlocks = async () => {
      const blocks = await readBlocks();
      assert.equal(blocks.length, 3);
      officialBlock(blocks[0], { count: 20, headline: '预计节省 ¥1,196.00（92.28%）', site: '本站折算价 ¥100.00', standard: '¥1,296.00' });
      enteredBlock(blocks[1], { count: 1, site: '本站折算价 ¥1.50', standard: '¥2.00', verdict: /相对补录\S*便宜 ¥0\.50（25%）/ });
      assert.deepEqual(blocks[2], ['未计入比价：4 个模型', '2 个未收录参考价', '1 个无法完整比较', '1 个数据不全']);
    };
    await checkJudgedBlocks();
    // The footer explains the renamed columns and the entered prices by meaning, not by rote wording.
    const foot = await text(page.locator('.fv-foot'));
    for (const part of [/官方定价[^。]*每百万 Token[^。]*美元单价/, /官方标准价[^。]*官方定价/, /补录/, /不是实际账单|只作参考/]) assert.match(foot, part, 'the footer explains the prices');
    assert.doesNotMatch(foot, /参考单价|参考估算|推算单价/);
    assert.equal(await pricingRows.count(), 20, 'first page shows 20 models');
    assert.equal(await pricingPager.locator('.fv-page-summary').textContent(), '显示第 1 到 20 条，共 25 条');
    // Exercise the widest navigation window inside a real phone-width card, not just the two-page fixture.
    await page.setViewportSize({ width: 320, height: 844 });
    await page.evaluate(() => document.querySelector('.fv-pricing-card').append(pagination({ total: 120, page: 5, pageSize: 10, onPage: n => { document.body.dataset.selectedPage = n; }, onPageSize() {} })));
    const longPager = pricingPager.last();
    assert(await longPager.evaluate(bar => [...bar.querySelectorAll('.fv-page-step')].every(step => step.getBoundingClientRect().left >= bar.getBoundingClientRect().left && step.getBoundingClientRect().right <= bar.getBoundingClientRect().right)), 'both step buttons fit even in the middle of twelve pages');
    await longPager.getByRole('button', { name: '下一页' }).click();
    assert.equal(await page.locator('body').getAttribute('data-selected-page'), '6');
    await longPager.evaluate(bar => { bar.remove(); window.scrollTo(0, 0); });
    await page.setViewportSize({ width: 390, height: 844 });
    assert.deepEqual(await stickyColumns(pricingCard, '.fv-sticky-col', '.fv-table-scroll', ['.fv-sticky-col']), ['rgb(249, 250, 251)', 'rgb(236, 253, 245)']);
    await page.getByRole('button', { name: '下一页', exact: true }).click();
    assert.equal(await pricingRows.count(), 5, 'second page shows remaining 5 models');
    assert.equal(await pricingPager.locator('.fv-page-summary').textContent(), '显示第 21 到 25 条，共 25 条');
    assert((await pricingRows.last().textContent()).includes('未收录参考价'));
    // The summary is the server's total over every comparable row: it does not follow the page on screen.
    await checkJudgedBlocks();
    // The units and the comparison are explained under one icon, which opens on hover or focus and fits a phone.
    const helpButton = basis().getByRole('button', { name: '说明', exact: true }), bubble = basis().locator('[role="tooltip"]');
    assert.equal(await bubble.isVisible(), false);
    await helpButton.hover(); await bubble.waitFor();
    const helpBox = await bubble.boundingBox(); assert(helpBox.x >= 0 && helpBox.x + helpBox.width <= 390, 'the explanation fits the phone width');
    // The explanation is read by meaning: how each renamed amount is built, what the difference and the share
    // are, that none of it is what anyone paid, where the official prices come from, that entered prices stay
    // apart from the official comparison, and which usage is counted.
    const explanation = (await bubble.innerText()).replace(/\s+/g, ' ');
    for (const part of [
      /本站折算价\s*=\s*[^。]*站内额度\s*÷\s*每 ¥1 对应的额度/,
      /官方标准价\s*[:：=]\s*[^。]*官方定价[^。]*人民币/,
      /差价\s*=\s*本站折算价\s*[−-]\s*官方标准价/,
      /百分比[^。]*官方标准价[^。]*为零时不计百分比/,
      /非个人实付[^。]*不从优惠充值、赠送额度或订阅/,
      /官方定价[^。]*公开价格库/,
      /管理员补录[^。]*未核验为官方价[^。]*单独汇总/,
      /不计入与官方的比较/,
      /仅统计实际记为余额扣费的用量[^。]*不含历史订阅记录/,
      /订阅分组或混合用量暂不可比/, /缺单价的行不按 0 计/,
    ]) assert.match(explanation, part, 'the explanation covers every rule');
    assert.doesNotMatch(explanation, /参考单价|参考估算|推算单价/);
    await page.mouse.move(0, 0); await bubble.waitFor({ state: 'hidden' });
    await helpButton.focus(); await bubble.waitFor();
    await page.screenshot({ path: path.join(directory, 'pricing-mobile-light.png'), fullPage: true });
    await helpButton.blur(); await bubble.waitFor({ state: 'hidden' });
    await groupSelect().selectOption('2');
    await page.waitForFunction(() => document.querySelectorAll('.fv-pricing-row').length === 3);
    assert.equal(await pricingPager.locator('.fv-page-summary').textContent(), '显示第 1 到 3 条，共 3 条', 'changing group resets pagination to page 1');
    const groupBlocks = await readBlocks();
    assert.equal(groupBlocks.length, 2, 'a source without a judged row gets no block');
    officialBlock(groupBlocks[0], { count: 20, headline: '预计节省 ¥1,196.00（92.28%）', site: '本站折算价 ¥100.00', standard: '¥1,296.00' });
    assert.deepEqual(groupBlocks[1], ['未计入比价：1 个模型', '共扣 30 额度，折合 ¥3.00', '1 个未收录参考价']);
    // Without a basis nothing is converted: the header stays the same, the raw deduction and the USD estimate
    // stand in, and no verdict is drawn.
    pricingMode = 'no-basis';
    await groupSelect().selectOption('1');
    await page.waitForFunction(() => document.querySelector('.fv-basis')?.textContent.includes('未设置完整折算基准') && document.querySelectorAll('.fv-pricing-row').length === 20);
    assert.match(await basisText(), /^未设置完整折算基准，暂无法比较 未设额度兑换率 · 未设美元汇率.*站点经营 → 成本与定价/);
    await checkHead();
    await nothingPaid();
    assert.deepEqual(await moneyCells(pricingRows.nth(0)), ['未设额度兑换率', '未设置折算基准，暂无法比较', 'US$1.2500（未设美元汇率）']);
    assert.deepEqual(await moneyCells(pricingRows.nth(5)), ['未设额度兑换率', '未收录参考价', '未收录参考价']);
    assert.deepEqual((await deductions()).slice(0, 2), ['72 额度', '125 额度'], 'the deducted credits need no conversion basis');
    assert.equal(await compare().locator('.fv-cmp-verdict').count(), 0, 'no verdict without a basis');
    const rawBlocks = await readBlocks();
    officialBlock(rawBlocks[0], { count: 20, site: '本站扣费 1,000 额度', standard: '$180.00（USD）' });
    enteredBlock(rawBlocks[1], { count: 1, site: '本站扣费 15 额度', standard: '$0.28（USD）' });
    assert.deepEqual(rawBlocks[2], ['未计入比价：4 个模型', '2 个未收录参考价', '1 个无法完整比较', '1 个数据不全'], 'the raw totals are still the server\'s own');
    // An answer without any comparison shows no amounts and no verdict, and never a zero: the same header, the
    // usage, the deducted credits and the official unit prices.
    pricingMode = 'legacy';
    await groupSelect().selectOption('2');
    await page.waitForFunction(() => !document.querySelector('.fv-basis') && document.querySelectorAll('.fv-pricing-row').length === 3);
    assert.equal(await compare().count(), 0); assert.equal(await basis().isVisible(), false);
    await checkHead();
    await nothingPaid();
    assert.deepEqual(await moneyCells(pricingRows.first()), ['无折算数据', '暂无法比较', '无折算数据']);
    assert.deepEqual(await rowCells(pricingRows.first()), ['gpt-sample', '1.0K', '1.5M', '72 额度', '无折算数据', '暂无法比较', '$2', '$8', '$0.2', '—', '无折算数据']);
    // A compact server fixture exercises each direction at headline level, independent of table pagination.
    const pricePath = /\/_helper\/api\/portal\/models(?:\?.*)?$/;
    const dateFilter = page.getByRole('combobox', { name: '时间段' });
    const contract = pricingContract(25);
    const sampleTotals = { ...judged(72, 1.25), rows: 1, actual_cost: '72.00' };
    let officialTotals = sampleTotals, standardAvailable = true;
    const mockModels = async route => {
      const query = new URL(route.request().url()).searchParams;
      const groups = standardAvailable ? [{ id: 1, name: '按量' }, { id: 2, name: '备用' }] : [];
      const selected = groups.length ? Number(query.get('group_id') ?? 1) : null;
      const models = selected === 1 ? contract.models : [];
      const comparison = { ...contract.comparison, scope: selected ? 'standard' : 'unknown',
        official: selected === 1 ? officialTotals : null, custom: selected === 1 ? contract.comparison.custom : null };
      return route.fulfill({ json: { ...Object.fromEntries(query), groups, group_id: selected, models, comparison,
        summary: pricingSummary(models, comparison), group_estimate: null } });
    };
    await page.route(pricePath, mockModels);
    await groupSelect().selectOption('1');
    await compare().getByRole('heading', { name: '预计节省 ¥1.80（20%）', exact: true }).waitFor();
    await compare().locator('.fv-cmp-line').filter({ hasText: /本站折算价 ¥7\.20 ｜ 官方标准价 ¥9\.00/ }).waitFor();
    for (const [paid, ref, headline, range] of [[125, 1.25, '预计多花 ¥3.50（38.89%）', 'month'], [90, 1.25, '预计与官方持平', '30'], [20, 0, '预计多花 ¥2.00', '7']]) {
      officialTotals = { ...judged(paid, ref), rows: 1 }; await dateFilter.selectOption(range);
      await compare().getByRole('heading', { name: headline, exact: true }).waitFor();
    }
    officialTotals = null; await dateFilter.selectOption('30');
    await compare().getByText('管理员补录 · 未核验为官方价 · 1 个模型', { exact: true }).waitFor();
    assert.equal(await compare().getByRole('heading').count(), 0, 'no official verdict over entered prices');
    // Delay a previous selection, then complete it after the current answer has painted.
    let release, entered;
    const waiting = new Promise(resolve => { entered = resolve; });
    await page.route(pricePath, async route => { entered(); await new Promise(resolve => { release = resolve; }); await mockModels(route); }, { times: 1 });
    officialTotals = sampleTotals;
    await dateFilter.selectOption('month'); await waiting;
    assert.equal(await compare().count(), 0, 'old summary is removed while loading');
    await groupSelect().selectOption('2');
    await page.getByText('当前条件下暂无使用记录', { exact: true }).waitFor();
    const slowReply = page.waitForResponse(res => res.url().includes('/portal/models?') && new URL(res.url()).searchParams.get('group_id') === '1');
    release(); await (await slowReply).finished(); await page.evaluate(() => new Promise(requestAnimationFrame));
    assert.equal(await groupSelect().inputValue(), '2'); assert.equal(await compare().getByRole('heading').count(), 0);
    standardAvailable = false;
    await page.goto(origin + '/_helper/features/pricing?token=x'); await page.getByText('暂无可用于价格统计的公开按量分组', { exact: true }).waitFor();
    assert.equal(await groupSelect().isDisabled(), true);
    assert.equal(await groupSelect().locator('option').count(), 0);
    await page.unroute(pricePath, mockModels);
    // No verified catalog at all is different from a verified catalog lacking this model.
    // Preserve the site's independently computable amount but do not invent a reference price.
    const offline = async route => route.fulfill({ json: { groups: [{ id: 1, name: '公开按量', subscription_type: 'standard' }], group_id: 1, catalog: false,
      group_estimate: null, summary: { rows: 1, unpriced: null, estimated: 0, actual_cost: '0.00', net: null, coverage: 'unavailable' },
      models: [{ model: 'fixture-without-a-catalog', actual_cost: 3218.8, official: null, comparison: { source: null, status: 'unavailable', site_cny: '321.88', missing: { reference_cny: '参考价暂不可用' } } }],
      comparison: { ...contract.comparison, official: null, custom: null, scope: 'standard' } } });
    await page.route(pricePath, offline);
    await page.goto(origin + '/_helper/features/pricing?token=x');
    await pricingRows.first().locator('.pill.gray').filter({ hasText: /^参考价暂不可用$/ }).waitFor();
    assert.deepEqual(await moneyCells(pricingRows.first()), ['¥321.88', '参考价暂不可用', '参考价暂不可用']);
    assert.deepEqual(await deductions(), ['3,218.8 额度'], 'the deducted credits need no price either');
    await page.unroute(pricePath, offline);
    const groupSummary = page.locator('.helper-gc-summary');
    const detail = groupSummary.locator('.gc-sum-detail');
    const breakdown = groupSummary.locator('.gc-cost-breakdown');
    const compact = async locator => (await locator.innerText()).replace(/[\s,]/g, '');
    pricingMode = 'allocation';
    let memberView;
    for (const token of ['x', 'fixture-admin-jwt']) {
      await page.goto(origin + `/_helper/features/pricing?token=${token}&theme=light`);
      await pricingRows.first().waitFor();
      await checkHead();
      assert.equal(new URLSearchParams(modelQueries.at(-1)).has('start_date'), false, 'both roles use the site rolling window');
      await groupSummary.locator('.gc-status-label.gc-balanced').waitFor();
      assert.match(await groupSummary.locator('.gc-headline').innerText(), /0\.5×/);
      assert.equal(await groupSummary.locator('.gc-meter,.gc-scale').count(), 0);
      for (const value of ['0.516667×', '¥300.00', '+¥10.00', '103.33%', '6,000 额度']) {
        await groupSummary.locator('.gc-sum-grid').getByText(value, { exact: true }).waitFor();
      }
      await detail.locator('summary').click();
      await breakdown.waitFor();
      const platforms = breakdown.locator('.gc-cost-platform');
      assert.equal(await platforms.count(), 2);
      const annual = platforms.filter({ hasText: /^OpenAI/ }), monthly = platforms.filter({ hasText: /^Gemini/ });
      assert.match(await compact(annual), /¥4800\.00÷12≈¥400\.00/);
      assert.match(await compact(monthly), /2笔.*¥80\.00/);
      assert.match(await compact(annual.locator('.gc-cost-current')), /OpenAI主力.*¥400\.00×60%≈¥240\.00/);
      assert.match(await compact(annual), /Claude专线.*¥400\.00×40%≈¥160\.00/);
      assert.match(await compact(monthly.locator('.gc-cost-current')), /OpenAI主力.*¥80\.00×75%≈¥60\.00/);
      assert.match(await compact(monthly), /Claude专线.*¥80\.00×25%≈¥20\.00/);
      assert.match(await compact(breakdown.locator('.gc-cost-total')), /¥240\.00\+¥60\.00≈¥300\.00/);
      // Inspect each numeric fraction with its own result, not just the figures above the disclosure.
      const equations = await detail.locator('math:visible').evaluateAll(nodes => nodes.map(math =>
        [...math.querySelectorAll('mtext')].map(part => part.textContent.replace(/[\s,]/g, '')).slice(-3)));
      for (const expected of [['300.00×10', '6000.00', '0.5×'], ['3100.00', '6000.00', '0.516667×']]) {
        assert(equations.some(parts => expected.every((value, i) => parts[i] === value)), `missing numeric formula: ${expected}`);
      }
      const calculation = await compact(detail);
      assert.match(calculation, /\(4800\.00÷12×60%\+80\.00×75%\)×10÷6000\.00.*0\.5×/);
      assert.match(calculation, /3100\.00额度÷10额度\/元≈¥310\.00/);
      assert.match(calculation, /¥310\.00−¥300\.00≈\+¥10\.00/);
      assert.match(calculation, /¥310\.00÷¥300\.00×100%≈103\.33%/);
      const view = [await compact(groupSummary), await compact(compare()), await rowCells(pricingRows.first())];
      if (memberView) assert.deepEqual(view, memberView, 'the full pricing view is identical for both roles');
      else memberView = view;
      assert(await groupSummary.evaluate(el => document.documentElement.scrollWidth <= innerWidth &&
        [el, ...el.querySelectorAll('.gc-cost-platform,.gc-cost-total,.gc-sum-detail')].every(node => {
          const rect = node.getBoundingClientRect();
          return rect.left >= 0 && rect.right <= innerWidth && node.scrollWidth <= node.clientWidth + 1;
        })), 'expanded allocation and formulas fit the phone width');
      await dateFilter.selectOption('7');
      await pricingRows.first().waitFor();
      assert.equal(await groupSummary.count(), 0, 'a different range keeps only the comparison');
      assert(await compare().isVisible());
      await dateFilter.selectOption('30');
      await groupSummary.locator('.gc-status-label.gc-balanced').waitFor();
      await groupSelect().selectOption('2');
      await page.getByText('当前条件下暂无使用记录', { exact: true }).waitFor();
      assert.equal(await groupSummary.count(), 0);
      assert.doesNotMatch(await page.locator('#feature-main').textContent(), /4800\.00|103\.33%|0\.516667×/);
    }
    pricingMode = 'standard';
    await page.goto(origin + '/_helper/features/pricing?token=x&theme=dark');
    await pricingRows.first().waitFor();
    assert.deepEqual(await stickyColumns(pricingCard, '.fv-sticky-col', '.fv-table-scroll', ['.fv-sticky-col']), ['rgb(30, 41, 59)', 'rgb(16, 51, 41)']);
    assert.deepEqual(await groupSelect().locator('option').allTextContents(), ['OpenAI 主力', 'Claude 专线']);
    pricingMode = 'cases';
    await page.goto(origin + '/_helper/features/pricing?token=fixture-admin-jwt&theme=light');
    await pricingRows.first().waitFor();
    await checkHead();
    await nothingPaid();
    assert(!calls.some(path => path.endsWith('/modules')), 'portal data checks access without an extra preflight');
    assert.equal(await page.locator('.fv-pricing-stats,.grid > .card').count(), 0);
    // Only the separate group estimate can describe a profit, never the price comparison or model rows.
    for (const word of ['净盈亏', '实际结余', '盈利', '亏损']) {
      const matches = page.locator('#feature-main').getByText(word, { exact: false });
      assert.equal(await matches.evaluateAll((nodes, word) => nodes.filter(node => word !== '盈利' || !node.closest('.helper-gc-summary')).length, word), 0,
        `the old margin vocabulary (${word}) is gone outside the group estimate`);
    }
    assert.equal(await groupSelect().inputValue(), '1');
    assert.match(await text(compare().locator('.fv-cmp-scope')), /^比较范围：OpenAI 主力 · \d{4}-\d{2}-\d{2} 至 \d{4}-\d{2}-\d{2} · 全站用户的余额扣费 · [^·]*取价 2026-11-28 02:00$/);
    await compare().locator('.fv-cmp-grid').waitFor();
    const adminBlocks = await readBlocks();
    officialBlock(adminBlocks[0], { count: 2, headline: '预计节省 ¥10.55（97.69%）', site: '本站折算价 ¥0.25', standard: '¥10.80' });
    enteredBlock(adminBlocks[1], { count: 1, site: '本站折算价 ¥0.60', standard: '¥57.60', verdict: /相对补录\S*便宜 ¥57\.00（98\.96%）/ });
    assert.deepEqual(adminBlocks[2], ['未计入比价：3 个模型', '1 个无法完整比较', '1 个未收录参考价', '1 个数据不全'], 'both roles use the same comparison buckets');
    const verdicts = pricingRows.locator('.fv-cmp-result');
    assert.deepEqual(await verdicts.allTextContents(), ['无法完整比较', '相对补录参考价便宜 ¥57.00（98.96%）', '比官方便宜 ¥10.65（98.61%）', '比官方贵 ¥0.10', '未收录参考价', '数据不全']);
    assert.deepEqual(await moneyCells(pricingRows.nth(3)), ['¥0.10', '比官方贵 ¥0.10', '¥0.00'], 'a free reference is still compared, with no share against zero');
    assert.deepEqual(await enteredMarks(pricingRows.nth(1)), [['补录', true, null], null, null, null, ['管理员补录 · 未核验为官方价', true, null]], 'the administrator sees the same entered marks');
    // Zero, fractional and unknown deductions are still in credits. No account cost for either role.
    assert.deepEqual(await pricingRows.evaluateAll((rows, COL) => rows.map(row => {
      const cells = [...row.cells].map(cell => cell.textContent.replace(/\s+/g, ' ').trim());
      return [cells[COL.deduction], ...COL.units.map(index => cells[index]), cells[COL.standard]];
    }), COL), [['6 额度', '$2', '—', '—', '—', '缺少已用 Token 类别的单价'], ['6 额度', '$8补录', '—', '—', '—', '¥57.60管理员补录 · 未核验为官方价'],
      ['1.5 额度', '$1.5', '—', '—', '—', '¥10.80'], ['1 额度', '$0', '—', '—', '—', '¥0.00'],
      ['0 额度', '—', '—', '—', '—', '未收录参考价'], ['—', '$2', '—', '—', '—', '¥14.40']]);
    assert.equal(await pricingCard.getByRole('columnheader', { name: '上游账号记账成本' }).count(), 0);
    // The direction is carried by the words alone: a verdict has the colour of any other cell, in both themes.
    const styles = (locator, key) => locator.evaluateAll((nodes, key) => nodes.map(node => getComputedStyle(node)[key]), key);
    for (const dark of [false, true]) {
      await page.evaluate(dark => document.documentElement.classList.toggle('dark', dark), dark);
      const plain = await pricingRows.first().locator('td').nth(6).evaluate(node => getComputedStyle(node).color);
      assert((await styles(verdicts, 'color')).every(value => value === plain), 'a verdict is plain text whichever way it goes');
      assert.equal(await pricingRows.evaluateAll(rows => rows.some(row => /fv-profit|fv-loss/.test(row.className))), false, 'legacy profit/loss colors are not used');
    }
    await page.getByRole('combobox', { name: '按量分组', exact: true }).selectOption('2');
    await compare().getByText('未计入比价：1 个模型', { exact: true }).waitFor();
    assert.equal(await text(compare().locator('.fv-cmp-notice')), '所选范围内没有可完整比较的模型（无法完整比较），未按 0 计。');
    assert.match(await text(compare().locator('.fv-cmp-scope')), /^比较范围：Claude 专线 · /);
    assert.equal(leaks, 0); assert.equal(await page.evaluate(() => localStorage.length + sessionStorage.length), 0); assert.deepEqual(errors, []);
    await page.close();

    // 可用模型 is display only and copy-first: names as the gateway lists them, the facts the public
    // catalog states, reference prices that are never this site's, and no admin or picker chrome.
    const models = await browser.newPage({ viewport: { width: 1280, height: 1000 }, locale: 'zh-CN' });
    models.on('pageerror', error => errors.push(error.message));
    const openCatalog = async (body, theme = 'light', width = 1280) => {
      catalogBody = body;
      await models.setViewportSize({ width, height: 900 });
      await models.goto(origin + `/_helper/features/catalog?token=fixture-jwt&theme=${theme}`);
      await models.locator(body.groups.some(group => group.models.length) ? '.fv-cat-row' : '.fv-cat-group').first().waitFor();
    };
    // The catalog opening keeps a visible spinner and never flashes the no-match state while the
    // first read is in flight.
    let releaseCatalog;
    const catalogHeld = new Promise(resolve => { releaseCatalog = resolve; });
    await models.route(url => url.pathname === '/_helper/api/portal/catalog', async route => { await catalogHeld; await route.continue(); }, { times: 1 });
    catalogBody = catalogContract();
    await models.goto(origin + '/_helper/features/catalog?token=fixture-jwt&theme=light');
    await models.getByText('正在加载可用模型…', { exact: true }).waitFor();
    assert.equal(await models.locator('.fv-cat-none').isVisible(), false, 'the loading state never flashes the no-match line');
    assert.equal(await models.locator('.fv-cat-group').count(), 0, 'the loading state paints no half-filled group');
    releaseCatalog();
    await models.locator('.fv-cat-row').first().waitFor();
    assert.equal(await models.getByText('正在加载可用模型…', { exact: true }).evaluateAll(nodes => nodes.filter(node => node.offsetParent !== null).length), 0, 'the opening spinner ends with the first paint');
    await openCatalog(catalogContract());
    assert.equal(new URL(models.url()).search, '');
    assert((await models.title()).includes('可用模型'));
    assert.equal(await models.locator('#feature-main h1,.page-head,select,[role="tablist"],#feature-main a').count(), 0, 'no duplicate title, picker or links');
    assert.deepEqual(await models.locator('.fv-cat-table th').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['模型', '输入 → 输出', '思考强度', '上下文 / 最大输出', '参考价']);
    assert.equal(await models.locator('.fv-cat-table th').last().getAttribute('title'), '优先为公开模型库的厂商公开价；标「管理员补录」的为管理员补录的参考价，未核验为官方价。USD / 百万 Token，不是本站售价');
    assert.deepEqual(await models.locator('.fv-cat-group .helper-group-badge').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['OpenAI 主力', 'Gemini 备用', 'Claude 专线']);
    assert.match(await text(models.locator('.fv-cat-toolbar')), /^3 个分组 · 4 个模型 · 更新于 \d{2}:\d{2}$/);
    const rows = models.locator('.fv-cat-row'), row = rows.nth(0);
    const cells = async locator => locator.locator('td').evaluateAll(nodes => nodes.map(node => node.textContent.replace(/\s+/g, ' ').trim()));
    assert.deepEqual(await cells(row), ['gpt-5.2', '文本 图片 → 文本', 'lowmediumhighxhigh', '400.0K / 128.0K', '输入 $1.25 · 输出 $10缓存读 $0.125']);
    assert.equal(await row.locator('.fv-cat-reasoning .fv-muted').count(), 0, 'no trailing 默认 label beside effort pills');
    // `none` is never published, whichever source states it, and the remaining levels are buttons in the catalog's order.
    assert.equal((await text(models.locator('.fv-cat'))).includes('none'), false, 'the off level is not a level the page offers');
    assert.deepEqual(await row.locator('.fv-cat-effort').evaluateAll(nodes => nodes.map(node => [node.tagName, node.textContent, node.classList.contains('is-default')])),
      [['BUTTON', 'low', false], ['BUTTON', 'medium', false], ['BUTTON', 'high', true], ['BUTTON', 'xhigh', false]], 'the default level is marked');
    assert.equal(await row.getByRole('button', { name: '复制档位 high', exact: true }).getAttribute('title'), 'high（模型默认） · 高');
    assert.equal(await row.getByRole('button', { name: '复制档位 low', exact: true }).getAttribute('title'), 'low · 低');
    assert.equal(await row.locator('th').count(), 0);
    assert.deepEqual(await cells(rows.nth(1)), ['claude-opus-4-5', '文本 图片 → —', '支持思考', '200.0K / 64.0K', '输入 $5 · 输出 $25缓存读 $0.5 · 缓存写 $3.75'], 'a missing output list or unpublished levels states nothing instead of guessing');
    // An entered price is shown where the catalog has none, labelled as entered, with no capability guessed for it.
    assert.deepEqual(await cells(rows.nth(2)), ['enterprise-ft', '—', '—', '—', '输入 $3 · 输出 $12管理员补录 · 参考价']);
    assert.equal(await rows.nth(2).locator('.fv-cat-source').getAttribute('title'), '管理员补录 · 未核验为官方价');
    assert.equal(await rows.nth(2).locator('.fv-cat-source').evaluate(node => node.classList.contains('amber')), true);
    assert.equal(await row.locator('.fv-cat-source').count(), 0, 'a public price carries no mark');
    assert.deepEqual(await cells(rows.nth(3)), ['private-finetune', '—', '—', '—', '未收录参考价'], 'an unknown model keeps its name and copy button only');
    assert.equal(await rows.nth(3).getByRole('button', { name: '复制 private-finetune', exact: true }).count(), 1);
    assert((await text(models.locator('.fv-cat-group').nth(1))).includes('当前未公布可用模型'), 'an empty listing and an unreadable one read differently');
    assert((await text(models.locator('.fv-cat-group').nth(2))).includes('暂时无法读取该分组的模型清单'));
    assert.equal(await models.locator('.fv-cat-group').nth(2).locator('button').count(), 0);
    assert.equal(await text(models.locator('.fv-cat-group').nth(2).locator('.fv-cat-count')), '', 'an unreadable listing is never announced as a group with no models');
    assert.match(await text(models.locator('.fv-cat-foot')), /公开模型库，仅供参考。 参考价优先为公开模型库的厂商公开价（USD \/ 百万 Token）；标「管理员补录」的为管理员补录的参考价，未核验为官方价。均不是本站售价。/);
    assert.equal(await models.locator('.fv-cat-note').count(), 0, 'why a listing is missing is administrator detail');
    // Copy: the Clipboard API first, the hidden selection in a frame that is not allowed to use it, a selected name if both fail.
    const copy = row.getByRole('button', { name: '复制 gpt-5.2', exact: true }), status = models.locator('#feature-main [role="status"]');
    await models.evaluate(() => { window.__copied = []; navigator.clipboard.writeText = async value => { window.__copied.push(value); }; });
    await copy.click(); await models.waitForFunction(() => document.querySelector('#feature-main [role="status"]').textContent === '已复制 gpt-5.2');
    assert.deepEqual(await models.evaluate(() => window.__copied), ['gpt-5.2']);
    assert.equal(await copy.evaluate(node => node.classList.contains('is-copied')), true);
    await models.waitForFunction(() => !document.querySelector('.fv-cat-row .fv-copy').classList.contains('is-copied'));
    assert.equal(await models.locator('.fv-copy-source').count(), 0);
    await models.evaluate(() => { window.__selections = []; navigator.clipboard.writeText = async () => { throw new DOMException('Denied', 'NotAllowedError'); };
      document.execCommand = command => { window.__selections.push([command, document.activeElement.value]); return true; }; });
    await copy.click(); await models.waitForFunction(() => window.__selections.length === 1);
    assert.deepEqual(await models.evaluate(() => window.__selections[0]), ['copy', 'gpt-5.2'], 'a denied Clipboard API falls back to a selection copy');
    assert.equal(await models.locator('.fv-copy-source').count(), 0, 'the helper textarea does not linger');
    await models.evaluate(() => { document.execCommand = () => false; });
    await copy.click(); await models.waitForFunction(() => document.querySelector('#feature-main [role="status"]').textContent === '复制失败，请手动复制 gpt-5.2');
    assert.equal(await models.evaluate(() => window.getSelection().toString()), 'gpt-5.2', 'when nothing can be copied the name is selected for Ctrl/⌘+C');
    // A level copies its raw value, by click or from the keyboard, with the same fallbacks; nothing else is copied with it.
    await models.evaluate(() => { window.__copied = []; navigator.clipboard.writeText = async value => { window.__copied.push(value); }; });
    const high = row.getByRole('button', { name: '复制档位 high', exact: true });
    await high.click(); await models.waitForFunction(() => document.querySelector('#feature-main [role="status"]').textContent === '已复制 high');
    assert.deepEqual(await models.evaluate(() => window.__copied), ['high'], 'the English value is copied, never the Chinese label');
    assert.equal(await high.evaluate(node => node.classList.contains('is-copied')), true);
    await models.waitForFunction(() => !document.querySelector('.fv-cat-effort').classList.contains('is-copied'));
    await row.getByRole('button', { name: '复制档位 low', exact: true }).focus(); await models.keyboard.press('Enter');
    await models.waitForFunction(() => window.__copied.length === 2);
    assert.deepEqual(await models.evaluate(() => window.__copied), ['high', 'low'], 'Enter on a focused level copies it');
    await models.evaluate(() => { window.__selections = []; navigator.clipboard.writeText = async () => { throw new DOMException('Denied', 'NotAllowedError'); };
      document.execCommand = command => { window.__selections.push([command, document.activeElement.value]); return true; }; });
    await row.getByRole('button', { name: '复制档位 medium', exact: true }).click(); await models.waitForFunction(() => window.__selections.length === 1);
    assert.deepEqual(await models.evaluate(() => window.__selections[0]), ['copy', 'medium'], 'a denied Clipboard API falls back to a selection copy for a level too');
    assert.equal(await models.locator('.fv-copy-source').count(), 0);
    await models.evaluate(() => { document.execCommand = () => false; });
    await row.getByRole('button', { name: '复制档位 medium', exact: true }).click(); await models.waitForFunction(() => document.querySelector('#feature-main [role="status"]').textContent === '复制失败，请手动复制 medium');
    assert.equal(await models.locator('.fv-copy-source').count(), 0, 'the helper textarea does not linger after a failed copy');
    // Search filters models, or keeps a whole group matched by its name.
    const search = models.getByRole('searchbox', { name: '搜索模型或分组' });
    await search.fill('CLAUDE');
    assert.equal(await models.locator('.fv-cat-row:not([hidden])').count(), 1);
    assert.equal(await text(models.locator('.fv-cat-group').first().locator('.fv-cat-count')), '1 / 4 个模型');
    assert.equal(await models.locator('.fv-cat-group:not([hidden])').count(), 1);
    await search.fill('主力');
    assert.equal(await models.locator('.fv-cat-row:not([hidden])').count(), 4, 'a group matched by its name keeps every model');
    assert.equal(await text(models.locator('.fv-cat-group').first().locator('.fv-cat-count')), '4 个模型');
    await search.fill('zzz'); await models.locator('.fv-cat-none').waitFor(); assert.equal(await models.locator('.fv-cat-group:not([hidden])').count(), 0);
    await search.fill('claude');
    await models.evaluate(() => { window.__selections = []; document.execCommand = command => { window.__selections.push([command, document.activeElement.value]); return true; }; });
    await models.locator('.fv-cat-group').first().getByRole('button', { name: '复制全部', exact: true }).click();
    await models.waitForFunction(() => window.__selections.length === 1);
    assert.deepEqual(await models.evaluate(() => window.__selections[0]), ['copy', 'claude-opus-4-5'], '复制全部 copies what the filter still lists');
    await search.fill('');
    await models.locator('.fv-cat-group').first().getByRole('button', { name: '复制全部', exact: true }).click();
    await models.waitForFunction(() => window.__selections.length === 2);
    assert.deepEqual(await models.evaluate(() => window.__selections[1]), ['copy', 'gpt-5.2\nclaude-opus-4-5\nenterprise-ft\nprivate-finetune'], '复制全部 still gives one model name per line and no level');
    await models.screenshot({ path: path.join(directory, 'catalog.png'), fullPage: true });
    // sub2api names groups in the viewer's interface language and passes it to embedded pages as lang.
    await openCatalog(catalogContract(), 'light', 390);
    await models.goto(origin + `/_helper/features/catalog?token=fixture-jwt&theme=light&lang=zh-CN`);
    await rows.first().waitFor();
    assert.deepEqual(portalLocales.filter(([path]) => /session|catalog$/.test(path)).slice(-2), [['/_helper/api/portal/session', 'zh-CN'], ['/_helper/api/portal/catalog', 'zh-CN']], 'every portal request carries the interface language');
    assert(portalLocales.slice(0, 2).every(([, locale]) => locale === undefined), 'and none is invented without one');
    await models.setViewportSize({ width: 1280, height: 900 });
    // The administrator's switch off: no price, no word about where a price would come from.
    await openCatalog(catalogContract({ prices: false }));
    assert.equal(await models.locator('.fv-cat-table th').count(), 4); assert.equal(await models.locator('.fv-cat-price').count(), 0);
    const switchedOff = await text(models.locator('#feature-main'));
    assert.equal(switchedOff.includes('$'), false, 'a switched-off price setting shows no price at all');
    for (const word of ['补录', '参考价', '售价']) assert.equal(switchedOff.includes(word), false, `and no provenance (${word})`);
    assert.equal(await models.locator('.fv-cat-effort').count(), 4, 'model facts remain');
    // No public catalog and no entered price: only names and copy buttons remain, as before.
    await openCatalog(catalogOutage(false));
    assert.deepEqual(await models.locator('.fv-cat-table th').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['模型'], 'without the public catalog and an entered price only names and copy buttons remain');
    assert((await text(models.locator('.fv-cat-foot'))).includes('公开模型库暂不可用'));
    assert.match(await text(models.locator('.fv-cat-toolbar')), /^1 个分组 · 4 个模型$/);
    // No public catalog but an entered price: it is shown, labelled as entered, and no other model is called absent.
    await openCatalog(catalogOutage());
    assert.deepEqual(await models.locator('.fv-cat-table th').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['模型', '参考价']);
    assert.deepEqual(await rows.nth(2).locator('td').allTextContents(), ['enterprise-ft', '输入 $3 · 输出 $12管理员补录 · 参考价'], 'the entered price survives the outage with its label');
    assert.deepEqual(await rows.nth(0).locator('td').allTextContents(), ['gpt-5.2', '—'], 'a model without an entered price is unknown while the catalog is down, not absent');
    assert.equal((await text(models.locator('.fv-cat'))).includes('未收录'), false);
    assert.match(await text(models.locator('.fv-cat-foot')), /公开模型库暂不可用，暂无法展示模型能力与公开参考价。 标「管理员补录」的参考价为管理员补录，未核验为官方价，不是本站售价。$/);
    // During the same outage, administrator-supplemented capabilities keep their columns,
    // each marked as supplemented rather than the public catalog's word.
    const outageSupplemented = catalogOutage();
    outageSupplemented.groups[0].models[0] = { ...outageSupplemented.groups[0].models[0],
      input_modalities: ['text', 'image'], output_modalities: ['text'], context_tokens: 131072, max_output_tokens: 16384,
      reasoning: { supported: true, efforts: ['low', 'high'], default: null },
      provenance: { input_modalities: true, output_modalities: true, context_tokens: true, max_output_tokens: true, efforts: true } };
    outageSupplemented.groups[0].models.splice(1);
    await openCatalog(outageSupplemented);
    assert.deepEqual(await models.locator('.fv-cat-table th').evaluateAll(nodes => nodes.map(node => node.textContent.trim())),
      ['模型', '输入 → 输出', '思考强度', '上下文 / 最大输出'], 'supplemented capabilities keep their columns during a catalog outage');
    assert.deepEqual(await rows.first().locator('td').allTextContents(),
      ['gpt-5.2', '文本 图片 → 文本', 'lowhigh（补录）', '131.1K / 16.4K'], 'supplemented facts render with the supplement mark');
    assert.equal(await rows.first().locator('.fv-cat-supplement').getAttribute('title'), '档位为管理员补录，非公开模型库数据');
    assert.match(await text(models.locator('.fv-cat-foot')), /公开模型库暂不可用：模型能力仅展示管理员补录的信息（未核验）/, 'the outage footnote attributes the capabilities honestly');
    assert((await text(models.locator('.fv-cat-foot'))).includes('暂无法展示模型能力') === false, 'the blanket unavailability note is gone when supplements render');
    // The same supplemented model with the catalog online keeps the per-cell marks and the
    // footnote names the supplement provenance — which it must not do without any supplement.
    await openCatalog({ ...outageSupplemented, catalog: true });
    assert.match(await text(models.locator('.fv-cat-foot')), /标「补录」的为管理员补录，仅供参考/, 'online footnote names the supplement provenance only when one renders');
    assert.equal(await rows.first().locator('.fv-cat-supplement').count(), 1);
    await openCatalog(catalogContract());
    assert((await text(models.locator('.fv-cat-foot'))).includes('标「补录」') === false, 'no supplement mark in the footnote when nothing is supplemented');
    const stale = catalogContract(); stale.groups[0] = { ...stale.groups[0], stale: true, note: '读取模型清单超时，请稍后重试' };
    await openCatalog(stale);
    assert.equal(await text(models.locator('.fv-cat-stale')), '暂时无法更新，以下为上次读取的清单：读取模型清单超时，请稍后重试', 'a stale listing says so, and why to an administrator');
    await openCatalog(catalogContract(), 'dark', 390);
    assert.equal(await rows.first().evaluate(node => getComputedStyle(node).display), 'grid', 'narrow pages show one grid per model instead of a wide table');
    assert.equal(await models.locator('.fv-cat-table thead').isVisible(), false);
    assert.equal(await rows.first().locator('.fv-cat-reasoning').evaluate(node => getComputedStyle(node, '::before').content), '"思考强度"');
    assert.equal(await rows.nth(2).locator('.fv-cat-price').evaluate(node => getComputedStyle(node, '::before').content), '"参考价"');
    assert(await models.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'the catalog fits a narrow embedded page');
    await models.screenshot({ path: path.join(directory, 'catalog-mobile-dark.png'), fullPage: true });
    // Same-name site trends never make a model row depend on the chart library.
    const chartURL = url => url.pathname === '/_helper/static/chart.umd.js';
    const trendURL = url => url.pathname === '/_helper/static/latency-trend.js';
    const chartCount = count => models.waitForFunction(n => window.Chart && Object.keys(Chart.instances).length === n, count);
    const hours = [0, 1350, 920, 2100, 800, 450, 650, 700, 800, 830, null, 1250, 900, 1330, 980, 721].map((ms, index) => ({
      label: `${String(index).padStart(2, '0')}:00`, first_token: { p50: ms, p95: ms == null ? null : ms + 900 }, duration: { p50: 4000, p95: 9000 }
    }));
    const emptyTime = { p50: null, p95: null };
    const latency = { date: '2026-12-23', updated_at: '2026-12-23T15:32:00+08:00', timezone: 'Asia/Shanghai', models: [
      { model: 'gpt-5.2', hours },
      { model: 'claude-opus-4-5', hours: hours.map((h, i) => ({ ...h, first_token: emptyTime, duration: i === 8 ? h.duration : emptyTime })) },
    ] };
    const firstPlot = row.locator('.fv-cat-plot canvas'), tooltip = models.locator('.fv-cat-tooltip');
    let releaseScript;
    const scriptHeld = new Promise(resolve => { releaseScript = resolve; });
    for (const url of [trendURL, chartURL]) {
      await models.route(url, async route => { await scriptHeld; await route.continue(); }, { times: 1 });
    }
    const requested = [trendURL, chartURL].map(url => models.waitForRequest(request => url(new URL(request.url()))));
    await openCatalog(catalogContract({ latency }));
    await Promise.all(requested);
    assert.equal(await firstPlot.count(), 0);
    assert.match(await text(models.locator('.fv-cat-legend')), /全站 · 更新于 15:32/);
    await search.fill('gpt');
    await models.evaluate(() => { navigator.clipboard.writeText = async value => { window.__copied = value; }; });
    await copy.click();
    assert.equal(await models.evaluate(() => window.__copied), 'gpt-5.2');
    releaseScript();
    await chartCount(1);
    const inlineStrip = () => firstPlot.evaluate(canvas => {
      const chart = canvas.getBoundingClientRect(), plot = canvas.parentElement;
      return chart.height === parseFloat(getComputedStyle(plot).fontSize) && chart.width <= 8 * chart.height &&
        plot.getBoundingClientRect().height >= 24 && !canvas.closest('td').textContent;
    });
    assert(await inlineStrip(), 'only a font-high strip in the cell, with a larger touch target');
    assert.deepEqual(await firstPlot.evaluate(canvas => {
      const c = Chart.getChart(canvas), bars = c.getDatasetMeta(0).data;
      return [c.config.type, c.options.animation, c.options.plugins.legend.display, c.options.plugins.tooltip.enabled,
        c.data.datasets.length, c.data.datasets[0].data, bars[0].height > 0, bars[10].height > 0,
        bars[1].options.backgroundColor, bars.at(-1).options.backgroundColor];
    }), ['bar', false, false, false, 1, hours.map(h => h.first_token.p50 == null ? null : h.first_token.p50 / 1000),
      true, false, 'rgb(13 148 136)', 'rgb(17 94 89)']);
    await search.fill('');
    await chartCount(2);
    const reading = row.getByRole('img', { name: /gpt-5.2 · 今日首字延迟中位数，左右方向键/ });
    assert.equal(await models.locator('.fv-cat-latency :is(details,summary,table), .fv-cat-timing-note').count(), 0);
    assert.equal(await rows.nth(1).locator('.fv-cat-latency').textContent(), '', 'duration-only models also omit the reading');
    assert.match(await rows.nth(1).locator('.fv-cat-plot').getAttribute('aria-label'), /今日总耗时/);
    assert(await rows.nth(1).locator('canvas').evaluate(canvas => Chart.getChart(canvas).getDatasetMeta(0).data[8].height > 0));
    assert.equal(await rows.nth(2).locator('.fv-cat-latency').textContent(), '—');
    await models.mouse.move(0, 0);
    await models.screenshot({ path: path.join(directory, 'catalog-inline.png'), animations: 'disabled' });
    await row.locator('.fv-cat-effort').last().focus();
    await models.keyboard.press('Tab');
    await tooltip.waitFor();
    assert.equal(await reading.getAttribute('aria-describedby'), await tooltip.getAttribute('id'));
    assert.match(await text(tooltip), /15:00.*首字延迟.*中位数: 0.721s.*P95: 1.621s/);
    await models.keyboard.press('Escape');
    await tooltip.waitFor({ state: 'hidden' });
    await models.keyboard.press('ArrowRight');
    await tooltip.waitFor();
    assert.match(await text(tooltip), /00:00.*首字延迟.*中位数: 0.00s.*P95: 0.90s/);
    const hoverHour = async index => firstPlot.hover({ position: await firstPlot.evaluate((canvas, i) =>
      ({ x: Chart.getChart(canvas).scales.x.getPixelForValue(i), y: 6 }), index) });
    await hoverHour(9);
    await tooltip.filter({ hasText: '09:00' }).waitFor();
    await hoverHour(10);
    await tooltip.waitFor({ state: 'hidden' }); // missing hour, not a zero
    await hoverHour(11);
    await tooltip.filter({ hasText: '11:00' }).waitFor();
    await models.evaluate(() => window.dispatchEvent(new Event('scroll')));
    await tooltip.waitFor({ state: 'hidden' });
    assert.equal(await firstPlot.evaluate(canvas => Chart.getChart(canvas).tooltip.getActiveElements().length), 0);
    await hoverHour(9);
    await tooltip.filter({ hasText: '09:00' }).waitFor();
    await models.keyboard.press('ArrowRight');
    await tooltip.filter({ hasText: '11:00' }).waitFor();
    assert(!/请求|样本|undefined/.test(await text(tooltip)));
    await models.screenshot({ path: path.join(directory, 'catalog-latency.png') });
    await models.keyboard.press('Escape');
    await tooltip.waitFor({ state: 'hidden' });
    await firstPlot.click();
    assert.equal(await row.locator('.fv-cat-latency :is(summary,details,table)').count(), 0, 'click never opens a detail row');
    await models.mouse.move(0, 0);
    await tooltip.waitFor({ state: 'hidden' });
    const durationPlot = rows.nth(1).locator('canvas');
    await durationPlot.hover({ position: await durationPlot.evaluate(canvas => ({ x: Chart.getChart(canvas).scales.x.getPixelForValue(8), y: 6 })) });
    await tooltip.waitFor();
    assert.match(await text(tooltip), /08:00.*总耗时.*中位数: 4.00s.*P95: 9.00s/);
    await search.focus();
    await models.keyboard.press('Escape');
    await tooltip.waitFor({ state: 'hidden' });
    await models.mouse.move(0, 0);
    const chartReads = catalogViews.length;
    for (const dark of [false, true]) {
      const palettes = new Set();
      for (const accent of ['blue', 'indigo', 'amber', 'rose', 'teal']) {
        await models.evaluate(({ dark, accent }) => {
          document.documentElement.classList.toggle('dark', dark);
          document.documentElement.dataset.accent = accent;
        }, { dark, accent });
        const palette = await firstPlot.evaluate((canvas, dark) => {
          const style = getComputedStyle(document.documentElement), dataset = Chart.getChart(canvas).data.datasets[0];
          return { actual: [dataset.backgroundColor[0], dataset.backgroundColor.at(-1), dataset.hoverBackgroundColor],
            expected: (dark ? [500, 300, 100] : [600, 800, 950]).map(step => `rgb(${style.getPropertyValue(`--helper-primary-${step}`).trim()})`) };
        }, dark);
        assert.deepEqual(palette.actual, palette.expected, `chart uses ${accent} ramp in ${dark ? 'dark' : 'light'} mode`);
        palettes.add(palette.actual.join(','));
      }
      assert.equal(palettes.size, 5);
    }
    assert.equal(catalogViews.length, chartReads, 'repainting the theme must not request another snapshot');
    for (const width of [390, 320]) {
      await models.mouse.move(0, 0);
      await models.setViewportSize({ width, height: 844 });
      await models.waitForFunction(() => {
        const canvas = document.querySelector('.fv-cat-plot canvas');
        return canvas && Math.abs(Chart.getChart(canvas).width - canvas.parentElement.getBoundingClientRect().width) < 1;
      });
      assert(await inlineStrip(), `inline strip fits ${width}px at one em`);
      await reading.focus();
      await models.keyboard.press('Escape');
      await models.keyboard.press('ArrowLeft');
      await tooltip.filter({ hasText: '15:00' }).waitFor();
      assert(await tooltip.evaluate(node => {
        const r = node.getBoundingClientRect();
        return r.left >= 7 && r.right <= innerWidth - 7 && r.top >= 0 && r.bottom <= innerHeight &&
          [...node.children].every(line => line.clientHeight <= 20);
      }), 'last-hour tooltip stays inside the viewport without wrapping the date or readings');
      assert.equal(await rows.nth(2).locator('.fv-cat-latency').isVisible(), false, 'no empty mobile performance block');
      assert(await rows.first().evaluate(node => node.closest('.table-wrap').scrollWidth <= node.closest('.table-wrap').clientWidth && document.documentElement.scrollWidth <= innerWidth));
      await models.screenshot({ path: path.join(directory, `catalog-latency-dark-${width}.png`), animations: 'disabled' });
      await search.focus();
    }
    await models.setViewportSize({ width: 320, height: 480 });
    await models.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await chartCount(0);
    await models.evaluate(() => window.scrollTo(0, 0));
    await firstPlot.waitFor();
    await search.fill('enterprise');
    await chartCount(0);
    await search.fill('gpt');
    await chartCount(1);
    await models.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true })));
    await chartCount(0);
    assert.equal(await tooltip.count(), 0);
    await models.route(chartURL, route => route.abort(), { times: 1 });
    await openCatalog(catalogContract({ latency }));
    await models.locator('.fv-cat-data-only').waitFor();
    await search.fill('gpt');
    assert.equal(await rows.locator('canvas, details, .fv-cat-latency:visible').count(), 0, 'no empty chart column or detail fallback when loading fails');
    assert.equal(await models.locator('.fv-cat-row:visible').count(), 1);
    const touch = await browser.newPage({ viewport: { width: 320, height: 700 }, hasTouch: true });
    try {
      await touch.goto(origin + '/_helper/features/catalog?token=fixture-jwt&theme=light');
      const strip = touch.locator('.fv-cat-plot').first(), bubble = touch.getByRole('tooltip');
      const x = await strip.locator('canvas').evaluate(canvas => Chart.getChart(canvas).scales.x.getPixelForValue(9));
      await strip.tap({ position: { x, y: 3 } }); // Touch the padding, not the tiny bar.
      await bubble.waitFor();
      assert.match(await text(bubble), /09:00.*首字延迟.*中位数: 0.83s.*P95: 1.73s/);
      await touch.locator('.fv-cat-count').first().tap();
      await bubble.waitFor({ state: 'hidden' });
      assert.equal(await touch.locator('.fv-cat-latency :is(details,table)').count(), 0);
    } finally { await touch.close(); }
    const midnight = await browser.newPage();
    try {
      const now = new Date('2026-12-23T23:59:55+08:00');
      await midnight.clock.install({ time: now });
      await midnight.clock.pauseAt(new Date(now.getTime() + 1000));
      catalogBody = catalogContract({ latency: { ...latency, expires_at: '2026-12-23T16:00:00Z' } });
      await midnight.goto(origin + '/_helper/features/catalog?token=fixture-jwt&theme=light');
      await midnight.locator('.fv-cat-plot canvas').first().waitFor({ timeout: 5000 });
      const reads = catalogViews.length;
      await midnight.clock.fastForward(5000);
      assert.equal(await midnight.locator('.fv-cat-latency, .fv-cat-legend, .fv-cat-tooltip').count(), 0);
      assert.equal(await midnight.locator('.fv-cat-row').count(), 4);
      assert.equal(catalogViews.length, reads, 'expiring performance does not trigger a catalog read');
    } finally { await midnight.close(); }
    catalogBody = catalogContract({ latency });
    const dataOnly = await browser.newPage();
    try {
      await dataOnly.addInitScript(() => { window.IntersectionObserver = undefined; });
      await dataOnly.goto(origin + '/_helper/features/catalog?token=fixture-jwt&theme=light');
      await dataOnly.getByRole('searchbox').fill('gpt');
      assert.equal(await dataOnly.locator('.fv-cat-row:visible').count(), 1, 'search still works without IntersectionObserver');
      assert.equal(await dataOnly.locator('.fv-cat-latency, .fv-cat-legend, .fv-cat-plot, details').count(), 0);
    } finally { await dataOnly.close(); }
    await models.evaluate(() => { navigator.clipboard.writeText = async value => { window.__copied = value; }; });
    await copy.click();
    assert.equal(await models.evaluate(() => window.__copied), 'gpt-5.2');
    // A mixed cache state shows the fresh groups at once with per-group spinners on the pending
    // ones, then exactly one full read completes them. Rows that were usable stay usable and
    // searchable through the whole update.
    quickCatalog = { ...catalogContract({ latency }), pending: true, groups: catalogContract().groups.map(group =>
      group.id === 5 ? { ...group, status: 'pending', models: [] } : group) };
    catalogBody = catalogContract({ latency: { ...latency, models: latency.models.slice(1) } });
    // Hold the full follow-up read before the page opens: the quick answer passes (its query is
    // not empty), the bare full read waits, so the in-flight state is deterministic.
    let releaseFull, fullIntercepts = 0;
    const fullHeld = new Promise(resolve => { releaseFull = resolve; });
    // The intercept sees the bare full read before the fixture does: counting at the intercept
    // is how the in-flight follow-up is observed while it is still held.
    await models.route(url => url.pathname === '/_helper/api/portal/catalog' && url.search === '', async route => { fullIntercepts++; await fullHeld; await route.continue(); }, { times: 1 });
    const mixedAt = catalogViews.length;
    await models.goto(origin + '/_helper/features/catalog?token=fixture-jwt&theme=light');
    await models.locator('.fv-cat-row').first().waitFor();
    assert.equal(catalogViews[mixedAt], 'quick', 'the first catalog read asks for the quick view');
    await models.locator('.fv-cat-group').nth(1).locator('.spinner').waitFor();
    assert((await text(models.locator('.fv-cat-group').nth(1))).includes('正在读取'), 'a pending group spins in place');
    assert.equal(await models.locator('.fv-cat-group').nth(0).locator('.fv-cat-row').count(), 4, 'a fresh group is fully usable while another is pending');
    await search.fill('gpt');
    assert.equal(await models.locator('.fv-cat-row:not([hidden])').count(), 1, 'search applies to the rows already shown');
    const followUpDeadline = Date.now() + 4000;
    while (fullIntercepts < 1 && Date.now() < followUpDeadline) await models.waitForTimeout(80);
    assert.equal(fullIntercepts, 1, 'exactly one full read follows the mixed quick answer');
    assert.equal(catalogViews.slice(mixedAt + 1).filter(value => value === 'quick').length, 0, 'the quick view is never re-asked');
    assert.equal(await models.locator('.fv-cat-row:not([hidden])').count(), 1, 'the search and its rows survive the wait for the full read');
    assert.equal(await models.locator('.fv-cat-none').isVisible(), false, 'a mixed state never flashes the no-match line');
    assert((await text(models.locator('.fv-cat-group').nth(1))).includes('正在读取'), 'the pending group keeps spinning while the full read is in flight');
    await chartCount(1);
    releaseFull();
    await models.locator('.fv-cat-group').nth(1).locator('.spinner').waitFor({ state: 'detached' });
    await chartCount(0);
    assert.equal(await row.locator('.fv-cat-plot').count(), 0, 'full response replaced latency on an otherwise identical group');
    assert((await text(models.locator('.fv-cat-group').nth(1))).includes('当前未公布可用模型'), 'the completed group replaces its spinner with the real state');
    assert.equal(await models.getByRole('searchbox', { name: '搜索模型或分组' }).inputValue(), 'gpt', 'the full completion keeps the search text');
    assert.equal(await models.locator('.fv-cat-row:not([hidden])').count(), 1, 'and keeps the filtered rows usable');
    assert(catalogViews.slice(mixedAt + 1).filter(value => value === null).length === 1, 'completion does not start another read');
    await search.fill('');
    // If the first completion failed, the same pending group must spin again on retry.
    const fullCatalogURL = url => url.pathname === '/_helper/api/portal/catalog' && url.search === '';
    await models.route(fullCatalogURL, route => route.fulfill({ status: 503, json: {} }), { times: 1 });
    // The page removes the menu token from its URL after opening; reload would not sign in.
    await models.goto(origin + '/_helper/features/catalog?token=fixture-jwt&theme=light');
    await models.getByRole('alert').waitFor();
    assert.equal(await models.locator('.fv-cat-group').nth(0).locator('.fv-cat-row').count(), 4);
    let releaseRetry;
    const retryHeld = new Promise(resolve => { releaseRetry = resolve; });
    await models.route(fullCatalogURL, async route => { await retryHeld; await route.continue(); }, { times: 1 });
    await models.getByRole('button', { name: '重新加载', exact: true }).click();
    await models.locator('.fv-cat-group').nth(1).locator('.spinner').waitFor();
    releaseRetry();
    await models.getByText('当前未公布可用模型', { exact: true }).first().waitFor();
    let deny;
    const revocation = new Promise(resolve => { deny = resolve; });
    await models.route(fullCatalogURL, async route => { await revocation; await route.fulfill({ status: 403, json: {} }); }, { times: 1 });
    await openCatalog(catalogContract());
    await chartCount(2);
    deny();
    await models.getByRole('alert').waitFor();
    await chartCount(0);
    assert.equal(await tooltip.count(), 0);
    assert.equal(await rows.count(), 0);
    quickCatalog = null;
    // A malformed catalog read fails into the report with a retry instead of silent emptiness.
    feedProblem = 'catalog-nonjson';
    await models.goto(origin + '/_helper/features/catalog?token=fixture-jwt&theme=light');
    await models.getByRole('alert').waitFor();
    assert((await models.getByRole('alert').textContent()).trim(), 'a non-JSON catalog is a readable error');
    assert.equal(await models.locator('.fv-cat-row').count(), 0, 'and paints no invented rows');
    feedProblem = '';
    await models.getByRole('button', { name: '重新加载', exact: true }).click();
    await models.locator('.fv-cat-row').first().waitFor();
    assert.equal(await models.locator('[role="alert"]').count(), 0, 'the retry recovers the catalog');
    assert.deepEqual(errors, []);
    await models.close();

    // Verify the actual helper HTML, CSP, JWT handshake and assets in a menu
    // iframe. Only the upstream data/model are fake; portal and storage are real.
    const parentOrigin = `http://localhost:${server.address().port}`;
    realBackend = await startRealFeatureBackend(directory, parentOrigin);
    realBackendOrigin = realBackend.origin; liveIngress = true;
    const livePage = await browser.newPage({ viewport: { width: 1280, height: 1100 }, hasTouch: true });
    const traffic = [], assetResponses = [], liveErrors = [];
    livePage.on('request', request => traffic.push({ url: request.url(), headers: request.headers() }));
    livePage.on('response', response => { if (new URL(response.url()).pathname.startsWith('/_helper/static/')) assetResponses.push({ path: new URL(response.url()).pathname, status: response.status(), type: response.headers()['content-type'] }); });
    livePage.on('pageerror', error => liveErrors.push(error.message));
    const menu = () => livePage.frameLocator('#feature-menu');
    for (const mode of ['same', 'cross']) {
      const beforeMenu = traffic.length;
      await livePage.goto(parentOrigin + `/real-menu?mode=${mode}&auth=user`);
      await menu().locator('.helper-gallery-work').first().waitFor();
      assert.equal(await menu().locator('select,[role="tab"],[role="tablist"]').count(), 0);
      assert.deepEqual(await menu().locator('.helper-gallery-work').evaluateAll(nodes => [...new Set(nodes.map(node => node.dataset.groupId))]), ['3'], 'real portal exposes only the JWT user’s current group');
      const rowForModel = model => menu().locator('.helper-gallery-work').filter({ hasText: model });
      const loopback = rowForModel('fixture-loopback-model'), peer = rowForModel('fixture-peer-model');
      assert.equal(await menu().locator('.helper-gallery-work').count(), 2, 'both configurations of the permitted group are visible');
      assert.notEqual(await loopback.getAttribute('data-config-id'), await peer.getAttribute('data-config-id'));
      assert.equal(await loopback.locator('.helper-gallery-thumb-mini').count(), 1);
      assert.equal(await peer.locator('.helper-gallery-thumb-mini').count(), 2);
      assert.equal((await loopback.locator('.helper-gallery-effort').textContent()).trim(), '思考强度：high');
      assert.equal(await menu().locator('#feature-main h1,.page-head').count(), 0);
      assert.equal(await menu().locator('.helper-gallery-stat').count(), 0);
      assert.equal(await menu().getByText('禁止泄露分组', { exact: true }).count(), 0);
      assert.equal(traffic.slice(beforeMenu).filter(request => new URL(request.url).pathname.endsWith('/gallery/feed')).length, 1);
      const directFrame = await livePage.locator('#feature-menu').elementHandle().then(handle => handle.contentFrame());
      assert.equal(new URL(directFrame.url()).search, '', 'the actual feature page removes query JWT before API calls');
      const storage = await directFrame.evaluate(() => ['localStorage', 'sessionStorage'].map(name => { try { return window[name].length; } catch (error) { if (error.name === 'SecurityError') return 'blocked'; throw error; } }));
      assert(storage.every(value => value === 0 || value === 'blocked'), 'portal JWT/session stays in memory even when third-party storage is blocked');
      await peer.locator('.helper-gallery-thumb-mini').last().click();
      await menu().getByText('生成提示词', { exact: true }).waitFor();
      assert.equal(await menu().locator('.helper-gallery-dialog .helper-gallery-prompt').textContent(), '请生成一个精美、有创意、可交互的独立 HTML 或 SVG 作品。只输出完整代码，不使用外部资源。');
      assert(new URL(traffic.at(-1).url).pathname.startsWith(`/_helper/api/portal/gallery/configs/${await peer.getAttribute('data-config-id')}/works/`));
      await menu().getByRole('button', { name: '关闭', exact: true }).click();
    }
    // Save one uploaded picture using the real administrator API. Opening the handbook must
    // not request that image (or send a portal credential) until its chapter is opened.
    const guideEndpoint = realBackendOrigin + '/_helper/api/admin/guide';
    const guideAuth = { Authorization: `Bearer ${guideTestAdmin}` };
    const draft = await fetch(guideEndpoint, { headers: guideAuth });
    assert.equal(draft.status, 200);
    const handbookDoc = (await draft.json()).document;
    const upload = await fetch(guideEndpoint + '/images', { method: 'POST', headers: guideAuth,
      body: await fs.readFile(path.join(root, 'helper/static/guides/models.webp')) });
    assert.equal(upload.status, 200);
    const uploadId = (await upload.json()).id;
    handbookDoc.chapters.find(ch => ch.id === 'models').steps[0].image = uploadId;
    // The second keys step carries the Markdown subset end to end: paired markers render, stray
    // ones stay verbatim, and HTML/URL syntax never becomes an element — in every reader alike.
    const markdownSample = '确认**名称**与*分组*；查看 `sk-demo` 变量。\n注意：\n- **遮住**密钥\n- 命令 `*` 原样\n1. 第一步\n2. 第二步\n未闭合 **标记 和算式 2 * 3 * 4 保持原文。\n***三星*** 不成对；跨行 **标记\n换行后** 保持原文。\n<script>alert("x")</script> 与 ![图](https://evil.example.test/x.png) 与 [链接](https://evil.example.test) 按文本显示。';
    handbookDoc.chapters.find(ch => ch.id === 'keys').steps[1].text = markdownSample;
    const changedGuide = await fetch(guideEndpoint, { method: 'PUT', body: JSON.stringify(handbookDoc),
      headers: { ...guideAuth, 'If-Match': draft.headers.get('etag'), 'Content-Type': 'application/json' } });
    assert.equal(changedGuide.status, 200);
    await checkPublicGuide(browser, realBackendOrigin, parentOrigin, guideAuth, handbookDoc, uploadId);
    // With the public URL revoked, the original JWT-protected reader still serves the same document and image.
    const uploadedURL = realBackendOrigin + '/_helper/api/portal/guide/images/' + uploadId;
    await livePage.goto(parentOrigin + '/real-menu?mode=cross&auth=user&feature=guide');
    const handbook = menu().locator('[data-onb="reader"]');
    await handbook.getByText('为一个客户端创建一把密钥', { exact: true }).waitFor();
    assert.equal(await handbook.getByRole('tab').count(), 5);
    await assertMarkdownStep(handbook.locator('[data-onb-chapter="keys"] [data-gh-step="reader"]').nth(1), 'signed-in guide');
    const firstImage = handbook.locator('[data-onb-chapter="keys"] img').first();
    await firstImage.scrollIntoViewIfNeeded();
    await firstImage.evaluate(image => image.decode());
    assert(await firstImage.evaluate(image => image.naturalWidth >= 600));
    await firstImage.click();
    await menu().getByRole('dialog').waitFor();
    await livePage.keyboard.press('Escape');
    await menu().getByRole('dialog').waitFor({ state: 'hidden' });
    assert(!traffic.some(item => item.url === uploadedURL));
    const uploaded = livePage.waitForResponse(response => response.url() === uploadedURL);
    await handbook.getByRole('tab', { name: /查找可用模型/ }).click();
    assert.equal((await uploaded).status(), 200);
    const modelImage = handbook.locator('[data-onb-chapter="models"] img');
    await modelImage.scrollIntoViewIfNeeded();
    await modelImage.evaluate(el => el.decode());
    assert(await modelImage.evaluate(el => el.src.startsWith('data:image/webp;base64,')));
    await modelImage.click();
    await menu().getByRole('dialog', { name: '查看大图' }).getByRole('img').evaluate(el => el.decode());
    await livePage.keyboard.press('Escape');
    await menu().getByRole('dialog', { name: '查看大图' }).waitFor({ state: 'hidden' });
    const pictureRead = traffic.find(item => item.url === uploadedURL);
    assert(pictureRead.headers['x-portal-session'] && !pictureRead.headers.authorization && !pictureRead.headers.referer);
    const catalogLink = handbook.locator('[data-onb-chapter="models"] a[href$="/custom/sub2api-helper-catalog"]');
    assert.equal(await catalogLink.getAttribute('href'), parentOrigin + '/custom/sub2api-helper-catalog');
    assert.match(await catalogLink.getAttribute('rel'), /noreferrer/);
    await handbook.getByRole('tab', { name: /请求报错/ }).click();
    const trouble = handbook.locator('[data-onb-chapter="errors"]');
    assert.match(await trouble.innerText(), /400[\s\S]*429[\s\S]*503/);
    assert.equal(await trouble.locator('a[href$="/usage"]').count(), 1);
    assert.equal(await handbook.locator('a[href*="token="]').count(), 0);
    assert.match(await trouble.innerText(), /不要提供 API 密钥/);
    const desktop = livePage.viewportSize();
    await livePage.setViewportSize({ width: 390, height: 812 });
    await livePage.goto(parentOrigin + '/real-menu?mode=cross&auth=user&feature=guide&theme=dark');
    const picker = handbook.getByRole('combobox', { name: '选择章节' });
    await assertMarkdownStep(handbook.locator('[data-onb-chapter="keys"] [data-gh-step="reader"]').nth(1), 'signed-in guide phone dark');
    await picker.selectOption('4');
    await trouble.getByRole('heading', { name: /400 \/ 404/ }).waitFor();
    assert(await picker.evaluate(select => document.documentElement.classList.contains('dark') && document.documentElement.scrollWidth <= innerWidth));
    for (const image of await trouble.locator('img').all()) {
      await image.scrollIntoViewIfNeeded();
      await image.evaluate(el => el.decode());
      assert(await image.evaluate(el => el.naturalWidth > 0));
    }
    await trouble.getByRole('button', { name: '上一章' }).click();
    assert.equal(await picker.inputValue(), '3');
    assert(await picker.evaluate(el => scrollY === 0), 'turning the page starts at the new chapter heading');
    await livePage.setViewportSize(desktop);
    assert(!traffic.some(item => item.url.includes('/api/v1/usage/errors')));
    const expectedAssets = ['feature.js', 'gallery-view.js', 'style.css', 'gallery-view.css', 'feature-view.css', 'guide-steps.js', 'onboarding.js'];
    for (const asset of expectedAssets) assert(assetResponses.some(response => response.path.endsWith('/' + asset) && response.status === 200), `real menu must load ${asset}`);
    assert(assetResponses.every(response => response.status === 200), JSON.stringify(assetResponses));
    for (const request of traffic.filter(value => new URL(value.url).pathname.startsWith('/_helper/static/'))) {
      assert.match(new URL(request.url).search, /^(\?v=[0-9a-f]{12})?$/, 'static assets carry at most the content version, never the menu token');
      assert.equal(request.headers.authorization, undefined);
      assert(!request.headers.referer, 'initial parser asset fetches must not leak the iframe JWT in Referer');
    }
    await livePage.goto(parentOrigin + '/real-menu?mode=cross&auth=empty');
    await menu().locator('.helper-gallery-empty', { hasText: '暂无参测结果' }).waitFor();
    assert((await menu().locator('.helper-gallery-empty').textContent()).trim());
    assert((await menu().locator('.helper-gallery-empty').boundingBox()).height <= 120);
    assert.equal(await menu().locator('.helper-gallery-work,.helper-gallery-stat,select').count(), 0);
    assert.equal(await menu().getByRole('link', { name: '配置参测来源', exact: true }).count(), 0);
    const frameTitle = async () => (await livePage.locator('#feature-menu').elementHandle().then(handle => handle.contentFrame())).title();
    const openPricing = async auth => {
      const [response] = await Promise.all([
        livePage.waitForResponse(response => new URL(response.url()).pathname === '/_helper/api/portal/models'),
        livePage.goto(parentOrigin + `/real-menu?mode=cross&auth=${auth}&feature=pricing`),
      ]);
      assert(response.ok(), `real pricing API returned ${response.status()}: ${await response.text()}`);
      const prices = await response.json();
      assert.equal(prices.group_id, 3);
      assert.equal(prices.summary.rows, prices.models.length);
      assert('group_estimate' in prices && !('group_meter' in prices));
      assert.doesNotMatch(JSON.stringify(prices), /"(?:account_cost|account_id|user_id|username|email|api_key|secret|private_future_field)"|fixture-model-key|real-feature-.*-jwt/);
      return prices;
    };
    const adminPrices = await openPricing('admin');
    const prices = await openPricing('user');
    assert.equal(prices.models[0].requests, 500, 'a member sees all 500 requests, not their own 5');
    for (const field of ['models', 'summary', 'comparison', 'group_estimate']) assert.deepEqual(prices[field], adminPrices[field], field);
    await menu().locator('.fv-pricing-row').first().waitFor();
    assert.match(await menu().locator('.fv-cmp-scope').innerText(), /全站用户的余额扣费/);
    assert.equal(await menu().locator('#feature-main h1,.page-head').count(), 0, 'pricing iframe must not duplicate the host title or intro');
    assert.equal(await menu().getByText('模型价格统计', { exact: true }).count(), 0);
    assert((await menu().locator('#feature-main').textContent()).includes('gpt-sample'));
    assert((await frameTitle()).includes('模型价格统计'), 'feature identity remains accessible through document title');

    // Use iframe-local coordinates: a bubble can fit the host page and still overflow its iframe.
    const trigger = menu().getByRole('button', { name: '说明', exact: true }), tip = menu().getByRole('tooltip', { includeHidden: true });
    const layout = () => trigger.evaluate(button => {
      const rect = selector => { const { top, left, width, height } = document.querySelector(selector).getBoundingClientRect(); return [top, left, width, height]; };
      return [rect('.fv-basis'), rect('.fv-pricing-table'), document.documentElement.scrollWidth];
    });
    for (const [width, dark] of [[320, false], [390, true], [1000, false]]) {
      await livePage.locator('#feature-menu').evaluate((el, width) => { el.style.width = `${width}px`; el.style.height = '360px'; }, width);
      await trigger.evaluate((button, dark) => document.documentElement.classList.toggle('dark', dark), dark);
      // Key events belong to the active document; focus the iframe without focusing the tooltip.
      const groupControl = menu().getByRole('combobox', { name: '按量分组', exact: true });
      await groupControl.focus(); await groupControl.hover();
      // The upstream card transitions its responsive padding after the iframe resize.
      await trigger.evaluate(async () => { await new Promise(requestAnimationFrame); await Promise.all(document.getAnimations().filter(a => a.effect.getTiming().iterations !== Infinity).map(a => a.finished.catch(() => {}))); });
      const before = await layout();
      await trigger.hover(); assert(await tip.isVisible(), `mouse hover opens the explanation in the ${width}px iframe`);
      assert.deepEqual(await layout(), before, `tooltip must not move or resize the basis, table or document at ${width}px`);
      assert(await tip.evaluate(el => { const r = el.getBoundingClientRect(); return r.left >= 0 && r.right <= document.documentElement.clientWidth && r.top >= 0 && r.bottom <= innerHeight; }));
      await livePage.keyboard.press('Escape'); await tip.waitFor({ state: 'hidden' });
      await livePage.mouse.move(0, 0);
      await menu().getByRole('combobox', { name: '时间段' }).focus(); await livePage.keyboard.press('Tab'); await tip.waitFor();
      await livePage.keyboard.press('Escape'); await tip.waitFor({ state: 'hidden' });
      await trigger.tap(); await tip.waitFor(); await trigger.tap(); await tip.waitFor({ state: 'hidden' });
      await trigger.tap(); await tip.waitFor(); await menu().locator('.fv-basis-label').tap(); await tip.waitFor({ state: 'hidden' });
      const reference = menu().locator('.fv-pricing-row [data-price-detail="reference"]').first();
      // The real reference cell lives in an overflowing table, not beside the standalone basis icon.
      await reference.scrollIntoViewIfNeeded();
      const rowLayout = () => reference.evaluate(button => { const tr = button.closest('tr').getBoundingClientRect(); return [tr.width, tr.height, document.documentElement.scrollWidth]; });
      const rowBefore = await rowLayout(), detail = menu().locator('#helper-price-breakdown');
      await reference.focus(); await detail.waitFor();
      assert.deepEqual(await rowLayout(), rowBefore);
      assert(await detail.evaluate(node => { const r=node.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight; }));
      await livePage.keyboard.press('Escape'); await detail.waitFor({state:'detached'});
      await reference.tap(); await detail.waitFor(); await reference.tap(); await detail.waitFor({state:'detached'});
    }

    // Both portal roles see the same public ledger, without the management shortcut.
    for (const auth of ['user', 'admin']) {
      await livePage.goto(parentOrigin + `/real-menu?mode=cross&auth=${auth}&feature=operations`);
      await menu().getByRole('heading', { name: '站点收支公开', exact: true }).waitFor();
      assert((await frameTitle()).includes('站点收支公开'));
      assert.equal(await menu().getByText(/本站以覆盖运行成本为目标/).count(), 1);
      await menu().getByRole('heading', { name: /\d{4} 年度收支/ }).waitFor();
      assert.equal(await menu().getByRole('button', { name: '记一笔' }).count(), 0);
      assert.equal(await menu().getByText('前往管理台记账').count(), 0);
      assert.equal(await menu().locator('a[href$="#operations"]').count(), 0);
    }

    // Ranking through the real portal API: usage, unit prices, rewards and masked identities.
    const openRanking = async auth => {
      // The table already exists while loading, so wait for a data row; keep what the API returned.
      const pending = livePage.waitForResponse(response => new URL(response.url()).pathname === '/_helper/api/portal/ranking').catch(() => null);
      const before = traffic.length;
      await livePage.goto(parentOrigin + `/real-menu?mode=cross&auth=${auth}&feature=ranking`);
      await menu().locator('tbody tr td:nth-child(2)').first().waitFor();
      assert.equal(traffic.slice(before).filter(request => new URL(request.url).pathname === '/_helper/api/portal/ranking').length, 1, 'one ranking request per page load');
      const response = await pending;
      assert(response && response.ok(), 'the ranking API answers 200');
      return response.text();
    };
    const ordinaryBody = await openRanking('user');
    assert.equal(await menu().locator('#feature-main h1,.page-head').count(), 0, 'ranking iframe must not duplicate the host title or intro');
    assert.equal(await menu().getByText('用户用量排名', { exact: true }).count(), 0);
    assert((await frameTitle()).includes('用户用量排名'), 'feature identity remains accessible through document title');
    for (const removed of ['月度奖项设置', '评选规则', '结算时间']) assert.equal(await menu().getByText(removed).count(), 0, `the old ${removed} panel is gone`);
    assert.deepEqual(await menu().locator('thead th').evaluateAll(nodes => nodes.map(node => node.textContent.replace('↓', '').trim())),
      ['#', '用户', '请求数', '输入 Token', '输出 Token', '缓存 Token', '总 Token', '费用', '单价 (/1M)', '预计奖励'], 'the header appends unit price and reward');
    await checkPolicy(menu(), true);
    const official = await rankingRows(menu());
    const masked = ['ad***@example.test', 'al***@example.test', 'bo***@example.test', 'ca***@example.test', 'da***@example.test', 'fr***@example.test'];
    assert.deepEqual(official.map(row => row.user), [masked[0], masked[1] + '我', ...masked.slice(2)], 'ordinary viewers see masked labels, with Alice (user 7) marked as me');
    assert.deepEqual(await menu().locator('tbody .fv-rk-sticky-user').evaluateAll(cells => cells.map(cell => cell.title)), masked, 'the title preserves only the supplied masked label');
    assert.deepEqual(await menu().locator('tbody .fv-rk-crown').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['1', '2', '3'], 'only the top three carry medal badges');
    assert.deepEqual(official.map(row => row.reward), ['$30.00', '$20.00', '$10.00', '—', '—', '—'], 'reward badges belong to the official ranks');
    assert.deepEqual(official.map(row => [row.numbers[0].replace(/\D/g, ''), ...row.numbers.slice(1)]), [
      ['5000', '50.0M', '5.0M', '0', '55.0M', '$500.0000'],
      ['8200', '18.3M', '4.2M', '123.5K', '22.6M', '$245.8000'], ['6400', '31.0M', '2.0M', '1.0M', '34.0M', '$180.2400'], ['4100', '5.1M', '1.0M', '80.0K', '6.2M', '$128.6000'],
      ['900', '1.5M', '250.0K', '0', '1.8M', '$77.2500'], ['120', '300.0K', '20.0K', '0', '320.0K', '$12.5000']], 'numbers use the upstream formatting');
    assert((await menu().locator('#feature-main').textContent()).includes('共 6 位用户'), 'eligible users include the active administrator');
    assert.match(await menu().locator('#feature-main section.card > div > p').textContent(), /^\d{1,2} 月用量排行 · 统计至 \d{1,2}月\d{1,2}日 23:59:59，月结后可领取 · 管理员(?:不)?参与排名与获奖$/, 'the cutoff ends the statistics without promising an automatic payout');
    const ordinary = JSON.parse(ordinaryBody);
    assert.deepEqual(official.map(row => row.unitPrice), ordinary.ranking.map(row => `$${row.unit_price}`));
    assert.deepEqual(await menu().locator('.fv-rk-hall .fv-rk-name').allTextContents(), masked.slice(0, 3));
    assert(ordinary.ranking.every(row => Object.keys(row).every(key => !/^(user_id|username|email|cost|account_cost|tokens)$/.test(key))), 'ordinary rows carry no id, name, email or standard cost');
    assert(!/Alice|Bob|Carol|Dave|Erin|Frank|Administrator|[\w.+-]+@example\.test/i.test(ordinaryBody + await menu().locator('table').textContent()), 'ordinary ranking exposes neither usernames nor complete fixture addresses');
    assert.match(ordinary.rewards.settlement_at, /^\d{4}-\d{2}-\d{2}T23:59:59[+-]\d{2}:\d{2}$/);
    // Bob (rank 3) overtakes Alice when sorted by tokens; rank and reward stay official.
    await menu().getByRole('button', { name: '总 Token', exact: true }).click();
    assert.deepEqual(await menu().locator('th[aria-sort="descending"]').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['总 Token ↓']);
    assert.deepEqual(await rankingRows(menu()), [official[0], official[2], official[1], official[3], official[4], official[5]], 'sorting only reorders rows: rank, reward and numbers stay official');
    await menu().getByRole('button', { name: '总 Token', exact: true }).click();
    assert.deepEqual((await rankingRows(menu())).map(row => row.rank), ['1', '3', '2', '4', '5', '6'], 'clicking the active column keeps the order');

    const admin = JSON.parse(await openRanking('admin'));
    const fixtureEmails = ['admin@example.test', 'alice@example.test', 'bob@example.test', 'carol@example.test', 'dave@example.test', 'frank@example.test'];
    assert.deepEqual(admin.ranking.map(row => row.user_id), [99, 7, 8, 10, 11, 13], 'administrators receive real user ids in the official order');
    assert(admin.ranking.every(row => Object.keys(row).every(key => !/^(username|email|cost|account_cost)$/.test(key))), 'labels come from the user list and usage never carries the standard cost');
    const named = await rankingRows(menu());
    assert.deepEqual(named.map(row => row.user), admin.ranking.map((row, i) => `${fixtureEmails[i]}${row.user_id === 99 ? '我' : ''}#${row.user_id}`), 'the pinned identity shows the email to administrators even when the user has a name');
    assert.deepEqual(named.map(row => [row.rank, row.reward, ...row.numbers]), official.map(row => [row.rank, row.reward, ...row.numbers]), 'both viewers see the same ranks, rewards and numbers');
    assert.equal(await menu().locator('tbody td:nth-child(2)').first().getAttribute('title'), fixtureEmails[0], 'a truncated label stays available as the cell title');
    await checkPolicy(menu(), true);
    assert.equal(await menu().locator('tbody').getByText('我', { exact: true }).count(), 1, 'the administrator sees their own first-place row marked as me');
    assert.equal(await menu().locator('.fv-rk-podium-1').getByText('我', { exact: true }).count(), 1);
    // The catalog through the real portal API: only the viewer's active groups, names from the gateway,
    // facts from the public catalog, and never the ordinary key that read a listing.
    const openCatalogLive = async (auth, query = '') => {
      const pending = livePage.waitForResponse(response => new URL(response.url()).pathname === '/_helper/api/portal/catalog').catch(() => null);
      await livePage.goto(parentOrigin + `/real-menu?mode=cross&auth=${auth}&feature=catalog${query}`);
      await menu().locator('.fv-cat-row').first().waitFor();
      const response = await pending;
      assert(response && response.ok(), 'the catalog API answers 200');
      return response.text();
    };
    const userCatalog = await openCatalogLive('user');
    const userGroups = JSON.parse(userCatalog).groups;
    assert.deepEqual(userGroups.map(group => [group.id, group.name, group.status]), [[3, 'OpenAI 主力', 'ok']], 'an ordinary viewer sees only the groups they may use');
    assert(!/fixture-model-key|never-rendered|note/.test(userCatalog), 'no key material and no administrator notes leave the server');
    assert.deepEqual(userGroups[0].models.map(model => [model.name, model.known, model.reasoning?.efforts ?? null, model.price?.input ?? null]),
      [['fixture-loopback-model', false, null, null], ['gpt-sample', true, ['low', 'high'], 1]], 'the gateway states the names and its own effort levels; the public catalog states the rest');
    assert.equal(await menu().locator('#feature-main h1,.page-head').count(), 0, 'catalog iframe must not duplicate the host title or intro');
    assert.equal(await menu().getByText('可用模型', { exact: true }).count(), 0);
    assert((await frameTitle()).includes('可用模型'), 'feature identity remains accessible through document title');
    assert((await menu().locator('#feature-main').textContent()).includes('禁止泄露分组') === false);
    assert.deepEqual(await menu().locator('.fv-cat-table th').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['模型', '输入 → 输出', '思考强度', '上下文 / 最大输出', '参考价']);
    assert.equal((await menu().locator('.fv-cat-reasoning').first().textContent()).includes('none'), false, 'the real projection publishes no off level');
    // Copying inside the real menu frame, which upstream embeds without a clipboard permission.
    await menu().getByRole('button', { name: '复制 fixture-loopback-model', exact: true }).click();
    await menu().getByRole('status').filter({ hasText: '已复制 fixture-loopback-model' }).waitFor();
    const adminCatalog = JSON.parse(await openCatalogLive('admin'));
    assert.deepEqual(adminCatalog.groups.map(group => [group.id, group.status]), [[3, 'ok'], [4, 'unavailable']], 'an administrator sees every active group');
    assert.match(adminCatalog.groups[1].note, /管理员模型 Key/, 'and why a listing is missing');
    assert.equal(JSON.parse(userCatalog).prices, true);
    // The page sends the interface language upstream gave it (lang), and names follow it exactly as in sub2api.
    const localizedUser = JSON.parse(await openCatalogLive('user', '&lang=zh-CN'));
    assert.equal(localizedUser.groups[0].name, 'OpenAI 主力（zh-CN）', 'a user gets the name sub2api localises for their JWT');
    assert.equal(traffic.filter(request => new URL(request.url).pathname === '/_helper/api/portal/catalog').at(-1).headers['x-locale'], 'zh-CN');
    const localizedAdmin = JSON.parse(await openCatalogLive('admin', '&lang=zh-CN'));
    assert.equal(localizedAdmin.groups[0].name, '中文主力分组', 'an administrator gets the translation the admin API returns unlocalised');
    assert.equal(JSON.parse(await openCatalogLive('admin')).groups[0].name, 'OpenAI 主力', 'without a language the group keeps its own name');
    assert.equal(traffic.some(request => /\/(chart\.umd|latency-trend)\.js/.test(request.url)), false, 'no plot assets on a cold catalog');
    const report = await fetch(realBackendOrigin + '/_helper/api/admin/model-latency', { headers: guideAuth });
    assert.equal(report.status, 200);
    assert.deepEqual(JSON.parse(await openCatalogLive('user')).latency.models.map(item => item.model), ['gpt-sample']);
    await menu().locator('.fv-cat-plot canvas').waitFor();
    const chartAssets = traffic.filter(request => request.url.includes('/chart.umd.js'));
    assert.equal(chartAssets.length, 1);
    assert.match(chartAssets[0].url, /\/_helper\/static\/chart\.umd\.js\?v=[a-f0-9]{12}$/);
    assert(!chartAssets[0].headers.referer, 'the lazy chart request carries no menu URL');
    const beforeInvalid = traffic.length;
    await livePage.goto(parentOrigin + '/real-menu?mode=cross&auth=invalid');
    await menu().getByRole('alert').waitFor();
    assert((await menu().getByRole('alert').textContent()).trim(), 'invalid login keeps a compact readable error');
    assert.equal(await menu().locator('.helper-gallery').count(), 0, 'forged user_id=99 cannot turn an invalid JWT into an administrator');
    assert.equal(traffic.slice(beforeInvalid).filter(request => new URL(request.url).pathname.includes('/api/portal/gallery')).length, 0);
    const beforeMissing = traffic.length;
    await livePage.goto(parentOrigin + '/real-menu?mode=cross&auth=missing');
    await menu().getByRole('alert').waitFor();
    assert((await menu().getByRole('alert').textContent()).includes('请从 sub2api'));
    assert.equal(traffic.slice(beforeMissing).filter(request => new URL(request.url).pathname.endsWith('/api/portal/session')).length, 0);

    const beforeBlocked = traffic.filter(request => new URL(request.url).pathname.endsWith('/api/portal/session')).length;
    await livePage.goto(origin + '/real-menu?mode=cross&auth=user');
    await livePage.waitForTimeout(300);
    assert.equal(traffic.filter(request => new URL(request.url).pathname.endsWith('/api/portal/session')).length, beforeBlocked, 'an unauthorized ancestor must be blocked by the actual helper CSP before executing feature JS');
    assert.equal(await menu().locator('#feature-main').count(), 0);
    assert.deepEqual(liveErrors, []);
    await livePage.close();
    console.log(JSON.stringify({ passed: true, screenshots: directory, checks: ['single aggregate flat feed without selectors/tabs', 'latest participants ahead of bounded recent history', 'source/model/thought on each card', 'actual queued participant placeholders', 'executed prompt plaintext in on-demand detail', 'HTML CSS renders/animates in sandbox', 'legacy broken images become notes without requests; valid inline GIF remains', 'raw SVG visible', 'scripts/network blocked', 'no detail prefetch or group fanout', 'summary feed with revision unchanged answers and lazy batched previews without prefetch', 'no polling while idle; queued/running backoff stops after completion', 'deadline arms one due check with at most two supplementary reads', 'hidden page reads nothing, resume merges one recheck', 'revocation applied on deliberate recheck, closing rows and details', 'held reads time out, malformed answers fail readable, explicit retry recovers without reloading', 'offscreen previews fill only on scroll and never refetch', 'catalog opens behind a spinner; mixed quick state spins per group with exactly one full follow-up keeping search and rows', 'compact empty state without invented participants', 'gallery/pricing/ranking frames have no duplicate titles or intro', 'price page: usage, deducted credits, 本站折算价, the server comparison (cheap, dear, level, zero reference, labelled entered price, excluded rows with their reason), official unit prices and official standard total in the settled order, with a neutral summary of the server totals, basis line and explanation; scope, no-basis and legacy answers; no paid unit prices; sticky columns, pagination, dark', 'real pricing data', 'upstream-style ranking table with official ranks and reward badges (empty, error, sticky columns, pagination, sort, capped)', 'anonymous and admin ranking through the real portal API', 'display-only catalog: names, catalog facts, public and entered reference prices with their provenance, copy (Clipboard API, selection fallback, manual), copyable raw effort levels and no none', 'catalog search and 复制全部', 'catalog price switch, public catalog outage with and without an entered price, stale state, narrow grid', 'real catalog through the portal API with group ACL and no key material', 'copy inside the real menu frame', 'group names in the viewer\'s interface language (page header, admin translation, user localisation)', 'empty user/admin configuration entry', 'actual same-origin and loopback cross-origin menu iframe', 'real JWT rejection and current group ACL', 'real CSP rejects unauthorized ancestor', 'all real feature assets load without JWT referrer', 'detached cleanup', 'mobile/dark/no key storage'] }, null, 2));
  } finally {
    if (realBackend) {
      realBackend.child.kill('SIGTERM');
      await Promise.race([new Promise(resolve => realBackend.child.once('exit', resolve)), new Promise(resolve => setTimeout(() => { realBackend.child.kill('SIGKILL'); resolve(); }, 3000))]);
    }
    await browser.close(); await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
