/* Offline browser regression against the production native bridge. */
'use strict';
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const requireDependency = createRequire(path.join(root, 'ui/package.json'));
const { chromium } = requireDependency(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');

(async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-native-ui-'));
  const css = path.join(directory, 'fixture-native.css');
  const compile = spawnSync(process.execPath, [path.join(root, 'ui/node_modules/tailwindcss/lib/cli.js'), '-i', path.join(root, 'ui/upstream.css'), '-c', path.join(root, 'ui/upstream.tailwind.config.js'), '--content', ['guide-steps.js', 'key-guide-ui.js', 'native.js'].map(name => path.join(root, 'helper/static', name)).concat([path.join(__dirname, 'index.html'), path.join(__dirname, 'fixture.js')]).join(','), '-o', css, '--minify'], { encoding: 'utf8' });
  assert.equal(compile.status, 0, compile.stderr);
  // The native entry point is one script. helper/app.py joins its parts; the fixture serves the same bytes.
  const bundle = /def native_bundle\(\):\s+return (b"(?:[^"\\]|\\.)*")\.join\(\(STATIC[^\n]*?for name in \(([^)]*)\)\)/.exec(await fs.readFile(path.join(root, 'helper/app.py'), 'utf8'));
  assert.ok(bundle, 'helper/app.py builds the native script from its parts');
  const names = bundle[2].split(',').map(name => name.trim().replace(/"/g, '')).filter(Boolean);
  const parts = await Promise.all(names.map(name => fs.readFile(path.join(root, 'helper/static', name))));
  const separator = Buffer.from(JSON.parse(bundle[1].slice(1)));
  const joined = parts.reduce((all, part, index) => index ? Buffer.concat([all, separator, part]) : part, Buffer.alloc(0));
  assert.ok(joined.includes(Buffer.from('helperKeyGuideUI')) && joined.includes(Buffer.from('__sub2apiHelperNative')), 'both halves of the native script are served');
  // The CSS is served the same way: one concatenation of the stylesheets app.py names.
  const stylesheets = /def native_stylesheet\(\):\s+return b"(?:[^"\\]|\\.)*"\.join\(\(STATIC[^\n]*?for name in \(([^)]*)\)\)/.exec(await fs.readFile(path.join(root, 'helper/app.py'), 'utf8'));
  assert.ok(stylesheets, 'helper/app.py serves the native stylesheet from its parts');
  const cssNames = stylesheets[1].split(',').map(name => name.trim().replace(/"/g, '')).filter(Boolean);
  assert.deepEqual(cssNames, ['guide-steps.css', 'native.css'], 'the shared step styles precede the native ones');
  const joinedCss = Buffer.concat(await Promise.all(cssNames.map(name => fs.readFile(path.join(root, 'helper/static', name)))));
  assert.ok(joinedCss.includes(Buffer.from('gh-step')) && joinedCss.includes(Buffer.from('helper-native-dialog')), 'both halves of the native stylesheet are served');
  // Run the exact read-only self-check an operator can use on an existing deployment.
  const guide = await fs.readFile(path.join(root, 'docs/native-list-troubleshooting.md'), 'utf8');
  const probe = guide.match(/```js\n([\s\S]*?)\n```/)[1];
  const calls = [], resourceReads = [], schedules = new Map(), fingerprint = { items: [] };
  let emailRateLimit = false, statusFailure = false, enhancementEnabled = true;
  let mailProblem = null;
  // Group key guides as the Helper serves them: notes alone are {text}, a document is answered as saved.
  const guides = new Map(), keyGroups = new Map([[1, 3], [2, 4], [33, 3]]), parked = new Map();
  let readFailure = 0, writeFailure = 0, nextRead = null;
  const served = saved => saved == null ? { text: '' } : typeof saved === 'string' ? { text: saved } : saved;
  const guideApi = {
    guides, keyGroups,
    hold: new Set(), // key ids whose replies wait until release(), so the test chooses the order
    release(id) { for (const reply of parked.get(String(id))?.splice(0) || []) reply(); },
    parkedCount: id => parked.get(String(id))?.length || 0,
    failRead(code) { readFailure = code; },
    answer(body) { nextRead = body; }, // the next member's read answers this instead of the saved guide
    failWrite(code) { writeFailure = code; },
  };
  // The site's own key detail endpoint, answered the way the real one answers: code 0 with the
  // full plaintext key the member owns. mutate/shape rewrite one read (once, or until reset),
  // hold/release park reads so the test chooses the order they answer in.
  const keysApi = {
    user: 88,           // the user ID of the member fixture-user-jwt authenticates as
    reads: [],          // { id, authorization } of every detail read the member's dialog makes
    fail: 0,            // the next read answers this HTTP status, once
    mutate: null,       // fn(data) => data: rewrites one read's data object, once
    shape: undefined,   // fixed answer for reads while set; undefined uses the default shape
    hold: new Set(), parked: new Map(),
    release(id) { for (const reply of this.parked.get(String(id))?.splice(0) || []) reply(); },
    parkedCount(id) { return this.parked.get(String(id))?.length || 0; },
    // Distinguish what the browser fetches from what the official DOM already displays.
    keyOf: id => `detail-${id}-synthetic-not-a-real-key-0000`,
  };
  const uploads = new Map(); // uploaded guide pictures: opaque ID → {src, bytes}
  const observed = new Map([[1, false], [2, true], [33, false]]);
  const userMailsMap = new Map([
    [7, { user_id: 7, reminded: true, kind: 'idle_reminder', idle_reminder: { rule_id: 1, rule_name: '30 天未活跃提醒', at: '2026-11-02T08:00:00Z' }, reminder_test: null, at: '2026-11-02T08:00:00Z', count: 1, tone: 'yellow', tone_label: '已发闲置提醒（30 天未活跃提醒）', tone_at: '2026-11-02T08:00:00Z', source: 'mail', has_mail: true }],
    [8, { user_id: 8, reminded: false, kind: 'manual_native', idle_reminder: null, reminder_test: null, at: '2026-11-02T09:30:00Z', count: 1, tone: null, tone_label: '', tone_at: '', source: '', has_mail: true }],
  ]);
  let userMailFail = 0, clearMarksFail = false, dismissFail = false;
  const summaryReads = [];
  // Held summary reads answer when release() says so, with the items as they were when the read
  // arrived: the test chooses the order slow answers land in, and a slow answer stays as stale as a network one.
  let userMailHold = false;
  const userMailParked = [];
  const userMailRelease = () => { for (const reply of userMailParked.splice(0)) reply(); };
  // What native_api.py derives a row's summary from: the same plans as the detail endpoint below.
  const planSummary = id => {
    const value = schedules.get(id);
    if (value?.mode === 'rule' && value?.schedule_id === 10) return { account_id: id, mode: 'rule', name: '夜间共享规则', start: '23:00', end: '09:00', timezone: 'America/New_York', weekdays: [0, 1, 2, 3, 4, 5, 6] };
    if (value?.mode === 'window') return { account_id: id, mode: 'window', name: value.name || `账号 #${id} 定时调度`, start: value.start, end: value.end, timezone: value.timezone, weekdays: value.weekdays };
    return null;
  };
  const summaryApi = {
    hold: false, parked: [], // held reads answer when release() says so: the test chooses the order
    release() { for (const reply of summaryApi.parked.splice(0)) reply(); },
    fail: 0,                 // the next read answers this status, once
    shape: null,             // the next read answers this in place of account 1's summary
    extra: null,             // the next read also answers this item, whatever was asked
    persistThenFail: false,  // the next save is kept, and still answers 502
    refuseSave: false,        // the next save is refused and not kept
  };
  const server = http.createServer(async (request, response) => {
    try {
      const url = new URL(request.url, 'http://localhost');
      const send = (status, body, headers = {}) => { response.writeHead(status, { 'Content-Type': 'application/json', ...headers }); response.end(JSON.stringify(body)); };
      if (url.pathname === '/api/v1/admin/system/check-updates') {
        return url.searchParams.has('force') ? send(200, { code: 0, data: { current_version: 'test' } })
          : send(200, { code: 1, message: '已跳过自动检查' }, { 'Server-Timing': 'helper-skip-update;dur=0', 'Cache-Control': 'no-store' });
      }
      if (url.pathname.startsWith('/_helper/api/')) {
        const chunks = []; for await (const chunk of request) chunks.push(chunk);
        const rawBuffer = Buffer.concat(chunks), raw = rawBuffer.toString('utf8');
        // Only JSON requests parse as JSON; picture uploads arrive as the image file itself.
        const body = raw && (request.headers['content-type'] || '').includes('application/json') ? JSON.parse(raw) : undefined;
        const call = { path: url.pathname + url.search, method: request.method, body, authorization: request.headers.authorization, ui: request.headers['x-admin-ui-request'], headers: JSON.stringify(request.headers) };
        // A separate, strictly read-only list lookup. Keep the guide suite's exact
        // allowlist for key and group requests, and audit every lookup below.
        if (call.path === '/_helper/api/native/fingerprint-resources') {
          resourceReads.push({ ...call, bytes: rawBuffer.length });
          return call.authorization === 'Bearer fixture-admin-jwt' ? send(200, { items: fingerprint.items }) : send(403, { detail: '需要管理员身份' });
        }
        calls.push(call);
        assert.equal(request.headers['x-admin-ui-request'], '1');
        if (url.pathname === '/_helper/api/session/revoke') return send(200, { ok: true });
        // A member reads the guide of the key of a group, with her own session only. The answer
        // carries the user and group the read was vouched for, as key_guides.py vouches them.
        const keyGuide = url.pathname.match(/^\/_helper\/api\/native\/keys\/(\d+)\/key-guide$/);
        if (keyGuide) {
          const number = keyGuide[1];
          if (request.headers.authorization !== 'Bearer fixture-user-jwt') return send(403, { detail: '需要用户身份' });
          const reply = () => { const status = readFailure || 200, custom = nextRead; readFailure = 0; nextRead = null; return send(status, status !== 200 ? { detail: '模拟读取失败' } : custom || served(guides.get(keyGroups.get(Number(number)))), { 'X-Guide-User-Id': String(keysApi.user), 'X-Guide-Group-Id': String(keyGroups.get(Number(number)) || '') }); };
          if (guideApi.hold.has(number)) { if (!parked.has(number)) parked.set(number, []); parked.get(number).push(reply); } else reply();
          return;
        }
        // A member reads one picture of the key guide this key's group saved, as her own session allows.
        const memberImage = url.pathname.match(/^\/_helper\/api\/native\/keys\/(\d+)\/key-guide\/images\/([0-9a-f]{32})$/);
        if (memberImage) {
          if (request.headers.authorization !== 'Bearer fixture-user-jwt') return send(403, { detail: '需要用户身份' });
          if (!keyGroups.has(Number(memberImage[1]))) return send(404, { detail: '图片不存在' });
          const item = uploads.get(memberImage[2]);
          return item ? send(200, { src: item.src }) : send(404, { detail: '图片不存在' });
        }
        if (!['Bearer fixture-admin-jwt', 'Bearer fixture-admin-two'].includes(request.headers.authorization)) return send(403, { detail: '需要管理员身份' });
        if (fingerprint.reply && url.pathname.startsWith('/_helper/api/accounts/1/fingerprint')) return fingerprint.reply(call, send);
        if (fingerprint.reply && url.pathname.startsWith('/_helper/api/accounts/2/fingerprint') && request.method === 'GET') {
          return send(200, url.pathname.endsWith('/models') ? { items: [] } : { enabled: true, isolated: false });
        }
        // Only an administrator, as for every other management route of the Helper.
        const groupImageUpload = url.pathname.match(/^\/_helper\/api\/native\/groups\/(\d+)\/key-guide\/images$/);
        if (groupImageUpload) {
          assert.equal(request.method, 'POST', 'uploading a guide picture is a POST');
          assert(rawBuffer.length > 0 && rawBuffer.length <= 2 * 1024 * 1024, 'a picture upload is binary within budget');
          assert.equal((request.headers['content-type'] || '').includes('application/json'), false, 'a picture upload is not JSON');
          const id = crypto.createHash('sha256').update(rawBuffer).digest('hex').slice(0, 32);
          uploads.set(id, { src: `data:image/png;base64,${rawBuffer.toString('base64')}`, bytes: rawBuffer.length });
          return send(200, { id });
        }
        const groupImageRead = url.pathname.match(/^\/_helper\/api\/native\/groups\/(\d+)\/key-guide\/images\/([0-9a-f]{32})$/);
        if (groupImageRead) {
          const item = uploads.get(groupImageRead[2]);
          return item ? send(200, { src: item.src }) : send(404, { detail: '图片不存在' });
        }
        const groupGuide = url.pathname.match(/^\/_helper\/api\/native\/groups\/(\d+)\/key-guide$/);
        if (groupGuide) {
          const id = Number(groupGuide[1]), status = writeFailure || 200;
          writeFailure = 0;
          if (request.method === 'PUT' && status === 200) guides.set(id, body);
          return send(request.method === 'PUT' ? status : 200, status !== 200 ? { detail: '模拟保存失败' } : served(guides.get(id)));
        }
        if (url.pathname.endsWith('/status')) { if (statusFailure) { statusFailure = false; return send(503, { detail: '模拟暂时不可用' }); } return send(200, url.searchParams.get('include_mail') === 'false' ? { timezone: 'America/New_York' } : { timezone: 'America/New_York', mail_configured: !mailProblem, mail_problem_text: mailProblem }); }
        if (url.pathname === '/_helper/api/accounts/schedule-summaries') {
          const ids = url.searchParams.getAll('account_id');
          const answer = () => {
            const status = summaryApi.fail, shape = summaryApi.shape, extra = summaryApi.extra; summaryApi.fail = 0; summaryApi.shape = null; summaryApi.extra = null;
            if (status) return send(status, { detail: '模拟摘要读取失败' });
            const items = ids.map(Number).map(id => {
              const plan = planSummary(id), fp = fingerprint.mark?.(id);
              if (id === 1 && shape) return shape;
              return fp ? { account_id: id, ...plan, fingerprint: fp } : plan;
            }).filter(Boolean);
            return send(200, { items: [...items, ...(extra ? [extra] : [])] });
          };
          if (summaryApi.hold) { summaryApi.parked.push(answer); return; }
          return answer();
        }
        const sharedRule ={ id: 10, name: '夜间共享规则', start: '23:00', end: '09:00', timezone: 'America/New_York', weekdays: [0, 1, 2, 3, 4, 5, 6], enabled: true, account_count: 1, in_window_now: true };
        let match = url.pathname.match(/\/accounts\/(\d+)\/schedule$/);
        if (match) {
          const id = Number(match[1]);
          const existing = schedules.get(id);
          if (request.method === 'PUT') {
            if (summaryApi.persistThenFail) {
              summaryApi.persistThenFail = false; schedules.set(id, body); observed.set(id, true);
              return send(502, { detail: '定时计划已保存，但即时调度状态未确认；请刷新检查执行结果' });
            }
            if (id === 2) return send(409, { detail: '其他计划正在管理' });
            if (summaryApi.refuseSave) { summaryApi.refuseSave = false; return send(409, { detail: '其他计划正在管理' }); }
            if (body?.mode === 'all_day' && body?.remove_from_schedule_id === 10) {
              schedules.delete(id); observed.set(id, true);
            } else {
              schedules.set(id, body); observed.set(id, true);
            }
          }
          const value = schedules.get(id) || existing;
          const inShared = value?.mode === 'rule' && value?.schedule_id === 10;
          return send(200, {
            account_id: id === 99 ? 100 : id,
            fingerprint: id === 1 ? fingerprint.summary : undefined,
            dispatch_block: id === 1 ? fingerprint.block : undefined,
            account_name: id === 33 ? '循环复用后的账号' : '示例账号 ' + id,
            schedulable: observed.get(id) ?? false,
            managed: !!value && (value.mode === 'window' || inShared),
            read_only: id === 2 || inShared,
            conflict: id === 2 ? '该账号已由其他定时计划管理' : (inShared ? '该账号已由时段规则「夜间共享规则」管理' : null),
            ...(inShared ? { shared_schedule: { id: 10, name: '夜间共享规则', start: '23:00', end: '09:00', timezone: 'America/New_York', weekdays: [0, 1, 2, 3, 4, 5, 6], other_account_count: 1 } } : {}),
            available_schedules: [sharedRule],
            ...(value?.name ? { name: value.name } : {}),
            mode: value?.mode || 'all_day',
            start: value?.start || '23:00',
            end: value?.end || '09:00',
            timezone: value?.timezone || 'America/New_York',
            weekdays: value?.weekdays || [0, 1, 2, 3, 4, 5, 6]
          });
        }
        if (url.pathname === '/_helper/api/users/mail-summaries') {
          const ids = url.searchParams.getAll('user_id');
          assert(ids.length >= 1 && ids.length <= 100 && ids.every(v => /^[1-9]\d*$/.test(v)), 'user_id params are valid positive integers');
          if (userMailFail) { const status = userMailFail; userMailFail = 0; return send(status, { detail: '模拟用户邮件摘要读取失败' }); }
          const refresh = url.searchParams.get('refresh');
          assert(refresh === null || (refresh === 'true' && ids.length === 1), 'refresh=true only ever asks for one user');
          summaryReads.push({ ids, refresh: refresh === 'true' });
          const items = [...new Set(ids)].map(id => userMailsMap.get(Number(id))).filter(Boolean); // request-time snapshot
          const answer = () => send(200, { items });
          if (userMailHold) { userMailParked.push(answer); return; }
          return answer();
        }
        match = url.pathname.match(/^\/_helper\/api\/users\/(\d+)\/balance-flag\/dismiss$/);
        if (match) {
          assert.equal(request.method, 'POST', 'dismissing a balance mark is a POST');
          assert.deepEqual(Object.keys(body), ['balance_flag_id'], 'the body names the episode and nothing else');
          if (dismissFail) { dismissFail = false; return send(500, { detail: '模拟余额清除失败' }); }
          const id = Number(match[1]), entry = userMailsMap.get(id);
          if (!entry || entry.balance_flag_id !== body.balance_flag_id) return send(409, { detail: '余额标记已变化' });
          if (entry.under) userMailsMap.set(id, entry.under); else userMailsMap.delete(id);
          return send(200, { ok: true });
        }
        match = url.pathname.match(/^\/_helper\/api\/users\/(\d+)\/mail-marks\/clear$/);
        if (match) {
          assert.equal(request.method, 'POST', 'clearing marks is a POST');
          assert.match(request.headers.authorization || '', /^Bearer /, 'clearing marks carries the administrator session');
          if (clearMarksFail) { clearMarksFail = false; return send(500, { detail: '模拟清除失败' }); }
          const id = Number(match[1]), before = userMailsMap.get(id);
          userMailsMap.delete(id);
          return send(200, { ok: true, cleared: Boolean(before), reminded: Boolean(before?.reminded), count: before?.count || 0 });
        }
        match = url.pathname.match(/\/users\/(\d+)(\/email)?$/);
        if (match) {
          const id = Number(match[1]);
          if (match[2]) {
            if (emailRateLimit) { emailRateLimit = false; return send(429, { detail: 'rate limit' }, { 'Retry-After': '60' }); }
            const prev = userMailsMap.get(id);
            const templated = body.template_id === 'builtin:maintenance' ? { tone: 'gray', tone_label: '已发模板邮件「服务维护通知」', tone_at: '2026-11-03T10:00:00Z', source: 'mail' } : {};
            userMailsMap.set(id, prev
              ? { ...prev, count: (prev.count || 0) + 1, ...templated }
              : { user_id: id, reminded: false, kind: 'manual_native', idle_reminder: null, reminder_test: null, at: '2026-11-03T10:00:00Z', count: 1, tone: null, tone_label: '', tone_at: '', source: '', has_mail: true, ...templated });
            return send(200, { ok: true });
          }
          return send(200, {
            id: id === 9 ? 999 : id,
            username: '<img src=x onerror=alert(1)>',
            email: `fresh${id}@example.invalid`,
            status: 'active',
            role: 'user',
            last_used_at: '2026-10-01T12:00:00Z',
            templates: [
              { id: 'template:5', name: '续费提醒模板', subject: '续费提醒 · {username}', body: '您好 {username}（{email}），上次活跃：{last_used_at}', builtin: false },
              { id: 'builtin:inactive', name: '长期未使用提醒', subject: '账户长期未使用提醒', body: '您好 {username}，您的账户近期未使用，请及时登录查看。', builtin: true },
              { id: 'builtin:maintenance', name: '服务维护通知', subject: '服务维护通知', body: '您好 {username}，服务将进行维护，请留意管理员后续通知。', builtin: true },
            ]
          });
        }
        return send(404, { detail: 'Unknown fixture API' });
      }
      // The site's plan list is independent of Helper's own batch summaries.
      if (/^\/api\/v1\/admin\/accounts\/\d+\/scheduled-test-plans$/.test(url.pathname)) {
        return send(200, { code: 0, data: [] });
      }
      // The site's own key detail is not a Helper route, so it never carries the helper header.
      const keyDetail = url.pathname.match(/^\/api\/v1\/keys\/(\d+)$/);
      if (keyDetail) {
        for await (const chunk of request) void chunk;
        const id = keyDetail[1];
        keysApi.reads.push({ id, authorization: request.headers.authorization || '' });
        assert.equal(request.headers['x-admin-ui-request'], undefined, 'the site endpoint never sees a Helper header');
        const answer = () => {
          const status = keysApi.fail, mutate = keysApi.mutate, shape = keysApi.shape;
          keysApi.fail = 0; keysApi.mutate = null;
          if (status) return send(status, { code: status, message: '模拟读取失败', data: null });
          if (shape !== undefined) return send(200, shape);
          const group = keyGroups.get(Number(id)) || 0;
          let data = { id: Number(id), user_id: keysApi.user, group_id: group, key: keysApi.keyOf(id), name: `密钥 ${id}`, status: 'active' };
          if (mutate) data = mutate(data) ?? data;
          return send(200, { code: 0, message: '', data });
        };
        if (keysApi.hold.has(id)) { if (!keysApi.parked.has(id)) keysApi.parked.set(id, []); keysApi.parked.get(id).push(answer); } else answer();
        return;
      }
      // The built-in example pictures are real files: an editor or reader asking for one gets the bundled bytes.
      const builtinPicture = url.pathname.match(/^\/_helper\/static\/guides\/([a-z][a-z0-9-]{0,30})\.webp$/);
      if (builtinPicture) {
        try {
          const file = await fs.readFile(path.join(root, 'helper/static/guides', `${builtinPicture[1]}.webp`));
          response.writeHead(200, { 'Content-Type': 'image/webp' }); response.end(file);
        } catch (_) { response.writeHead(404, { 'Content-Type': 'text/plain' }); response.end('no such picture'); }
        return;
      }
      const files ={ '/fixture.js': path.join(__dirname, 'fixture.js'), '/fixture.css': path.join(__dirname, 'fixture.css'), '/fixture-native.css': css };
      const file = files[url.pathname] || path.join(__dirname, 'index.html');
      const type = url.pathname === '/_helper/native.js' || url.pathname === '/native.css' ? ({ '/_helper/native.js': 'text/javascript', '/native.css': 'text/css' })[url.pathname] : file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html';
      let body = url.pathname === '/_helper/native.js' ? joined : url.pathname === '/native.css' ? joinedCss : await fs.readFile(file);
      if (type === 'text/html' && !enhancementEnabled) {
        body = Buffer.from(body.toString('utf8').replace('<link rel="stylesheet" href="/native.css">', '').replace('<script src="/_helper/native.js" data-sub2api-helper-native="script" defer></script>', ''));
      }
      response.writeHead(200, { 'Content-Type': type, 'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-src 'self'; object-src 'none'" }); response.end(body);
    } catch (error) { response.writeHead(500, { 'Content-Type': 'application/json' }); response.end(JSON.stringify({ detail: error.message })); }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    // Clipboard permission: a guide block is copied and read back in guide.cjs.
    const page = await browser.newPage({ viewport: { width: 1440, height: 1100 }, locale: 'zh-CN', permissions: ['clipboard-read', 'clipboard-write'] });
    await page.addInitScript(() => {
      window.fixtureOriginalFetch = window.fetch;
      window.fixtureOriginalXHROpen = XMLHttpRequest.prototype.open;
      window.fixtureOriginalXHRSend = XMLHttpRequest.prototype.send;
    });
    const errors = [], browserDialogs = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', item => { if (item.type() === 'error' && !/Failed to load resource/.test(item.text())) errors.push(item.text()); });
    page.on('dialog', item => { browserDialogs.push(item.message()); item.dismiss(); });
    const actions = kind => page.locator(`[data-helper-native-action="${kind}"]`);
    const dialog = page.locator('.helper-native-dialog');
    const close = async () => { await dialog.getByRole('button', { name: '关闭', exact: true }).first().click(); await dialog.waitFor({ state: 'detached' }); };
    await page.goto(origin + '/admin/accounts');
    await actions('accounts').first().waitFor();
    assert.equal(await page.evaluate(() => window.fetch === window.fixtureOriginalFetch && XMLHttpRequest.prototype.open === window.fixtureOriginalXHROpen && XMLHttpRequest.prototype.send === window.fixtureOriginalXHRSend), true, 'enhancement must not intercept business fetch/XHR');
    assert.equal(await actions('accounts').count(), 2);
    assert.equal(calls.filter(c => c.method === 'PUT').length, 0);
    await page.locator('tr[data-row-id="1"]').getByRole('button', { name: '编辑', exact: true }).click();
    assert.equal(await page.evaluate(() => fixture.nativeClicks), 1, 'existing native action unchanged');
    await page.locator('tr[data-row-id="1"] [data-helper-native-action]').click();
    await dialog.getByText('全天（未接管）', { exact: true }).waitFor();
    assert.equal(await dialog.locator('[name="mode"][value="all_day"]').isChecked(), true);
    // The dialog ends with its own actions only: no launcher for the management console.
    assert.equal(await dialog.locator('.helper-native-advanced, iframe').count(), 0, 'schedule dialog has no advanced-console launcher');
    assert.deepEqual(await dialog.locator('.modal-footer button').allTextContents(), ['取消', '保存设置']);
    assert(!(await dialog.textContent()).includes('高级功能'));
    await dialog.getByText(/原站调度开关：关闭/).waitFor();
    assert.equal(calls.filter(c => c.method === 'PUT').length, 0, 'default/opening performs no writes');
    assert.equal(calls.filter(c => c.path.endsWith('/session')).length, 0, 'opening a dialog never requests a console session');
    await page.screenshot({ path: path.join(directory, 'accounts-default-all-day.png'), fullPage: true });
    await dialog.getByRole('button', { name: '保存设置', exact: true }).click();
    await dialog.getByText('设置已保存。原生列表的调度状态将在下次刷新时同步。', { exact: true }).waitFor();
    assert.deepEqual(await dialog.locator('.modal-footer button').allTextContents(), ['关闭'], 'saved dialog offers nothing but close');
    assert.deepEqual(calls.find(c => c.method === 'PUT').body, { mode: 'all_day' }); await close();
    await page.locator('tr[data-row-id="1"] [data-helper-native-action]').click();
    await dialog.locator('[name="mode"][value="window"]').check();
    assert.equal(await dialog.locator('.modal-footer button[type="submit"]').count(), 1, 'primary submit button lives in .modal-footer');
    assert.equal(await dialog.locator('.modal-body button[type="submit"]').count(), 0, 'no duplicate submit button inside .modal-body');
    assert.equal(await dialog.locator('details.helper-native-more').evaluate(node => node.open), false, 'more settings collapsed by default');
    assert.equal(await dialog.locator('[data-helper-schedule-summary]').textContent(), '示例账号 1 每天 23:00 开启、次日 09:00 关闭（America/New_York）');
    assert.equal(await dialog.locator('[name="start"]').inputValue(), '23:00');
    assert.equal(await dialog.locator('[name="end"]').inputValue(), '09:00');
    await dialog.getByRole('button', { name: '保存设置', exact: true }).click(); await dialog.getByText(/设置已保存/).waitFor(); await close();
    assert.equal(schedules.get(1).mode, 'window'); assert.equal(schedules.get(1).weekdays.length, 7); assert.equal(schedules.get(1).timezone, 'America/New_York', 'new native schedule uses configured default timezone');
    schedules.set(1, { mode: 'window', name: '自定义夜间计划', start: '23:00', end: '09:00', timezone: 'Europe/London', weekdays: [1, 3, 5] });
    await page.locator('tr[data-row-id="1"] [data-helper-native-action]').click();
    await dialog.locator('[data-helper-schedule-summary]').waitFor();
    assert.equal(await dialog.locator('details.helper-native-more').evaluate(node => node.open), false, 'more settings stays collapsed when editing legacy schedule');
    assert.equal(await dialog.locator('[data-helper-schedule-summary]').textContent(), '示例账号 1 周二、周四、周六 23:00 开启、次日 09:00 关闭（Europe/London）');
    await dialog.locator('[name="end"]').fill('08:30');
    await dialog.getByRole('button', { name: '保存设置', exact: true }).click(); await dialog.getByText(/设置已保存/).waitFor(); await close();
    assert.deepEqual(schedules.get(1), { mode: 'window', name: '自定义夜间计划', start: '23:00', end: '08:30', timezone: 'Europe/London', weekdays: [1, 3, 5] }, 'collapsed fields preserve saved name, weekdays, and third timezone');
    await page.evaluate(() => { document.body.style.zoom = '2'; });
    const rowActionLayout = await page.locator('tr[data-row-id="1"]').evaluate(row => {
      const nativeBtn = row.querySelector('td:last-child button:not([data-helper-native-action])');
      const helperBtn = row.querySelector('td:last-child [data-helper-native-action]');
      const label = helperBtn.querySelector('span');
      const style = getComputedStyle(label);
      const nb = nativeBtn.getBoundingClientRect(), hb = helperBtn.getBoundingClientRect();
      return { overlap: nb.right > hb.left + 1 && nb.left < hb.right - 1 && nb.bottom > hb.top + 1 && nb.top < hb.bottom - 1, writingMode: style.writingMode, whiteSpace: style.whiteSpace };
    });
    assert.equal(rowActionLayout.overlap, false, 'injected button must not overlap native action button at 200% zoom');
    assert.equal(rowActionLayout.writingMode, 'horizontal-tb');
    assert.equal(rowActionLayout.whiteSpace, 'nowrap');
    await page.evaluate(() => { document.body.style.zoom = ''; });
    await page.locator('tr[data-row-id="2"] [data-helper-native-action]').click();
    await dialog.getByText('该账号已由其他定时计划管理', { exact: true }).waitFor();
    assert.equal(await dialog.getByRole('button', { name: '保存设置', exact: true }).isDisabled(), true); await close();
    const countBefore = calls.length;
    await page.evaluate(() => fixture.recycle(33));
    await page.locator('tr[data-row-id="33"] [data-helper-native-action]').click();
    await dialog.getByRole('heading', { name: '账号定时 · 循环复用后的账号' }).waitFor();
    // The reused row also asks for the summary of the ID it shows now; only the click reads the detail.
    assert.equal(calls.slice(countBefore).find(c => c.method === 'GET' && /\/accounts\/\d+\/schedule$/.test(c.path))?.path, '/_helper/api/accounts/33/schedule', 'reused row reads current ID at click');
    await dialog.locator('[name="mode"][value="rule"]').check();
    await dialog.locator('[data-helper-rule-preview]').waitFor();
    assert((await dialog.locator('[data-helper-rule-preview]').textContent()).includes('夜间共享规则'));
    await dialog.getByRole('button', { name: '保存设置', exact: true }).click();
    await dialog.getByText(/设置已保存/).waitFor();
    assert.deepEqual(schedules.get(33), { mode: 'rule', schedule_id: 10 }, 'applying existing rule sends mode=rule and schedule_id');
    await close();
    await page.locator('tr[data-row-id="33"] [data-helper-native-action]').click();
    await dialog.locator('[data-helper-shared-schedule="10"]').waitFor();
    assert.equal(await dialog.getByRole('button', { name: '保存设置', exact: true }).isDisabled(), true, 'shared-rule account disables direct overwrite');
    await dialog.getByRole('button', { name: '仅将此账号移出规则并改为全天', exact: true }).click();
    await dialog.getByText(/已将 循环复用后的账号 从「夜间共享规则」移出并设为全天运行/).waitFor();
    assert.equal(schedules.has(33), false, 'explicit remove_from_schedule_id detaches only this account');
    await close();
    await page.evaluate(() => { for (let n = 0; n < 30; n++) { const span = document.createElement('span'); document.body.append(span); span.remove(); } });
    await page.waitForTimeout(100); assert.equal(await actions('accounts').count(), 2, 'observer dedupes buttons');
    // The account list pays only for the timezone; mail readiness is the users page's cost.
    assert(calls.filter(c => c.path === '/_helper/api/status?include_mail=false').length > 0, 'accounts page reads the timezone-only status');
    assert.equal(calls.filter(c => c.path === '/_helper/api/status').length, 0, 'no page before users resolves mail readiness');
    const statuses = calls.filter(c => /^\/_helper\/api\/status/.test(c.path)).length;
    await page.waitForTimeout(150); assert.equal(calls.filter(c => /^\/_helper\/api\/status/.test(c.path)).length, statuses, 'no status polling');
    await page.evaluate(() => fixture.rows([99])); await actions('accounts').first().click();
    await dialog.getByText('账号身份或状态响应不完整，已停止操作。', { exact: true }).waitFor();
    assert.equal(await dialog.getByRole('button', { name: '保存设置' }).count(), 0); await close();
    await page.getByRole('button', { name: '原生用户', exact: true }).click(); await actions('users').first().waitFor();
    assert(calls.filter(c => c.path === '/_helper/api/status').length > 0, 'users page resolves mail readiness with the full status');
    await page.locator('tr[data-row-id="7"] [data-helper-native-action]').click();
    await dialog.getByText('fresh7@example.invalid', { exact: true }).waitFor();
    assert.equal(await dialog.locator('img').count(), 0, 'untrusted API labels are text');
    await dialog.locator('[name="template"]').selectOption('template:5');
    assert((await dialog.locator('[data-helper-email-preview]').textContent()).includes('fresh7@example.invalid'), 'custom template renders placeholders into live preview');
    assert.equal(await dialog.locator('img').count(), 0, 'template preview keeps untrusted username text-only');
    await dialog.locator('[name="template"]').selectOption('builtin:maintenance');
    const yellow7 = { ...userMailsMap.get(7) }; // This send only checks the request; the mock would re-tint the row gray.
    await dialog.getByRole('button', { name: '发送邮件', exact: true }).click(); await dialog.getByText('邮件已发送给用户 #7。', { exact: true }).waitFor();
    userMailsMap.set(7, yellow7);
    const sent = calls.filter(c => c.path.endsWith('/email')); assert.equal(sent.length, 1); assert.equal(sent[0].path, '/_helper/api/users/7/email'); assert.deepEqual(Object.keys(sent[0].body).sort(), ['body', 'subject', 'template_id']); assert.equal(sent[0].body.template_id, 'builtin:maintenance'); await close();
    emailRateLimit = true;
    await page.locator('tr[data-row-id="8"] [data-helper-native-action]').click(); await dialog.getByText('fresh8@example.invalid', { exact: true }).waitFor();
    await dialog.locator('[name="template"]').selectOption('builtin:inactive'); await dialog.getByRole('button', { name: '发送邮件', exact: true }).click();
    await dialog.getByText('操作过于频繁，请 60 秒后重试。', { exact: true }).waitFor(); assert.equal(calls.filter(c => c.path.endsWith('/email')).length, 2); await close();
    await page.evaluate(() => sessionStorage.setItem('helper_setup_session', 'keep-standalone-setup'));
    await page.locator('tr[data-row-id="7"] [data-helper-native-action]').click(); await dialog.getByText('fresh7@example.invalid', { exact: true }).waitFor();
    // The mail dialog ends with its own actions only: no launcher, iframe or session for the management console.
    assert.equal(await dialog.locator('.helper-native-advanced, iframe').count(), 0, 'mail dialog has no advanced-console launcher');
    assert.deepEqual(await dialog.locator('.modal-footer button').allTextContents(), ['取消', '发送邮件']);
    assert(!(await dialog.textContent()).includes('高级功能'));
    assert.equal(calls.filter(c => c.path.endsWith('/session')).length, 0, 'opening a dialog never requests a console session');
    assert.equal(calls.filter(c => c.path === '/_helper/api/session/revoke').length, 0, 'initial login and unchanged identity must not revoke sessions');
    const revokeFirst = page.waitForResponse(value => new URL(value.url()).pathname === '/_helper/api/session/revoke' && value.request().headers().authorization === 'Bearer fixture-admin-jwt');
    mailProblem = '尚未在 Helper 填写 SMTP 密码';
    await page.evaluate(() => fixture.identity('fixture-admin-two'));
    assert.equal((await revokeFirst).status(), 200);
    const revoked = calls.find(c => c.path === '/_helper/api/session/revoke');
    assert.equal(revoked.method, 'POST'); assert.equal(revoked.body, undefined); assert.equal(revoked.ui, '1');
    await dialog.waitFor({ state: 'detached' });
    assert.equal(await page.evaluate(() => sessionStorage.getItem('helper_setup_session')), 'keep-standalone-setup', 'native identity change never wipes standalone setup session');
    await actions('users').first().waitFor(); await actions('users').first().click(); await dialog.getByText('fresh7@example.invalid', { exact: true }).waitFor();
    await dialog.getByText(`邮件服务尚未就绪：请在 Helper 管理台「用户运营 → 邮件服务」确认 sub2api 的 SMTP 设置并填写 SMTP 密码。${mailProblem}`, { exact: true }).waitFor();
    assert.equal(await dialog.getByRole('button', { name: '发送邮件', exact: true }).isDisabled(), true);
    assert.equal(calls.at(-1).authorization, 'Bearer fixture-admin-two', 'per-request current native JWT'); await close();
    mailProblem = null;
    const revokeSecond = page.waitForResponse(value => new URL(value.url()).pathname === '/_helper/api/session/revoke' && value.request().headers().authorization === 'Bearer fixture-admin-two');
    await page.evaluate(() => fixture.identity('fixture-user-jwt'));
    assert.equal((await revokeSecond).status(), 200);
    await page.getByRole('button', { name: '重试连接助手' }).waitFor(); assert.equal(await actions('users').count(), 0, 'forged auth_user role cannot grant actions');
    assert.equal(await page.locator('[data-helper-native-unavailable]').count(), 1);
    await page.evaluate(() => fixture.identity('fixture-admin-jwt')); await actions('users').first().waitFor();
    await page.setViewportSize({ width: 390, height: 844 }); await page.waitForTimeout(100); assert.equal(await actions('users').count(), 2);
    await actions('users').first().click(); await dialog.getByText('fresh7@example.invalid', { exact: true }).waitFor();
    const mobileBox = await dialog.boundingBox(); assert(mobileBox.width <= 358 && mobileBox.height <= 760 && mobileBox.y >= 0);
    await page.screenshot({ path: path.join(directory, 'mobile-mail.png'), fullPage: true }); await close();
    await page.evaluate(() => fixture.mobileID(false));
    await page.getByText('在列设置中显示 ID 后，可使用邮件或定时按钮。', { exact: true }).waitFor();
    assert.equal(await actions('users').count(), 0, 'hidden mobile ID never guessed from name/order');
    assert.equal(await page.locator('[data-helper-native-mobile-hint]').count(), 1, 'one compact mobile hint');
    assert.deepEqual(await page.evaluate(probe), { usersPage: true, injected: true, started: true, desktopRowMarker: false, mobileFields: true, mobileIdField: false, mailButton: false, retry: false, mobileHint: true });
    await page.evaluate(() => fixture.mobileID(true)); await actions('users').first().waitFor();
    assert.equal(await page.locator('[data-helper-native-mobile-hint]').count(), 0, 'hint removed once real ID is visible');
    await page.evaluate(() => fixture.rows(['not-an-id']));
    await page.getByText('当前 ID 格式不兼容，助手未添加行操作。', { exact: true }).waitFor();
    assert.equal(await actions('users').count(), 0, 'malformed ID fails closed');
    await page.evaluate(() => history.pushState({}, '', '/profile')); await page.waitForTimeout(50);
    assert.equal(await page.locator('[data-helper-native-mobile-hint]').count(), 0, 'route exit removes mobile hint');
    await page.evaluate(() => fixture.route('users')); await actions('users').first().waitFor();
    await page.setViewportSize({ width: 1440, height: 1100 });
    statusFailure = true; await page.reload(); await page.getByRole('button', { name: '重试连接助手' }).waitFor();
    assert.deepEqual(await page.evaluate(probe), { usersPage: true, injected: true, started: true, desktopRowMarker: true, mobileFields: false, mobileIdField: false, mailButton: false, retry: true, mobileHint: false });
    await page.getByRole('button', { name: '重试连接助手' }).click(); await actions('users').first().waitFor();
    await page.getByRole('button', { name: '深色', exact: true }).click(); await actions('users').first().click(); await dialog.getByText('fresh7@example.invalid', { exact: true }).waitFor();
    await page.screenshot({ path: path.join(directory, 'desktop-mail-dark.png'), fullPage: true });
    await page.evaluate(() => history.pushState({}, '', '/login')); await dialog.waitFor({ state: 'detached' }); assert.equal(await page.evaluate(() => sessionStorage.getItem('helper_setup_session')), 'keep-standalone-setup', 'route exit never wipes standalone setup session');
    enhancementEnabled = false;
    await page.goto(origin + '/admin/accounts');
    await page.locator('tr[data-row-id="1"]').waitFor();
    assert.equal(await page.evaluate(() => window.__sub2apiHelperNative), undefined, 'disabling enhancement and refreshing removes injected script');
    assert.equal(await page.locator('[data-helper-native-action]').count(), 0, 'disabling enhancement removes injected action buttons');
    await page.locator('tr[data-row-id="1"]').getByRole('button', { name: '编辑', exact: true }).click();
    assert.equal(await page.evaluate(() => fixture.nativeClicks), 1, 'native table actions continue working after rollback');
    assert.equal(schedules.get(1).name, '自定义夜间计划', 'saved backend schedule remains active after UI rollback');
    const apiCallsBefore = calls.length + resourceReads.length;
    enhancementEnabled = true; // New documents can be injected; the existing SPA still cannot.
    await page.getByRole('button', { name: '原生用户', exact: true }).click();
    const plain = { usersPage: true, injected: false, started: false, desktopRowMarker: true, mobileFields: false, mobileIdField: false, mailButton: false, retry: false, mobileHint: false };
    assert.deepEqual(await page.evaluate(probe), plain, 'unmodified first document stays unmodified on SPA navigation');
    assert.equal(calls.length + resourceReads.length, apiCallsBefore, 'read-only check needs no Helper API');
    await page.route('**/_helper/native.js', route => route.abort());
    await page.reload(); assert.deepEqual(await page.evaluate(probe), { ...plain, injected: true }, 'script tag alone is not proof of execution');
    await page.unroute('**/_helper/native.js');
    await page.reload(); await actions('users').first().waitFor();
    assert.deepEqual(await page.evaluate(probe), { ...plain, injected: true, started: true, mailButton: true }, 'new injected document renders actions on direct navigation');
    // Match VersionBadge.vue's public shell, without changing the official client or its requests.
    const versionPage = await browser.newPage();
    await versionPage.goto(origin + '/admin/dashboard');
    await versionPage.evaluate(() => {
      document.body.insertAdjacentHTML('beforeend', '<aside class="sidebar"><div class="sidebar-header"><div class="sidebar-brand"><div class="relative"><button title="已是最新">v1.0</button><div><div class="p-4"><div class="mb-4 text-center"><span class="bg-green-100">✓</span><p class="text-xs">已是最新</p></div></div></div></div></div></div></aside>');
      window.checkVersion = query => new Promise(resolve => {
        const xhr = new XMLHttpRequest();
        xhr.open('GET', '/api/v1/admin/system/check-updates?' + query);
        xhr.onload = () => resolve(JSON.parse(xhr.responseText).code);
        xhr.send();
      });
    });
    assert.equal(await versionPage.evaluate(() => window.checkVersion('timezone=Asia%2FShanghai')), 1);
    await versionPage.locator('.sidebar-brand p').getByText(/未自动检查更新/).waitFor({ timeout: 5000 });
    assert.equal(await versionPage.locator('.sidebar-brand .bg-green-100').isVisible(), false);
    assert.equal(await versionPage.evaluate(() => window.checkVersion('force=true&timezone=Asia%2FShanghai')), 0);
    await versionPage.locator('.sidebar-brand p').getByText('已是最新').waitFor({ timeout: 5000 });
    assert.equal(await versionPage.locator('.sidebar-brand .bg-green-100').isVisible(), true);
    assert.deepEqual(await versionPage.evaluate(() => performance.getEntriesByType('resource').filter(e => e.name.includes('/polls.')).map(e => e.name)), []);
    await versionPage.close();
    const guideChecks = await require('./guide.cjs')({ page, origin, directory, calls, api: guideApi, keys: keysApi, uploads });
    // Account plan marks: the clock by the account name, the enabled 定时 action, and their reads.
    const planChecks = await require('./plans.cjs')({ page, directory, calls, api: summaryApi, schedules, dialog });
    // User mail highlights on /admin/users: yellow tint for confirmed idle/test reminders, plain row for manual-only mail.
    const frames = () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    const mailSummaryCalls = from => calls.slice(from).filter(c => c.path.startsWith('/_helper/api/users/mail-summaries'));
    const usersStart = calls.length;
    await page.evaluate(() => fixture.route('users'));
    await page.locator('tr[data-row-id="7"].helper-native-tone').waitFor();
    await frames();
    assert.deepEqual(mailSummaryCalls(usersStart).map(c => c.path), ['/_helper/api/users/mail-summaries?user_id=7&user_id=8'], 'users mail summaries batch visible user IDs');
    const row7 = page.locator('tr[data-row-id="7"]'), row8 = page.locator('tr[data-row-id="8"]');
    assert.equal(await row7.getAttribute('data-helper-tone'), 'yellow');
    assert.deepEqual(await row7.locator('td').evaluateAll(cells => [...new Set(cells.map(c => getComputedStyle(c).backgroundColor))]), ['rgb(255, 251, 235)'], 'light mode reminded user row is yellow');
    const row7Btn = row7.locator('[data-helper-native-action="users"]');
    assert.equal(await row7Btn.evaluate(node => node.classList.contains('helper-native-tone-btn')), true);
    assert.match(await row7Btn.getAttribute('title'), /^已发闲置提醒（30 天未活跃提醒） · \d{4}\/\d{2}\/\d{2} \d{2}:\d{2}$/);
    assert.match(await row7Btn.getAttribute('aria-label'), /^给此用户发送邮件 · 已发闲置提醒（30 天未活跃提醒）/, 'reminded row keeps the action name in the accessible label');
    assert.equal(await row8.evaluate(node => node.classList.contains('helper-native-tone') || node.hasAttribute('data-helper-tone')), false, 'manual-only user row is not highlighted yellow');
    const row8Btn = row8.locator('[data-helper-native-action="users"]');
    assert.equal(await row8Btn.evaluate(node => node.classList.contains('helper-native-tone-btn')), false);
    assert.match(await row8Btn.getAttribute('title'), /^最近发信 · \d{4}\/\d{2}\/\d{2} \d{2}:\d{2}$/);
    // Dark mode tint matches ui/adapters.css #2b2726 -> rgb(43, 39, 38).
    await page.evaluate(() => document.documentElement.classList.add('dark'));
    assert.deepEqual(await row7.locator('td').evaluateAll(cells => [...new Set(cells.map(c => getComputedStyle(c).backgroundColor))]), ['rgb(43, 39, 38)'], 'dark mode reminded user row matches console dark amber tint');
    await page.evaluate(() => document.documentElement.classList.remove('dark'));
    // Desktop /admin/users renders plain String(id) without #; corroborate when data-index === id.
    userMailsMap.set(1, { user_id: 1, reminded: true, kind: 'reminder_test', idle_reminder: null, reminder_test: { rule_id: 2, rule_name: '测试规则', at: '2026-11-02T10:00:00Z' }, at: '2026-11-02T10:00:00Z', count: 1, tone: 'yellow', tone_label: '已发测试提醒（测试规则）', tone_at: '2026-11-02T10:00:00Z', source: 'mail', has_mail: true });
    await page.evaluate(() => fixture.rows([8, 1]));
    await page.locator('tr[data-row-id="1"].helper-native-tone').waitFor();
    assert.match(await page.locator('tr[data-row-id="1"] [data-helper-native-action="users"]').getAttribute('title'), /^已发测试提醒（测试规则） · /);
    // Recycled row immediately clears stale yellow highlight.
    await page.evaluate(() => fixture.rows([7, 8]));
    await page.locator('tr[data-row-id="7"].helper-native-tone').waitFor();
    await page.evaluate(() => fixture.recycle(99));
    await frames(); await frames();
    assert.equal(await page.locator('tr[data-row-id="99"]').evaluate(node => node.classList.contains('helper-native-tone') || node.hasAttribute('data-helper-tone')), false, 'recycled row clears stale reminded class and attribute');
    assert.equal(await page.locator('tr[data-row-id="99"] [data-helper-native-action="users"]').evaluate(node => node.classList.contains('helper-native-tone-btn')), false);
    // Mobile card view highlights reminded user card cleanly.
    await page.evaluate(() => fixture.rows([7, 8]));
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('[data-helper-native-card="true"].helper-native-tone').waitFor();
    assert.equal(await page.locator('[data-helper-native-card="true"].helper-native-tone').count(), 1, 'only the reminded mobile card is highlighted');
    assert.equal(await page.locator('[data-helper-native-card="true"].helper-native-tone').evaluate(node => getComputedStyle(node).backgroundColor), 'rgb(255, 251, 235)');
    await page.setViewportSize({ width: 1440, height: 1100 });
    await page.locator('tr[data-row-id="7"].helper-native-tone').waitFor();
    // Sending manual email triggers recheck of /users/mail-summaries for that user.
    const beforeSendMail = calls.length;
    await row8Btn.click();
    await dialog.getByText('fresh8@example.invalid', { exact: true }).waitFor();
    await dialog.locator('[name="template"]').selectOption('builtin:maintenance');
    const recheckPromise = page.waitForResponse(res => new URL(res.url()).pathname === '/_helper/api/users/mail-summaries' && new URL(res.url()).search === '?user_id=8');
    await dialog.getByRole('button', { name: '发送邮件', exact: true }).click();
    await dialog.getByText('邮件已发送给用户 #8。', { exact: true }).waitFor();
    assert.equal((await recheckPromise).status(), 200, 'sending email rechecks user mail summary');
    assert(mailSummaryCalls(beforeSendMail).some(c => c.path === '/_helper/api/users/mail-summaries?user_id=8'));
    assert.equal(calls.slice(beforeSendMail).find(c => c.method === 'POST' && c.path === '/_helper/api/users/8/email').body.template_id, 'builtin:maintenance', 'a template mail names its template, never a colour');
    await close();
    // The template's colour (gray here) now tints the row, in both themes, and the 邮件 button follows it.
    await page.locator('tr[data-row-id="8"].helper-native-tone-gray').waitFor();
    assert.deepEqual(await row8.locator('td').evaluateAll(cells => [...new Set(cells.map(c => getComputedStyle(c).backgroundColor))]), ['rgb(243, 244, 246)'], 'template tone paints the row');
    assert.match(await row8Btn.getAttribute('title'), /^已发模板邮件「服务维护通知」 · \d{4}\/\d{2}\/\d{2} \d{2}:\d{2}$/);
    // A free-form mail (no template) adds to the count and leaves that tint as it was.
    await row8Btn.click();
    await dialog.getByText('fresh8@example.invalid', { exact: true }).waitFor();
    await dialog.locator('[name="subject"]').fill('自定义主题'); await dialog.locator('[name="body"]').fill('自定义正文');
    await dialog.getByRole('button', { name: '发送邮件', exact: true }).click();
    await dialog.getByText('邮件已发送给用户 #8。', { exact: true }).waitFor();
    assert.equal(Object.hasOwn(calls.filter(c => c.method === 'POST' && c.path === '/_helper/api/users/8/email').at(-1).body, 'template_id'), false, 'a custom mail sends no template id');
    await close();
    await page.locator('tr[data-row-id="8"].helper-native-tone-gray').waitFor();
    // 清除提醒标记 lives in the official row 更多 menu and returns a marked row to normal.
    const clearItem = page.locator('[data-helper-native-menu="clear-marks"]');
    await page.locator('tr[data-row-id="7"]').getByRole('button', { name: '更多', exact: true }).click();
    await clearItem.waitFor();
    assert.equal(await clearItem.count(), 1, 'one clear item per opened menu');
    assert.deepEqual(await page.locator('.action-menu-content .py-1 > *').evaluateAll(nodes => nodes.map(n => n.dataset.helperNativeMenu || n.textContent.trim() || 'divider')),
      ['API密钥', '分组', 'divider', '充值', '退款', '平台限额', '充值记录', 'clear-marks', 'divider', '删除'], 'the item sits with the other actions, above the divider and the red 删除');
    assert.equal(await clearItem.evaluate(node => node.className), 'flex w-full items-center gap-2 px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-dark-700', 'same classes as the official items');
    // A failed clear keeps the row yellow, says why and stays usable.
    clearMarksFail = true;
    await clearItem.click();
    await page.waitForFunction(() => /模拟清除失败/.test(document.querySelector('[data-helper-native-menu="clear-marks"]')?.title || ''));
    assert.equal(await clearItem.isDisabled(), false, 'a failed clear can be retried');
    assert.equal(await page.locator('tr[data-row-id="7"]').getAttribute('data-helper-tone'), 'yellow', 'a failed clear leaves the row yellow');
    const clearStart = calls.length;
    await clearItem.click();
    await page.waitForFunction(() => !document.querySelector('.action-menu-content'));
    await page.waitForFunction(() => !document.querySelector('tr[data-row-id="7"].helper-native-tone'));
    assert.deepEqual(calls.slice(clearStart).filter(c => c.path.includes('mail-marks')).map(c => [c.method, c.path]), [['POST', '/_helper/api/users/7/mail-marks/clear']]);
    assert.equal(await page.locator('tr[data-row-id="7"]').getAttribute('data-helper-tone'), null, 'the row is plain after clearing');
    assert.equal(await row7.locator('[data-helper-native-action="users"]').evaluate(node => node.classList.contains('helper-native-tone-btn')), false);
    // A user with nothing recorded gets the plain official menu; a menu not opened from a row gets nothing.
    await page.locator('tr[data-row-id="7"]').getByRole('button', { name: '更多', exact: true }).click();
    await page.locator('.action-menu-content').waitFor(); await frames();
    assert.equal(await clearItem.count(), 0, 'no marks, no clear item');
    await page.mouse.click(5, 5);
    userMailsMap.set(7, { user_id: 7, reminded: true, kind: 'idle_reminder', idle_reminder: { rule_id: 3, rule_name: '30 天未活跃提醒', at: '2026-11-01T10:00:00Z' }, reminder_test: null, at: '2026-11-01T10:00:00Z', count: 1, tone: 'yellow', tone_label: '已发闲置提醒（30 天未活跃提醒）', tone_at: '2026-11-01T10:00:00Z', source: 'mail', has_mail: true });
    // Compact UsersView with no ID column: a combined (wallet + subscription) summary still paints every cell.
    const totalLabel = '余额 $178.28 低于今日总消耗（含订阅） $253.47';
    userMailsMap.set(201, { user_id: 201, source: 'balance', tone: 'green', tone_label: totalLabel,
      balance_expires_at: new Date(Date.now() + 600000).toISOString(), balance_flag_id: 'mixed' });
    await page.evaluate(() => {
      fixture.rows([201]);
      const row = document.querySelector('tr[data-row-id="201"]'), header = row.closest('table').tHead.rows[0];
      const actions = row.lastElementChild;
      header.replaceChildren(); row.replaceChildren();
      for (const [name, text] of [['', ''], ['用户', '示例'], ['用户来源', 'VIP'], ['余额', '$178.28'],
        ['用量', '今日: $253.4660'], ['并发数', '0 / 10'], ['最后使用时间', '15:57:43'], ['操作', '']]) {
        const th = document.createElement('th'); th.textContent = name; header.append(th);
        if (name === '操作') row.append(actions);
        else row.insertCell().textContent = text;
      }
      row.cells[0].append(Object.assign(document.createElement('input'), { type: 'checkbox' }));
    });
    const mixed = page.locator('tr[data-row-id="201"][data-helper-tone="green"]');
    await mixed.waitFor();
    assert.equal(await mixed.locator('[data-helper-native-action="users"]').getAttribute('title'), totalLabel);
    for (const [dark, color] of [[false, 'rgb(240, 253, 244)'], [true, 'rgb(31, 42, 36)']]) {
      await page.evaluate(value => document.documentElement.classList.toggle('dark', value), dark);
      assert.deepEqual(await mixed.locator('td').evaluateAll(cells => cells.map(c => getComputedStyle(c).backgroundColor)), Array(8).fill(color));
    }
    await page.evaluate(() => document.documentElement.classList.remove('dark'));
    userMailsMap.delete(201);
    // The balance rule tints a row with no mail behind it: its own colour, a title without a time, and nothing to clear.
    userMailsMap.set(21, { user_id: 21, reminded: false, kind: '', idle_reminder: null, reminder_test: null, at: '', count: 0, tone: 'red', tone_label: '余额 $1 低于今日总消耗（含订阅） $3', tone_at: '', source: 'balance', has_mail: false, balance_expires_at: new Date(Date.now() + 600000).toISOString(), balance_flag_id: 'flag-21-a' });
    await page.evaluate(() => fixture.rows([21, 7]));
    await page.locator('tr[data-row-id="21"].helper-native-tone-red').waitFor();
    assert.deepEqual(await page.locator('tr[data-row-id="21"] td').evaluateAll(cells => [...new Set(cells.map(c => getComputedStyle(c).backgroundColor))]), ['rgb(254, 242, 242)'], 'balance tone paints the row');
    assert.equal(await page.locator('tr[data-row-id="21"] [data-helper-native-action="users"]').getAttribute('title'), '余额 $1 低于今日总消耗（含订阅） $3');
    await page.locator('tr[data-row-id="21"]').getByRole('button', { name: '更多', exact: true }).click();
    await page.locator('.action-menu-content').waitFor(); await frames();
    assert.equal(await clearItem.count(), 0, 'a row tinted only by the balance rule has no mail marks to clear');
    const balanceItem = page.locator('[data-helper-native-menu="clear-balance"]');
    assert.equal(await balanceItem.count(), 1, 'a balance-only row has its own clear entry');
    assert.equal((await balanceItem.textContent()).trim(), '清除余额标记');
    // A refused clear keeps the row red and usable; the failure also reads the row freshly (it may be stale).
    dismissFail = true;
    let reads = summaryReads.length;
    await balanceItem.click();
    await page.waitForFunction(() => /模拟余额清除失败/.test(document.querySelector('[data-helper-native-menu="clear-balance"]')?.title || ''));
    await frames(); await frames();
    assert.equal(await page.locator('tr[data-row-id="21"]').getAttribute('data-helper-tone'), 'red', 'a failed balance clear leaves the row red');
    assert.deepEqual(summaryReads.slice(reads).map(r => [r.ids.join(','), r.refresh]), [['21', true]], 'a failed clear reads that one row freshly');
    // The episode moved on in the meantime: the old target is refused (409) and the row is read again, not cleared.
    userMailsMap.get(21).balance_flag_id = 'flag-21-b';
    reads = summaryReads.length;
    await balanceItem.click();
    await page.waitForFunction(() => document.querySelector('[data-helper-native-menu="clear-balance"]')?.dataset.helperFlag !== 'flag-21-a');
    assert.equal(await page.locator('tr[data-row-id="21"]').getAttribute('data-helper-tone'), 'red', 'a stale target clears nothing');
    // The menu item follows the new episode; a successful clear drops the row's colour without a reload.
    await frames();
    const clearBalanceStart = calls.length;
    await balanceItem.waitFor();
    assert.equal(await balanceItem.getAttribute('data-helper-flag'), 'flag-21-b');
    await balanceItem.click();
    await page.waitForFunction(() => !document.querySelector('tr[data-row-id="21"].helper-native-tone'));
    assert.deepEqual(calls.slice(clearBalanceStart).filter(c => c.path.includes('balance-flag')).map(c => [c.method, c.path, c.body]), [['POST', '/_helper/api/users/21/balance-flag/dismiss', { balance_flag_id: 'flag-21-b' }]]);
    assert.equal(calls.slice(clearBalanceStart).filter(c => c.path.includes('mail-marks')).length, 0, 'the mail clear is a different action');
    await page.mouse.click(5, 5);
    userMailsMap.delete(21);
    // A row with both marks lists the two clears as two entries; clearing the balance one leaves the mail colour.
    userMailsMap.set(22, { user_id: 22, reminded: false, kind: 'manual_native', idle_reminder: null, reminder_test: null, at: '2026-11-02T09:30:00Z', count: 1, tone: 'red', tone_label: '余额 $1 低于今日总消耗（含订阅） $3', tone_at: '', source: 'balance', has_mail: true, balance_expires_at: new Date(Date.now() + 600000).toISOString(), balance_flag_id: 'flag-22',
      under: { user_id: 22, reminded: true, kind: 'idle_reminder', idle_reminder: null, reminder_test: null, at: '2026-11-02T09:30:00Z', count: 1, tone: 'yellow', tone_label: '已发闲置提醒（30 天未活跃提醒）', tone_at: '2026-11-02T09:30:00Z', source: 'mail', has_mail: true } });
    await page.evaluate(() => fixture.rows([22, 7]));
    await page.locator('tr[data-row-id="22"].helper-native-tone-red').waitFor();
    await page.locator('tr[data-row-id="22"]').getByRole('button', { name: '更多', exact: true }).click();
    await page.locator('[data-helper-native-menu="clear-balance"]').waitFor();
    assert.deepEqual(await page.locator('.action-menu-content .py-1 > [data-helper-native-menu]').evaluateAll(nodes => nodes.map(n => [n.dataset.helperNativeMenu, n.textContent.trim()])), [['clear-marks', '清除提醒标记'], ['clear-balance', '清除余额标记']]);
    await page.locator('[data-helper-native-menu="clear-balance"]').click();
    await page.locator('tr[data-row-id="22"].helper-native-tone-yellow').waitFor();
    userMailsMap.delete(22);
    // The entries make the menu taller than upstream's fixed positioning estimate: opened near the
    // viewport bottom the menu is slid back into view, so both clears and 删除 stay reachable.
    const low = await browser.newPage({ viewport: { width: 1280, height: 420 }, locale: 'zh-CN' });
    low.on('pageerror', error => errors.push(error.message));
    userMailsMap.set(22, { user_id: 22, reminded: false, kind: 'manual_native', idle_reminder: null, reminder_test: null, at: '2026-11-02T09:30:00Z', count: 1, tone: 'red', tone_label: '余额 $1 低于今日总消耗（含订阅） $3', tone_at: '', source: 'balance', has_mail: true, balance_expires_at: new Date(Date.now() + 600000).toISOString(), balance_flag_id: 'flag-22',
      under: { user_id: 22, reminded: true, kind: 'idle_reminder', idle_reminder: null, reminder_test: null, at: '2026-11-02T09:30:00Z', count: 1, tone: 'yellow', tone_label: '已发闲置提醒（30 天未活跃提醒）', tone_at: '2026-11-02T09:30:00Z', source: 'mail', has_mail: true } });
    await low.goto(origin + '/admin/users');
    await low.locator('tr[data-row-id="7"]').waitFor();
    await low.evaluate(() => fixture.rows([7, 8, 23, 22]));
    await low.locator('tr[data-row-id="22"].helper-native-tone-red').waitFor();
    await low.evaluate(() => { const row = document.querySelector('tr[data-row-id="22"]'); window.scrollTo(0, window.scrollY + row.getBoundingClientRect().bottom - window.innerHeight + 20); });
    const triggerY = await low.locator('tr[data-row-id="22"]').getByRole('button', { name: '更多', exact: true }).evaluate(node => node.getBoundingClientRect().top);
    assert.ok(triggerY > 300 && triggerY < 420, `the trigger sits near the bottom of the short viewport, at ${triggerY}`);
    await low.locator('tr[data-row-id="22"]').getByRole('button', { name: '更多', exact: true }).click();
    await low.locator('[data-helper-native-menu="clear-balance"]').waitFor();
    await frames();
    const fit = await low.evaluate(() => {
      const menu = document.querySelector('.action-menu-content').getBoundingClientRect();
      const entries = [...document.querySelectorAll('[data-helper-native-menu]')].map(node => node.getBoundingClientRect());
      const last = [...document.querySelectorAll('.action-menu-content .py-1 > button')].at(-1).getBoundingClientRect();
      return { menuBottom: menu.bottom, entriesInside: entries.every(box => box.top >= menu.top - 1 && box.bottom <= menu.bottom + 1), lastVisible: last.bottom <= window.innerHeight, height: window.innerHeight };
    });
    assert.ok(fit.menuBottom <= fit.height + 1, `the menu is no longer clipped by the viewport (bottom ${fit.menuBottom} of ${fit.height})`);
    assert.equal(fit.entriesInside, true, 'both clear entries are inside the visible menu');
    assert.equal(fit.lastVisible, true, 'the red 删除 entry is visible too');
    await low.locator('[data-helper-native-menu="clear-balance"]').click();
    await low.locator('tr[data-row-id="22"].helper-native-tone-yellow').waitFor();
    await low.close();
    userMailsMap.delete(22);
    // The official balance form: after it is sent and closed, that one row is read again, freshly, and a lifted colour goes.
    userMailsMap.set(21, { user_id: 21, reminded: false, kind: '', idle_reminder: null, reminder_test: null, at: '', count: 0, tone: 'red', tone_label: '余额 $1 低于今日总消耗（含订阅） $3', tone_at: '', source: 'balance', has_mail: false, balance_expires_at: new Date(Date.now() + 600000).toISOString(), balance_flag_id: 'flag-21-c' });
    await page.evaluate(() => fixture.rows([21, 7]));
    await page.locator('tr[data-row-id="21"].helper-native-tone-red').waitFor();
    await page.locator('tr[data-row-id="21"]').getByRole('button', { name: '更多', exact: true }).click();
    await page.getByRole('button', { name: '充值', exact: true }).click();
    await page.locator('#balance-form').waitFor();
    userMailsMap.delete(21); // what the server concludes once the top-up has landed
    reads = summaryReads.length;
    const balanceCalls = calls.length;
    await page.locator('#balance-form button[type="submit"]').click();
    await page.locator('#balance-form').waitFor({ state: 'detached' });
    await page.waitForFunction(() => !document.querySelector('tr[data-row-id="21"].helper-native-tone'));
    assert.deepEqual(await page.evaluate(() => fixture.balanceSubmits), [21]);
    assert.deepEqual(summaryReads.slice(reads).map(r => [r.ids.join(','), r.refresh]), [['21', true]], 'one fresh read for the top-up target, no per-row reads');
    assert.equal(calls.slice(balanceCalls).filter(c => c.path.includes('mail-summaries')).length, 1);
    // A top-up that lifts the balance mark over a past mail brings that mail's colour back, not a plain row.
    userMailsMap.set(21, { user_id: 21, reminded: false, kind: '', idle_reminder: null, reminder_test: null, at: '', count: 0, tone: 'red', tone_label: '余额 $1 低于今日总消耗（含订阅） $3', tone_at: '', source: 'balance', has_mail: true, balance_expires_at: new Date(Date.now() + 600000).toISOString(), balance_flag_id: 'flag-21-m',
      under: { user_id: 21, reminded: true, kind: 'idle_reminder', idle_reminder: null, reminder_test: null, at: '2026-11-02T09:30:00Z', count: 1, tone: 'yellow', tone_label: '已发闲置提醒（30 天未活跃提醒）', tone_at: '2026-11-02T09:30:00Z', source: 'mail', has_mail: true } });
    await page.evaluate(() => fixture.rows([7, 8])); await frames(); await page.evaluate(() => fixture.rows([21, 7]));
    await page.locator('tr[data-row-id="21"].helper-native-tone-red').waitFor();
    await page.locator('tr[data-row-id="21"]').getByRole('button', { name: '更多', exact: true }).click();
    await page.getByRole('button', { name: '充值', exact: true }).click();
    await page.locator('#balance-form').waitFor();
    userMailsMap.set(21, userMailsMap.get(21).under); // the top-up landed: the balance source is gone, the mail remains
    await page.locator('#balance-form button[type="submit"]').click();
    await page.locator('tr[data-row-id="21"].helper-native-tone-yellow').waitFor();
    assert.equal(await page.locator('tr[data-row-id="21"]').getAttribute('data-helper-tone'), 'yellow', 'recharging past the mark restores the mail colour underneath');
    await page.evaluate(() => fixture.rows([7, 8])); await frames(); await page.evaluate(() => fixture.rows([21, 7]));
    // Leaving the visible set evicts the summary. Re-entry needs a new fetch plus a paint, not just two frames.
    await page.locator('tr[data-row-id="21"].helper-native-tone-yellow').waitFor();
    assert.equal(await page.locator('tr[data-row-id="21"]').getAttribute('data-helper-tone'), 'yellow', 'a re-render keeps the restored mail colour');
    userMailsMap.delete(21);
    await page.evaluate(() => fixture.rows([7, 8]));
    // A top-up that is refused leaves the form open: nothing is read, nothing changes.
    userMailsMap.set(21, { user_id: 21, reminded: false, kind: '', idle_reminder: null, reminder_test: null, at: '', count: 0, tone: 'red', tone_label: '余额 $1 低于今日总消耗（含订阅） $3', tone_at: '', source: 'balance', has_mail: false, balance_expires_at: new Date(Date.now() + 600000).toISOString(), balance_flag_id: 'flag-21-d' });
    await page.evaluate(() => fixture.rows([7, 8])); await frames(); await page.evaluate(() => fixture.rows([21, 7]));
    await page.locator('tr[data-row-id="21"].helper-native-tone-red').waitFor();
    await page.evaluate(() => { fixture.balanceStay = true; });
    await page.locator('tr[data-row-id="21"]').getByRole('button', { name: '更多', exact: true }).click();
    await page.getByRole('button', { name: '充值', exact: true }).click();
    reads = summaryReads.length;
    await page.locator('#balance-form button[type="submit"]').click();
    await frames(); await frames();
    assert.equal(summaryReads.length, reads, 'a form that stays open reads nothing');
    await page.evaluate(() => { fixture.balanceStay = false; document.querySelector('.fixture-balance').remove(); });
    await page.evaluate(() => fixture.rows([7, 8]));
    userMailsMap.delete(21);
    await page.evaluate(() => fixture.rows([7, 8]));
    // Restore the fixture record for the identity scenario below, which reloads every summary.
    // Identity change clears stale reminded highlight immediately when the new identity has none.
    const saved7 = userMailsMap.get(7), saved8 = userMailsMap.get(8);
    userMailsMap.delete(7); userMailsMap.delete(8);
    await page.evaluate(() => fixture.identity('fixture-admin-two'));
    await frames(); await frames();
    assert.equal(await page.locator('.helper-native-tone, [data-helper-tone]').count(), 0, 'identity switch clears stale reminded highlights');
    userMailsMap.set(7, saved7); userMailsMap.set(8, saved8);
    await page.evaluate(() => fixture.identity('fixture-admin-jwt'));
    await page.locator('tr[data-row-id="7"].helper-native-tone').waitFor();
    // Navigating away from /admin/users clears all reminded classes/attributes.
    await page.evaluate(() => fixture.route('accounts'));
    await frames();
    assert.equal(await page.locator('.helper-native-tone, [data-helper-tone]').count(), 0, 'leaving /admin/users clears reminded highlights');
    userMailsMap.delete(1);
    // Timers and focus on a page with its own clock: the list is read about once a minute while shown, and a balance colour ends at its expiry.
    const timed = await browser.newPage({ viewport: { width: 1440, height: 1100 }, locale: 'zh-CN' });
    timed.on('pageerror', error => errors.push(error.message));
    await timed.clock.install();
    const quiet = () => timed.waitForTimeout(250);
    const batchReads = from => summaryReads.slice(from).map(r => `${r.ids.join(',')}${r.refresh ? '!' : ''}`);
    const soon = async ms => new Date((await timed.evaluate(() => Date.now())) + ms).toISOString(); // the page's own, moving clock
    userMailsMap.set(21, { user_id: 21, reminded: false, kind: '', idle_reminder: null, reminder_test: null, at: '', count: 0, tone: 'red', tone_label: '余额 $1 低于今日总消耗（含订阅） $3', tone_at: '', source: 'balance', has_mail: false, balance_expires_at: new Date(Date.now() + 1800000).toISOString(), balance_flag_id: 'flag-t' });
    let from = summaryReads.length;
    await timed.goto(origin + '/admin/users');
    await timed.locator('tr[data-row-id="7"].helper-native-tone').waitFor(); await quiet();
    assert.deepEqual(batchReads(from), ['7,8'], 'first read is one batch');
    await timed.evaluate(() => fixture.rows([21, 7, 8]));
    await timed.locator('tr[data-row-id="21"].helper-native-tone-red').waitFor(); await quiet();
    from = summaryReads.length;
    userMailsMap.delete(7); // changed by someone else: only the minute timer can notice
    await timed.clock.runFor(61000); await quiet();
    assert.deepEqual(batchReads(from), ['21,7,8'], 'one minute later: one batch for the whole list, no per-row reads');
    await timed.waitForFunction(() => !document.querySelector('tr[data-row-id="7"].helper-native-tone'));
    assert.equal(await timed.locator('tr[data-row-id="21"]').getAttribute('data-helper-tone'), 'red', 'a refresh does not blink the other rows');
    // A failed refresh changes nothing on screen.
    from = summaryReads.length; userMailFail = 503;
    await timed.clock.runFor(60000); await quiet();
    assert.equal(summaryReads.length, from, 'the failing read never reached the mock list ' + JSON.stringify(summaryReads.slice(from)));
    assert.equal(await timed.locator('tr[data-row-id="21"]').getAttribute('data-helper-tone'), 'red', 'a failed refresh keeps the old colour until its expiry');
    // Hidden: the timer stops. Shown again: one read.
    const away = hidden => timed.evaluate(value => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => value }); document.dispatchEvent(new Event('visibilitychange')); }, hidden);
    await away(true); from = summaryReads.length;
    await timed.clock.runFor(180000); await quiet();
    assert.equal(summaryReads.length, from, 'nothing is read while the page is hidden');
    await away(false); await quiet();
    assert.deepEqual(batchReads(from).length, 1, 'coming back reads the list once');
    from = summaryReads.length;
    await timed.evaluate(() => { window.dispatchEvent(new Event('blur')); window.dispatchEvent(new Event('focus')); }); await quiet();
    assert.equal(summaryReads.length - from, 1, 'focus after a blur reads the list once');
    from = summaryReads.length;
    await timed.evaluate(() => window.dispatchEvent(new Event('focus'))); await quiet();
    assert.equal(summaryReads.length, from, 'a focus with no blur reads nothing');
    // The colour ends at its own expiry, before the next minute, and the row is then read again (a failure leaves it plain).
    await quiet();
    userMailsMap.set(21, { ...userMailsMap.get(21), balance_expires_at: await soon(20000) });
    await timed.evaluate(() => fixture.rows([7, 8])); await quiet(); await timed.evaluate(() => fixture.rows([21, 7, 8]));
    await timed.locator('tr[data-row-id="21"].helper-native-tone-red').waitFor(); await quiet();
    from = summaryReads.length; userMailFail = 0;
    await timed.clock.runFor(21000); await quiet();
    await timed.waitForFunction(() => !document.querySelector('tr[data-row-id="21"].helper-native-tone'));
    assert.deepEqual(batchReads(from), ['21'], 'the expired colour goes at once; the row alone is read again');
    // Leaving the list stops everything.
    await timed.evaluate(() => fixture.route('accounts')); await quiet();
    from = summaryReads.length;
    await timed.clock.runFor(180000); await quiet();
    assert.equal(summaryReads.length, from, 'leaving the list stops the timer');
    await timed.close();
    userMailsMap.delete(21);
    // A self-service top-up the administrator never sees: no form submit marks the row, so only the
    // periodic refreshes correct it. While one batch read is still in flight, coming back to the
    // foreground must still mark the list for a newer read — a dropped refresh leaves the stale
    // balance colour on the row until the next minute — and the stale answer that does land must
    // not put the colour back, even across a re-render. (A read is abandoned after fifteen seconds,
    // so the race is driven with real-time visibility events, not the minute timer.)
    {
      const race = await browser.newPage({ viewport: { width: 1440, height: 1100 }, locale: 'zh-CN' });
      race.on('pageerror', error => errors.push(error.message));
      const calm = () => race.waitForTimeout(250);
      const away = hidden => race.evaluate(value => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => value }); document.dispatchEvent(new Event('visibilitychange')); }, hidden);
      userMailsMap.set(21, { user_id: 21, reminded: false, kind: '', idle_reminder: null, reminder_test: null, at: '', count: 0, tone: 'red', tone_label: '余额 $1 低于今日总消耗（含订阅） $3', tone_at: '', source: 'balance', has_mail: false, balance_expires_at: new Date(Date.now() + 1800000).toISOString(), balance_flag_id: 'flag-race' });
      await race.goto(origin + '/admin/users');
      await race.locator('tr[data-row-id="7"]').waitFor();
      await race.evaluate(() => fixture.rows([21, 7, 8]));
      await race.locator('tr[data-row-id="21"].helper-native-tone-red').waitFor(); await calm();
      userMailHold = true; // the network is slow: the refresh about to start will not answer in time
      const raceBefore = summaryReads.length;
      await away(true); await away(false); await calm();
      assert.equal(summaryReads.length, raceBefore + 1, 'returning to the foreground started one batch read');
      userMailsMap.delete(21); // the member tops herself up while that read is still out
      await away(true); await away(false); await calm(); // foreground again: the refresh must survive the read in flight
      userMailHold = false;
      userMailRelease(); // the first answer lands now, still carrying the pre-top-up red
      await race.waitForFunction(() => !document.querySelector('tr[data-row-id="21"].helper-native-tone'), null, { timeout: 10000 });
      assert.equal(await race.locator('tr[data-row-id="21"]').getAttribute('data-helper-tone'), null, 'a self-service top-up lifts the colour promptly, not one refresh late');
      assert.ok(summaryReads.length >= raceBefore + 2, 'the surviving refresh reads the list again after the stale answer');
      await race.evaluate(() => fixture.rows([21, 7, 8])); await calm();
      assert.equal(await race.locator('tr[data-row-id="21"]').getAttribute('data-helper-tone'), null, 'a re-render does not paint the stale colour back');
      await race.close();
    }
    // The official balance form that is still open after thirty seconds (a very slow save): the row is
    // read once at the deadline instead of the watch being dropped, the way the fallback promises.
    {
      const slow = await browser.newPage({ viewport: { width: 1440, height: 1100 }, locale: 'zh-CN' });
      slow.on('pageerror', error => errors.push(error.message));
      await slow.clock.install();
      const slowCalm = () => slow.waitForTimeout(250);
      const slowSoon = async ms => new Date((await slow.evaluate(() => Date.now())) + ms).toISOString();
      userMailsMap.set(21, { user_id: 21, reminded: false, kind: '', idle_reminder: null, reminder_test: null, at: '', count: 0, tone: 'red', tone_label: '余额 $1 低于今日总消耗（含订阅） $3', tone_at: '', source: 'balance', has_mail: false, balance_expires_at: await slowSoon(1800000), balance_flag_id: 'flag-slow' });
      await slow.goto(origin + '/admin/users');
      await slow.evaluate(() => fixture.rows([21, 7, 8]));
      await slow.locator('tr[data-row-id="21"].helper-native-tone-red').waitFor(); await slowCalm();
      await slow.evaluate(() => { fixture.balanceStay = true; });
      await slow.locator('tr[data-row-id="21"]').getByRole('button', { name: '更多', exact: true }).click();
      await slow.getByRole('button', { name: '充值', exact: true }).click();
      await slow.locator('#balance-form').waitFor();
      await slow.locator('#balance-form button[type="submit"]').click();
      await slowCalm();
      const slowReads = summaryReads.length;
      await slow.clock.runFor(31000);
      userMailsMap.delete(21); // the top-up commits while the dialog is still open
      await slow.evaluate(() => fixture.rows([21, 7, 8])); // a mutation runs the scan that flushes the watch
      await slowCalm();
      assert.deepEqual(summaryReads.slice(slowReads).map(r => [r.ids.join(','), r.refresh]), [['21', true]], 'thirty seconds in, the watched row is read once, freshly');
      await slow.waitForFunction(() => !document.querySelector('tr[data-row-id="21"].helper-native-tone'), null, { timeout: 10000 });
      await slow.evaluate(() => { fixture.balanceStay = false; document.querySelector('.fixture-balance')?.remove(); });
      await slow.close();
      userMailsMap.delete(21);
    }
    const fingerprintChecks = await require('./fingerprint.cjs')({ page, origin, calls, resourceReads, fingerprint, dialog, close, schedules, directory });
    await require('./heartbeat.cjs')({ browser, origin, directory });
    assert(resourceReads.length > 0);
    for (const read of resourceReads) {
      assert.deepEqual([read.method, read.ui, read.bytes], ['GET', '1', 0]);
      assert(['Bearer fixture-admin-jwt', 'Bearer fixture-admin-two', 'Bearer fixture-user-jwt'].includes(read.authorization));
      assert(!read.headers.includes('synthetic-not-a-real-key'));
    }
    assert.deepEqual(browserDialogs, [], 'native flows use explicit modal buttons, no browser confirm');
    assert.equal(await page.evaluate(() => window.fetch === window.fixtureOriginalFetch && XMLHttpRequest.prototype.open === window.fixtureOriginalXHROpen && XMLHttpRequest.prototype.send === window.fixtureOriginalXHRSend), true, 'navigation/logout must keep native fetch/XHR unchanged');
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ passed: true, screenshots: directory, apiCalls: calls.length + resourceReads.length, checks: ['unmanaged read makes zero writes', 'explicit all-day/window saves', 'foreign plan read-only', 'virtual row current-ID lookup', 'observer dedupe/no polling', 'SPA route changes', 'fresh selected user only', 'untrusted labels text-only', '429 no retry', 'dialogs have no console launcher or extra session', 'identity change closes dialog and revokes session', 'explicit best-effort session revoke', 'no business fetch/XHR interception', 'regular user denied', 'mobile visible ID only', 'transient failure explicit retry', 'dark/mobile modal bounds', 'no browser confirm', ...guideChecks, ...planChecks, ...fingerprintChecks, 'native /admin/users yellow highlight (light/dark/mobile/recycle/identity/recheck)', 'balance mark: refresh after the official form, minute timer, hidden/focus lifecycle, expiry, separate clears, stale and failed actions', 'balance mark: recharge restores the mail colour underneath, foreground refresh survives a read in flight, stale answers never repaint, slow form still read at the deadline'] }, null, 2));
  } finally { await browser.close(); await new Promise(resolve => server.close(resolve)); }
})().catch(error => { console.error(error); process.exitCode = 1; });
