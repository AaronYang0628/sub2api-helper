/* Offline regression for saved group records, explicit editing and shared jobs. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const { chromium } = createRequire(path.join(root, 'ui/package.json'))(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');
const malicious = '<img src=x onerror=window.PWNED=1>';
const configs = new Map([
  [1, { config_id: 1, group_id: 1, name: malicious, model: 'old-model', key_id: 10, api_format: 'chat', interval_minutes: 30, enabled: false, prompt: '只返回完整 SVG 作品。', running: false }],
  [2, { config_id: 2, group_id: 2, name: '已撤销 Key 的分组', model: 'kept-model', key_id: 20, api_format: 'responses', reasoning_effort: 'high', interval_minutes: 30, enabled: true, prompt: '保留的创作提示词', running: false }],
  // Pairs only an older release could have saved: a stored ``none`` beside ``default`` on one setup.
  // Like the real API, the fixture reports the converted level and names the conflict instead of ``none``.
  [61, { config_id: 61, group_id: 1, name: '旧关闭档位', model: 'legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'none', interval_minutes: 30, enabled: true, running: false }],
  [62, { config_id: 62, group_id: 1, name: '同组默认档位', model: 'legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'default', interval_minutes: 30, enabled: true, running: false }],
  [63, { config_id: 63, group_id: 1, name: '待对比的旧档位', model: 'second-legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'none', interval_minutes: 30, enabled: false, running: false }],
  [64, { config_id: 64, group_id: 1, name: '待对比的默认档位', model: 'second-legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'default', interval_minutes: 30, enabled: false, running: false }],
  [65, { config_id: 65, group_id: 1, name: '待删除对照的旧档位', model: 'third-legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'none', interval_minutes: 30, enabled: false, running: false }],
  [66, { config_id: 66, group_id: 1, name: '待删除的对照配置', model: 'third-legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'default', interval_minutes: 30, enabled: false, running: false }],
]);
const upstreamGroups = [1, 2, 3, 4].map(id => ({ id, name: `官方分组 ${id}`, platform: 'openai', status: 'active' }));
let keys = [{ id: 10, name: 'Primary team key', group_id: 1, group_name: '第一组' }, { id: 30, name: 'New group key', group_id: 3, group_name: '第三组' }];
const writes = [], errors = [], logRequests = [];
const CONFLICT = others => `旧的「关闭」思考强度现按「默认」使用，与同分组配置 ${others.map(value => `#${value}`).join('、')} 的模型、Key、接口格式和档位重复；请为其中一个配置选择不同思考强度后再生成`;
const ROUND_CONFLICT = config => `同题对比中的配置 #${config} 因旧的「关闭」思考强度按「默认」使用而与同分组配置重复；请调整参测配置，或为其选择不同思考强度后再生成`;
const DUPLICATE = '该分组已有相同模型、Key、接口格式和思考力度的配置';
// Mirror helper/gallery.py: the converted level, the sibling it equals, and duplicates compared after conversion.
const effortOf = group => group.reasoning_effort === 'none' ? 'default' : (group.reasoning_effort ?? 'default');
const sameSetup = (a, b) => a !== b && a.group_id === b.group_id && ['model', 'key_id', 'api_format'].every(key => a[key] === b[key]) && effortOf(a) === effortOf(b);
const conflictsOf = group => group.reasoning_effort === 'none' ? [...configs.values()].filter(other => sameSetup(other, group)).map(other => other.config_id) : [];
const servedGroup = group => ({ ...group, reasoning_effort: effortOf(group), conflicts: conflictsOf(group), next_at: conflictsOf(group).length ? null : group.next_at ?? null });
// Like the real API: the saved switch stays, but a round that will be refused names the blocked
// participants and shows no next run.
const servedComparison = () => {
  if (!comparisonConfig) return null;
  const conflicts = comparisonConfig.config_ids.filter(configID => conflictsOf(configs.get(configID)).length);
  return { ...comparisonConfig, conflicts, next_at: conflicts.length ? null : comparisonConfig.next_at };
};
const failedLog = { id: 4, config_id: 2, group_id: 2, round_id: null, config_name: '保留配置', model: 'kept-model', api_format: 'responses', reasoning_effort: 'high',
  created_at: '2026-11-19T05:00:00Z', finished_at: '2026-11-19T05:00:01Z', latency_ms: 1000, status: 'failed', error: '模型服务暂不可用', diagnostic: 'http=503',
  summary: { status: 503, type: 'server_error', code: 'busy', message: '服务繁忙，请稍后再试。', request_id: 'req-log-4', retry_after: 10, elapsed_ms: 980 } };
const otherLog = { ...failedLog, config_id: 1, group_id: 1, config_name: '第一组', model: 'old-model', api_format: 'chat', reasoning_effort: 'default', summary: null, diagnostic: null, error: null };
// If a log response lacks a name or interface, the panel must not guess them.
const legacyLog = { ...otherLog, id: 0, config_name: null, api_format: null, status: 'failed', error: '生成失败，请检查模型、Key 权限或服务连接', diagnostic: 'lookup status=403' };
const logItems = [failedLog, { ...otherLog, id: 3, status: 'success' }, { ...otherLog, id: 2, error: '生成已中断，结果未确认，本次请求不会自动重试' },
  { ...otherLog, id: 1, status: 'running', finished_at: null, latency_ms: null }, legacyLog];
configs.get(2).last_error = failedLog.error;
let failLogs = false, failEarlier = false;
let nextConfigID = 51, rejectDelete = false, holdRun = null, rejectPause = false;
let failCatalog = false, failOptions = false, keyError = null, runReads = 0, rejectSave = false;
let comparisonConfig = null, comparisonRound = null, comparisonReads = 0, rejectComparison = false;
let roundSequence = 100, autoFinishRound = true, holdStop = null;
const member = configID => comparisonConfig?.config_ids.includes(configID) || false;
function detail(configID) { return { group: { ...servedGroup(configs.get(configID)), comparison_member: member(configID) }, stats: { success_24h: 1, failed_24h: 0, total: 1 }, works: configID === 2 ? [failedLog] : [] }; }
// Like the real API: ``none`` is refused before the Key is read, and setups are compared after conversion.
const noneSubmitted = body => body.reasoning_effort === 'none';
const duplicateSubmitted = (body, current) => ['model', 'key_id', 'api_format', 'reasoning_effort'].some(key => key in body)
  && [...configs.values()].some(other => other !== current && other.group_id === (current ?? body).group_id && ['model', 'key_id', 'api_format'].every(key => other[key] === body[key]) && effortOf(other) === body.reasoning_effort);
const fixture = `
Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{if(window.COPY_FAILS)throw new Error('denied');window.COPIED=text}}});
const execCopy=document.execCommand.bind(document);document.execCommand=command=>command==='copy'&&window.COPY_FAILS?false:execCopy(command);
window.helperGallery=(container)=>{ window.VIEW_CREATED=true;container.textContent='最近生成的作品';return {ready:Promise.resolve(),refresh(){window.VIEW_REFRESHES=(window.VIEW_REFRESHES||0)+1},focusSource(id){window.VIEW_SOURCE=id},destroy(){window.VIEW_DESTROYED=true}} };
const request=async(path,method='GET',data)=>{const response=await fetch('/_helper/api/admin'+path,{method,headers:{'Content-Type':'application/json'},...(data===undefined?{}:{body:JSON.stringify(data)})});const body=await response.json();if(!response.ok)throw new Error(body.detail);return body};
window.controller=helperGalleryAdmin(document.getElementById('admin'),{request});
`;
(async () => {
  const screenshots = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-gallery-admin-'));
  const capture = async (page, name) => page.screenshot({ path: path.join(screenshots, name), fullPage: true });
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (url.pathname.startsWith('/_helper/api/')) {
      let raw = ''; for await (const part of req) raw += part;
      const body = raw ? JSON.parse(raw) : undefined;
      const match = url.pathname.match(/^\/_helper\/api\/admin\/gallery\/configs\/(\d+)(\/run|\/pause)?$/);
      let output, status = 200;
      if (url.pathname === '/_helper/api/admin/gallery') {
        if (failCatalog) { status = 503; output = { detail: '已保存分组目录暂不可用，请稍后刷新。' }; }
        else output = { groups: [...configs.values()].map(group => ({ ...servedGroup(group), comparison_member: member(group.config_id) })), timezone: 'Asia/Shanghai', default_timeout_seconds: 300 };
      } else if (url.pathname === '/_helper/api/admin/gallery/logs') {
        const query = Object.fromEntries(url.searchParams); logRequests.push(query);
        if (failLogs || (failEarlier && query.before_id)) { status = 503; output = { detail: '记录暂时不可用。' }; }
        else {
          const matching = logItems.filter(row => (query.failures === 'false' || row.status === 'failed') && (!query.before_id || row.id < Number(query.before_id)) && (!query.config_id || row.config_id === Number(query.config_id)));
          const items = matching.slice(0, Math.min(2, Number(query.limit || 50)));
          output = { items, next_before_id: matching.length > items.length ? items.at(-1).id : null, timezone: 'Asia/Shanghai' };
        }
      } else if (url.pathname === '/_helper/api/admin/gallery/options') {
        if (failOptions) { status = 503; output = { detail: '分组与 Key 目录暂不可用。' }; }
        else output = { groups: upstreamGroups, keys: keyError ? [] : keys, group_error: null, key_error: keyError };
      } else if (req.method === 'POST' && /^\/_helper\/api\/admin\/gallery\/comparison\/rounds\/\d+\/stop$/.test(url.pathname)) {
        writes.push({ path: url.pathname, method: req.method, body });
        if (holdStop) await holdStop;
        if (!comparisonRound || !url.pathname.endsWith(`/rounds/${comparisonRound.id}/stop`)) {
          status = 409; output = { detail: '该轮次已不存在，请刷新后查看当前轮次' };
        } else {
          if (comparisonRound.status === 'running') {
            comparisonRound.status = 'interrupted'; comparisonConfig.running = false;
            for (const item of comparisonRound.items) if (['queued', 'running'].includes(item.status)) {
              item.status = 'interrupted'; configs.get(item.config_id).running = false;
            }
          }
          output = { config: servedComparison(), round: comparisonRound };
        }
      } else if (/^\/_helper\/api\/admin\/gallery\/comparison(?:\/(?:run|pause))?$/.test(url.pathname)) {
        if (req.method !== 'GET') writes.push({ path: url.pathname, method: req.method, body });
        // Like the real API: a timer or a round holding a blocked legacy config is refused before any work.
        const blockedMembers = (req.method === 'PUT' ? body.config_ids : comparisonConfig?.config_ids || []).filter(configID => conflictsOf(configs.get(configID)).length > 0);
        if (req.method === 'DELETE') comparisonConfig = null;
        else if (req.method === 'PUT' && body.enabled && blockedMembers.length) { status = 409; output = { detail: ROUND_CONFLICT(blockedMembers[0]) }; }
        else if (req.method === 'PUT') {
          if (rejectComparison) { status = 422; output = { detail: '同题设置暂时无法保存，请重试。' }; }
          else comparisonConfig = { ...body, next_at: body.enabled ? '2026-11-19T00:00:00Z' : null, running: false };
        } else if (url.pathname.endsWith('/pause')) comparisonConfig.enabled = false;
        else if (url.pathname.endsWith('/run') && blockedMembers.length) { status = 409; output = { detail: ROUND_CONFLICT(blockedMembers[0]) }; }
        else if (url.pathname.endsWith('/run')) {
          comparisonConfig.running = true; comparisonReads = 0;
          comparisonRound = { id: ++roundSequence, prompt: comparisonConfig.prompt, status: 'running', items: comparisonConfig.config_ids.map((configID, index) => ({ config_id: configID, group_id: configs.get(configID).group_id, name: configs.get(configID).name, model: configs.get(configID).model, status: index ? 'queued' : 'running' })) };
        } else if (autoFinishRound && comparisonRound?.status === 'running' && ++comparisonReads > 1) {
          comparisonRound.status = 'partial'; comparisonConfig.running = false;
          comparisonRound.items.forEach((item, index) => { item.status = index ? 'failed' : 'success'; });
        }
        output ??= { config: servedComparison(), round: comparisonRound, timezone: 'Asia/Shanghai' };
      } else if (url.pathname === '/_helper/api/admin/gallery/configs' && req.method === 'POST') {
        writes.push({ path: url.pathname, method: req.method, body });
        if (noneSubmitted(body)) { status = 422; output = { detail: [{ loc: ['body', 'reasoning_effort'], msg: 'Input should be one of the documented levels', type: 'literal_error' }] }; }
        else if (rejectSave) { status = 409; output = { detail: '所选 Key 已失效，请刷新后重试。' }; }
        else if (duplicateSubmitted(body, null)) { status = 409; output = { detail: DUPLICATE }; }
        else {
          const configID = nextConfigID++;
          configs.set(configID, { ...body, config_id: configID, running: false }); output = detail(configID);
        }
      } else if (match) {
        const configID = Number(match[1]);
        if (req.method !== 'GET') writes.push({ path: url.pathname, method: req.method, body });
        if (!configs.has(configID)) { status = 404; output = { detail: '配置不存在' }; }
        else if (req.method === 'DELETE') {
          if (rejectDelete) { status = 409; output = { detail: '正在生成，不能删除此配置。' }; }
          else {
            configs.delete(configID);
            if (comparisonRound) comparisonRound.items = comparisonRound.items.filter(item => item.config_id !== configID);
            output = { deleted: true };
          }
        } else if (req.method === 'PUT' && noneSubmitted(body)) { status = 422; output = { detail: [{ loc: ['body', 'reasoning_effort'], msg: 'Input should be one of the documented levels', type: 'literal_error' }] }; }
        else if (req.method === 'PUT') {
          if (rejectSave) { status = 422; output = { detail: '所选 Key 已失效，请刷新后重试。' }; }
          else if (duplicateSubmitted(body, configs.get(configID))) { status = 409; output = { detail: DUPLICATE }; }
          else { configs.set(configID, { ...configs.get(configID), ...body, config_id: configID }); output = detail(configID); }
        } else if (match[2] === '/pause') { if (rejectPause) { status = 503; output = { detail: '暂停失败，请稍后重试。' }; } else { configs.get(configID).enabled = false; output = detail(configID); } }
        else if (match[2] === '/run' && conflictsOf(configs.get(configID)).length) { status = 409; output = { detail: CONFLICT(conflictsOf(configs.get(configID))) }; }
        else if (match[2] === '/run') { if (holdRun) await holdRun; configs.get(configID).running = true; runReads = 0; output = { status: 'queued' }; }
        else {
          const group = configs.get(configID);
          if (!group) { status = 404; output = { detail: '分组未配置' }; }
          else { if (group.running && ++runReads > 1) group.running = false; output = detail(configID); }
        }
      } else { status = 404; output = { detail: 'Not found' }; }
      res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(output)); return;
    }
    if (url.pathname === '/fixture.js') { res.writeHead(200, { 'Content-Type': 'text/javascript' }); res.end(fixture); return; }
    if (url.pathname.startsWith('/_helper/static/')) {
      const file = path.join(root, 'helper/static', path.basename(url.pathname));
      res.writeHead(200, { 'Content-Type': file.endsWith('.js') ? 'text/javascript' : 'text/css' }); res.end(await fs.readFile(file)); return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html', 'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'" });
    res.end('<!doctype html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,"><link rel="stylesheet" href="/_helper/static/style.css"><link rel="stylesheet" href="/_helper/static/gallery-admin.css"><script src="/_helper/static/icons.js" defer></script><script src="/_helper/static/gallery-admin.js" defer></script><script src="/fixture.js" defer></script></head><body class="embedded"><main id="admin" class="embed-shell"></main></body></html>');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1100 }, locale: 'zh-CN' });
    page.on('pageerror', error => errors.push(error.message)); let acceptDialog = true, lastDialog = '';
    page.on('dialog', dialog => { lastDialog = dialog.message(); return acceptDialog ? dialog.accept() : dialog.dismiss(); });
    const card = groupID => page.locator(`[data-gallery-group-id="${groupID}"]`);
    const row = configID => page.locator(`[data-gallery-config-id="${configID}"]`);
    const edit = async configID => { await row(configID).getByRole('button', { name: /^编辑配置 / }).click(); await page.locator('[name=gallery_model]').waitFor(); };
    const close = async () => page.getByRole('button', { name: '关闭编辑', exact: true }).click();
    await page.goto(`http://127.0.0.1:${server.address().port}/_helper/setup`);
    await row(1).waitFor(); assert.equal(await page.locator('[data-gallery-group-id]').count(), 2);
    assert.equal(await page.locator('[name=gallery_model]').count(), 0, 'persisted records do not auto-open a form');
    assert.equal(await page.evaluate(() => window.VIEW_CREATED), undefined, 'work grid stays collapsed until requested');
    assert.match(await row(1).innerText(), /old-model/); assert.match(await row(1).innerText(), /Primary team key/); assert.match(await row(1).innerText(), /默认/);
    assert.match(await row(2).innerText(), /高/); assert.equal(await page.evaluate(() => window.PWNED), undefined); assert.equal(await page.locator('#admin img').count(), 0);
    await capture(page, 'saved-groups.png');
    // ``none`` is retired: never offered, never submitted. A stored legacy ``none`` is shown and used as
    // the default. One whose converted setup equals a sibling's is kept with its history but never run.
    const effortOptions = () => page.locator('[name=gallery_reasoning_effort] option').evaluateAll(nodes => nodes.map(node => [node.value, node.textContent]));
    const runButton = configID => row(configID).getByRole('button', { name: '生成一轮', exact: true });
    const formRun = () => page.locator('.helper-gallery-admin-form').getByRole('button', { name: '生成一轮', exact: true });
    assert.match(await row(61).innerText(), /默认/); assert.doesNotMatch(await row(61).innerText(), /无/); assert.match(await row(61).innerText(), /档位重复/);
    assert.equal(await runButton(61).isDisabled(), true, 'a converted legacy setup equal to a sibling is never run');
    assert.match(await runButton(61).getAttribute('title'), /与配置 #62 重复/);
    assert.doesNotMatch(await row(62).innerText(), /档位重复/); assert.equal(await runButton(62).isDisabled(), false, 'the sibling it equals still runs');
    assert.doesNotMatch(await row(63).innerText(), /无/);
    await edit(61);
    assert.deepEqual(await effortOptions(), [['default', '默认'], ['minimal', '最低'], ['low', '低'], ['medium', '中'], ['high', '高'], ['xhigh', '超高'], ['max', '最高']], 'the retired level is not offered');
    assert.equal(await page.locator('[name=gallery_reasoning_effort]').inputValue(), 'default', 'a stored legacy ``none`` is offered as the default it runs as');
    await page.getByText('旧的「关闭」思考强度现按「默认」使用，与配置 #62 的模型、Key、接口格式和档位重复。此配置不会自动或手动生成，也不会参与同题轮次；请选择不同思考强度后保存。', { exact: true }).waitFor();
    assert.equal(await formRun().isDisabled(), true); assert.equal(await page.locator('[name=gallery_enabled]').isEnabled(), true, 'a running timer can still be switched off');
    await capture(page, 'legacy-none-conflict.png');
    // Saving the converted level again is an ordinary duplicate; the server message is shown as is.
    await page.getByRole('button', { name: '保存配置', exact: true }).click();
    await page.getByText('该分组已有相同模型、Key、接口格式和思考力度的配置', { exact: true }).waitFor();
    assert.equal(configs.get(61).reasoning_effort, 'none', 'a refused save leaves the stored setup untouched');
    assert.deepEqual(writes.at(-1).body, { name: '旧关闭档位', model: 'legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'default', interval_minutes: 30, timeout_seconds: null, enabled: true });
    // Choosing another level restores the configuration.
    await page.locator('[name=gallery_reasoning_effort]').selectOption('low'); await page.getByRole('button', { name: '保存配置', exact: true }).click(); await page.getByText('配置已保存。', { exact: true }).waitFor();
    assert.equal(configs.get(61).reasoning_effort, 'low'); assert.doesNotMatch(await row(61).innerText(), /档位重复/); assert.match(await row(61).innerText(), /低/);
    assert.equal(await runButton(61).isDisabled(), false);
    await edit(63); assert.equal(await formRun().isDisabled(), true); assert.equal(await page.locator('[name=gallery_enabled]').isDisabled(), true, 'a blocked config cannot switch its timer on'); await close();
    // The list-area success message of this block must not linger for the later save checks: a refresh clears it.
    await page.getByRole('button', { name: '刷新分组', exact: true }).click();
    await page.waitForFunction(() => [...document.querySelectorAll('button')].some(node => node.textContent.includes('刷新分组') && !node.disabled));
    const logs = page.locator('details.helper-gallery-logs'), failures = logs.getByLabel('仅看失败'), filter = logs.getByLabel('配置', { exact: true });
    const earlier = logs.getByRole('button', { name: '加载更早记录' });
    assert.equal(logRequests.length, 0, 'a closed log panel never queries history');
    await logs.locator('summary').click();
    const failedRow = logs.getByRole('row').filter({ hasText: '保留配置' });
    await failedRow.waitFor(); assert.equal(await failures.isChecked(), true);
    assert.equal(logRequests.at(-1).failures, 'true');
    assert.equal(await filter.locator('option[value="2"]').textContent(), '#2 · 已撤销 Key 的分组 · kept-model');
    assert.deepEqual(await logs.locator('th').allTextContents(), ['时间', '配置', '耗时', '结果', '类型 / 代码', '摘要', 'Request ID']);
    assert.match(await failedRow.innerText(), /kept-model · 高 · 当前接口 Responses/);
    assert.equal(await failedRow.locator('.pill.red').innerText(), '生成失败');
    assert.match(await failedRow.innerText(), /HTTP 503/); assert.match(await failedRow.innerText(), /server_error \/ busy/);
    assert.equal(await failedRow.getByText(failedLog.summary.message).getAttribute('title'), failedLog.summary.message);
    assert.equal(await failedRow.locator('code').innerText(), 'req-log-4');
    assert.equal(await logs.locator('.pill.amber').innerText(), '已中断');
    assert.equal(await logs.getByTitle('网关未返回可识别的错误体').innerText(), '—');
    await failedRow.getByRole('button', { name: '复制该条诊断' }).click();
    const copiedFailure = '[2026-11-19T05:00:00Z] 配置「保留配置」#2（分组 2） 模型 kept-model · 思考强度 高 · 当前接口 responses · 耗时 1000ms\n结果：失败 · HTTP 503 · type=server_error · code=busy · request_id=req-log-4\n原因：模型服务暂不可用\n摘要：服务繁忙，请稍后再试。\n诊断：http=503';
    assert.equal(await page.evaluate(() => window.COPIED), copiedFailure);
    // When both copy paths are denied, the row itself carries the whole diagnosis for manual selection.
    await page.evaluate(() => { window.COPY_FAILS = true; });
    await failedRow.getByRole('button', { name: '复制该条诊断' }).click(); await logs.getByText('复制失败，请手动选择并复制日志。').waitFor();
    const selectable = await failedRow.innerText();
    for (const part of ['生成失败', 'HTTP 503', 'server_error / busy', 'http=503', failedLog.error, failedLog.summary.message, 'req-log-4']) assert.ok(selectable.includes(part), `row text lacks ${part}`);
    await page.evaluate(() => { window.COPY_FAILS = false; });
    await failures.uncheck(); await logs.locator('.pill.green').waitFor();
    assert.equal(logRequests.at(-1).failures, 'false'); assert.equal(await logs.locator('tbody tr').count(), 2);
    // A failed later page keeps the loaded rows and the cursor, and the same click retries it.
    failEarlier = true; await earlier.click(); await logs.getByText('生成日志读取失败：记录暂时不可用。').waitFor();
    assert.equal(await logs.locator('tbody tr').count(), 2); assert.equal(logRequests.at(-1).before_id, '3');
    assert.equal(await earlier.isVisible(), true); assert.equal(await earlier.isEnabled(), true);
    failEarlier = false; await earlier.click(); await logs.locator('.pill.blue').waitFor();
    assert.equal(logRequests.at(-1).before_id, '3'); assert.equal(await logs.locator('tbody tr').count(), 4);
    await earlier.click(); const legacyRow = logs.getByRole('row').filter({ hasText: 'lookup status=403' }); await legacyRow.waitFor();
    assert.equal(await earlier.isVisible(), false); assert.equal(await logs.locator('tbody tr').count(), 5);
    assert.match(await legacyRow.innerText(), /未知[\s\S]*old-model · 默认 · 当前接口 未知/, 'unknown name and interface are not borrowed from the current configuration');
    await logs.getByRole('button', { name: '复制全部失败' }).click();
    const blocks = (await page.evaluate(() => window.COPIED)).split('\n\n');
    assert.equal(blocks.length, 3); assert.equal(blocks[0], copiedFailure); assert.match(blocks[1], /结果：已中断\n/);
    assert.match(blocks[2], /配置「未知」#1[\s\S]*当前接口 未知[\s\S]*诊断：lookup status=403$/);
    await filter.selectOption('2'); await logs.getByText('最近 1 条 · 失败 1 条').waitFor();
    assert.equal(logRequests.at(-1).config_id, '2'); assert.equal(logRequests.at(-1).before_id, undefined);
    failLogs = true; await failures.check(); await logs.getByText('生成日志读取失败：记录暂时不可用。').waitFor();
    assert.equal(await logs.locator('table').count(), 0, 'a 503 does not display the previous table');
    failLogs = false; await filter.selectOption(''); await failedRow.waitFor();
    await edit(1); const model = page.locator('[name=gallery_model]');
    assert.equal(await model.inputValue(), 'old-model'); assert.equal(await page.locator('[name=gallery_reasoning_effort]').inputValue(), 'default');
    assert.equal(await page.locator('[name=gallery_prompt]').count(), 0);
    await page.getByText('生成会实际调用所选模型并消耗该分组 Key 的额度。单独生成使用「同题对比」已保存的统一提示词，未保存过时用默认提示词。', { exact: true }).waitFor();
    await model.fill('new-model'); await page.locator('[name=gallery_api_format]').selectOption('responses'); await page.locator('[name=gallery_reasoning_effort]').selectOption('xhigh');
    const timeoutControl = page.getByLabel('生成超时（秒）', { exact: false });
    assert.equal(await timeoutControl.inputValue(), '', 'old groups inherit server timeout');
    assert.equal(await timeoutControl.getAttribute('placeholder'), '默认 300 秒');
    const writesBeforeTimeout = writes.length;
    await timeoutControl.fill('29'); assert.equal(await timeoutControl.evaluate(node => node.checkValidity()), false);
    await timeoutControl.fill('901'); assert.equal(await timeoutControl.evaluate(node => node.checkValidity()), false);
    await timeoutControl.fill('600.5'); assert.equal(await timeoutControl.evaluate(node => node.checkValidity()), false);
    assert.equal(writes.length, writesBeforeTimeout);
    await timeoutControl.fill('600');
    await capture(page, 'group-timeout-600.png');
    await page.locator('[name=gallery_interval_minutes]').fill('45'); await page.getByRole('button', { name: '保存配置', exact: true }).click();
    await page.getByText('配置已保存。', { exact: true }).waitFor(); assert.equal(await page.locator('[name=gallery_model]').count(), 0);
    assert.deepEqual(writes.find(value => value.path === '/_helper/api/admin/gallery/configs/1' && value.method === 'PUT').body, { name: malicious, model: 'new-model', key_id: 10, api_format: 'responses', reasoning_effort: 'xhigh', interval_minutes: 45, timeout_seconds: 600, enabled: false });
    assert.match(await row(1).innerText(), /new-model/); assert.match(await row(1).innerText(), /超高/); assert.equal(configs.get(2).model, 'kept-model', 'editing one row preserves other persisted jobs');
    await edit(1); assert.equal(await timeoutControl.inputValue(), '600');
    await page.locator('[name=gallery_enabled]').check(); await page.getByText('自动生成已开启。', { exact: true }).waitFor();
    assert.equal(writes.at(-1).body.timeout_seconds, 600, 'enabling preserves group timeout');
    assert.equal('prompt' in writes.at(-1).body, false, 'enabling does not send legacy config prompts');
    const geometry = await page.locator('.helper-gallery-admin-form .helper-switch').evaluate(label => { const track=label.querySelector('.switch').getBoundingClientRect(),caption=label.lastElementChild.getBoundingClientRect();return {width:track.width,left:caption.left,right:track.right}; });
    assert(geometry.width >= 40 && geometry.left >= geometry.right, 'switch track and label must not overlap');
    await page.locator('[name=gallery_enabled]').uncheck(); await page.getByText('自动生成已暂停。', { exact: true }).waitFor();
    const priorLogReads = logRequests.length;
    await page.locator('.helper-gallery-admin-form').getByRole('button', { name: '生成一轮', exact: true }).click(); await page.getByText('本轮生成已结束，可在下方查看作品。', { exact: true }).waitFor({ timeout: 8000 });
    await failedRow.waitFor(); assert.equal(logRequests.length, priorLogReads + 1, 'the poll reloads open logs once when a config stops running');
    await logs.locator('summary').click();
    assert.equal(writes.filter(value => value.path.endsWith('/run')).length, 1); await close();
    const runsBeforeReset = writes.filter(value => value.path.endsWith('/run')).length;
    await edit(1); await timeoutControl.fill(''); await page.getByRole('button', { name: '保存配置', exact: true }).click();
    await page.getByText('配置已保存。', { exact: true }).waitFor();
    assert.equal(configs.get(1).timeout_seconds, null, 'clearing restores server default');
    assert.equal(writes.filter(value => value.path.endsWith('/run')).length, runsBeforeReset, 'timeout save never generates');
    await edit(1); assert.equal(await timeoutControl.inputValue(), ''); await close();
    await edit(2); assert.equal(await page.locator('.helper-gallery-admin-form .helper-gallery-admin-error').innerText(), '最近生成失败：模型服务暂不可用（诊断：http=503） · Request ID req-log-4');
    assert.equal(await page.getByRole('button', { name: '保存配置', exact: true }).isDisabled(), true); assert.equal(await page.locator('[name=gallery_enabled]').isEnabled(), true); await close();
    const originalFailure = { ...failedLog };
    Object.assign(failedLog, { reasoning_effort: 'medium', diagnostic: 'http=400', effort_hint: { key_id: 20, api_format: 'responses', levels: ['low','high','max'] } });
    await edit(2);
    const advice = page.locator('.helper-gallery-admin-form .helper-gallery-admin-error');
    await advice.filter({ hasText: '本次请求为 medium；该次网关列出的档位：low、high、max' }).waitFor();
    assert.equal(await page.locator('[name=gallery_reasoning_effort]').inputValue(), 'high', 'failure does not change the saved effort');
    await model.fill('different-model'); assert.doesNotMatch(await advice.innerText(), /网关列出/);
    await model.fill('kept-model'); await page.locator('[name=gallery_api_format]').selectOption('chat');
    assert.doesNotMatch(await advice.innerText(), /网关列出/); await close();
    failedLog.api_format = 'chat'; // the joined current config changed; the request snapshot did not
    await logs.locator('summary').click(); await failedRow.getByText(/本次请求接口 Responses/).waitFor();
    await failedRow.getByRole('button', { name: '复制该条诊断' }).click();
    assert.match(await page.evaluate(() => window.COPIED), /本次请求接口 responses/);
    await logs.locator('summary').click();
    delete failedLog.effort_hint; Object.assign(failedLog, originalFailure);
    await row(2).getByRole('button', { name: '暂停', exact: true }).click(); await page.getByText('自动生成已暂停。', { exact: true }).waitFor(); assert.equal(configs.get(2).enabled, false);
    await page.getByRole('button', { name: '新增分组', exact: true }).click(); const picker = page.getByRole('combobox', { name: '选择要添加的分组', exact: true });
    assert.equal(await picker.locator('option[value="1"]').count(), 0, 'saved groups cannot be accidentally re-added'); await picker.selectOption('4');
    await page.locator('[name=gallery_model]').waitFor(); assert.equal(await page.locator('[name=gallery_name]').inputValue(), '官方分组 4'); assert.equal(await page.getByRole('button', { name: '保存配置', exact: true }).isDisabled(), true);
    await page.getByText('此分组尚无可用 API Key。', { exact: false }).waitFor(); await close(); assert.equal(configs.has(4), false);
    await page.getByRole('button', { name: '新增分组', exact: true }).click(); await picker.selectOption('3'); await page.locator('[name=gallery_model]').fill('new-group-model'); await page.locator('[name=gallery_reasoning_effort]').selectOption('medium');
    rejectSave = true; await page.getByRole('button', { name: '保存配置', exact: true }).click(); await page.getByText('所选 Key 已失效，请刷新后重试。', { exact: true }).waitFor(); assert.equal(await page.locator('[name=gallery_model]').inputValue(), 'new-group-model'); rejectSave = false;
    await page.getByRole('button', { name: '保存配置', exact: true }).click(); await page.getByText('配置已保存。', { exact: true }).waitFor(); assert.equal(configs.get(51).reasoning_effort, 'medium'); assert.equal(configs.get(51).enabled, false); assert.equal(await page.locator('[data-gallery-group-id]').count(), 3);
    assert.deepEqual([writes.at(-1).path, writes.at(-1).method, writes.at(-1).body.group_id], ['/_helper/api/admin/gallery/configs', 'POST', 3]);
    await card(1).getByRole('button', { name: '添加模型' }).click();
    assert.equal(await page.locator('[name=gallery_key_id]').inputValue(), '10');
    assert.equal(await page.locator('[name=gallery_key_id] option[value="30"]').count(), 0);
    await model.fill('same-group-model'); await page.getByRole('button', { name: '保存配置', exact: true }).click(); await row(52).waitFor();
    assert.equal(configs.get(52).group_id, 1); assert.equal(configs.get(52).key_id, 10);
    assert.equal(await card(1).locator('[data-gallery-config-id]').count(), 8);
    const slowPath = '**/_helper/api/admin/gallery/configs/1';
    let releaseDetail;
    await page.route(slowPath, route => { releaseDetail = () => route.fulfill({ json: detail(1) }); }, { times: 1 });
    const firstRequest = page.waitForRequest(request => request.url().endsWith('/gallery/configs/1'));
    await row(1).getByRole('button', { name: /^编辑配置 / }).click(); await firstRequest;
    await edit(52); const lateDetail = page.waitForResponse(response => response.url().endsWith('/gallery/configs/1'));
    await releaseDetail(); await (await lateDetail).finished();
    assert.equal(await model.inputValue(), 'same-group-model', 'late details cannot select a sibling config');
    await page.locator('[name=gallery_enabled]').check(); await page.getByText('自动生成已开启。', { exact: true }).waitFor();
    assert.equal(configs.get(1).enabled, false); assert.equal(configs.get(52).enabled, true);
    await row(52).getByRole('button', { name: '暂停', exact: true }).click(); await page.getByText('自动生成已暂停。', { exact: true }).waitFor();
    assert.equal(writes.at(-1).path, '/_helper/api/admin/gallery/configs/52/pause'); assert.equal(configs.get(52).enabled, false);
    await edit(52); await model.fill('draft'); acceptDialog = false; await row(1).getByRole('button', { name: /^编辑配置 / }).click();
    assert.equal(await model.inputValue(), 'draft'); acceptDialog = true; await close();
    let releaseRun; holdRun = new Promise(resolve => { releaseRun = resolve; });
    await row(52).getByRole('button', { name: '生成一轮' }).click();
    assert.equal(await row(1).getByRole('button', { name: '生成一轮' }).isDisabled(), true);
    assert.equal(await row(52).getByRole('button', { name: '删除' }).isDisabled(), true);
    releaseRun(); holdRun = null;
    await row(52).getByText('生成中', { exact: true }).waitFor();
    assert.equal(await page.locator('button').filter({ hasText: '终止本轮' }).evaluate(node => node.hidden), true, 'a standalone job has no round to stop');
    assert.equal(await row(1).getByRole('button', { name: '生成一轮' }).isDisabled(), true);
    await page.getByText('本轮生成已结束，可在下方查看作品。', { exact: true }).waitFor();
    assert.equal(writes.at(-1).path, '/_helper/api/admin/gallery/configs/52/run');
    const sharedPanel = page.locator('details.helper-gallery-comparison'); assert.equal(await sharedPanel.getAttribute('open'), null); await sharedPanel.locator(':scope > summary').click();
    await page.locator('[name=gallery_comparison_config_ids][value="1"]').check(); await page.locator('[name=gallery_comparison_config_ids][value="52"]').check(); assert.equal(await page.locator('[name=gallery_comparison_config_ids][value="2"]').isDisabled(), true);
    const commonPrompt = '所有分组请用 SVG 创作相同主题：海边落日。';
    assert.equal(await page.locator('[name=gallery_comparison_prompt]').inputValue(), '请生成一个精美、有创意、可交互的独立 HTML 或 SVG 作品。只输出完整代码，不使用外部资源。');
    await page.locator('[name=gallery_comparison_prompt]').fill(commonPrompt); await page.getByRole('button', { name: '保存同题设置', exact: true }).click(); await page.getByText('同题设置已保存。', { exact: true }).waitFor();
    assert.deepEqual(writes.find(value=>value.path.endsWith('/comparison')&&value.method==='PUT').body, { config_ids: [1,52], prompt: commonPrompt, interval_minutes: 30, enabled: false });
    await sharedPanel.locator(':scope > summary').click(); await row(1).getByRole('button', { name: '同题已暂停', exact: true }).click(); assert.notEqual(await sharedPanel.getAttribute('open'), null, 'membership link opens shared settings');
    await edit(52); assert.equal(await page.locator('[name=gallery_prompt]').count(), 0); assert.equal(await page.locator('[name=gallery_reasoning_effort]').inputValue(), 'default');
    assert.equal(await timeoutControl.isVisible(), true, 'shared participants keep per-group timeout setting');
    await timeoutControl.fill('900'); await page.getByRole('button', { name: '保存配置', exact: true }).click(); await page.getByText('配置已保存。', { exact: true }).waitFor();
    assert.equal(configs.get(52).timeout_seconds, 900);
    assert.equal('prompt' in writes.at(-1).body, false);
    await page.locator('[name=gallery_comparison_enabled]').check(); await page.getByText('同题定时已开启。', { exact: true }).waitFor(); await page.locator('[name=gallery_comparison_enabled]').uncheck(); await page.getByText('同题定时已暂停，当前一轮会继续完成。', { exact: true }).waitFor();
    // A run that finished while the panel was closed, with no client-visible running state to
    // invalidate the cache, must still appear on the next expansion.
    logItems.unshift({ ...failedLog, id: 6, config_name: '关闭期间完成的配置', summary: null, diagnostic: null, error: '模型网关限流或额度受限（HTTP 429），本次不会自动重试' });
    // Opening after a completed standalone run refreshes the cached rows. Wait for that
    // request (not a still-visible cached row) before counting the shared round's reload.
    await Promise.all([page.waitForResponse(response => response.url().includes('/gallery/logs?')), logs.locator('summary').click()]);
    await logs.getByText('关闭期间完成的配置').waitFor(); logItems.shift();
    await failedRow.waitFor(); const beforeComparisonLogReads = logRequests.length;
    await page.getByRole('button', { name: '同题生成一轮', exact: true }).click(); await page.getByText('本轮同题对比已结束，可在下方查看各配置的作品。', { exact: true }).waitFor({ timeout: 8000 }); assert.equal(comparisonRound.status, 'partial');
    await failedRow.waitFor(); assert.equal(logRequests.length, beforeComparisonLogReads + 1); await logs.locator('summary').click();
    // Every round here is simulated locally. Distinguish a stale tab's stop from a
    // subsequent explicit stop, and keep the form locked through the status read-back.
    const sharedRun = sharedPanel.getByRole('button', { name: '同题生成一轮', exact: true });
    const stop = sharedPanel.getByRole('button', { name: '终止本轮', exact: true });
    const prompt = sharedPanel.locator('[name=gallery_comparison_prompt]');
    const participant = value => sharedPanel.locator(`[name=gallery_comparison_config_ids][value="${value}"]`);
    const saveShared = sharedPanel.getByRole('button', { name: '保存同题设置', exact: true });
    await participant(51).check(); await saveShared.click(); await sharedPanel.getByText('同题设置已保存。', { exact: true }).waitFor();
    autoFinishRound = false; await sharedRun.click(); await stop.waitFor();
    const staleID = comparisonRound.id, beforeStops = writes.length;
    acceptDialog = false; await stop.click(); assert.match(lastDialog, /已完成的作品会保留.*排队中的任务不会再开始.*上游的请求仍可能计费/);
    assert.equal(writes.length, beforeStops); acceptDialog = true;
    let releaseStop;
    holdStop = new Promise(resolve => { releaseStop = resolve; });
    const stopRequest = () => page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith('/stop'));
    await Promise.all([stopRequest(), stop.click()]);
    comparisonRound.id = ++roundSequence; // a different round started before the stale POST reached the server
    releaseStop(); holdStop = null;
    await sharedPanel.getByText('该轮次已不存在，请刷新后查看当前轮次', { exact: true }).waitFor();
    assert.deepEqual(writes.slice(beforeStops).map(w => w.path), [`/_helper/api/admin/gallery/comparison/rounds/${staleID}/stop`]);
    assert.equal(await prompt.isDisabled(), true); assert.equal(await participant(51).isDisabled(), true);
    // Loading the catalog during a round can leave a participant's row marked as running.
    const currentID = comparisonRound.id, [first, active] = comparisonRound.items;
    first.status = 'success'; active.status = 'running'; configs.get(active.config_id).running = true;
    await page.getByRole('button', { name: '刷新分组', exact: true }).click(); await row(active.config_id).getByText('生成中', { exact: true }).waitFor();
    holdStop = new Promise(resolve => { releaseStop = resolve; });
    await Promise.all([stopRequest(), stop.click()]); assert.match(lastDialog, new RegExp(`第 ${currentID} 轮`));
    assert.equal(await stop.isDisabled(), true); assert.equal(await saveShared.isDisabled(), true);
    let returnStatus, readStarted;
    const reading = new Promise(resolve => { readStarted = resolve; });
    await page.route('**/_helper/api/admin/gallery/comparison', route => { returnStatus = () => route.fulfill({ status: 503, json: { detail: '状态暂不可用' } }); readStarted(); }, { times: 1 });
    releaseStop(); holdStop = null; await reading;
    assert.equal(await prompt.isDisabled(), true, 'the POST alone does not unlock the form');
    await returnStatus(); await sharedPanel.getByText('未能刷新生成状态：状态暂不可用 请刷新分组确认。', { exact: true }).waitFor();
    assert.equal(await participant(51).isDisabled(), true, 'a failed read-back leaves the form locked');
    await sharedPanel.getByText('本轮已中断，已完成的作品已保留。', { exact: true }).waitFor();
    assert.deepEqual(writes.slice(beforeStops).map(w => w.path), [staleID, currentID].map(value => `/_helper/api/admin/gallery/comparison/rounds/${value}/stop`), 'only reads are retried');
    await stop.waitFor({ state: 'hidden' }); await row(active.config_id).getByText('生成中', { exact: true }).waitFor({ state: 'hidden' });
    const result = sharedPanel.locator('.helper-gallery-admin-round-details'); await result.locator('summary').click();
    assert.match(await result.innerText(), /已中断 2 项 · 成功 1 \/ 3/);
    assert.equal(await result.getByText('已中断', { exact: true }).count(), 2);
    assert.equal(await result.getByText('已完成', { exact: true }).count(), 1);
    assert.equal(await result.getByText('等待生成', { exact: true }).count(), 0);
    await participant(52).uncheck(); await prompt.fill(commonPrompt + ' 修改后'); await saveShared.click();
    await sharedPanel.getByText('同题设置已保存。', { exact: true }).waitFor();
    assert.deepEqual(writes.at(-1).body, { config_ids: [1, 51], prompt: commonPrompt + ' 修改后', interval_minutes: 30, enabled: false });
    assert.equal(comparisonRound.prompt, commonPrompt, 'edits do not rewrite the stopped round');
    autoFinishRound = true;
    await page.locator('[name=gallery_comparison_prompt]').fill(commonPrompt+' 保留编辑。'); rejectComparison=true; await page.getByRole('button',{name:'保存同题设置',exact:true}).click(); await page.getByText('同题设置暂时无法保存，请重试。',{exact:true}).waitFor(); assert.equal(await page.locator('[name=gallery_comparison_prompt]').inputValue(),commonPrompt+' 保留编辑。'); rejectComparison=false;
    await page.getByRole('button',{name:'退出同题配置',exact:true}).click(); await page.getByText('已退出同题配置，作品已保留。',{exact:true}).waitFor(); assert.equal(comparisonConfig,null); assert.equal(comparisonRound.items.length,3); assert.match(await row(1).innerText(),/已暂停/);
    await row(52).getByRole('button',{name:/^查看配置 /}).click(); await page.waitForFunction(()=>window.VIEW_CREATED===true && window.VIEW_SOURCE===52);
    const remove = row(52).getByRole('button', { name: '删除' }), beforeDelete = writes.length;
    acceptDialog = false; await remove.click(); assert.match(lastDialog, /将同时删除该配置下的全部历史作品，且不可恢复/); assert.equal(writes.length, beforeDelete);
    acceptDialog = true; rejectDelete = true; await edit(52); await model.fill('pending'); await remove.click(); await page.getByText('正在生成，不能删除此配置。', { exact: true }).waitFor(); assert.equal(await model.inputValue(), 'pending');
    rejectDelete = false;
    await page.route('**/_helper/api/admin/gallery/comparison', route => route.fulfill({ status: 503, json: { detail: '读取失败' } }), { times: 1 });
    await remove.click(); await page.getByText('配置和历史作品已删除，但预览或同题列表未能刷新。请刷新分组。', { exact: true }).waitFor();
    assert.equal(writes.at(-1).path, '/_helper/api/admin/gallery/configs/52'); assert.equal(writes.at(-1).method, 'DELETE'); assert.equal(configs.has(52), false); assert.equal(configs.get(1).model, 'new-model');
    assert.equal(await card(1).locator('[data-gallery-config-id]').count(), 7);
    await edit(1); await page.locator('[name=gallery_model]').fill('unsaved model retained'); await page.getByRole('button',{name:'刷新分组',exact:true}).click(); assert.equal(await page.locator('[name=gallery_model]').inputValue(),'unsaved model retained'); await close();
    configs.get(2).enabled=true; failOptions=true; await page.getByRole('button',{name:'刷新分组',exact:true}).click(); await page.getByText('分组目录暂不可用：',{exact:false}).waitFor(); assert.equal(await page.locator('[data-gallery-group-id]').count(),3); assert.equal(await page.getByRole('button',{name:'新增分组',exact:true}).isDisabled(),true);
    await row(2).getByRole('button',{name:'暂停',exact:true}).click(); await page.getByText('自动生成已暂停。',{exact:true}).waitFor(); assert.equal(configs.get(2).enabled,false,'options failure cannot prevent stopping an existing job');
    failOptions=false; failCatalog=true; await page.getByRole('button',{name:'刷新分组',exact:true}).click(); await page.getByText('已保存分组目录暂不可用，请稍后刷新。',{exact:true}).waitFor(); assert.equal(await page.locator('[data-gallery-group-id]').count(),3,'cached records remain visible'); assert.equal(await page.getByRole('button',{name:'新增分组',exact:true}).isDisabled(),true,'unconfirmed saved catalog cannot create over an unknown job'); await page.reload(); await page.getByText('无法确认已有配置，请刷新后重试。',{exact:true}).waitFor(); assert.equal(await page.locator('[name=gallery_model]').count(),0); assert.equal(await page.getByRole('button',{name:'新增分组',exact:true}).isDisabled(),true);
    failCatalog=false; await page.getByRole('button',{name:'刷新分组',exact:true}).click(); await row(1).waitFor(); assert.match(await row(1).innerText(),/new-model/); assert.match(await row(1).innerText(),/超高/);
    await page.setViewportSize({width:390,height:844}); await page.evaluate(()=>document.documentElement.classList.add('dark')); await page.waitForTimeout(350); assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true); await capture(page, 'saved-groups-mobile-dark.png');
    await edit(1); await capture(page, 'single-group-editor-mobile.png'); assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true); await close();
    await page.setViewportSize({ width: 1440, height: 1100 }); await page.evaluate(() => document.documentElement.classList.remove('dark'));
    // An opened last-round list must survive the run polling below: it is re-rendered for shared data only.
    await page.locator('details.helper-gallery-comparison').evaluate(node => { node.open = true; });
    const roundDetails = page.locator('details.helper-gallery-admin-round-details');
    if (await roundDetails.getAttribute('open') === null) await roundDetails.locator(':scope > summary').click();
    assert.notEqual(await roundDetails.getAttribute('open'), null, 'the last round starts expanded');
    // A run started by the scheduler after the catalog was loaded is only noticed through a detail read:
    // opening the editor must keep reading until it ends, or every run button stays disabled. The same
    // configuration can be started again later; a finished poll must not count as a running one.
    const editorRun = page.locator('.helper-gallery-admin-form').getByRole('button', { name: '生成一轮', exact: true });
    for (let cycle = 0; cycle < 2; cycle++) {
      configs.get(1).running = true; runReads = 0;
      await edit(1);
      assert.equal(await editorRun.isDisabled(), true, 'the editor opens on the active scheduled run');
      assert.equal(await row(51).getByRole('button', { name: '生成一轮', exact: true }).isDisabled(), true, 'the single slot stays taken');
      await page.waitForFunction(() => [...document.querySelectorAll('.helper-gallery-admin-form button')].some(node => node.textContent.includes('生成一轮') && !node.disabled), null, { timeout: 8000 });
      assert.equal(await row(51).getByRole('button', { name: '生成一轮', exact: true }).isEnabled(), true, 'the finished run releases the slot without a manual refresh');
      if (!cycle) {
        assert.notEqual(await roundDetails.getAttribute('open'), null, 'run polling leaves the opened round expanded');
        configs.get(1).running = false; runReads = 0; await close();
      }
    }
    configs.get(1).running = false; runReads = 0;
    // A poll response that arrives after a pause is stale: it must not switch the saved schedule back on,
    // or the next save would restart the timer.
    configs.get(1).enabled = true; await page.getByRole('button', { name: '刷新分组', exact: true }).click(); await page.waitForFunction(() => document.querySelector('[name=gallery_enabled]')?.checked === true);
    const toggle = page.locator('[name=gallery_enabled]');
    const firstRead = page.waitForResponse(response => response.url().endsWith('/gallery/configs/1') && response.request().method() === 'GET'); firstRead.catch(() => {}); // keep a later failure from being masked by this pending wait
    await editorRun.click(); await page.getByText('任务已提交，正在等待生成结果…', { exact: true }).waitFor(); await firstRead;
    runReads = 0; // The fixture ends a run on its second read; the held read must still report an active run.
    let releaseRead, readHeld; const heldRead = new Promise(resolve => { releaseRead = resolve; }), pollInFlight = new Promise(resolve => { readHeld = resolve; });
    await page.route('**/_helper/api/admin/gallery/configs/1', async route => { const response = await route.fetch(); readHeld(); await heldRead; await route.fulfill({ response }); }, { times: 1 });
    await pollInFlight; // the periodic read now holds the pre-pause state
    await toggle.uncheck(); await page.getByText('自动生成已暂停。', { exact: true }).waitFor(); assert.equal(configs.get(1).enabled, false);
    const staleArrived = page.waitForResponse(response => response.url().endsWith('/gallery/configs/1') && response.request().method() === 'GET'); staleArrived.catch(() => {}); // keep a later failure from being masked by this pending wait
    releaseRead();
    await staleArrived; await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await page.locator('[name=gallery_enabled]').isChecked(), false, 'a stale poll read cannot restore a paused schedule');
    await page.getByText('本轮生成已结束，可在下方查看作品。', { exact: true }).waitFor({ timeout: 8000 });
    assert.equal(await page.locator('[name=gallery_enabled]').isChecked(), false, 'the finished run leaves the schedule paused');
    await close(); configs.get(1).running = false; runReads = 0;
    // A pause that fails invalidates nothing: the poll read already in flight still applies and the
    // active run is read to its end instead of leaving every run button disabled.
    configs.get(1).enabled = true; await edit(1); await page.waitForFunction(() => document.querySelector('[name=gallery_enabled]')?.checked === true);
    const secondRead = page.waitForResponse(response => response.url().endsWith('/gallery/configs/1') && response.request().method() === 'GET'); secondRead.catch(() => {}); // keep a later failure from being masked by this pending wait
    await editorRun.click(); await page.getByText('任务已提交，正在等待生成结果…', { exact: true }).waitFor(); await secondRead;
    runReads = 0;
    let releaseAgain, readHeldAgain; const heldAgain = new Promise(resolve => { releaseAgain = resolve; }), inFlightAgain = new Promise(resolve => { readHeldAgain = resolve; });
    await page.route('**/_helper/api/admin/gallery/configs/1', async route => { const response = await route.fetch(); readHeldAgain(); await heldAgain; await route.fulfill({ response }); }, { times: 1 });
    await inFlightAgain;
    rejectPause = true; await toggle.uncheck(); await page.getByText('暂停失败，请稍后重试。', { exact: true }).waitFor(); rejectPause = false;
    releaseAgain();
    await page.getByText('本轮生成已结束，可在下方查看作品。', { exact: true }).waitFor({ timeout: 8000 });
    assert.equal(await toggle.isChecked(), true, 'the failed pause leaves the schedule as it was');
    await close(); configs.get(1).running = false; runReads = 0;
    // A round holding a blocked legacy config is never requested, by hand or when its timer is
    // switched on. The panel names the configuration; adjusting the participants restores the round.
    const sharedForm = page.locator('form.helper-gallery-comparison-form'), comparisonSummary = sharedPanel.locator(':scope > summary .caption');
    if (await sharedPanel.getAttribute('open') === null) await sharedPanel.locator(':scope > summary').click();
    await page.locator('[name=gallery_comparison_config_ids][value="63"]').check(); await page.locator('[name=gallery_comparison_config_ids][value="64"]').check();
    assert.match(await page.locator('label.check-chip').filter({ has: page.locator('[name=gallery_comparison_config_ids][value="63"]') }).innerText(), /#63（档位重复）/);
    await page.getByRole('button', { name: '保存同题设置', exact: true }).click(); await page.getByText('同题设置已保存。', { exact: true }).waitFor();
    assert.deepEqual(comparisonConfig.config_ids, [63, 64]);
    await sharedForm.getByText('配置 #63 的旧「关闭」思考强度现按「默认」使用，与同分组另一配置的模型、Key、接口格式和档位重复；本轮不会生成，也不会开启定时。请调整参测配置，或为其选择不同思考强度。', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: '同题生成一轮', exact: true }).isDisabled(), true);
    assert.equal(await page.locator('[name=gallery_comparison_enabled]').isDisabled(), true);
    // The saved switch and the next-run time agree with the refusal: no upcoming round is promised.
    await page.getByText('参测配置的旧「关闭」档位与同分组另一配置重复，本轮不会按定时生成；请调整参测配置或为其选择不同档位。', { exact: true }).waitFor();
    assert.match(await comparisonSummary.innerText(), /2 个参与配置 · 定时已暂停 · 档位重复$/);
    await capture(page, 'legacy-none-comparison-conflict.png');
    const comparisonRunsBefore = writes.filter(value => value.path.endsWith('/comparison/run')).length;
    // Resolving the pair by the other setup's edit refreshes the saved round as well: the panel stops
    // refusing and an unsaved draft survives, without leaving the comparison or reloading by hand.
    // Nothing is generated here; only the button is checked.
    await page.locator('[name=gallery_comparison_prompt]').fill(commonPrompt + ' 未保存草稿');
    await edit(64); await page.locator('[name=gallery_reasoning_effort]').selectOption('high');
    // The editor closes only after the save and the conflict refresh have both completed.
    await page.getByRole('button', { name: '保存配置', exact: true }).click(); await page.locator('[name=gallery_model]').waitFor({ state: 'hidden', timeout: 8000 });
    assert.equal(await sharedForm.locator('.helper-gallery-admin-conflict').innerText(), '');
    assert.equal(await sharedForm.getByText('参测配置的旧「关闭」档位与同分组另一配置重复，本轮不会按定时生成；请调整参测配置或为其选择不同档位。', { exact: true }).count(), 0);
    assert.doesNotMatch(await comparisonSummary.innerText(), /档位重复/);
    assert.doesNotMatch(await row(63).innerText(), /档位重复/);
    assert.equal(await page.locator('[name=gallery_comparison_prompt]').inputValue(), commonPrompt + ' 未保存草稿', 'an unsaved comparison draft survives the refresh');
    // With an unsaved draft the run button stays disabled by design; committing the draft shows the round is allowed again.
    await page.getByRole('button', { name: '保存同题设置', exact: true }).click();
    await page.waitForFunction(() => [...document.querySelectorAll('button')].some(node => node.textContent.includes('同题生成一轮') && !node.disabled), null, { timeout: 8000 });
    assert.deepEqual(comparisonConfig.config_ids, [63, 64]);
    await page.getByRole('button', { name: '退出同题配置', exact: true }).click(); await page.getByText('已退出同题配置，作品已保留。', { exact: true }).waitFor(); assert.equal(comparisonConfig, null);
    // Outside a comparison, deleting the other setup recovers the blocked row the same way.
    assert.match(await row(65).innerText(), /档位重复/); assert.equal(await runButton(65).isDisabled(), true);
    await row(66).getByRole('button', { name: '删除', exact: true }).click(); await page.getByText('配置和历史作品已删除。', { exact: true }).waitFor();
    assert.equal(configs.has(66), false); assert.doesNotMatch(await row(65).innerText(), /档位重复/); assert.equal(await runButton(65).isDisabled(), false, 'the row blocked by the deleted setup recovers on its own');
    assert.equal(writes.filter(value => value.path.endsWith('/comparison/run')).length, comparisonRunsBefore, 'no round was requested while a conflict was being resolved');
    // Past runs keep the level they were sent with, including the retired one, in the row and in the copy.
    const noneLog = { ...otherLog, id: 7, config_id: 61, config_name: '旧关闭档位', model: 'legacy-model', api_format: 'chat', reasoning_effort: 'none', status: 'failed', error: '模型输出在到达长度上限时被截断，未得到可展示的作品；可降低思考强度、缩短提示词或更换模型，本次不会自动重试', diagnostic: 'chat items=message parts=text thought=0 status=length reason=-', summary: null };
    logItems.unshift(noneLog);
    try {
      await Promise.all([page.waitForResponse(response => response.url().includes('/gallery/logs?')), logs.locator('summary').click()]);
      const historyRow = logs.getByRole('row').filter({ hasText: '旧关闭档位' }); await historyRow.waitFor();
      assert.match(await historyRow.innerText(), /legacy-model · 无 · 当前接口 Chat Completions/);
      await historyRow.getByRole('button', { name: '复制该条诊断' }).click();
      assert.match(await page.evaluate(() => window.COPIED), /配置「旧关闭档位」#61（[\s\S]*思考强度 无[\s\S]*诊断：chat items=message parts=text thought=0 status=length reason=-$/);
    } finally { logItems.shift(); if (await logs.getAttribute('open') !== null) await logs.locator('summary').click(); }
    configs.clear(); keys=[]; comparisonConfig=null; await page.reload(); await page.getByText('还没有配置模型分组',{exact:true}).waitFor(); await page.getByText('已读取 4 个上游分组，尚无可用的分组 API Key。',{exact:false}).waitFor(); assert.equal(await page.getByRole('button',{name:'新增分组',exact:true}).isEnabled(),true); await capture(page, 'empty-no-key.png');
    keyError='可用 Key 查询失败'; await page.getByRole('button',{name:'刷新分组',exact:true}).click(); await page.getByText('API Key 目录暂不可用，请刷新后确认可用的分组 Key。',{exact:true}).waitFor();
    assert.equal(await page.evaluate(()=>localStorage.length+sessionStorage.length),0); await page.locator('.helper-gallery-admin-preview > summary').click(); await page.waitForFunction(()=>window.VIEW_CREATED===true); await page.evaluate(()=>document.getElementById('admin').remove()); await page.waitForFunction(()=>window.VIEW_DESTROYED===true); assert.deepEqual(errors,[]);
    console.log(JSON.stringify({passed:true,screenshots,checks:['persisted list without automatic form/grid','same-group add/edit/select by config ID and Key ownership', 'single run and in-flight guard', 'cancel, conflict and confirmed config deletion','scheduled run noticed on editor open releases the run buttons','opened round list survives run polling','stale poll read dropped after a pause','failed pause keeps polling the active run','Key names, reasoning strength and per-group timeout safe payload','native switch geometry','revoked-key and options-failure pause','official no-Key groups remain visible','new saves and failed edits retained','shared membership links and operations','stale stop never targets a newer round','stop read-back recovery, preserved work and editing participants/prompt','refresh retains draft and jobs','catalog failure and retry','meaningful empty state','mobile/dark and lazy-view cleanup','retired none level is neither offered nor submitted','converted legacy none equal to a sibling is kept, named and never run','round holding a blocked config is refused until the participants change','history keeps the level a past run was sent with']},null,2));
  } finally { await browser.close(); await new Promise(resolve=>server.close(resolve)); }
})().catch(error=>{console.error(error);process.exitCode=1});
