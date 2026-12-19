/* Standalone offline browser regression for helper/static/polls.js.
 *
 * The fixture is a plain-DOM stand-in for the upstream v0.2.29 pieces the component
 * touches: the admin announcement form (#announcement-form), the announcement popup
 * (z-[120], data-testid dismiss, X icon in preview and check icon when real), the bell
 * detail modal (z-[110]) and an unrelated markdown body (payment help). A miniature
 * markdown renderer mimics how marked+DOMPurify turn the announcement source into
 * paragraphs, links and <br> line breaks.
 *
 * The scan loop copies what native.js does: on mutations it calls
 * window.helperPolls.native({request, token}) with a request helper that mirrors the
 * native one (Bearer JWT, X-Admin-UI-Request, JSON, timeouts). The mock server answers
 * the poll contract exactly; no real service or credentials are involved.
 *
 * Run from the repository root:
 *   HELPER_PLAYWRIGHT_PATH=... HELPER_CHROMIUM_PATH=/usr/bin/chromium node tests/native_ui/polls.cjs
 */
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

const FIXTURE_HTML = `<!doctype html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,">
<link rel="stylesheet" href="/upstream.css">
<link rel="stylesheet" href="/polls.css">
<script src="/fixture-polls.js" defer></script>
<script src="/polls.js" defer></script>
<title>Polls fixture</title></head>
<body><div id="app"></div></body></html>`;

/* The page-side stand-in. Element order, class lists and test ids follow
 * AnnouncementsView.vue, AnnouncementPopup.vue and AnnouncementBell.vue of v0.2.29. */
const FIXTURE_JS = String.raw`'use strict';
(() => {
  const app = document.getElementById('app');
  const node = (name, attrs, ...children) => {
    const n = document.createElement(name);
    for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
    for (const child of children) if (child !== undefined && child !== null) n.append(child instanceof Node ? child : document.createTextNode(String(child)));
    return n;
  };
  // A miniature of marked(breaks:true, gfm:true) + DOMPurify for the inputs this test uses:
  // blank lines split paragraphs, single newlines become <br>, [text](href) becomes a link.
  function markdown(source) {
    const escape = value => value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    const inline = value => escape(value).replace(/\[([^\]]*)\]\(([^)\s]+)\)/g, (all, text, href) => '<a href="' + href + '">' + text + '</a>');
    return source.split(/\n{2,}/).map(part => '<p>' + inline(part).replace(/\n/g, '<br>') + '</p>').join('\n');
  }
  const PREVIEW_X = 'M6 18L18 6M6 6l12 12';
  const REAL_CHECK = 'M5 13l4 4L19 7';
  function svg(d) {
    const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    for (const [k, v] of Object.entries({ viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '2', class: 'h-4 w-4' })) s.setAttribute(k, v);
    const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    p.setAttribute('d', d); p.setAttribute('stroke-linecap', 'round'); p.setAttribute('stroke-linejoin', 'round');
    s.append(p); return s;
  }
  const state = { inputCount: 0, scanCount: 0, textareaValue: '' };

  /* The native request helper, copied from native.js: same headers, JSON and error shape. */
  function token() { try { return localStorage.getItem('auth_token') || ''; } catch (_) { return ''; } }
  async function request(path, method = 'GET', body, signal) {
    const jwt = token();
    if (!jwt) throw new Error('请先登录 sub2api。');
    const controller = new AbortController(), timer = setTimeout(() => controller.abort(), 15000);
    const abandon = () => controller.abort();
    signal?.addEventListener('abort', abandon);
    if (signal?.aborted) controller.abort();
    try {
      const response = await fetch('/_helper/api' + path, { method, credentials: 'omit', redirect: 'error', signal: controller.signal,
        headers: { Authorization: 'Bearer ' + jwt, 'X-Admin-UI-Request': '1', ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}) },
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}) });
      let data; try { data = await response.json(); } catch (_) { throw new Error('助手响应格式不兼容，请检查代理和版本。'); }
      if (!response.ok) {
        let detail = typeof data?.detail === 'string' ? data.detail : data?.detail?.message || '助手拒绝了此操作。';
        if (response.status === 429) { const retry = response.headers.get('Retry-After'); detail = /^\d+$/.test(retry || '') ? '操作过于频繁，请 ' + retry + ' 秒后重试。' : '操作过于频繁，请稍后再试。'; }
        throw new Error(detail);
      }
      return data;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('助手请求超时，请检查服务后重试。');
      if (error instanceof TypeError) throw new Error('无法连接助手服务，请检查代理与网络。');
      throw error;
    } finally { clearTimeout(timer); signal?.removeEventListener('abort', abandon); }
  }

  /* The scan loop native.js runs: gated like scanPolls, driven by mutations. */
  let scheduled = false;
  function scan() {
    scheduled = false;
    state.scanCount++;
    if (typeof window.helperPolls?.native !== 'function') return;
    if (!document.querySelector('#announcement-form, .markdown-body a[href^="/custom/sub2api-helper-polls?poll="]')) return;
    window.helperPolls.native({ request, token });
  }
  function scheduleScan() { if (!scheduled) { scheduled = true; requestAnimationFrame(scan); } }
  new MutationObserver(scheduleScan).observe(document.body, { childList: true, subtree: true });

  function clearOverlays() { for (const overlay of document.querySelectorAll('body > div.fixed')) overlay.remove(); }

  const fixture = {
    state,
    markdown,
    identity(jwt) { localStorage.setItem('auth_token', jwt); scheduleScan(); },
    /* The create/edit dialog of AnnouncementsView.vue: one form#announcement-form with a
     * title input and the content textarea, inside a wide BaseDialog. */
    openForm(content = '') {
      clearOverlays();
      const textarea = node('textarea', { rows: '6', class: 'input' });
      textarea.value = content;
      state.textareaValue = content;
      textarea.addEventListener('input', () => { state.textareaValue = textarea.value; state.inputCount++; });
      const form = node('form', { id: 'announcement-form', class: 'space-y-4' },
        node('div', {}, node('label', { class: 'input-label' }, '标题'), node('input', { type: 'text', class: 'input' })),
        node('div', {}, node('label', { class: 'input-label' }, '内容'), textarea));
      const overlay = node('div', { class: 'fixed inset-0 z-50 flex items-center justify-center bg-black/50' },
        node('div', { class: 'modal-content w-full max-w-2xl bg-white dark:bg-dark-800 p-6 rounded-xl' }, form,
          node('div', { class: 'flex justify-end gap-3 mt-4' }, node('button', { type: 'submit', form: 'announcement-form', class: 'btn btn-primary' }, '保存'))));
      form.addEventListener('submit', event => { event.preventDefault(); state.formSubmits = (state.formSubmits || 0) + 1; });
      document.body.append(overlay);
      scheduleScan();
      return textarea;
    },
    closeOverlays() { clearOverlays(); scheduleScan(); },
    /* AnnouncementPopup.vue: z-[120], panel max-w-[680px], dismiss with data-testid whose svg
     * path is the X in preview and the check when real. icon:'none' simulates a future layout. */
    popup({ content, preview = false, icon, clear = true } = {}) {
      if (clear) clearOverlays();
      const useIcon = icon || (preview ? 'x' : 'check');
      const dismiss = node('button', { 'data-testid': 'announcement-popup-dismiss', class: 'rounded-xl px-6 py-2.5 text-sm font-medium text-white' },
        node('span', { class: 'flex items-center gap-2' }, useIcon === 'none' ? '' : svg(useIcon === 'x' ? PREVIEW_X : REAL_CHECK), preview ? '关闭' : '标记已读'));
      const overlay = node('div', { class: 'fixed inset-0 z-[120] flex items-start justify-center overflow-y-auto bg-gradient-to-br from-black/70 via-black/60 to-black/70 p-4 pt-[8vh] backdrop-blur-md' },
        node('div', { class: 'w-full max-w-[680px] overflow-hidden rounded-3xl bg-white shadow-2xl ring-1 ring-black/5 dark:bg-dark-800' },
          node('div', { class: 'px-8 py-6 border-b' }, node('h2', { class: 'text-2xl font-bold' }, '公告标题')),
          node('div', { class: 'max-h-[50vh] overflow-y-auto bg-white px-8 py-8 dark:bg-dark-800' },
            node('div', { class: 'pl-6' }, node('div', { class: 'markdown-body prose prose-sm max-w-none dark:prose-invert' }))),
          node('div', { class: 'border-t px-8 py-5' }, dismiss)));
      overlay.querySelector('.markdown-body').innerHTML = markdown(content);
      document.body.append(overlay);
      scheduleScan();
    },
    /* AnnouncementBell.vue detail modal: z-[110], wider panel, its own close button. */
    bellDetail({ content, clear = true } = {}) {
      if (clear) clearOverlays();
      const overlay = node('div', { class: 'fixed inset-0 z-[110] flex items-start justify-center overflow-y-auto bg-gradient-to-br from-black/70 via-black/60 to-black/70 p-4 pt-[6vh] backdrop-blur-md' },
        node('div', { class: 'w-full max-w-[780px] overflow-hidden rounded-3xl bg-white shadow-2xl dark:bg-dark-800' },
          node('div', { class: 'px-8 py-6 border-b' }, node('h2', { class: 'text-2xl font-bold' }, '公告标题')),
          node('div', { class: 'max-h-[60vh] overflow-y-auto bg-white px-8 py-8 dark:bg-dark-800' },
            node('div', { class: 'pl-6' }, node('div', { class: 'markdown-body prose prose-sm max-w-none dark:prose-invert' }))),
          node('div', { class: 'border-t px-8 py-5' }, node('button', { class: 'rounded-xl border px-5 py-2.5 text-sm' }, '关闭'))));
      overlay.querySelector('.markdown-body').innerHTML = markdown(content);
      document.body.append(overlay);
      scheduleScan();
    },
    bellList({ content } = {}) {
      clearOverlays();
      const overlay = node('div', { class: 'fixed inset-0 z-[100] flex items-start justify-center overflow-y-auto p-4 pt-[8vh]' },
        node('div', { class: 'w-full max-w-[620px] rounded-3xl bg-white dark:bg-dark-800' },
          node('div', { class: 'markdown-body' })));
      overlay.querySelector('.markdown-body').innerHTML = markdown(content);
      document.body.append(overlay);
      scheduleScan();
    },
    /* PaymentView.vue also renders markdown bodies; a poll link there is never enhanced. */
    paymentHelp({ content } = {}) {
      clearOverlays();
      const div = node('div', { class: 'markdown-body w-full' });
      div.innerHTML = markdown(content);
      app.replaceChildren(div);
      scheduleScan();
    },
    clearPage() { app.replaceChildren(); clearOverlays(); scheduleScan(); },
    scanNow() { scan(); },
    scans() { return state.scanCount; },
  };
  window.fixture = fixture;
  localStorage.setItem('auth_token', 'admin-jwt');
  scheduleScan();
})();`;

(async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-polls-ui-'));
  // Upstream component classes (.btn/.input) compiled from the real source, as the native site serves them.
  const fixtureDir = path.join(directory, 'content');
  await fs.mkdir(fixtureDir);
  await fs.writeFile(path.join(fixtureDir, 'fixture-polls.js'), FIXTURE_JS);
  await fs.writeFile(path.join(fixtureDir, 'index.html'), FIXTURE_HTML);
  const css = path.join(directory, 'upstream.css');
  const compile = spawnSync(process.execPath, [path.join(root, 'ui/node_modules/tailwindcss/lib/cli.js'), '-i', path.join(root, 'ui/upstream.css'), '-c', path.join(root, 'ui/upstream.tailwind.config.js'),
    '--content', [path.join(root, 'helper/static/polls.js'), path.join(fixtureDir, 'fixture-polls.js'), path.join(fixtureDir, 'index.html')].join(','), '-o', css, '--minify'], { encoding: 'utf8' });
  assert.equal(compile.status, 0, compile.stderr);

  /* ===== Mock poll backend, implementing the documented contract. ===== */
  const calls = [];
  const control = { hold: new Set(), parked: new Map(), failNextCreate: 0, failNextClose: false, release(id) { for (const reply of control.parked.get(id)?.splice(0) || []) reply(); } };
  const polls = new Map();
  let sequence = 0;
  function addPoll(fields) {
    sequence++;
    const id = crypto.createHash('sha256').update(`poll-${sequence}-${crypto.randomBytes(4).toString('hex')}`).digest('hex').slice(0, 32);
    const poll = {
      id, question: fields.question, options: fields.options, multiple: Boolean(fields.multiple),
      closes_at: fields.closes_at ?? null, closed: Boolean(fields.closed), revision: fields.revision ?? 1,
      announcement_id: fields.announcement_id ?? null, votes: new Map(Object.entries(fields.votes || {})),
    };
    polls.set(id, poll);
    return poll;
  }
  function counts(poll) {
    return poll.options.map((_, index) => [...poll.votes.values()].filter(choices => choices.includes(index)).length);
  }
  function userView(poll, person) {
    const mine = poll.votes.get(person) || [];
    const over = poll.closed || (poll.closes_at && Date.parse(poll.closes_at) <= Date.now());
    return {
      id: poll.id, question: poll.question, options: [...poll.options], multiple: poll.multiple,
      closes_at: poll.closes_at, closed: poll.closed, revision: poll.revision, choices: mine,
      results: mine.length ? { voters: poll.votes.size, counts: counts(poll) } : null,
    };
  }
  function adminView(poll) {
    return { ...userView(poll, 'nobody'), results: { voters: poll.votes.size, counts: counts(poll) }, announcement_id: poll.announcement_id };
  }
  const people = { 'Bearer admin-jwt': { person: 'admin', admin: true }, 'Bearer admin-two': { person: 'admin2', admin: true }, 'Bearer user-jwt': { person: 'user', admin: false }, 'Bearer console-token': { person: 'console-admin', admin: true } };
  function parseBody(raw, request) { return raw && (request.headers['content-type'] || '').includes('application/json') ? JSON.parse(raw) : undefined; }

  const server = http.createServer(async (request, response) => {
    try {
      const url = new URL(request.url, 'http://localhost');
      const chunks = []; for await (const chunk of request) chunks.push(chunk);
      const raw = Buffer.concat(chunks).toString('utf8');
      const send = (status, body) => { response.writeHead(status, { 'Content-Type': 'application/json' }); response.end(JSON.stringify(body)); };
      if (url.pathname.startsWith('/_helper/api/')) {
        const body = parseBody(raw, request);
        calls.push({ path: url.pathname + url.search, method: request.method, body, authorization: request.headers.authorization || '' });
        const who = people[request.headers.authorization || ''];
        if (!who) return send(401, { detail: '需要登录' });

        const nativeVote = url.pathname.match(/^\/_helper\/api\/native\/polls\/([0-9a-f]{32})(\/vote)?$/);
        if (nativeVote) {
          const poll = polls.get(nativeVote[1]);
          if (!poll) return send(404, { detail: '投票不存在或已结束' });
          if (!nativeVote[2]) {
            const answer = () => send(200, userView(poll, who.person));
            if (control.hold.has(poll.id)) {
              if (!control.parked.has(poll.id)) control.parked.set(poll.id, []);
              control.parked.get(poll.id).push(answer);
              return;
            }
            return answer();
          }
          assert.equal(request.method, 'POST', 'a vote is a POST');
          assert.deepEqual(Object.keys(body).sort(), ['choices', 'revision'], 'a vote carries choices and revision only');
          if (body.revision !== poll.revision) return send(409, { detail: '投票内容已更新，请刷新后重试。' });
          if (poll.closed) return send(409, { detail: '投票已关闭。' });
          if (poll.closes_at && Date.parse(poll.closes_at) <= Date.now()) return send(409, { detail: '投票已截止。' });
          if (poll.votes.has(who.person)) return send(409, { detail: '你已经投过票了。' });
          const choices = Array.isArray(body.choices) ? body.choices.filter(Number.isInteger) : [];
          if (!choices.length || choices.some(choice => choice < 0 || choice >= poll.options.length) || new Set(choices).size !== choices.length) return send(400, { detail: '选项无效。' });
          if (!poll.multiple && choices.length !== 1) return send(400, { detail: '此投票只能选择一个选项。' });
          poll.votes.set(who.person, choices);
          return send(200, userView(poll, who.person));
        }

        const adminPrefix = url.pathname.match(/^\/_helper\/api\/(native\/admin|admin)\/polls(?:\/([0-9a-f]{32})(\/close)?)?$/);
        if (adminPrefix) {
          if (!who.admin) return send(403, { detail: '需要管理员身份' });
          const id = adminPrefix[2], closing = Boolean(adminPrefix[3]);
          if (!id) {
            if (request.method === 'GET') return send(200, { items: [...polls.values()].map(adminView) });
            if (request.method === 'POST') {
              if (control.failNextCreate) { control.failNextCreate = 0; return send(500, { detail: '模拟创建失败' }); }
              const options = Array.isArray(body?.options) ? body.options.filter(option => typeof option === 'string' && option.trim()) : [];
              if (typeof body?.question !== 'string' || !body.question.trim()) return send(400, { detail: '请填写问题' });
              if (options.length < 2 || options.length > 10) return send(400, { detail: '选项数量需在 2 到 10 之间' });
              if (new Set(options).size !== options.length) return send(400, { detail: '选项不能重复' });
              const poll = addPoll({ question: body.question.trim(), options, multiple: body.multiple, closes_at: body.closes_at ?? null });
              return send(200, adminView(poll));
            }
            return send(405, { detail: 'method' });
          }
          const poll = polls.get(id);
          if (!poll) return send(404, { detail: '投票不存在' });
          if (closing) {
            assert.equal(request.method, 'POST', 'closing is a POST');
            if (control.failNextClose) { control.failNextClose = false; return send(500, { detail: '模拟关闭失败' }); }
            if (body?.revision !== poll.revision) return send(409, { detail: '投票已被其他人修改，请刷新。' });
            poll.closed = true;
            return send(200, adminView(poll));
          }
          if (request.method === 'PUT') {
            if (body?.revision !== poll.revision) return send(409, { detail: '投票已被其他人修改，请刷新。' });
            if (poll.votes.size > 0) return send(409, { detail: '已有用户投票，不能再修改题目。' });
            const options = Array.isArray(body?.options) ? body.options.filter(option => typeof option === 'string' && option.trim()) : [];
            if (options.length < 2 || options.length > 10 || new Set(options).size !== options.length) return send(400, { detail: '选项无效' });
            poll.question = String(body.question || poll.question);
            poll.options = options;
            poll.multiple = Boolean(body.multiple);
            poll.closes_at = body.closes_at ?? null;
            poll.revision++;
            return send(200, adminView(poll));
          }
          if (request.method === 'DELETE') {
            if (body?.revision !== poll.revision) return send(409, { detail: '投票已被其他人修改，请刷新。' });
            if (poll.announcement_id != null) return send(409, { detail: '已关联公告的投票不能在此删除。' });
            polls.delete(id);
            return send(200, { ok: true });
          }
          return send(405, { detail: 'method' });
        }

        const portalVote = url.pathname.match(/^\/_helper\/api\/portal\/polls(?:\/([0-9a-f]{32})\/vote)?$/);
        if (portalVote) {
          if (!portalVote[1]) {
            const visible = [...polls.values()].filter(poll => poll.announcement_id != null);
            return send(200, { items: visible.map(poll => userView(poll, `portal-${who.person}`)) });
          }
          const poll = polls.get(portalVote[1]);
          if (!poll || poll.announcement_id == null) return send(404, { detail: '投票不存在或已结束' });
          const person = `portal-${who.person}`;
          if (body?.revision !== poll.revision) return send(409, { detail: '投票内容已更新，请刷新后重试。' });
          if (poll.closed || (poll.closes_at && Date.parse(poll.closes_at) <= Date.now())) return send(409, { detail: '投票已结束。' });
          if (poll.votes.has(person)) return send(409, { detail: '你已经投过票了。' });
          const choices = Array.isArray(body.choices) ? body.choices.filter(Number.isInteger) : [];
          if (!choices.length || choices.some(choice => choice < 0 || choice >= poll.options.length)) return send(400, { detail: '选项无效。' });
          if (!poll.multiple && choices.length !== 1) return send(400, { detail: '此投票只能选择一个选项。' });
          poll.votes.set(person, choices);
          return send(200, userView(poll, person));
        }
        return send(404, { detail: 'unknown fixture api' });
      }
      const NOINJECT_HTML = FIXTURE_HTML.replace('<script src="/polls.js" defer></script>\n', '');
      const files = {
        '/': [FIXTURE_HTML, 'text/html'],
        '/admin/announcements': [FIXTURE_HTML, 'text/html'],
        '/noinject': [NOINJECT_HTML, 'text/html'],
        '/polls.js': [await fs.readFile(path.join(root, 'helper/static/polls.js'), 'utf8'), 'text/javascript'],
        '/polls.css': [await fs.readFile(path.join(root, 'helper/static/polls.css'), 'utf8'), 'text/css'],
        '/fixture-polls.js': [FIXTURE_JS, 'text/javascript'],
        '/upstream.css': [await fs.readFile(css, 'utf8'), 'text/css'],
      };
      const file = files[url.pathname] || [FIXTURE_HTML, 'text/html'];
      response.writeHead(200, { 'Content-Type': file[1], 'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'" });
      response.end(file[0]);
    } catch (error) {
      response.writeHead(500, { 'Content-Type': 'application/json' });
      response.end(JSON.stringify({ detail: error.message }));
    }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  const checks = [];

  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, locale: 'zh-CN' });
    const frames = () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', item => { if (item.type() === 'error' && !/Failed to load resource/.test(item.text())) errors.push(item.text()); });

    /* Seed data: single-choice published poll, multi-choice published poll, a closed one,
     * an expired one and one unpublished draft. */
    const future = new Date(Date.now() + 7 * 86400000).toISOString();
    const past = new Date(Date.now() - 3600000).toISOString();
    const single = addPoll({ question: '你更喜欢哪个时段？', options: ['上午', '下午', '晚上'], announcement_id: 42, revision: 3 });
    const multi = addPoll({ question: '团建地点投票', options: ['海边', '山里', '市内'], multiple: true, closes_at: future, announcement_id: 42, revision: 2 });
    const closedPoll = addPoll({ question: '已结束的旧投票', options: ['赞成', '反对'], closed: true, announcement_id: 42, votes: { admin: [0], user: [1], extra: [0] } });
    const expired = addPoll({ question: '过期未关闭的投票', options: ['甲', '乙'], closes_at: past, announcement_id: 42 });
    const draftSeed = addPoll({ question: '未发布的草稿', options: ['草稿甲', '草稿乙'] });
    const linkOf = id => `[参与投票](/custom/sub2api-helper-polls?poll=${id})`;

    await page.goto(origin + '/admin/announcements');
    await frames();

    /* ============ 1. The announcement form: insert, edit, close, delete. ============ */
    await page.evaluate(() => fixture.openForm(''));
    await page.locator('.helper-poll-tools').waitFor();
    assert.equal(await page.locator('[data-helper-polls-tools]').count(), 1, 'one toolbar under the content textarea');
    const toolbarButton = page.locator('.helper-poll-insert');
    assert.equal(await toolbarButton.getAttribute('type'), 'button', 'the insert trigger never submits the announcement form');
    await toolbarButton.click();
    const dialog = page.locator('dialog.helper-poll-dialog');
    await dialog.locator('.helper-poll-form-list').waitFor();
    await dialog.getByText('此公告还没有投票。', { exact: true }).waitFor();
    const listReads = () => calls.filter(c => c.method === 'GET' && c.path === '/_helper/api/native/admin/polls').length;
    assert.equal(listReads(), 1, 'opening the dialog reads the admin list once');

    // Create: validation happens locally, the save posts once and the link lands on its own line.
    await dialog.getByRole('button', { name: '新建投票', exact: true }).click();
    const editor = dialog.locator('.helper-poll-editor');
    await editor.waitFor();
    await editor.locator('.helper-poll-field input').first().fill('午饭吃什么？');
    const optionInputs = editor.locator('.helper-poll-editor-option input');
    await optionInputs.nth(0).fill('米饭');
    await optionInputs.nth(1).fill('面条');
    const inputEventsBefore = await page.evaluate(() => fixture.state.inputCount);
    const createReads = listReads();
    await editor.getByRole('button', { name: '保存并插入公告', exact: true }).click();
    await dialog.locator(`.helper-poll-manage-item .helper-poll-question`, { hasText: '午饭吃什么？' }).waitFor();
    const creates = calls.filter(c => c.method === 'POST' && c.path === '/_helper/api/native/admin/polls');
    assert.equal(creates.length, 1, 'exactly one create POST');
    assert.deepEqual(creates[0].body, { question: '午饭吃什么？', options: ['米饭', '面条'], multiple: false, closes_at: null }, 'create body follows the contract');
    assert.equal(listReads(), createReads, 'saving does not re-read the whole list');
    const createdId = creates[0].body && pollsByQuestion('午饭吃什么？');
    function pollsByQuestion(question) { return [...polls.values()].find(p => p.question === question)?.id; }
    assert.ok(createdId && /^[0-9a-f]{32}$/.test(createdId), 'the created poll id is 32 lowercase hex');
    const textareaModel = () => page.evaluate(() => fixture.state.textareaValue);
    const expectedLine = `[参与投票](/custom/sub2api-helper-polls?poll=${createdId})`;
    assert.equal((await textareaModel()).trim(), expectedLine, 'the markdown line was inserted into the live v-model');
    assert.equal(await page.evaluate(() => fixture.state.inputCount), inputEventsBefore + 1, 'exactly one bubbling input event for Vue');
    assert.equal((await textareaModel()).split('参与投票').length - 1, 1, 'one link only');
    await dialog.locator('.helper-poll-badge.draft', { hasText: '草稿' }).waitFor();

    // Multiple scans while the dialog is open duplicate nothing and read nothing more.
    const scansBefore = await page.evaluate(() => fixture.scans());
    await page.evaluate(() => { fixture.scanNow(); fixture.scanNow(); fixture.scanNow(); });
    await frames();
    assert.equal(await page.locator('[data-helper-polls-tools]').count(), 1, 'repeated scans keep one toolbar');
    assert.equal(await page.locator('dialog.helper-poll-dialog').count(), 1, 'repeated scans keep one dialog');
    assert.equal(listReads(), createReads, 'repeated scans never re-read the list');
    checks.push('form toolbar/dialog dedupe across scans');

    // Edit before the first vote: PUT carries the current revision, the link does not move.
    const row = id => dialog.locator(`.helper-poll-manage-item[data-poll-id="${id}"]`);
    await row(createdId).getByRole('button', { name: '编辑', exact: true }).click();
    await editor.waitFor();
    assert.equal(await editor.locator('.helper-poll-field input').first().inputValue(), '午饭吃什么？', 'editor prefilled from the saved poll');
    await editor.locator('.helper-poll-editor-option input').nth(1).fill('面条加蛋');
    await editor.getByRole('button', { name: '保存修改', exact: true }).click();
    await row(createdId).getByText('面条加蛋', { exact: true }).waitFor();
    const updates = calls.filter(c => c.method === 'PUT');
    assert.equal(updates.length, 1);
    assert.equal(updates[0].path, `/_helper/api/native/admin/polls/${createdId}`);
    assert.equal(updates[0].body.revision, 1, 'edit sends the revision it read');
    assert.deepEqual(updates[0].body.options, ['米饭', '面条加蛋']);
    assert.equal((await textareaModel()).trim(), expectedLine, 'editing never rewrites the announcement link');
    assert.equal(await page.evaluate(() => fixture.state.inputCount), inputEventsBefore + 1, 'editing a poll emits no input event');

    // A revision mismatch keeps the editor content and shows the server message.
    await row(createdId).getByRole('button', { name: '编辑', exact: true }).click();
    await editor.waitFor();
    polls.get(createdId).revision = 99; // someone else saved in between
    await editor.getByRole('button', { name: '保存修改', exact: true }).click();
    await editor.getByText('投票已被其他人修改，请刷新。', { exact: true }).waitFor();
    assert.equal(await editor.locator('.helper-poll-field input').first().inputValue(), '午饭吃什么？', 'a failed save keeps the editor content');
    polls.get(createdId).revision = 2;
    polls.get(createdId).options = ['米饭', '面条加蛋'];
    await editor.getByRole('button', { name: '取消编辑', exact: true }).click();
    checks.push('create + pre-first-vote edit + revision conflict keeps editor');

    // Failed create: the error is shown in the editor and nothing is inserted.
    control.failNextCreate = 1;
    await dialog.getByRole('button', { name: '新建投票', exact: true }).click();
    await editor.waitFor();
    await editor.locator('.helper-poll-field input').first().fill('会失败的投票');
    await editor.locator('.helper-poll-editor-option input').nth(0).fill('甲');
    await editor.locator('.helper-poll-editor-option input').nth(1).fill('乙');
    await editor.getByRole('button', { name: '保存并插入公告', exact: true }).click();
    await editor.getByText('模拟创建失败', { exact: true }).waitFor();
    assert(!(await textareaModel()).includes('会失败'), 'a failed create inserts nothing');
    await editor.getByRole('button', { name: '取消编辑', exact: true }).click();

    // Close needs the two-step confirm and then freezes the row; delete removes draft and link.
    const closeButton = row(createdId).getByRole('button', { name: '提前关闭', exact: true });
    await closeButton.click();
    assert.equal((await row(createdId).getByRole('button', { name: '确认关闭？', exact: true }).count()), 1, 'first click only arms the close');
    assert.equal(polls.get(createdId).closed, false, 'arming closes nothing');
    await row(createdId).getByRole('button', { name: '确认关闭？', exact: true }).click();
    await row(createdId).locator('.helper-poll-badge.closed').waitFor();
    const closes = calls.filter(c => c.method === 'POST' && c.path.endsWith('/close'));
    assert.equal(closes.length, 1);
    assert.equal(closes[0].path, `/_helper/api/native/admin/polls/${createdId}/close`);
    assert.deepEqual(closes[0].body, { revision: 2 }, 'close carries the revision only');
    assert.equal(await row(createdId).getByRole('button', { name: '编辑' }).count(), 0, 'a closed poll offers no edit');
    assert.equal(polls.get(createdId).closed, true);
    checks.push('armed close freezes the poll row');

    const deleteButton = row(createdId).getByRole('button', { name: '清理草稿', exact: true });
    await deleteButton.click();
    await row(createdId).getByRole('button', { name: '确认删除？', exact: true }).click();
    await dialog.getByText('此公告还没有投票。', { exact: true }).waitFor();
    const deletes = calls.filter(c => c.method === 'DELETE');
    assert.equal(deletes.length, 1);
    assert.equal(deletes[0].path, `/_helper/api/native/admin/polls/${createdId}`);
    assert.deepEqual(deletes[0].body, { revision: 2 });
    assert.equal(polls.has(createdId), false, 'the draft is gone server-side');
    assert.equal((await textareaModel()).trim(), '', 'deleting the draft removes its markdown line');
    assert.equal(await page.evaluate(() => fixture.state.inputCount), inputEventsBefore + 2, 'one more input event for the removal');
    checks.push('draft cleanup removes the exact link line');

    // The form is never submitted by poll interactions.
    assert.equal(await page.evaluate(() => fixture.state.formSubmits || 0), 0, 'poll editing never submits the announcement');

    // Existing linked polls are listed when the dialog reopens; a missing one is called out.
    await page.evaluate(content => fixture.openForm(content), `请大家投票。\n\n${linkOf(single.id)}\n\n${linkOf(draftSeed.id)}\n\n${linkOf('deadbeefdeadbeefdeadbeefdeadbeef')}\n`);
    await page.locator('.helper-poll-tools').waitFor();
    await page.locator('.helper-poll-insert').click();
    await dialog.locator(`.helper-poll-manage-item[data-poll-id="${single.id}"]`).waitFor();
    assert.equal(await row(single.id).locator('.helper-poll-option').count(), 3, 'the published poll shows its options');
    assert.equal(await row(single.id).locator('.helper-poll-count').count(), 3, 'admin rows always carry totals');
    assert.equal(await row(draftSeed.id).getByRole('button', { name: '清理草稿' }).count(), 1, 'draft rows offer cleanup');
    assert.equal(await row(single.id).getByRole('button', { name: '清理草稿' }).count(), 0, 'a poll bound to an announcement is never offered for deletion');
    await dialog.getByText(/未在助手记录中找到/).waitFor();
    assert.equal(await row(single.id).getByRole('button', { name: '编辑' }).count(), 1, 'zero-vote polls can still be edited');
    await dialog.getByRole('button', { name: '完成', exact: true }).click();
    checks.push('reopened dialog lists linked, draft and missing polls');

    // The same link inside a sentence is the writer's own text: the dialog must neither
    // list it as a linked poll nor ever remove it during draft cleanup.
    const inlineDraft = addPoll({ question: '行内提及的草稿', options: ['一', '二'] });
    await page.evaluate(content => fixture.openForm(content), `请参考 [参与投票](/custom/sub2api-helper-polls?poll=${inlineDraft.id}) 了解详情。`);
    await page.locator('.helper-poll-tools').waitFor();
    await page.locator('.helper-poll-insert').click();
    await dialog.locator('.helper-poll-form-list').waitFor();
    await dialog.getByText('此公告还没有投票。', { exact: true }).waitFor();
    assert.equal(await dialog.locator(`[data-poll-id="${inlineDraft.id}"]`).count(), 0, 'an inline mention is never listed as a linked poll');
    await dialog.getByRole('button', { name: '完成', exact: true }).click();
    // A standalone marker of the same poll on its own line IS managed, and deleting the
    // draft removes that line while a different inline mention further down survives.
    await page.evaluate((content) => fixture.openForm(content),
      `正文。\n\n[参与投票](/custom/sub2api-helper-polls?poll=${inlineDraft.id})\n\n结尾处也提到 [参与投票](/custom/sub2api-helper-polls?poll=${inlineDraft.id}) 一词。`);
    await page.locator('.helper-poll-tools').waitFor();
    await page.locator('.helper-poll-insert').click();
    await row(inlineDraft.id).waitFor();
    await row(inlineDraft.id).getByRole('button', { name: '清理草稿', exact: true }).click();
    await row(inlineDraft.id).getByRole('button', { name: '确认删除？', exact: true }).click();
    await dialog.getByText('此公告还没有投票。', { exact: true }).waitFor();
    const afterCleanup = await textareaModel();
    assert.equal(afterCleanup.includes('结尾处也提到 [参与投票]'), true, 'the inline mention survives draft cleanup');
    assert.equal(afterCleanup.split('参与投票').length - 1, 1, 'exactly the standalone line was removed');
    assert.equal(afterCleanup.startsWith('正文。'), true, 'the leading text is intact');
    assert.match(afterCleanup, /正文。\n+结尾处也提到/, 'one blank line still separates the remaining paragraphs');
    await dialog.getByRole('button', { name: '完成', exact: true }).click();
    checks.push('inline mentions are neither listed nor removed');

    /* ============ 2. Popup voting, dedupe and read-only preview. ============ */
    await page.evaluate(content => fixture.popup({ content }), `请参与下面的投票。\n\n${linkOf(single.id)}\n\n谢谢。`);
    const popupCard = page.locator('div.z-\\[120\\] .helper-poll');
    await popupCard.waitFor();
    const anchorHidden = () => page.evaluate(id => {
      const anchor = document.querySelector(`a[href="/custom/sub2api-helper-polls?poll=${id}"]`);
      return Boolean(anchor && !anchor.getClientRects().length && anchor.closest('.helper-poll-gone'));
    }, single.id);
    assert.equal(await anchorHidden(), true, 'the exact link is hidden only after the question loaded');
    const singleReads = () => calls.filter(c => c.method === 'GET' && c.path === `/_helper/api/native/polls/${single.id}`).length;
    assert.equal(singleReads(), 1, 'the popup reads the question once');
    assert.equal(calls.filter(c => c.method === 'GET' && c.path === `/_helper/api/native/polls/${single.id}`).at(-1).authorization, 'Bearer admin-jwt', 'the vote read carries the current admin token');
    assert.equal(await popupCard.locator('input[type="radio"]').count(), 3, 'single-choice renders radios');
    assert.equal(await popupCard.getByText('上午').count(), 1);
    // Repeated scans never double the card nor repeat the read.
    await page.evaluate(() => { fixture.scanNow(); fixture.scanNow(); });
    await frames();
    assert.equal(await page.locator('div.z-\\[120\\] .helper-poll').count(), 1, 'scans dedupe the popup card');
    assert.equal(singleReads(), 1, 'scans never re-read the same link');
    checks.push('popup card dedupe, single read');

    // Vote once: radios, one POST with choices+revision, then results and the voter note.
    const votesBefore = calls.filter(c => c.method === 'POST' && c.path.endsWith('/vote')).length;
    await popupCard.locator('input[type="radio"]').nth(1).check();
    await popupCard.getByRole('button', { name: '提交投票', exact: true }).click();
    await popupCard.getByText('你已参与投票，结果实时统计。', { exact: true }).waitFor();
    const votePosts = calls.filter(c => c.method === 'POST' && c.path === `/_helper/api/native/polls/${single.id}/vote`);
    assert.equal(votePosts.length, 1, 'one vote POST');
    assert.deepEqual(votePosts[0].body, { choices: [1], revision: 3 }, 'vote carries 0-based choices and the read revision');
    assert.equal(await popupCard.locator('.helper-poll-option.mine').count(), 1, 'the chosen option is marked');
    assert.match(await popupCard.locator('.helper-poll-option.mine .helper-poll-count').textContent(), /1 票 · 100%/, 'the voter sees live totals');
    assert.equal(await popupCard.locator('input').count(), 0, 'a voted poll has no inputs anymore');
    await page.evaluate(() => fixture.scanNow());
    await frames();
    assert.equal(calls.filter(c => c.method === 'POST' && c.path.endsWith('/vote')).length, votesBefore + 1, 'no duplicate vote from scans');
    checks.push('single-choice popup vote with totals');

    // Reopening the popup is a fresh read that shows the voter state immediately.
    await page.evaluate(content => fixture.popup({ content }), `请参与下面的投票。\n\n${linkOf(single.id)}\n\n谢谢。`);
    await popupCard.waitFor();
    await popupCard.getByText('你已参与投票，结果实时统计。', { exact: true }).waitFor();
    assert.equal(singleReads(), 2, 'a new popup instance reads again');

    // Preview: X icon, read-only, uses the admin list, never the user endpoints.
    const userReadsBefore = singleReads();
    const adminReadsBefore = listReads();
    await page.evaluate(content => fixture.popup({ content, preview: true }), `请参与下面的投票。\n\n${linkOf(single.id)}\n\n谢谢。`);
    await popupCard.waitFor();
    await popupCard.getByText('公告预览：这里只确认投票位置，不读取结果，也不能投票。', { exact: true }).waitFor();
    assert.equal(await popupCard.locator('input').count(), 0, 'preview renders no inputs');
    assert.equal(await popupCard.locator('.helper-poll-count').count(), 0, 'preview shows no totals');
    assert.equal(await popupCard.getByRole('button', { name: '提交投票' }).count(), 0, 'preview has no submit');
    assert.equal(singleReads(), userReadsBefore, 'preview never reads the user endpoint');
    assert.equal(listReads(), adminReadsBefore + 1, 'preview reads the admin list once');
    assert.equal(await anchorHidden(), true, 'preview replaces the link visually');
    await page.evaluate(content => fixture.popup({ content, preview: true }), `${linkOf(single.id)}\n\n${linkOf(multi.id)}`);
    await popupCard.nth(1).waitFor();
    assert.equal(listReads(), adminReadsBefore + 2, 'multiple polls in the same preview share one admin request');
    assert.equal(await popupCard.locator('input').count(), 0);
    checks.push('admin preview is read-only and uses one admin list per popup');

    /* ============ 3. Bell detail: multi-choice vote, closed and expired states. ============ */
    await page.evaluate(content => fixture.bellDetail({ content }), `多选投票：\n\n${linkOf(multi.id)}`);
    const bellCard = page.locator('div.z-\\[110\\] .helper-poll');
    await bellCard.waitFor();
    assert.equal(await bellCard.locator('input[type="checkbox"]').count(), 3, 'multi-choice renders checkboxes');
    // Empty selection is rejected locally: no request at all.
    const multiVotes = () => calls.filter(c => c.method === 'POST' && c.path === `/_helper/api/native/polls/${multi.id}/vote`).length;
    await bellCard.getByRole('button', { name: '提交投票', exact: true }).click();
    await bellCard.getByText('请先选择至少一个选项。', { exact: true }).waitFor();
    assert.equal(multiVotes(), 0, 'an empty selection never reaches the server');
    await bellCard.locator('input[type="checkbox"]').nth(0).check();
    await bellCard.locator('input[type="checkbox"]').nth(2).check();
    await bellCard.getByRole('button', { name: '提交投票', exact: true }).click();
    await bellCard.getByText('你已参与投票，结果实时统计。', { exact: true }).waitFor();
    assert.equal(multiVotes(), 1);
    assert.deepEqual(calls.filter(c => c.path.endsWith('/vote')).at(-1).body, { choices: [0, 2], revision: 2 }, 'multi-choice carries every checked index');
    checks.push('bell detail multi-choice vote, local empty-validation');

    // A closed poll the user voted in: results stay visible; no way to vote again.
    await page.evaluate(content => fixture.bellDetail({ content }), `旧投票：\n\n${linkOf(closedPoll.id)}`);
    await bellCard.waitFor();
    await bellCard.locator('.helper-poll-badge.closed').waitFor();
    // admin voted in this one, so totals must be there.
    await bellCard.locator('.helper-poll-count').first().waitFor();
    assert.equal(await bellCard.locator('input').count(), 0, 'a closed poll has no inputs');
    assert.equal(await bellCard.locator('.helper-poll-option.mine').count(), 1, 'the voter mark survives closing');
    checks.push('closed poll keeps voter totals');

    // An expired poll the admin never voted in: a plain closed note, no results.
    await page.evaluate(content => fixture.bellDetail({ content }), `过期投票：\n\n${linkOf(expired.id)}`);
    await bellCard.waitFor();
    await bellCard.getByText('投票已截止。', { exact: true }).waitFor();
    assert.equal(await bellCard.locator('input').count(), 0, 'an expired poll is not votable');
    assert.equal(await bellCard.locator('.helper-poll-count').count(), 0, 'a non-voter never sees totals');
    checks.push('expired poll read-only without totals');

    // The same poll in the popup and the bell detail at once: two independent radio groups.
    const both = addPoll({ question: '两处同时打开的投票', options: ['选项一', '选项二'], announcement_id: 42 });
    await page.evaluate(content => fixture.popup({ content }), `同步\n\n${linkOf(both.id)}`);
    await page.locator('div.z-\\[120\\] .helper-poll').waitFor();
    await page.evaluate(content => fixture.bellDetail({ content, clear: false }), `同步\n\n${linkOf(both.id)}`);
    await page.locator('div.z-\\[110\\] .helper-poll').waitFor();
    assert.equal(await page.locator('div.z-\\[120\\] .helper-poll input[type="radio"]').count(), 2);
    assert.equal(await page.locator('div.z-\\[110\\] .helper-poll input[type="radio"]').count(), 2);
    const names = await page.evaluate(() => ({
      popup: [...document.querySelectorAll('div.z-\\[120\\] .helper-poll input')].map(n => n.name),
      bell: [...document.querySelectorAll('div.z-\\[110\\] .helper-poll input')].map(n => n.name),
    }));
    assert.ok(names.popup.length && new Set(names.popup).size === 1, 'one radio group inside the popup card');
    assert.ok(names.bell.length && new Set(names.bell).size === 1, 'one radio group inside the bell card');
    assert.notEqual(names.popup[0], names.bell[0], 'the two cards never share a radio group');
    await page.locator('div.z-\\[120\\] .helper-poll input[type="radio"]').first().check();
    assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll('div.z-\\[110\\] .helper-poll input')].map(n => n.checked)), [false, false], 'checking in the popup never deselects or selects in the bell card');
    await page.evaluate(() => fixture.closeOverlays());
    checks.push('same poll in popup and bell keeps independent radio groups');

    /* ============ 4. Identity switch: teardown, restore, re-read; late answers discarded. ============ */
    await page.evaluate(content => fixture.popup({ content }), `旧投票：\n\n${linkOf(closedPoll.id)}`);
    await popupCard.waitFor();
    await popupCard.locator('.helper-poll-count').first().waitFor();
    const closedReads = () => calls.filter(c => c.method === 'GET' && c.path === `/_helper/api/native/polls/${closedPoll.id}`).length;
    const beforeSwitch = closedReads();
    // The admin's vote was the first option; the user's vote is the second one. Waiting for
    // that mark proves the card was torn down and re-read under the new identity.
    assert.equal(await popupCard.locator('.helper-poll-option').nth(0).evaluate(node => node.classList.contains('mine')), true, 'the admin card shows the admin vote first');
    await page.evaluate(() => fixture.identity('user-jwt'));
    await frames();
    await popupCard.locator('.helper-poll-option.mine').first().waitFor();
    await page.waitForFunction(() => {
      const rows = document.querySelectorAll('div.z-\\[120\\] .helper-poll .helper-poll-option');
      return rows.length >= 2 && !rows[0].classList.contains('mine') && rows[1].classList.contains('mine');
    });
    assert.equal(closedReads(), beforeSwitch + 1, 'identity switch re-reads with the new session');
    assert.equal(calls.filter(c => c.path === `/_helper/api/native/polls/${closedPoll.id}`).at(-1).authorization, 'Bearer user-jwt', 'the re-read carries the new token');
    checks.push('identity switch re-reads poll state');
    // Back to admin; now cover the late-answer race on the single-choice poll.
    await page.evaluate(() => fixture.identity('admin-jwt'));
    await frames();
    const race = addPoll({ question: '竞态测试投票', options: ['一', '二'], announcement_id: 42 });
    control.hold.add(race.id);
    await page.evaluate(content => fixture.popup({ content }), `竞态：\n\n${linkOf(race.id)}`);
    await frames();
    await page.locator('div.z-\\[120\\] .helper-poll-mount .helper-poll-note').waitFor(); // loading state only
    await page.evaluate(() => fixture.identity('user-jwt'));
    await frames();
    control.hold.delete(race.id);
    control.release(race.id); // answers the admin read first, then the user read
    await popupCard.waitFor();
    assert.equal(await page.locator('div.z-\\[120\\] .helper-poll').count(), 1, 'the late admin answer never lands a second card');
    assert.equal(await popupCard.locator('input[type="radio"]').count(), 2, 'the surviving card is the new identity, still votable');
    assert.equal(calls.filter(c => c.path === `/_helper/api/native/polls/${race.id}`).length, 2, 'both identities read, only the current one painted');
    checks.push('late answer after identity switch is discarded');

    /* ============ 5. Degradation: wrong places, wrong shapes, unknown DOM. ============ */
    // Payment help markdown is not an announcement.
    const userReadsBeforeDegrade = calls.filter(c => c.method === 'GET' && /\/native\/polls\/[0-9a-f]{32}$/.test(c.path)).length;
    await page.evaluate(content => fixture.paymentHelp({ content }), `支付说明\n\n${linkOf(single.id)}`);
    await frames();
    assert.equal(await page.locator('.helper-poll').count(), 0, 'payment markdown is never enhanced');
    // A link with different text or embedded in a sentence is left alone.
    await page.evaluate(content => fixture.popup({ content }), `行内 [参与投票](/custom/sub2api-helper-polls?poll=${single.id}) 不是独立行`);
    await frames();
    assert.equal(await page.locator('.helper-poll').count(), 0, 'an inline link inside text stays a link');
    await page.evaluate(id => {
      const md = `独立行但文字不对\n\n[点击这里投票](/custom/sub2api-helper-polls?poll=${id})`;
      fixture.popup({ content: md });
    }, single.id);
    await frames();
    assert.equal(await page.locator('.helper-poll').count(), 0, 'a link with different text stays a link');
    assert.equal(await page.locator(`div.z-\\[120\\] a[href^="/custom/sub2api-helper-polls"]`).evaluateAll(as => as.filter(a => !a.classList.contains('helper-poll-gone')).length), 1, 'the differently-worded link stays visible');
    // Single-newline separation IS a standalone line: the backend accepts the source line
    // (the marker alone on its line), and marked renders it as a <br> inside one paragraph.
    // The card must enhance while the text on the line above stays visible.
    await page.evaluate(id => {
      fixture.popup({ content: `上一行文字\n[参与投票](/custom/sub2api-helper-polls?poll=${id})` });
    }, single.id);
    await frames();
    await page.locator('div.z-\\[120\\] .helper-poll').waitFor();
    assert.equal(await page.locator('div.z-\\[120\\] .helper-poll').count(), 1, 'a marker on its own single-newline line is enhanced');
    const sharedState = await page.evaluate(id => {
      const anchor = document.querySelector(`div.z-\\[120\\] a[href="/custom/sub2api-helper-polls?poll=${id}"]`);
      const paragraph = anchor?.closest('p');
      return {
        anchorHidden: anchor?.classList.contains('helper-poll-gone') === true,
        textVisible: Boolean(paragraph) && getComputedStyle(paragraph).display !== 'none' && (paragraph.textContent || '').includes('上一行文字'),
        breaksHidden: [...(paragraph?.querySelectorAll('br') || [])].every(br => br.classList.contains('helper-poll-gone')),
      };
    }, single.id);
    assert.equal(sharedState.anchorHidden, true, 'the enhanced single-newline link is hidden');
    assert.equal(sharedState.textVisible, true, 'the text sharing the paragraph stays visible');
    assert.equal(sharedState.breaksHidden, true, 'the separating break does not leave a blank line');
    const readsAfterShared = calls.filter(c => c.method === 'GET' && /\/native\/polls\/[0-9a-f]{32}$/.test(c.path)).length;
    assert.equal(readsAfterShared, userReadsBeforeDegrade + 1, 'the one legitimate enhancement reads once');
    // An unrecognized popup layout (no known dismiss icon) is skipped entirely.
    await page.evaluate(content => fixture.popup({ content, icon: 'none' }), `投票\n\n${linkOf(single.id)}`);
    await frames();
    assert.equal(await page.locator('.helper-poll').count(), 0, 'unknown popup chrome is never guessed');
    // The bell list (z-[100]) is not the detail modal.
    await page.evaluate(content => fixture.bellList({ content }), `列表\n\n${linkOf(single.id)}`);
    await frames();
    assert.equal(await page.locator('.helper-poll').count(), 0, 'the bell list is never enhanced');
    assert.equal(calls.filter(c => c.method === 'GET' && /\/native\/polls\/[0-9a-f]{32}$/.test(c.path)).length, readsAfterShared, 'no extra user reads for degraded content');
    checks.push('degradation: payment, inline, wrong text, single-newline standalone, unknown chrome, bell list');

    // A failing read keeps the original link usable and offers an explicit retry.
    const gone = addPoll({ question: '不存在的投票', options: ['一', '二'], announcement_id: 42 });
    polls.delete(gone.id); // bound upstream but unknown to the helper
    await page.evaluate(content => fixture.popup({ content }), `失效投票\n\n${linkOf(gone.id)}`);
    await frames();
    const fallback = page.locator('div.z-\\[120\\] .helper-poll-fallback');
    await fallback.waitFor();
    await fallback.getByText('投票不存在或已结束', { exact: true }).waitFor();
    assert.equal(await page.evaluate(id => {
      const anchor = document.querySelector(`a[href="/custom/sub2api-helper-polls?poll=${id}"]`);
      return anchor && !anchor.classList.contains('helper-poll-gone');
    }, gone.id), true, 'a failed read keeps the original link visible');
    const failureReads = () => calls.filter(c => c.method === 'GET' && c.path === `/_helper/api/native/polls/${gone.id}`).length;
    assert.equal(failureReads(), 1);
    await page.evaluate(() => { fixture.scanNow(); fixture.scanNow(); });
    await frames();
    assert.equal(failureReads(), 1, 'a failed read is not retried by scans');
    // Manual retry still fails but is wired; restore the poll and retry succeeds.
    polls.set(gone.id, gone);
    await fallback.getByRole('button', { name: '重试', exact: true }).click();
    await page.locator('div.z-\\[120\\] .helper-poll input[type="radio"]').first().waitFor();
    assert.equal(failureReads(), 2, 'the explicit retry reads again');
    checks.push('failed read keeps the link, no retry loop, manual retry works');

    /* ============ 5b. Robustness: late deadline, hostile text, dark mode, small screens. ============ */
    // The deadline passes while the card sits open: clicking submit must not vote, the card
    // must repaint into its closed state. This is the client-side re-check; the server would
    // refuse a late vote anyway.
    const ticking = addPoll({ question: '截止竞态投票', options: ['赞成', '反对'], closes_at: new Date(Date.now() + 1600).toISOString(), announcement_id: 42 });
    await page.evaluate(content => fixture.popup({ content }), `竞态\n\n${linkOf(ticking.id)}`);
    await popupCard.waitFor();
    await popupCard.locator('input[type="radio"]').first().check();
    await page.waitForTimeout(1900);
    const tickingVotes = () => calls.filter(c => c.method === 'POST' && c.path === `/_helper/api/native/polls/${ticking.id}/vote`).length;
    await popupCard.getByRole('button', { name: '提交投票', exact: true }).click();
    await popupCard.getByText('投票已截止。', { exact: true }).waitFor();
    assert.equal(tickingVotes(), 0, 'a vote after the visible deadline never leaves the browser');
    assert.equal(await popupCard.locator('input').count(), 0, 'the repainted card is no longer votable');
    checks.push('deadline at click time repaints instead of voting');

    // Hostile question and option text: everything lands as plain text nodes, never as markup.
    const evilText = '<img src=x onerror="window.__pollXss=1"><script>window.__pollXss=1</script>';
    const xss = addPoll({ question: evilText, options: [evilText, '正常选项'], announcement_id: 42 });
    await page.evaluate(content => fixture.popup({ content }), `注入\n\n${linkOf(xss.id)}`);
    await popupCard.waitFor();
    await popupCard.locator('input[type="radio"]').first().waitFor();
    assert.equal(await popupCard.locator('.helper-poll-question').textContent(), evilText, 'the question renders verbatim as text');
    assert.equal(await page.evaluate(() => Boolean(document.querySelector('div.z-\\[120\\] .helper-poll img, div.z-\\[120\\] .helper-poll script'))), false, 'no markup is ever parsed from poll data');
    assert.equal(await page.evaluate(() => window.__pollXss || 0), 0, 'no injected handler ran');
    checks.push('hostile question text stays inert text');

    // Dark mode: the card switches to its dark surface instead of keeping the light one.
    await page.evaluate(() => document.documentElement.classList.add('dark'));
    await frames();
    const darkBg = await page.evaluate(() => getComputedStyle(document.querySelector('div.z-\\[120\\] .helper-poll')).backgroundColor);
    assert.notEqual(darkBg, 'rgb(255, 255, 255)', 'the card is not the light surface in dark mode');
    assert.match(darkBg, /rgba?\(/, 'the dark surface is a real color');
    await page.evaluate(() => document.documentElement.classList.remove('dark'));
    await frames();
    const lightBg = await page.evaluate(() => getComputedStyle(document.querySelector('div.z-\\[120\\] .helper-poll')).backgroundColor);
    assert.equal(lightBg, 'rgb(255, 255, 255)', 'the card is the light surface again after dark mode ends');
    checks.push('dark mode restyles the card and restores');

    // Phone width: the card fits the viewport and the announcement scroll body does not
    // grow horizontal overflow.
    await page.setViewportSize({ width: 390, height: 844 });
    await page.evaluate(content => fixture.popup({ content }), `手机\n\n${linkOf(xss.id)}`);
    await popupCard.waitFor();
    await popupCard.locator('input[type="radio"]').first().waitFor();
    const mobileFit = await page.evaluate(() => {
      const card = document.querySelector('div.z-\\[120\\] .helper-poll');
      const rect = card.getBoundingClientRect();
      const scroll = document.querySelector('div.z-\\[120\\] .max-h-\\[50vh\\]');
      return { left: rect.left, right: rect.right, width: window.innerWidth, scrollOverflow: scroll.scrollWidth - scroll.clientWidth };
    });
    assert.ok(mobileFit.left >= -1 && mobileFit.right <= mobileFit.width + 1, `the card fits the phone viewport: ${JSON.stringify(mobileFit)}`);
    assert.ok(mobileFit.scrollOverflow <= 1, 'no horizontal overflow inside the announcement body');
    await page.setViewportSize({ width: 1280, height: 900 });
    checks.push('mobile viewport fits without horizontal overflow');

    // The true no-injection experience: a visitor without the script (blocked or old
    // deployment) sees the plain link, intact and navigable — the documented fallback.
    const plain = await browser.newPage({ viewport: { width: 1280, height: 900 }, locale: 'zh-CN' });
    plain.on('pageerror', error => errors.push('plain: ' + error.message));
    await plain.goto(origin + '/noinject');
    await plain.evaluate(content => fixture.popup({ content }), `降级\n\n${linkOf(single.id)}`);
    await plain.waitForTimeout(250);
    const plainState = await plain.evaluate(id => ({
      helperPresent: typeof window.helperPolls !== 'undefined',
      cards: document.querySelectorAll('.helper-poll, .helper-poll-mount').length,
      href: document.querySelector(`a[href^="/custom/sub2api-helper-polls"]`)?.getAttribute('href') || '',
      visible: Boolean(document.querySelector(`a[href^="/custom/sub2api-helper-polls"]`)?.offsetParent),
    }), single.id);
    assert.equal(plainState.helperPresent, false, 'the no-injection page really has no component');
    assert.equal(plainState.cards, 0, 'no enhancement without the script');
    assert.equal(plainState.href, `/custom/sub2api-helper-polls?poll=${single.id}`, 'the plain link keeps its exact target');
    assert.equal(plainState.visible, true, 'the plain link is visible');
    const readsBeforeNav = calls.filter(c => /\/native\/polls\//.test(c.path)).length;
    await Promise.all([
      plain.waitForURL(`**/custom/sub2api-helper-polls?poll=${single.id}`, { timeout: 4000 }),
      plain.locator(`a[href="/custom/sub2api-helper-polls?poll=${single.id}"]`).click(),
    ]);
    assert.equal(calls.filter(c => /\/native\/polls\//.test(c.path)).length, readsBeforeNav, 'the plain page makes no poll api calls');
    await plain.close();
    checks.push('no-injection page keeps the plain link working');
    await page.evaluate(() => fixture.closeOverlays());
    await frames();

    // Without injection the link is the whole experience (regression guard for the fallback).
    await page.evaluate(() => fixture.clearPage());
    await frames();
    const plainScans = await page.evaluate(() => fixture.scans());
    await page.waitForTimeout(150);
    assert.equal(await page.evaluate(() => fixture.scans()) - plainScans <= 2, true, 'an empty page does not scan-loop');

    /* ============ 6. Portal list: visible polls, focus, portal vote. ============ */
    await page.evaluate(() => fixture.identity('admin-jwt'));
    await page.evaluate(() => fixture.clearPage());
    await frames();
    const portalResult = await page.evaluate(async ids => {
      const container = document.createElement('div');
      document.getElementById('app').replaceChildren(container);
      const request = async (endpoint, method = 'GET', body) => {
        const response = await fetch(`/_helper/api/portal${endpoint}`, {
          method, credentials: 'omit', redirect: 'error',
          headers: { Authorization: 'Bearer admin-jwt', ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}) },
          ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
        });
        const data = await response.json().catch(() => null);
        if (!response.ok) throw Object.assign(new Error(data?.detail || `请求失败 (${response.status})`), { status: response.status });
        return data;
      };
      await window.helperPolls.portal(container, request, ids.focus);
      return {
        cards: container.querySelectorAll('.helper-poll').length,
        focused: container.querySelectorAll('.helper-poll-focused').length,
        questions: [...container.querySelectorAll('.helper-poll-question')].map(n => n.textContent),
        draftVisible: container.textContent.includes('未发布的草稿'),
        focusedQuestion: container.querySelector('.helper-poll-focused .helper-poll-question')?.textContent || '',
      };
    }, { focus: multi.id });
    assert.ok(portalResult.cards >= 4, 'published polls are listed');
    assert.equal(portalResult.focused, 1, 'the deep-linked poll is focused');
    assert.equal(portalResult.focusedQuestion, '团建地点投票', 'focus lands on the right card');
    assert.equal(portalResult.draftVisible, false, 'unpublished drafts are not in the portal list');
    // Vote through the portal contract on the single-choice poll (as a fresh portal person).
    const portalVote = await page.evaluate(async id => {
      const container = document.querySelector('#app > div');
      const card = [...container.querySelectorAll('.helper-poll')].find(n => n.textContent.includes('你更喜欢哪个时段？'));
      card.querySelectorAll('input[type="radio"]')[0].click();
      card.querySelector('.helper-poll-submit').click();
      await new Promise(done => setTimeout(done, 300));
      return { mine: card.querySelectorAll('.helper-poll-option.mine').length, note: card.textContent.includes('你已参与投票') };
    }, single.id);
    assert.equal(portalVote.mine, 1, 'the portal vote marks the choice');
    assert.equal(portalVote.note, true, 'the portal card confirms the vote');
    const portalPosts = calls.filter(c => c.method === 'POST' && c.path === `/_helper/api/portal/polls/${single.id}/vote`);
    assert.equal(portalPosts.length, 1);
    assert.deepEqual(portalPosts[0].body, { choices: [0], revision: 3 }, 'portal votes carry choices and revision');
    checks.push('portal list, deep-link focus, portal vote');

    /* ============ 7. Console management: totals, close, draft cleanup, failure. ============ */
    const manageResult = await page.evaluate(async ids => {
      const container = document.createElement('div');
      document.getElementById('app').replaceChildren(container);
      const api = async (path, method = 'GET', body) => {
        const response = await fetch(`/_helper/api/admin${path}`, {
          method, credentials: 'omit', redirect: 'error',
          headers: { Authorization: 'Bearer console-token', ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}) },
          ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
        });
        const data = await response.json().catch(() => null);
        if (!response.ok) throw Object.assign(new Error(data?.detail || `请求失败 (${response.status})`), { status: response.status });
        return data;
      };
      window.helperPolls.manage(container, api);
      await new Promise(done => setTimeout(done, 400));
      const rowOf = id => container.querySelector(`.helper-poll-manage-item[data-poll-id="${id}"]`);
      return {
        rows: container.querySelectorAll('.helper-poll-manage-item').length,
        draftRow: Boolean(rowOf(ids.draft)),
        draftHasDelete: rowOf(ids.draft) ? [...rowOf(ids.draft).querySelectorAll('button')].some(b => b.textContent === '清理草稿') : false,
        publishedHasDelete: rowOf(ids.single) ? [...rowOf(ids.single).querySelectorAll('button')].some(b => b.textContent === '清理草稿') : false,
        countsShown: rowOf(ids.single)?.textContent.includes('票 · ') === true,
        votersShown: rowOf(ids.single)?.textContent.includes('人参与') === true,
      };
    }, { draft: draftSeed.id, single: single.id });
    assert.ok(manageResult.rows >= 5, 'the management list includes every poll');
    assert.equal(manageResult.draftHasDelete, true, 'draft rows offer cleanup in the console');
    assert.equal(manageResult.publishedHasDelete, false, 'published polls are never offered for deletion');
    assert.equal(manageResult.countsShown, true, 'admin rows show per-option totals');
    assert.equal(manageResult.votersShown, true, 'admin rows show the voter count');
    // Close the multi-choice poll from the console: armed confirm, revision body, row updates.
    const multiClose = await page.evaluate(async id => {
      const container = document.querySelector('#app > div');
      const row = () => container.querySelector(`.helper-poll-manage-item[data-poll-id="${id}"]`);
      const button = [...row().querySelectorAll('button')].find(b => b.textContent === '提前关闭');
      button.click();
      await new Promise(done => setTimeout(done, 50));
      const armed = [...row().querySelectorAll('button')].find(b => b.textContent === '确认关闭？');
      if (!armed) return { armed: false };
      armed.click();
      await new Promise(done => setTimeout(done, 300));
      return { armed: true, closedBadge: row().textContent.includes('已关闭'), stillOpen: [...row().querySelectorAll('button')].some(b => b.textContent === '提前关闭') };
    }, multi.id);
    assert.equal(multiClose.armed, true, 'console close is two-step');
    assert.equal(multiClose.closedBadge, true, 'the row shows closed after confirm');
    assert.equal(multiClose.stillOpen, false, 'a closed poll offers no close button');
    const consoleCloses = calls.filter(c => c.method === 'POST' && c.path === `/_helper/api/admin/polls/${multi.id}/close`);
    assert.equal(consoleCloses.length, 1);
    assert.deepEqual(consoleCloses[0].body, { revision: 2 }, 'console close carries the revision');
    // A failed close keeps the row usable, shows the error and changes nothing server-side.
    control.failNextClose = true;
    const failClose = await page.evaluate(async id => {
      const container = document.querySelector('#app > div');
      const row = () => container.querySelector(`.helper-poll-manage-item[data-poll-id="${id}"]`);
      const button = [...row().querySelectorAll('button')].find(b => b.textContent === '提前关闭');
      if (!button) return { skipped: true };
      button.click();
      await new Promise(done => setTimeout(done, 80));
      [...row().querySelectorAll('button')].find(b => b.textContent === '确认关闭？')?.click();
      await new Promise(done => setTimeout(done, 350));
      return {
        error: container.textContent.includes('模拟关闭失败'),
        stillOpen: [...row().querySelectorAll('button')].some(b => b.textContent === '提前关闭'),
      };
    }, race.id);
    assert.equal(failClose.error, true, 'a failed close shows the server error');
    assert.equal(failClose.stillOpen, true, 'a failed close leaves the poll open and actionable');
    assert.equal(polls.get(race.id).closed, false, 'a failed close never closes the poll');
    // Draft cleanup through the console removes the row after the armed confirm.
    const cleanup = await page.evaluate(async id => {
      const container = document.querySelector('#app > div');
      const row = () => container.querySelector(`.helper-poll-manage-item[data-poll-id="${id}"]`);
      const before = container.querySelectorAll('.helper-poll-manage-item').length;
      const button = [...row().querySelectorAll('button')].find(b => b.textContent === '清理草稿');
      button.click();
      await new Promise(done => setTimeout(done, 50));
      [...row().querySelectorAll('button')].find(b => b.textContent === '确认删除？').click();
      await new Promise(done => setTimeout(done, 300));
      return { before, after: container.querySelectorAll('.helper-poll-manage-item').length, gone: !row() };
    }, draftSeed.id);
    assert.equal(cleanup.gone, true, 'the cleaned draft row disappears');
    assert.equal(cleanup.after, cleanup.before - 1, 'exactly one row was removed');
    const consoleDeletes = calls.filter(c => c.method === 'DELETE' && c.path === `/_helper/api/admin/polls/${draftSeed.id}`);
    assert.equal(consoleDeletes.length, 1);
    assert.equal(consoleDeletes[0].body.revision, 1);
    assert.equal(polls.has(draftSeed.id), false);
    checks.push('console totals, armed close, draft cleanup');

    /* ============ 8. Quiet page: no scan loops, no polling. ============ */
    const networkBefore = calls.length;
    await page.waitForTimeout(400);
    assert.equal(calls.length, networkBefore, 'idle scans make no network requests');
    assert.deepEqual(errors, [], 'no page errors');
    console.log(JSON.stringify({ passed: true, screenshots: directory, apiCalls: calls.length, checks }, null, 2));
  } finally { await browser.close(); await new Promise(resolve => server.close(resolve)); }
})().catch(error => { console.error(error); process.exitCode = 1; });
