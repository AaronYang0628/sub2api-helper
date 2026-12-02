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
]);
const upstreamGroups = [1, 2, 3, 4].map(id => ({ id, name: `官方分组 ${id}`, platform: 'openai', status: 'active' }));
let keys = [{ id: 10, name: 'Primary team key', group_id: 1, group_name: '第一组' }, { id: 30, name: 'New group key', group_id: 3, group_name: '第三组' }];
const writes = [], errors = [], logRequests = [];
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
const member = configID => comparisonConfig?.config_ids.includes(configID) || false;
function detail(configID) { return { group: { ...configs.get(configID), comparison_member: member(configID) }, stats: { success_24h: 1, failed_24h: 0, total: 1 }, works: configID === 2 ? [failedLog] : [] }; }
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
        else output = { groups: [...configs.values()].map(group => ({ ...group, comparison_member: member(group.config_id) })), timezone: 'Asia/Shanghai', default_timeout_seconds: 300 };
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
      } else if (/^\/_helper\/api\/admin\/gallery\/comparison(?:\/(?:run|pause))?$/.test(url.pathname)) {
        if (req.method !== 'GET') writes.push({ path: url.pathname, method: req.method, body });
        if (req.method === 'DELETE') comparisonConfig = null;
        else if (req.method === 'PUT') {
          if (rejectComparison) { status = 422; output = { detail: '同题设置暂时无法保存，请重试。' }; }
          else comparisonConfig = { ...body, next_at: body.enabled ? '2026-11-19T00:00:00Z' : null, running: false };
        } else if (url.pathname.endsWith('/pause')) comparisonConfig.enabled = false;
        else if (url.pathname.endsWith('/run')) {
          comparisonConfig.running = true; comparisonReads = 0;
          comparisonRound = { id: 1, prompt: comparisonConfig.prompt, status: 'running', items: comparisonConfig.config_ids.map((configID, index) => ({ config_id: configID, group_id: configs.get(configID).group_id, name: configs.get(configID).name, model: configs.get(configID).model, status: index ? 'queued' : 'running' })) };
        } else if (comparisonRound?.status === 'running' && ++comparisonReads > 1) {
          comparisonRound.status = 'partial'; comparisonConfig.running = false;
          comparisonRound.items.forEach((item, index) => { item.status = index ? 'failed' : 'success'; });
        }
        output ??= { config: comparisonConfig, round: comparisonRound, timezone: 'Asia/Shanghai' };
      } else if (url.pathname === '/_helper/api/admin/gallery/configs' && req.method === 'POST') {
        writes.push({ path: url.pathname, method: req.method, body });
        if (rejectSave) { status = 409; output = { detail: '所选 Key 已失效，请刷新后重试。' }; }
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
        } else if (req.method === 'PUT') {
          if (rejectSave) { status = 422; output = { detail: '所选 Key 已失效，请刷新后重试。' }; }
          else { configs.set(configID, { ...configs.get(configID), ...body, config_id: configID }); output = detail(configID); }
        } else if (match[2] === '/pause') { if (rejectPause) { status = 503; output = { detail: '暂停失败，请稍后重试。' }; } else { configs.get(configID).enabled = false; output = detail(configID); } }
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
    assert.deepEqual(writes[0].body, { name: malicious, model: 'new-model', key_id: 10, api_format: 'responses', reasoning_effort: 'xhigh', interval_minutes: 45, timeout_seconds: 600, enabled: false });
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
    assert.equal(await card(1).locator('[data-gallery-config-id]').count(), 2);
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
    await page.locator('[name=gallery_comparison_prompt]').fill(commonPrompt+' 保留编辑。'); rejectComparison=true; await page.getByRole('button',{name:'保存同题设置',exact:true}).click(); await page.getByText('同题设置暂时无法保存，请重试。',{exact:true}).waitFor(); assert.equal(await page.locator('[name=gallery_comparison_prompt]').inputValue(),commonPrompt+' 保留编辑。'); rejectComparison=false;
    await page.getByRole('button',{name:'退出同题配置',exact:true}).click(); await page.getByText('已退出同题配置，作品已保留。',{exact:true}).waitFor(); assert.equal(comparisonConfig,null); assert.equal(comparisonRound.items.length,2); assert.match(await row(1).innerText(),/已暂停/);
    await row(52).getByRole('button',{name:/^查看配置 /}).click(); await page.waitForFunction(()=>window.VIEW_CREATED===true && window.VIEW_SOURCE===52);
    const remove = row(52).getByRole('button', { name: '删除' }), beforeDelete = writes.length;
    acceptDialog = false; await remove.click(); assert.match(lastDialog, /将同时删除该配置下的全部历史作品，且不可恢复/); assert.equal(writes.length, beforeDelete);
    acceptDialog = true; rejectDelete = true; await edit(52); await model.fill('pending'); await remove.click(); await page.getByText('正在生成，不能删除此配置。', { exact: true }).waitFor(); assert.equal(await model.inputValue(), 'pending');
    rejectDelete = false;
    await page.route('**/_helper/api/admin/gallery/comparison', route => route.fulfill({ status: 503, json: { detail: '读取失败' } }), { times: 1 });
    await remove.click(); await page.getByText('配置和历史作品已删除，但预览或同题列表未能刷新。请刷新分组。', { exact: true }).waitFor();
    assert.equal(writes.at(-1).path, '/_helper/api/admin/gallery/configs/52'); assert.equal(writes.at(-1).method, 'DELETE'); assert.equal(configs.has(52), false); assert.equal(configs.get(1).model, 'new-model');
    assert.equal(await card(1).locator('[data-gallery-config-id]').count(), 1);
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
    configs.clear(); keys=[]; comparisonConfig=null; await page.reload(); await page.getByText('还没有配置模型分组',{exact:true}).waitFor(); await page.getByText('已读取 4 个上游分组，尚无可用的分组 API Key。',{exact:false}).waitFor(); assert.equal(await page.getByRole('button',{name:'新增分组',exact:true}).isEnabled(),true); await capture(page, 'empty-no-key.png');
    keyError='可用 Key 查询失败'; await page.getByRole('button',{name:'刷新分组',exact:true}).click(); await page.getByText('API Key 目录暂不可用，请刷新后确认可用的分组 Key。',{exact:true}).waitFor();
    assert.equal(await page.evaluate(()=>localStorage.length+sessionStorage.length),0); await page.locator('.helper-gallery-admin-preview > summary').click(); await page.waitForFunction(()=>window.VIEW_CREATED===true); await page.evaluate(()=>document.getElementById('admin').remove()); await page.waitForFunction(()=>window.VIEW_DESTROYED===true); assert.deepEqual(errors,[]);
    console.log(JSON.stringify({passed:true,screenshots,checks:['persisted list without automatic form/grid','same-group add/edit/select by config ID and Key ownership', 'single run and in-flight guard', 'cancel, conflict and confirmed config deletion','scheduled run noticed on editor open releases the run buttons','opened round list survives run polling','stale poll read dropped after a pause','failed pause keeps polling the active run','Key names, reasoning strength and per-group timeout safe payload','native switch geometry','revoked-key and options-failure pause','official no-Key groups remain visible','new saves and failed edits retained','shared membership links and operations','refresh retains draft and jobs','catalog failure and retry','meaningful empty state','mobile/dark and lazy-view cleanup']},null,2));
  } finally { await browser.close(); await new Promise(resolve=>server.close(resolve)); }
})().catch(error=>{console.error(error);process.exitCode=1});
