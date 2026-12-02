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
        return [{'id': gid, 'name': name, 'platform': 'openai', 'status': 'active'} for gid in await self.available_groups(token)]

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
                sub2api_admin_key='fixture-bound-admin-key', admin_token='fixture-helper-admin-token',
                native_ui=False, db_path=str(Path(__file__).with_name('real-feature.db')))
from helper.pricing_catalog import PriceCatalog
# A loaded catalog with a URL: ensure() reports it available without fetching anything.
catalog = PriceCatalog('https://prices.example.test/models.json')
catalog.models = {'gpt-sample': {'input_cost_per_token': 1e-06, 'output_cost_per_token': 4e-06, 'cache_read_input_token_cost': 1e-07}}
catalog.loaded_at = 0.0
catalog.ttl = float('inf')
app = app_module.create_app(config, store=store, upstream=FixtureUpstream(), mailer=FakeMailer(), background=False, price_catalog=catalog)
store.set_setting('modules', {'benchmark': True, 'pricing': True, 'ranking': True, 'catalog': True})
# An enabled reward rule gives the portal ranking its 预计奖励 column and statistics cutoff.
store.create('automations', {'name': 'Fixture monthly rewards', 'type': 'monthly_rewards', 'enabled': True, 'timezone': 'Asia/Shanghai', 'mode': 'automatic',
                             'rewards': [{'rank': 1, 'amount': 30}, {'rank': 2, 'amount': 20}, {'rank': 3, 'amount': 10}]})
config_runs = []
for group_id, name, model, effort, runs in [(3, '可见配置 A', 'fixture-loopback-model', 'high', 2),
                                            (3, '可见配置 B', 'fixture-peer-model', 'low', 3),
                                            (4, '禁止泄露分组', 'restricted-model', 'none', 1)]:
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

(async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-gallery-ui-'));
  const cssInput = path.join(directory, 'input.css'), cssFile = path.join(directory, 'native.css');
  await fs.writeFile(cssInput, await fs.readFile(path.join(root, 'ui/upstream.css'), 'utf8') + '\n' + await fs.readFile(path.join(root, 'ui/adapters.css'), 'utf8'));
  const compiled = spawnSync(process.execPath, [path.join(root, 'ui/node_modules/tailwindcss/lib/cli.js'), '-i', cssInput, '-c', path.join(root, 'ui/tailwind.config.js'), '-o', cssFile, '--minify'], { encoding: 'utf8' });
  assert.equal(compiled.status, 0, compiled.stderr);
  let empty = false, noWorks = false, fail = false, onlyFirst = false, rankingCutoff = 0, leaks = 0, pricingEmpty = false;
  const calls = [], portalLocales = [], modelQueries = [];
  let realBackendOrigin = '', liveIngress = false, realBackend;
  const fixtureCreatedAt = Date.now();
  const configs = [
    { config_id: 1, group_id: 11, name: '白鹭单车', model: 'fixture-html', reasoning_effort: 'high' },
    { config_id: 2, group_id: 11, name: '月夜纸船', model: 'fixture-svg', reasoning_effort: 'low' },
    { config_id: 3, group_id: 12, name: '失败示例', model: 'fixture-failed', reasoning_effort: 'default' },
    { config_id: 4, group_id: 13, name: '等待参与', model: 'fixture-queued', reasoning_effort: 'medium' },
  ];
  const sharedPrompt = '请用 HTML 或 SVG 生成一幅自然主题作品。\n<img src=x onerror=alert(1)> 仅为同轮提示词文本';
  const validInlineImage = 'data:image/gif;base64,' + Buffer.from('47494638396101000100800000000000ffffff21ff0b4e45545343415045322e30030100000021f904000a0000002c000000000100010000020244010021f904000a0000002c00000000010001000002024c01003b', 'hex').toString('base64');
  // This carries a PNG signature but is not decodable, exercising the actual
  // browser decoder rather than just a MIME/base64 check for historical HTML.
  const corruptInlineImage = 'data:image/png;base64,' + Buffer.from('89504e470d0a1a0a0000', 'hex').toString('base64');
  const html = '<style>@keyframes fly{from{transform:translateX(0)}to{transform:translateX(40px)}}body{background:#ecfeff}.scene{height:100vh;display:grid;place-items:center}#bird{width:70px;height:40px;background:#14b8a6;border-radius:50%;animation:fly .3s linear infinite alternate}</style><main class="scene"><div id="bird"></div></main><script>parent.PWNED=1;fetch("/leak")</script><img src="/leak" onerror="parent.PWNED=2"><img src="/old-asset.png" alt="旧图"><img src="' + corruptInlineImage + '" alt="损坏内嵌图"><picture><source srcset="/old-asset.png"><img id="valid-inline-image" src="' + validInlineImage + '" srcset="/old-asset.png 2x" alt="有效内嵌动图"></picture>';
  const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 240"><rect width="320" height="240" fill="#0f172a"/><circle id="moon" cx="230" cy="60" r="30" fill="#fef3c7"/><path id="boat" d="M60 155L155 120L225 155Z" fill="#14b8a6"/><text x="25" y="210" fill="white">月夜纸船</text></svg>';
  function work(configId, n) {
    const { config_id, group_id, name, model, reasoning_effort } = configs[configId - 1];
    const failed = configId === 3;
    return { id: `${['html', 'svg', 'failed'][configId - 1]}-${n}`, config_id, group_id, round_id: n ? `past-round-${n}` : 'latest-round',
      title: failed ? '失败作品' : `${name} ${n + 1}`, model, reasoning_effort, status: failed ? 'failed' : 'success',
      created_at: new Date(fixtureCreatedAt - n * 60000).toISOString(), latency_ms: failed ? null : 1200 + n, kind: 'html',
      ...(failed ? { error: 'Fixture generation failed.' } : { content: configId === 1 ? n === 0 ? html : '<style>body{background:#ccfbf1}</style><h2>静态作品</h2>' : svg }) };
  }
  function previewWork(configId, n) {
    const item = work(configId, n);
    item.preview = item.content;
    delete item.content;
    return item;
  }
  function feedItem(configId) {
    const config = configs[configId - 1];
    const item = {
      ...config,
      status: configId === 4 ? 'queued' : configId === 3 ? 'failed' : 'success',
      created_at: new Date(fixtureCreatedAt).toISOString(), round_id: 'latest-round',
      group_name: ['OpenAI 主力', 'Gemini 备用', 'Antigravity'][config.group_id - 11],
      platform: ['openai', 'gemini', 'antigravity'][config.group_id - 11],
      history: configId === 1 ? Array.from({ length: 6 }, (_, n) => previewWork(1, n + 1)) : configId === 2 ? Array.from({ length: 3 }, (_, n) => previewWork(2, n + 1)) : [],
    };
    if (configId !== 4) item.work = previewWork(configId, 0);
    // Even a malformed feed cannot splice a same-group sibling's work into this history.
    if (configId === 2) item.history.unshift(previewWork(1, 1));
    return item;
  }
  // The portal ranking contract: the current calendar month in the rule timezone. Rows 21-25 request
  // most but spend least, so a column sort has to happen over the whole list before the page is cut.
  const shanghaiNow = () => Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(new Date()).map(({ type, value }) => [type, value]));
  function rankingContract({ year, month, day }, noRows, mode, cutoff) {
    const last = new Date(Date.UTC(Number(year), Number(month), 0)).getUTCDate();
    return { start_date: `${year}-${month}-01`, end_date: `${year}-${month}-${day}`, timezone: 'Asia/Shanghai', truncated: Boolean(cutoff),
      ranking: noRows ? [] : Array.from({ length: cutoff || 25 }, (_, index) => { const rank = index + 1; return { rank, label: `${String.fromCharCode(97 + index)}a***@example.test`, is_me: rank === 7, requests: rank > 20 ? 9000 + rank : rank * 37,
        input_tokens: (25 - rank) * 1000000, output_tokens: (25 - rank) * 100000, cache_tokens: 0, total_tokens: (25 - rank) * 1100000, actual_cost: 1000 - rank * 10, reward: rank <= 3 && rank !== cutoff ? ['30.00', '20.00', '10.00'][index] : null, ...(rank === cutoff ? { tentative: true } : {}) }; }),
      rewards: mode ? { rewards: [{ rank: 1, amount: '30.00' }, { rank: 2, amount: '20.00' }, { rank: 3, amount: '10.00' }], timezone: 'Asia/Shanghai', mode,
        settlement_at: `${year}-${month}-${String(last).padStart(2, '0')}T23:59:59+08:00` } : null };
  }
  // The 模型价格统计 contract: one row per model with the public catalog's official unit prices, the paid
  // unit prices derived from the observed multiplier, and no price at all for a model the catalog does not
  // know. The multiplier climbs from 0.25 past 1, so paid prices fall below, match and rise above official.
  function pricingContract(count) {
    return Array.from({ length: count }, (_, index) => {
      const known = index !== count - 1;
      const multiplier = known ? Number((0.25 + index * 0.05).toFixed(6)) : null;
      const official = known ? { input: 2, output: 8, cache_read: 0.2, cache_write: null } : null;
      const actual = official && multiplier !== null ? Object.fromEntries(Object.entries(official).map(([key, value]) => [key, value === null ? null : Number((value * multiplier).toFixed(6))])) : null;
      const tokens = { input_tokens: 1234567 - index * 1000, output_tokens: 234567, cache_read_tokens: 34567, cache_write_tokens: 0 };
      return { model: index === 0 ? 'gpt-sample' : known ? `fixture-model-${String(index).padStart(2, '0')}` : 'private-finetune', requests: 1000 - index * 10, ...tokens,
        total_tokens: Object.values(tokens).reduce((sum, value) => sum + value, 0), cost: known ? 100 : 0, actual_cost: known ? 50 : 0, multiplier, official, actual };
    });
  }
  // Deliberately fixed server results: the view formats the numbers, it does not calculate the margins.
  function adminPricingContract(group) {
    const price = input => ({ input, output: null, cache_read: null, cache_write: null });
    const base = { requests: 1200, input_tokens: 1000000, output_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0, total_tokens: 1000000 };
    const rows = [
      { model: 'catalog-model', ...base, cache_write_tokens: 500000, total_tokens: 1500000, cost: 2, actual_cost: 6, multiplier: 3, official: price(2), actual: price(6),
        price_source: 'catalog', standard: '2.00', balance: '4.00', incomplete: ['cache_write'] },
      { model: 'custom-model', ...base, cost: 8, actual_cost: 6, multiplier: 0.75, official: null, actual: price(6),
        price_source: 'custom', custom: price('8.00'), standard: '8.00', balance: '-2.00' },
      { model: 'break-even', ...base, cost: 1.5, actual_cost: 1.5, multiplier: 1, official: price(1.5), actual: price(1.5),
        price_source: 'catalog', standard: '1.50', balance: '0.00' },
      { model: 'unpriced', ...base, cost: 5, actual_cost: 0, multiplier: 0, official: null, actual: null, price_source: null, standard: null, balance: null },
      // Upstream usage fields were missing: excluded from every total and marked in the row.
      { model: 'broken', ...base, cost: 3, actual_cost: null, multiplier: null, official: price(2), actual: null, price_source: 'catalog', standard: null, balance: null, invalid: true },
    ];
    const costs = [{ name: '托管', period: 'day', amount: '1.00', monthly: '30.00', share: '30.00' },
      { name: '域名', period: 'year', amount: '120.00', monthly: '10.00', share: '10.00' }];
    return { models: group ? rows.slice(0, 1) : rows, summary: { scope: group ? 'group' : 'all', days: 30, rows: group ? 1 : 5,
      unpriced: group ? 0 : 1, estimated: 1, actual_cost: group ? '6.00' : '13.50', standard: group ? '2.00' : '11.50', balance: group ? '4.00' : '2.00',
      fixed_cost: group ? null : '40.00', net: group ? null : '-38.00', costs: group ? [] : costs, coverage: 'ok' } };
  }
  // The 可用模型 contract: per-group gateway listings plus what the public catalog states. Never a site price.
  const catalogContract = (changes = {}) => ({ catalog: true, prices: true, updated_at: new Date().toISOString(), groups: [
    { id: 3, name: 'OpenAI 主力', platform: 'openai', status: 'ok', stale: false, models: [
      { name: 'gpt-5.2', known: true, mode: 'responses', input_modalities: ['text', 'image'], output_modalities: ['text'],
        reasoning: { supported: true, efforts: ['none', 'low', 'medium', 'high', 'xhigh'], default: 'none' }, context_tokens: 400000, max_output_tokens: 128000,
        price: { input: 1.25, output: 10, cache_read: 0.125, cache_write: null } },
      { name: 'claude-opus-4-5', known: true, mode: 'chat', input_modalities: ['text', 'image'], output_modalities: [],
        reasoning: { supported: true, efforts: null, default: null }, context_tokens: 200000, max_output_tokens: 64000,
        price: { input: 5, output: 25, cache_read: 0.5, cache_write: 3.75 } },
      { name: 'private-finetune', known: false, mode: null, input_modalities: [], output_modalities: [], reasoning: null, context_tokens: null, max_output_tokens: null, price: null },
    ] },
    { id: 5, name: 'Gemini 备用', platform: 'gemini', status: 'empty', stale: false, models: [] },
    { id: 4, name: 'Claude 专线', platform: 'anthropic', status: 'unavailable', stale: false, models: [] },
  ], ...changes });
  let catalogBody = catalogContract();
  const rankingRows = scope => scope.locator('tbody tr').evaluateAll(rows => rows.map(row => {
    const cells = [...row.querySelectorAll('td')].map(cell => cell.textContent.trim());
    return { rank: cells[0], user: cells[1], numbers: cells.slice(2, 8), reward: cells[8] };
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
      portalLocales.push([url.pathname, req.headers['x-locale']]);
      let body = ''; for await (const chunk of req) body += chunk; const input = body ? JSON.parse(body) : {};
      let value;
      if (url.pathname.endsWith('/session')) value = input.token === 'fixture-admin-jwt' ? { session: 'fixture-admin-session', role: 'admin' } : { session: 'fixture-session', role: 'user' };
      else if (url.pathname.endsWith('/modules')) value = { benchmark: true, ranking: true, catalog: true, pricing: true };
      else if (url.pathname === '/_helper/api/portal/catalog') value = catalogBody;
      else if (url.pathname === '/_helper/api/portal/models') {
        // Only the second group is narrower; an empty range answers with no models at all.
        modelQueries.push(url.search);
        value = { start_date: url.searchParams.get('start_date'), end_date: url.searchParams.get('end_date'), group_id: url.searchParams.get('group_id'), catalog: true,
          groups: [{ id: 1, name: 'OpenAI 主力', platform: 'openai' }, { id: 2, name: 'Claude 专线', platform: 'anthropic' }],
          ...(req.headers['x-portal-session'] === 'fixture-admin-session' ? adminPricingContract(url.searchParams.has('group_id'))
            : { models: pricingEmpty ? [] : pricingContract(url.searchParams.get('group_id') === '2' ? 3 : 25) }) };
      }
      else if (url.pathname === '/_helper/api/portal/ranking') {
        if (fail) { res.writeHead(503, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ detail: '示例服务暂时不可用' })); return; }
        // empty: no usage and no reward rule; noWorks: usage table still empty under a rule.
        value = rankingContract(shanghaiNow(), empty || noWorks, empty ? null : 'approval', rankingCutoff);
      }
      else if (url.pathname === '/_helper/api/portal/gallery/feed') {
        if (fail) { res.writeHead(503, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ detail: '示例服务暂时不可用' })); return; }
        const available = empty || noWorks ? [] : onlyFirst ? [1] : [1, 2, 3, 4];
        const latest = available.map(feedItem);
        value = { items: latest, next_at: empty ? null : new Date(Date.now() + 3600000).toISOString(), timezone: 'Asia/Shanghai' };
      }
      else {
        const match = url.pathname.match(/\/gallery\/configs\/(\d+)\/works\/([\w-]+)$/), configId = Number(match?.[1]);
        if (!match || !configs[configId - 1] || (onlyFirst && configId !== 1)) { res.writeHead(404); res.end(); return; }
        const detail = work(configId, Number(match[2].split('-').at(-1)));
        if (match[2] !== detail.id) { res.writeHead(404); res.end(); return; }
        value = { ...detail, prompt: sharedPrompt };
      }
      res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(value)); return;
    }
    const file = url.pathname === '/_helper/static/style.css' ? cssFile : path.join(root, url.pathname.startsWith('/_helper/static/') ? 'helper/static/' + path.basename(url.pathname) : 'helper/static/feature.html');
    res.writeHead(200, { 'Content-Type': file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html', 'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src 'self'; connect-src 'self'; object-src 'none'" }); res.end(await fs.readFile(file));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1100 }, locale: 'zh-CN' }), errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', item => { if (item.type() === 'error' && !/Blocked script execution|Content Security Policy|Failed to load resource|Refused to|violates the following/.test(item.text())) errors.push(item.text()); });
    await page.clock.install();
    await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt&theme=light');
    await page.getByRole('button', { name: '查看作品：白鹭单车 1', exact: true }).waitFor();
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
    assert.equal((await effort.textContent()).trim(), '思考强度：高');
    const effortStyle = await effort.evaluate(node => ({ weight: getComputedStyle(node).fontWeight, size: getComputedStyle(node).fontSize, colour: getComputedStyle(node).color }));
    assert.equal(effortStyle.weight, '400', 'effort is not bold');
    assert.equal(effortStyle.size, '12px', 'effort uses the meta line size, below the 15px model heading');
    assert.equal(effortStyle.colour, await firstWork.locator('.helper-gallery-meta').evaluate(node => getComputedStyle(node).color), 'effort shares the muted meta colour');
    assert((await page.locator('.helper-gallery-work[data-config-id="3"]').textContent()).includes('失败'));
    assert((await page.locator('.helper-gallery-work[data-config-id="3"]').textContent()).includes('fixture-failed'));
    const queued = page.locator('.helper-gallery-work[data-config-id="4"]');
    assert.match(await queued.textContent(), /等待|排队/);
    assert.equal(await queued.locator('button').count(), 0, 'an intended participant without a work has no clickable thumb button');
    assert.equal(calls.filter(value => value === '/_helper/api/portal/gallery/feed').length, 1, 'initial gallery uses one aggregate feed request');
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
    await page.getByRole('dialog', { name: '作品详情', exact: true }).waitFor();
    await page.getByText('生成提示词', { exact: true }).waitFor();
    assert.equal(await page.locator('.helper-gallery-switcher button').count(), 4, 'detail modal exposes latest plus history switcher');
    assert.equal(await page.locator('.helper-gallery-dialog .helper-gallery-prompt').textContent(), sharedPrompt);
    assert.equal(await page.locator('.helper-gallery-prompt img').count(), 0);
    assert.equal(calls.filter(value => value.endsWith('/gallery/configs/2/works/svg-0')).length, 1);
    await page.locator('.helper-gallery-switcher button').nth(1).click();
    await page.waitForFunction(() => document.querySelector('.helper-gallery-dialog .modal-title')?.textContent?.includes('月夜纸船 2'));
    assert.equal(calls.filter(value => value.endsWith('/gallery/configs/2/works/svg-1')).length, 1, 'history switcher loads previous work on demand');
    const box = await page.locator('.helper-gallery-dialog').boundingBox(); assert(box.width <= 1152 && box.height <= 1012 && box.y >= 0); await page.screenshot({ path: path.join(directory, 'gallery-detail.png'), fullPage: true }); await page.getByRole('button', { name: '关闭', exact: true }).click();
    const beforePoll = calls.filter(value => value === '/_helper/api/portal/gallery/feed').length;
    await page.clock.fastForward(30000); await page.waitForTimeout(100);
    assert(calls.filter(value => value === '/_helper/api/portal/gallery/feed').length > beforePoll, 'one aggregate feed refresh replaces per-group polling');
    assert.equal(await page.locator('.helper-gallery-work').count(), 4);
    assert.equal(await artworkHandle.evaluate(node => node.isConnected), true, 'unchanged aggregate refresh preserves iframe animation instead of rebuilding thumbnails');
    await page.setViewportSize({ width: 390, height: 844 }); await page.evaluate(() => document.documentElement.classList.add('dark')); await page.waitForTimeout(350);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'flat feed fits a narrow embedded page');
    await page.screenshot({ path: path.join(directory, 'gallery-mobile-dark.png'), fullPage: true });
    await page.getByRole('button', { name: '查看作品：月夜纸船 1', exact: true }).click(); await page.getByText('生成提示词', { exact: true }).waitFor();
    onlyFirst = true; await page.clock.fastForward(30000);
    await page.waitForFunction(() => document.querySelectorAll('.helper-gallery-work').length === 1);
    assert.equal(await page.locator('.helper-gallery-work[data-config-id="2"],.helper-gallery-work[data-config-id="3"],.helper-gallery-work[data-config-id="4"]').count(), 0);
    assert.equal(await page.locator('dialog').count(), 0, 'removing a configuration closes its detail even while a same-group sibling remains');
    assert.equal(await artworkHandle.evaluate(node => node.isConnected), true, 'removing one configuration preserves the sibling preview');
    await firstWork.locator('.helper-gallery-thumb-mini').first().click();
    await page.getByText('生成提示词', { exact: true }).waitFor();
    assert.equal(calls.at(-1), '/_helper/api/portal/gallery/configs/1/works/html-1', 'remaining sibling loads its own history');
    empty = true; await page.clock.fastForward(30000);
    await page.locator('.helper-gallery-empty', { hasText: '暂无参测结果' }).waitFor();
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
    empty = false; fail = true; await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt'); await page.getByText('示例服务暂时不可用', { exact: true }).waitFor(); fail = false; await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt'); await page.getByRole('button', { name: '查看作品：白鹭单车 1', exact: true }).waitFor();
    onlyFirst = false; noWorks = true; await page.goto(origin + '/_helper/features/benchmark?token=fixture-jwt'); await page.locator('.helper-gallery-empty', { hasText: '暂无参测结果' }).waitFor();
    assert.equal(await page.locator('.helper-gallery-work,.helper-gallery-stat,select').count(), 0, 'configured sources without work do not become invented participants or metric blocks');
    assert((await page.locator('.helper-gallery-empty').boundingBox()).height <= 120);
    noWorks = false;
    // Ranking page against the portal contract: upstream's usage table plus one 预计奖励 column, with the
    // # and 用户 columns pinned and the list paged instead of cut to a Top N.
    const rankingUrl = theme => origin + `/_helper/features/ranking?token=x&theme=${theme}`;
    const monthLabel = String(Number(shanghaiNow().month));
    const rankingCard = page.locator('#feature-main section.card');
    const rankingSubtitle = () => rankingCard.locator(':scope > div:first-child > p').textContent();
    const rankingCount = () => rankingCard.locator(':scope > div:first-child > div > span').textContent();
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
          return { bg: style.backgroundColor, shadow: style.boxShadow };
        }));
        assert.deepEqual(cells.map(cell => cell.bg), cells.map((_, i) => i < 2 || accent ? color : 'rgba(0, 0, 0, 0)'), `rank ${rank}: pinned and scrolling cell backgrounds`);
        assert.equal(cells[0].shadow, accent ? `${accent} 3px 0px 0px 0px inset` : 'none', `rank ${rank}: left accent`);
        assert(cells.slice(1).every(cell => !cell.shadow.includes(' 3px 0px')), 'only the pinned rank cell takes the accent');
      }
      await page.mouse.move(0, 0);
    };
    await page.setViewportSize({ width: 390, height: 844 });
    empty = true; await page.goto(rankingUrl('light')); await page.getByText('暂无数据', { exact: true }).waitFor();
    assert.equal(await page.locator('tbody tr').count(), 1, 'a month without usage shows the upstream empty row');
    assert.equal(await rankingSubtitle(), `${monthLabel} 月用量排行`, 'without a reward rule nothing promises a payout');
    assert.equal(await page.getByText('位用户').count(), 0, 'the user count stays hidden while empty');
    assert.equal(await rankingPager.count(), 0, 'an empty month has no page bar');
    fail = true; await page.goto(rankingUrl('light')); await page.getByRole('alert').waitFor();
    assert.equal(await page.locator('#feature-main section.card').count(), 0, 'a failed load leaves only the error');
    fail = false; empty = false; noWorks = true; await page.goto(rankingUrl('light')); await page.getByText('暂无数据', { exact: true }).waitFor();
    assert.match(await rankingSubtitle(), new RegExp(`^${monthLabel} 月用量排行 · 统计至 ${monthLabel}月\\d{1,2}日 23:59:59，审核后发放$`), 'the cutoff is a statistics deadline and approval mode says so');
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
    assert.deepEqual(await page.locator('tbody .rounded-full').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['1', '2', '3'], 'only the top three carry medal badges');
    assert.deepEqual(ranked.map(row => row.reward), ['$30.00', '$20.00', '$10.00', ...Array(17).fill('—')], 'reward badges belong to the official ranks');
    // 3.25rem on a phone: the rank column is exactly that wide, so the user column follows it without a gap.
    const checkRankColumns = async theme => {
      await page.mouse.move(0, 0);
      const header = theme === 'dark' ? 'rgb(30, 41, 59)' : 'rgb(249, 250, 251)';
      const column = [header, ...rankPalette[theme].slice(0, 3).map(([rest]) => rest)];
      assert.deepEqual(await stickyColumns(rankingCard, '.fv-rk-sticky-user', '.overflow-x-auto', ['.fv-rk-sticky-rank', '.fv-rk-sticky-user'],
        pinned => Math.abs(pinned[1][0] - pinned[0][0] - 52) < 0.5 && Math.abs(pinned[1][1] - pinned[0][1] - 52) < 0.5), [...column, ...column]);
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
    assert.equal(await page.locator('tbody .rounded-full').count(), 0, 'no medal row remains on a page without the top three');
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
    rankingCutoff = 25; await page.goto(rankingUrl('dark')); await page.locator('tbody tr td:nth-child(2)').first().waitFor();
    assert.equal(await rankingCount(), '已列出 25 位用户，榜单可能不完整', 'a capped list counts the listed rows and says the ranking may be incomplete');
    assert.equal(await page.locator('tbody .rounded-full').count(), 3, 'rows above the cut keep their medals');
    await checkRankColumns('dark');
    await rankingCard.locator('.overflow-x-auto').evaluate(node => { node.scrollLeft = 0; });
    // The real API marks a row tied at the cut-off cost as tentative: no medal, and the reward cell says so.
    await nextButton().click();
    const lastRow = page.locator('tbody tr').last();
    assert.equal((await rankingRows(page)).at(-1).reward, '暂定', 'a tentative row says so instead of showing a prize');
    assert.equal(await lastRow.locator('.rounded-full').count(), 0, 'a tentative row gets no rank medal');
    assert.equal(await lastRow.locator('td').first().locator('span').getAttribute('title'), '榜单可能不完整，该名次暂定');
    await page.screenshot({ path: path.join(directory, 'ranking-mobile-dark.png'), fullPage: true });
    rankingCutoff = 3;
    for (const theme of ['light', 'dark']) {
      await page.goto(rankingUrl(theme));
      await page.getByText('暂定', { exact: true }).waitFor();
      await checkRankStyle(3, rankPalette[theme][3]); // No bronze when the cut falls at rank 3.
    }
    rankingCutoff = 0;
    // Pricing page: one merged wide table with two-tier header, pinned model column and pagination.
    const pricingCard = page.locator('.fv-pricing-card');
    const pricingPager = pricingCard.locator('.fv-pagination');
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto(origin + '/_helper/features/pricing?token=x&theme=light');
    await page.locator('.fv-pricing-row').first().waitFor();
    assert.deepEqual(await page.locator('.fv-pricing-table thead tr:first-child th').evaluateAll(nodes => nodes.map(node => [node.textContent.trim(), node.getAttribute('rowspan'), node.getAttribute('colspan')])),
      [['模型', '2', null], ['用量统计', null, '3'], ['官方单价（$ / 1M）', null, '4'], ['实际单价（$ / 1M）', null, '4'], ['实际倍率', '2', null]]);
    assert.equal(await pricingCard.getByRole('columnheader', { name: '实际结余' }).count(), 0);
    assert.equal(await page.locator('.fv-pricing-stats,.grid > .card').count(), 0, 'ordinary viewers see no margin tiles');
    const usageCells = page.locator('.fv-pricing-row').first().locator('td');
    assert.equal(await usageCells.nth(1).textContent(), '1.0K');
    assert.equal(await usageCells.nth(1).getAttribute('title'), '1,000');
    assert.equal(await usageCells.nth(2).textContent(), '1.5M');
    assert.equal(await usageCells.nth(2).getAttribute('title'), '总 Token 1,503,701 · 输入 1,234,567 · 输出 234,567 · 缓存读 34,567 · 缓存写 0');
    assert.deepEqual(await page.locator('.fv-pricing-table thead tr:nth-child(2) th').evaluateAll(nodes => nodes.map(node => node.textContent.trim())),
      ['请求数', '总 Token', '实付费用', '输入', '输出', '缓存读', '缓存写', '输入', '输出', '缓存读', '缓存写']);
    assert.equal(await page.locator('.fv-pricing-row').count(), 20, 'first page shows 20 models');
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
    assert.deepEqual(await stickyColumns(pricingCard, '.fv-sticky-col', '.fv-table-scroll', ['.fv-sticky-col']), ['rgb(249, 250, 251)', 'rgb(255, 255, 255)']);
    await page.getByRole('button', { name: '下一页', exact: true }).click();
    assert.equal(await page.locator('.fv-pricing-row').count(), 5, 'second page shows remaining 5 models');
    assert.equal(await pricingPager.locator('.fv-page-summary').textContent(), '显示第 21 到 25 条，共 25 条');
    assert((await page.locator('.fv-pricing-row').last().textContent()).includes('未收录官方价'));
    await page.locator('select[aria-label="分组"]').selectOption('2');
    await page.waitForFunction(() => document.querySelectorAll('.fv-pricing-row').length === 3);
    assert.equal(await pricingPager.locator('.fv-page-summary').textContent(), '显示第 1 到 3 条，共 3 条', 'changing group resets pagination to page 1');
    pricingEmpty = true;
    await page.locator('select[aria-label="分组"]').selectOption('');
    await page.getByText('当前条件下暂无使用记录', { exact: true }).waitFor();
    pricingEmpty = false;
    await page.goto(origin + '/_helper/features/pricing?token=x&theme=dark');
    await page.locator('.fv-pricing-row').first().waitFor();
    assert.deepEqual(await stickyColumns(pricingCard, '.fv-sticky-col', '.fv-table-scroll', ['.fv-sticky-col']), ['rgb(30, 41, 59)', 'rgb(15, 23, 42)']);
    await page.goto(origin + '/_helper/features/pricing?token=fixture-admin-jwt&theme=light');
    const tiles = page.locator('.fv-pricing-stats > .card'), priceRows = pricingCard.locator('.fv-pricing-row');
    await tiles.first().waitFor();
    assert.deepEqual(await tiles.evaluateAll(cards => cards.map(card => [...card.children].map((p, i) => i === 0 ? p.firstChild.textContent : p.textContent))), [
      ['实付费用', '$13.50', '5 个模型'], ['标准价（官方价）', '$11.50', '按参考单价估算'],
      ['实际结余', '+$2.00', '1 个模型缺少参考价，未计入'], ['净盈亏', '−$38.00', '已扣除 2 项固定成本']]);
    assert.equal(await pricingCard.getByRole('columnheader', { name: '实际结余', exact: true }).getAttribute('rowspan'), '2');
    const margins = priceRows.locator('td:last-child > span:first-child');
    assert.deepEqual(await margins.allTextContents(), ['+$4.0000', '−$2.0000', '$0.0000', '—', '—']);
    assert.deepEqual((await priceRows.locator('td:nth-child(4)').allTextContents()).slice(-2), ['$0.0000', '—'], 'a missing payment is not a zero payment');
    assert.deepEqual(await priceRows.evaluateAll(rows => rows.map(row => [row.classList.contains('fv-profit'), row.classList.contains('fv-loss')])), [[true, false], [false, true], [false, false], [false, false], [false, false]]);
    assert.equal(await priceRows.last().getByText('数据不全', { exact: true }).getAttribute('title'), '上游返回的用量或费用字段缺失或无效，未计入合计');
    assert.equal(await priceRows.last().locator('.pill.gray').textContent(), '数据不全');
    assert.equal(await priceRows.first().getByText('单价不全', { exact: true }).getAttribute('title'), '缓存写');
    assert.equal(await priceRows.first().locator('.pill.amber').textContent(), '单价不全');
    const customCells = priceRows.nth(1).locator('td');
    assert.equal(await customCells.first().locator('.pill.blue').getAttribute('title'), '管理员补录：公开价格库未收录');
    assert.equal(await customCells.first().locator('.pill').textContent(), '补录官方价');
    assert.equal(await customCells.nth(4).textContent(), '$8'); assert.equal(await customCells.nth(8).textContent(), '$6');
    assert.match(await page.locator('.fv-foot').textContent(), /结余按当前参考单价估算，不是供应商账单；红色为盈利，绿色为亏损。$/);
    const styles = (locator, key) => locator.evaluateAll((nodes, key) => nodes.map(node => getComputedStyle(node)[key]), key);
    for (const dark of [false, true]) {
      await page.evaluate(dark => document.documentElement.classList.toggle('dark', dark), dark);
      const colors = dark ? ['rgb(248, 113, 113)', 'rgb(74, 222, 128)'] : ['rgb(220, 38, 38)', 'rgb(22, 163, 74)'];
      assert.deepEqual((await styles(margins, 'color')).slice(0, 2), colors);
      assert.deepEqual((await styles(tiles.locator('.text-xl'), 'color')).slice(2), colors);
      assert.deepEqual((await styles(priceRows.locator('td:nth-child(2)'), 'backgroundColor')).slice(0, 2), dark ? ['rgba(239, 68, 68, 0.1)', 'rgba(34, 197, 94, 0.1)'] : ['rgb(254, 242, 242)', 'rgb(240, 253, 244)']);
      (await styles(priceRows.locator('.fv-sticky-col'), 'boxShadow')).slice(0, 2).forEach((shadow, i) => assert(shadow.includes(`${colors[i]} 3px 0px 0px`)));
    }
    const readHelp = async (tile, action) => {
      const button = tile.getByRole('button', { name: '说明' }), bubble = tile.locator('[role="tooltip"]');
      assert.equal(await bubble.isVisible(), false);
      if (action === 'hover') await button.hover(); else await button.focus();
      await bubble.waitFor();
      const bounds = await bubble.boundingBox(), icon = await button.boundingBox();
      assert(bounds.x >= 0 && bounds.x + bounds.width <= 390 && bounds.y >= icon.y + icon.height - 1, 'tooltip fits below its icon inside the phone viewport');
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'tiles and the open tooltip do not widen the document');
      const lines = await bubble.locator(':scope > div').allTextContents();
      await page.mouse.move(0, 0); await button.blur(); await bubble.waitFor({ state: 'hidden' });
      return lines;
    };
    assert.match((await readHelp(tiles.nth(2), 'hover'))[0], /实际结余 = 实付费用 − 标准价。标准价 = Σ 各类 Token 用量 × 每百万 Token 单价/);
    assert.deepEqual(await readHelp(tiles.nth(3), 'focus'), [
      '净盈亏 = 实际结余 − 固定成本。固定成本 = Σ 成本项折合每月 × 所选天数 ÷ 30（日 ×30、月 ×1、年 ÷12）。',
      '托管：$1.00 /日 → $30.00 /月 → 本时段 $30.00', '域名：$120.00 /年 → $10.00 /月 → 本时段 $10.00',
      '成本项与补录官方价在 Helper 管理台「排名与奖励 → 定价与成本」维护。']);
    await page.getByRole('combobox', { name: '分组', exact: true }).selectOption('2');
    await tiles.last().getByText('选择「全部分组」后扣除固定成本', { exact: true }).waitFor();
    assert.equal(await tiles.last().locator('.text-xl').textContent(), '—');
    assert.equal(await tiles.nth(2).locator('p').last().textContent(), '1 个模型按已知单价估算');
    assert.deepEqual(await readHelp(tiles.last(), 'focus'), ['选择具体分组时不扣除固定成本；固定成本只在「全部分组」下按日期范围分摊后从结余中减去。']);
    assert.equal(leaks, 0); assert.equal(await page.evaluate(() => localStorage.length + sessionStorage.length), 0); assert.deepEqual(errors, []);
    await page.close();

    // 可用模型 is display only and copy-first: names as the gateway lists them, the facts the public
    // catalog states, reference prices that are never this site's, and no admin or picker chrome.
    const models = await browser.newPage({ viewport: { width: 1280, height: 1000 }, locale: 'zh-CN' });
    models.on('pageerror', error => errors.push(error.message));
    const text = async locator => (await locator.textContent()).replace(/\s+/g, ' ').trim();
    const openCatalog = async (body, theme = 'light', width = 1280) => {
      catalogBody = body;
      await models.setViewportSize({ width, height: 900 });
      await models.goto(origin + `/_helper/features/catalog?token=fixture-jwt&theme=${theme}`);
      await models.locator(body.groups.some(group => group.models.length) ? '.fv-cat-row' : '.fv-cat-group').first().waitFor();
    };
    await openCatalog(catalogContract());
    assert.equal(new URL(models.url()).search, '');
    assert((await models.title()).includes('可用模型'));
    assert.equal(await models.locator('#feature-main h1,.page-head,select,[role="tablist"],#feature-main a').count(), 0, 'no duplicate title, picker or links');
    assert.deepEqual(await models.locator('.fv-cat-table th').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['模型', '输入 → 输出', '思考强度', '上下文 / 最大输出', '公开参考价']);
    assert.deepEqual(await models.locator('.fv-cat-group .helper-group-badge').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['OpenAI 主力', 'Gemini 备用', 'Claude 专线']);
    assert.match(await text(models.locator('.fv-cat-toolbar')), /^3 个分组 · 3 个模型 · 更新于 \d{2}:\d{2}$/);
    const rows = models.locator('.fv-cat-row'), row = rows.nth(0);
    const cells = async locator => locator.locator('td').evaluateAll(nodes => nodes.map(node => node.textContent.replace(/\s+/g, ' ').trim()));
    assert.deepEqual(await cells(row), ['gpt-5.2', '文本 图片 → 文本', 'nonelowmediumhighxhigh默认', '400.0K / 128.0K', '输入 $1.25 · 输出 $10缓存读 $0.125']);
    assert.deepEqual(await row.locator('.fv-cat-effort').evaluateAll(nodes => nodes.map(node => [node.textContent, node.classList.contains('is-default')])),
      [['none', true], ['low', false], ['medium', false], ['high', false], ['xhigh', false]], 'the default level is marked, in the order the catalog advertises');
    assert.equal(await row.locator('th').count(), 0);
    assert.deepEqual(await cells(rows.nth(1)), ['claude-opus-4-5', '文本 图片 → —', '支持思考', '200.0K / 64.0K', '输入 $5 · 输出 $25缓存读 $0.5 · 缓存写 $3.75'], 'a missing output list or unpublished levels states nothing instead of guessing');
    assert.deepEqual(await cells(rows.nth(2)), ['private-finetune', '—', '—', '—', '未收录公开价'], 'an unknown model keeps its name and copy button only');
    assert.equal(await rows.nth(2).getByRole('button', { name: '复制 private-finetune', exact: true }).count(), 1);
    assert((await text(models.locator('.fv-cat-group').nth(1))).includes('当前未公布可用模型'), 'an empty listing and an unreadable one read differently');
    assert((await text(models.locator('.fv-cat-group').nth(2))).includes('暂时无法读取该分组的模型清单'));
    assert.equal(await models.locator('.fv-cat-group').nth(2).locator('button').count(), 0);
    assert.equal(await text(models.locator('.fv-cat-group').nth(2).locator('.fv-cat-count')), '', 'an unreadable listing is never announced as a group with no models');
    assert.match(await text(models.locator('.fv-cat-foot')), /公开模型库，仅供参考。 参考价为公开模型库的厂商公开价（USD \/ 百万 Token），不是本站售价。/);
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
    // Search filters models, or keeps a whole group matched by its name.
    const search = models.getByRole('searchbox', { name: '搜索模型或分组' });
    await search.fill('CLAUDE');
    assert.equal(await models.locator('.fv-cat-row:not([hidden])').count(), 1);
    assert.equal(await text(models.locator('.fv-cat-group').first().locator('.fv-cat-count')), '1 / 3 个模型');
    assert.equal(await models.locator('.fv-cat-group:not([hidden])').count(), 1);
    await search.fill('主力');
    assert.equal(await models.locator('.fv-cat-row:not([hidden])').count(), 3, 'a group matched by its name keeps every model');
    assert.equal(await text(models.locator('.fv-cat-group').first().locator('.fv-cat-count')), '3 个模型');
    await search.fill('zzz'); await models.locator('.fv-cat-none').waitFor(); assert.equal(await models.locator('.fv-cat-group:not([hidden])').count(), 0);
    await search.fill('claude');
    await models.evaluate(() => { window.__selections = []; document.execCommand = command => { window.__selections.push([command, document.activeElement.value]); return true; }; });
    await models.locator('.fv-cat-group').first().getByRole('button', { name: '复制全部', exact: true }).click();
    await models.waitForFunction(() => window.__selections.length === 1);
    assert.deepEqual(await models.evaluate(() => window.__selections[0]), ['copy', 'claude-opus-4-5'], '复制全部 copies what the filter still lists');
    await search.fill('');
    await models.locator('.fv-cat-group').first().getByRole('button', { name: '复制全部', exact: true }).click();
    await models.waitForFunction(() => window.__selections.length === 2);
    assert.deepEqual(await models.evaluate(() => window.__selections[1]), ['copy', 'gpt-5.2\nclaude-opus-4-5\nprivate-finetune'], '复制全部 gives one model name per line');
    await models.screenshot({ path: path.join(directory, 'catalog.png'), fullPage: true });
    // sub2api names groups in the viewer's interface language and passes it to embedded pages as lang.
    await openCatalog(catalogContract(), 'light', 390);
    await models.goto(origin + `/_helper/features/catalog?token=fixture-jwt&theme=light&lang=zh-CN`);
    await rows.first().waitFor();
    assert.deepEqual(portalLocales.filter(([path]) => /session|catalog$/.test(path)).slice(-2), [['/_helper/api/portal/session', 'zh-CN'], ['/_helper/api/portal/catalog', 'zh-CN']], 'every portal request carries the interface language');
    assert(portalLocales.slice(0, 2).every(([, locale]) => locale === undefined), 'and none is invented without one');
    await models.setViewportSize({ width: 1280, height: 900 });
    // The administrator's switches: no reference prices, then no public catalog at all.
    await openCatalog(catalogContract({ prices: false }));
    assert.equal(await models.locator('.fv-cat-table th').count(), 4); assert.equal(await models.locator('.fv-cat-price').count(), 0);
    assert.equal((await text(models.locator('#feature-main'))).includes('$'), false, 'a switched-off price setting shows no price at all');
    assert.equal(await models.locator('.fv-cat-effort').count(), 5, 'model facts remain');
    await openCatalog({ catalog: false, prices: true, updated_at: null, groups: [catalogContract().groups[0]] });
    assert.deepEqual(await models.locator('.fv-cat-table th').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['模型'], 'without the public catalog only names and copy buttons remain');
    assert((await text(models.locator('.fv-cat-foot'))).includes('公开模型库暂不可用'));
    assert.match(await text(models.locator('.fv-cat-toolbar')), /^1 个分组 · 3 个模型$/);
    const stale = catalogContract(); stale.groups[0] = { ...stale.groups[0], stale: true, note: '读取模型清单超时，请稍后重试' };
    await openCatalog(stale);
    assert.equal(await text(models.locator('.fv-cat-stale')), '暂时无法更新，以下为上次读取的清单：读取模型清单超时，请稍后重试', 'a stale listing says so, and why to an administrator');
    await openCatalog(catalogContract(), 'dark', 390);
    assert.equal(await rows.first().evaluate(node => getComputedStyle(node).display), 'grid', 'narrow pages show one grid per model instead of a wide table');
    assert.equal(await models.locator('.fv-cat-table thead').isVisible(), false);
    assert.equal(await rows.first().locator('.fv-cat-reasoning').evaluate(node => getComputedStyle(node, '::before').content), '"思考强度"');
    assert(await models.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'the catalog fits a narrow embedded page');
    await models.screenshot({ path: path.join(directory, 'catalog-mobile-dark.png'), fullPage: true });
    assert.deepEqual(errors, []);
    await models.close();

    // Verify the actual helper HTML, CSP, JWT handshake and assets in a menu
    // iframe. Only the upstream data/model are fake; portal and storage are real.
    const parentOrigin = `http://localhost:${server.address().port}`;
    realBackend = await startRealFeatureBackend(directory, parentOrigin);
    realBackendOrigin = realBackend.origin; liveIngress = true;
    const livePage = await browser.newPage({ viewport: { width: 1280, height: 1100 } });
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
      assert.equal((await loopback.locator('.helper-gallery-effort').textContent()).trim(), '思考强度：高');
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
    const expectedAssets = ['feature.js', 'gallery-view.js', 'style.css', 'gallery-view.css', 'feature-view.css'];
    for (const asset of expectedAssets) assert(assetResponses.some(response => response.path.endsWith('/' + asset) && response.status === 200), `real menu must load ${asset}`);
    assert(assetResponses.every(response => response.status === 200), JSON.stringify(assetResponses));
    for (const request of traffic.filter(value => new URL(value.url).pathname.startsWith('/_helper/static/'))) {
      assert.equal(new URL(request.url).search, '');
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
    const [priceResponse] = await Promise.all([
      livePage.waitForResponse(response => new URL(response.url()).pathname === '/_helper/api/portal/models'),
      livePage.goto(parentOrigin + '/real-menu?mode=cross&auth=user&feature=pricing'),
    ]);
    assert(priceResponse.ok(), `real pricing API returned ${priceResponse.status()}: ${await priceResponse.text()}`);
    await menu().locator('.fv-pricing-row').first().waitFor();
    assert.equal(await menu().locator('#feature-main h1,.page-head').count(), 0, 'pricing iframe must not duplicate the host title or intro');
    assert.equal(await menu().getByText('模型价格统计', { exact: true }).count(), 0);
    assert((await menu().locator('#feature-main').textContent()).includes('gpt-sample'));
    assert((await frameTitle()).includes('模型价格统计'), 'feature identity remains accessible through document title');

    // Ranking through the real portal API: upstream's usage table plus one 预计奖励 column.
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
      ['#', '用户', '请求数', '输入 Token', '输出 Token', '缓存 Token', '总 Token', '费用', '预计奖励'], 'the header copies upstream and appends the reward column');
    const official = await rankingRows(menu());
    const masked = ['ad***@example.test', 'al***@example.test', 'bo***@example.test', 'ca***@example.test', 'da***@example.test', 'fr***@example.test'];
    assert.deepEqual(official.map(row => row.user), [masked[0], masked[1] + '我', ...masked.slice(2)], 'ordinary viewers see masked labels, with Alice (user 7) marked as me');
    assert.deepEqual(await menu().locator('tbody .fv-rk-sticky-user').evaluateAll(cells => cells.map(cell => cell.title)), masked, 'the title preserves only the supplied masked label');
    assert.deepEqual(await menu().locator('tbody .rounded-full').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['1', '2', '3'], 'only the top three carry medal badges');
    assert.deepEqual(official.map(row => row.reward), ['$30.00', '$20.00', '$10.00', '—', '—', '—'], 'reward badges belong to the official ranks');
    assert.deepEqual(official.map(row => [row.numbers[0].replace(/\D/g, ''), ...row.numbers.slice(1)]), [
      ['5000', '50.0M', '5.0M', '0', '55.0M', '$500.0000'],
      ['8200', '18.3M', '4.2M', '123.5K', '22.6M', '$245.8000'], ['6400', '31.0M', '2.0M', '1.0M', '34.0M', '$180.2400'], ['4100', '5.1M', '1.0M', '80.0K', '6.2M', '$128.6000'],
      ['900', '1.5M', '250.0K', '0', '1.8M', '$77.2500'], ['120', '300.0K', '20.0K', '0', '320.0K', '$12.5000']], 'numbers use the upstream formatting');
    assert((await menu().locator('#feature-main').textContent()).includes('共 6 位用户'), 'eligible users include the active administrator');
    assert.match(await menu().locator('#feature-main section.card > div > p').textContent(), /^\d{1,2} 月用量排行 · 统计至 \d{1,2}月\d{1,2}日 23:59:59，月结后自动发放$/, 'the cutoff ends the statistics without promising a payout at that second');
    const ordinary = JSON.parse(ordinaryBody);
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
    assert.equal(await menu().getByText('我', { exact: true }).count(), 1, 'the administrator sees their own first-place row marked as me');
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
    assert.deepEqual(await menu().locator('.fv-cat-table th').evaluateAll(nodes => nodes.map(node => node.textContent.trim())), ['模型', '输入 → 输出', '思考强度', '上下文 / 最大输出', '公开参考价']);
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
    console.log(JSON.stringify({ passed: true, screenshots: directory, checks: ['single aggregate flat feed without selectors/tabs', 'latest participants ahead of bounded recent history', 'source/model/thought on each card', 'actual queued participant placeholders', 'executed prompt plaintext in on-demand detail', 'HTML CSS renders/animates in sandbox', 'legacy broken images become notes without requests; valid inline GIF remains', 'raw SVG visible', 'scripts/network blocked', 'no detail prefetch or group fanout', 'one aggregate poll with immediate ACL revocation cleanup', 'compact empty state without invented participants', 'gallery/pricing/ranking frames have no duplicate titles or intro', 'real pricing data', 'upstream-style ranking table with official ranks and reward badges (empty, error, sticky columns, pagination, sort, capped)', 'anonymous and admin ranking through the real portal API', 'display-only catalog: names, catalog facts, reference prices, copy (Clipboard API, selection fallback, manual)', 'catalog search and 复制全部', 'catalog price and catalog switches, stale state, narrow grid', 'real catalog through the portal API with group ACL and no key material', 'copy inside the real menu frame', 'group names in the viewer\'s interface language (page header, admin translation, user localisation)', 'empty user/admin configuration entry', 'actual same-origin and loopback cross-origin menu iframe', 'real JWT rejection and current group ACL', 'real CSP rejects unauthorized ancestor', 'all real feature assets load without JWT referrer', 'detached cleanup', 'mobile/dark/no key storage'] }, null, 2));
  } finally {
    if (realBackend) {
      realBackend.child.kill('SIGTERM');
      await Promise.race([new Promise(resolve => realBackend.child.once('exit', resolve)), new Promise(resolve => setTimeout(() => { realBackend.child.kill('SIGKILL'); resolve(); }, 3000))]);
    }
    await browser.close(); await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
